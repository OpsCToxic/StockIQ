"""Look-through roll-up: attribute the portfolio's move to the companies inside it (Phase 3).

`daily.py` regresses each holding as one security. For a fund that hides who did what: TSLL's
move is Tesla's move at about twice the size, and VOO's is five hundred companies. Here each
company inside a holding is decomposed on its own, with its own loadings, then weighted by the
exposure the portfolio has to it through that holding:

    holding change = sum over companies (exposure dollars x company return) + fund difference

The exposure weights are the look-through paths (`graph/exposure.py`): funded stock at its fund
weight and swap exposure at notional over net assets, so TSLL reaches Tesla at about 2x. The
fund difference is what the companies do not account for: fees, swap financing, cash, stale
fund weights, and any constituent without prices. It is shown, never folded into a company.

Same rules as `daily.py`: everything known by `report_as_of`; the betas for a day come from the 252
days strictly before it; a company with fewer than MIN_OBS earlier days has no loadings and its
whole move is shown as specific, flagged. Weights come from today's holdings and the latest fund
reports, so earlier days are pro forma.
"""

from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from sqlalchemy import Connection

from stockpad.graph.exposure import Exposure
from stockpad.modules.attribution.daily import (
    PARTS,
    AttributionData,
    Unattributable,
    beta_history,
    decompose,
)
from stockpad.modules.attribution.loadings import (
    FACTORS,
    MIN_OBS,
    choose_ticker,
    fit,
    load_price_series,
    total_returns,
)


@dataclass(frozen=True)
class CompanyData:
    entity_id: int
    name: str
    ticker: str
    returns: pd.Series
    excess: pd.Series


@dataclass(frozen=True)
class LookThroughData:
    base: AttributionData
    companies: dict[int, CompanyData]
    # holding security id -> [(company id, exposure as a multiple of the holding's value, kind)]
    weights: dict[int, list[tuple[int, float, str]]]
    no_prices: dict[int, str] = field(default_factory=dict)  # company id -> name, no usable prices


@dataclass(frozen=True)
class CompanyContribution:
    entity_id: int
    name: str
    ticker: str
    kind: str  # "direct" | "fund" | "swap"
    exposure: float  # dollars at the previous close
    day_return: float
    dollars: dict[str, float]  # by part; sums to exposure x day_return
    has_loadings: bool


@dataclass(frozen=True)
class HoldingLookThrough:
    name: str
    ticker: str
    start_value: float
    actual_change: float  # the holding's own move, in dollars
    companies: list[CompanyContribution]
    fund_difference: float  # actual change minus what the companies add up to
    uncovered_weight: float  # exposure (multiple of the holding) with no price for the day


@dataclass(frozen=True)
class LookThroughDay:
    day: date
    holdings: list[HoldingLookThrough]
    dollars: dict[str, float]  # companies only, by part
    fund_difference: float
    change: float  # the sum of the holdings' own moves
    pro_forma: bool

    def top_by_specific(self, n: int = 3) -> list[CompanyContribution]:
        """The companies whose own unexplained move is largest, merged across holdings."""
        merged = self.top_companies(len(self.holdings) * 1000)
        return sorted(merged, key=lambda c: abs(c.dollars["specific"]), reverse=True)[:n]

    def top_companies(self, n: int = 5) -> list[CompanyContribution]:
        """Contributions merged across holdings (Tesla through TSLL and VOO is one line)."""
        merged: dict[int, CompanyContribution] = {}
        for h in self.holdings:
            for c in h.companies:
                old = merged.get(c.entity_id)
                if old is None:
                    merged[c.entity_id] = c
                else:
                    dollars = {k: old.dollars[k] + c.dollars[k] for k in PARTS}
                    merged[c.entity_id] = CompanyContribution(
                        c.entity_id, c.name, c.ticker, "mixed", old.exposure + c.exposure,
                        c.day_return, dollars, old.has_loadings and c.has_loadings,
                    )  # fmt: skip
        return sorted(merged.values(), key=lambda c: abs(sum(c.dollars.values())), reverse=True)[:n]


def load_lookthrough_data(conn: Connection, base: AttributionData, x: Exposure) -> LookThroughData:
    """Prices and returns for every company the holdings reach, known by the report date."""
    calendar = list(base.factors.index)
    # Each path is a share of its holding's value in the same exposure, so the weights cannot
    # mix two reads of the holdings.
    weights: dict[int, dict[tuple[int, str], float]] = {}
    for p in x.paths:
        value = float(x.holding_value.get(p.holding_id, 0))
        if not value:
            continue
        key = (p.company_id, p.kind)
        weights.setdefault(p.holding_id, {})
        weights[p.holding_id][key] = weights[p.holding_id].get(key, 0.0) + float(p.value) / value
    companies: dict[int, CompanyData] = {}
    no_prices: dict[int, str] = {}
    for company_id in {c for w in weights.values() for c, _ in w}:
        name = x.names.get(company_id, str(company_id))
        ticker = choose_ticker(conn, company_id, base.report_as_of)
        if ticker is None:
            no_prices[company_id] = name
            continue
        prices = load_price_series(conn, company_id, ticker, base.report_as_of)
        returns = total_returns(prices.closes, calendar, prices.dividends, prices.split_factors)
        excess = (returns - base.factors["RF"].reindex(returns.index)).dropna()
        companies[company_id] = CompanyData(company_id, name, ticker, returns, excess)
    return LookThroughData(
        base,
        companies,
        {h: [(c, w, k) for (c, k), w in ws.items()] for h, ws in weights.items()},
        no_prices,
    )


def attribute_day_lookthrough(data: LookThroughData, day: date) -> LookThroughDay | Unattributable:
    base = data.base
    calendar = list(base.factors.index)
    if day not in base.factors.index:
        return Unattributable(day, "no factor returns known for that day")
    position = calendar.index(day)
    if position == 0:
        return Unattributable(day, "no earlier trading day")
    previous = calendar[position - 1]
    factor_day = {k: float(base.factors.loc[day, k]) for k in FACTORS}
    rf = float(base.factors.loc[day, "RF"])
    if any(v != v for v in factor_day.values()):  # NaN: a stand-in day with no ETF price
        return Unattributable(day, "no stand-in factor returns for that day (an ETF had no price)")
    factor_frame = base.published[list(FACTORS)]  # betas come from published days only
    fits: dict[int, tuple[dict[str, float], bool] | None] = {}

    def loadings(company: CompanyData) -> tuple[dict[str, float], bool] | None:
        if company.entity_id not in fits:
            history = beta_history(company.excess, day, base)
            fits[company.entity_id] = (
                (fit(history, factor_frame)[1], True) if len(history) >= MIN_OBS else None
            )
        return fits[company.entity_id]

    holdings: list[HoldingLookThrough] = []
    totals = dict.fromkeys(PARTS, 0.0)
    for h in base.holdings:
        if day not in h.returns.index or previous not in h.closes.index:
            continue
        start_value = h.qty * float(h.closes[previous])
        actual = start_value * float(h.returns[day])
        contributions: list[CompanyContribution] = []
        uncovered = 0.0
        for company_id, weight, kind in data.weights.get(h.security_id, []):
            company = data.companies.get(company_id)
            if company is None or day not in company.returns.index:
                uncovered += weight
                continue
            exposure = weight * start_value
            r = float(company.returns[day])
            fitted = loadings(company)
            if fitted is None:  # no loadings: all of the move is shown as specific, and flagged
                parts = dict.fromkeys(PARTS, 0.0)
                parts["specific"] = r
            else:
                betas = fitted[0]
                parts = decompose(r, rf, betas["const"], betas, factor_day)
            dollars = {k: exposure * v for k, v in parts.items()}
            for k, v in dollars.items():
                totals[k] += v
            contributions.append(
                CompanyContribution(
                    company_id,
                    company.name,
                    company.ticker,
                    kind,
                    exposure,
                    r,
                    dollars,
                    fitted is not None,
                )  # fmt: skip
            )
        implied = sum(sum(c.dollars.values()) for c in contributions)
        holdings.append(
            HoldingLookThrough(
                h.name, h.ticker, start_value, actual, contributions, actual - implied, uncovered
            )
        )
    if not holdings:
        return Unattributable(day, "no holding has a price for the day")
    return LookThroughDay(
        day=day,
        holdings=holdings,
        dollars=totals,
        fund_difference=sum(h.fund_difference for h in holdings),
        change=sum(h.actual_change for h in holdings),
        pro_forma=base.snapshot_as_of.date() > day,
    )
