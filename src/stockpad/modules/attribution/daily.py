"""Daily attribution: why did the portfolio move on a day (Phase 3, steps 1 to 3 of attribution).

Each holding's return on the day is split into the market, size, value and momentum factors, a
baseline (the risk-free rate plus the holding's own average excess return) and a specific part,
which is what the factors do not explain. The parts are added up across holdings in dollars, so
they sum exactly to the portfolio's change on the day.

    r = baseline + sum(beta_k * factor_k) + specific        (per holding, per day)

Point in time (invariant 2). `report_as_of` is when the explanation is made. Prices, factor returns,
splits and dividends must be known by then. The betas that explain a day are estimated on the 252
days strictly before it, so the day cannot explain itself.

Two limits, both reported, never hidden:
- **Factor lag.** The factor library publishes about a month late. Days after its newest one are
  split with stand-in factor returns estimated from ETFs (ADR 0023, `standin.py`), marked
  `estimated`; betas are still fitted on published days only. Without the stand-ins (ETF prices
  missing) those days cannot be attributed (`Unattributable`).
- **Pro forma.** There is one holdings snapshot, so any day before it is explained as if you held
  today's positions then (`pro_forma`). That is an exercise on your current portfolio, not a record
  of what you owned.

Not done: a sector factor, and the look-through roll-up (each fund is regressed as one security).
"""

import math
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd
from sqlalchemy import Connection, text

from stockpad.graph.snapshots import live_snapshots
from stockpad.modules.attribution.loadings import (
    FACTORS,
    MIN_OBS,
    WINDOW,
    choose_ticker,
    fit,
    load_factors,
    load_price_series,
    total_returns,
)
from stockpad.modules.attribution.standin import StandIns, stand_in_factors

PART_OF = {"Mkt-RF": "market", "SMB": "size", "HML": "value", "MOM": "momentum"}
PARTS = ("market", "size", "value", "momentum", "baseline", "specific")


@dataclass(frozen=True)
class HoldingData:
    security_id: int
    name: str
    ticker: str
    qty: float
    closes: pd.Series  # unadjusted, by trading date
    returns: pd.Series  # total returns, by trading date
    excess: pd.Series  # returns minus the risk-free rate


@dataclass(frozen=True)
class AttributionData:
    report_as_of: datetime
    snapshot_as_of: datetime
    cash: float
    factors: pd.DataFrame  # decimal fractions, one row per trading day, plus RF
    holdings: list[HoldingData]
    unpriced: list[str] = field(default_factory=list)  # held but no price history
    stand_ins: StandIns | None = None  # ETF stand-ins for the days after the library's newest

    @property
    def estimated(self) -> frozenset[date]:
        """Days whose factor returns are stand-ins, not published values."""
        return frozenset(self.stand_ins.returns.index) if self.stand_ins else frozenset()

    @property
    def published(self) -> pd.DataFrame:
        """The factor returns the library published: the only ones betas are fitted on."""
        return self.factors.drop(index=list(self.estimated))


def beta_history(excess: pd.Series, day: date, data: AttributionData) -> pd.Series:
    """The excess returns that estimate the betas explaining `day`: the WINDOW published days
    strictly before it. Stand-in days never feed a beta."""
    estimated = data.estimated
    return excess[[d < day and d not in estimated for d in excess.index]].tail(WINDOW)


@dataclass(frozen=True)
class HoldingAttribution:
    name: str
    ticker: str
    start_value: float
    day_return: float
    dollars: dict[str, float]  # by part
    n: int  # days behind the betas
    r_squared: float


@dataclass(frozen=True)
class DayAttribution:
    day: date
    start_value: float  # holdings at the previous close plus cash
    change: float  # dollars
    dollars: dict[str, float]  # by part; sums to `change`
    holdings: list[HoldingAttribution]
    skipped: list[tuple[str, str]]  # (holding, why it could not be explained)
    pro_forma: bool
    estimated: bool = False  # the factor returns that day are ETF stand-ins (ADR 0023)
    # On a stand-in day: one standard deviation, in dollars, of the factor parts' error, from the
    # stand-ins' calibration. That much may belong to the specific part instead, or the other way.
    factor_sd: float | None = None


@dataclass(frozen=True)
class Unattributable:
    day: date
    reason: str


def decompose(
    day_return: float,
    rf: float,
    alpha: float,
    betas: dict[str, float],
    factor_day: dict[str, float],
) -> dict[str, float]:
    """Split one day's return into parts that add up to it exactly."""
    parts = {PART_OF[k]: betas[k] * factor_day[k] for k in FACTORS}
    parts["baseline"] = rf + alpha
    parts["specific"] = day_return - sum(parts.values())
    return parts


def load_attribution_data(conn: Connection, report_as_of: datetime) -> AttributionData | None:
    """Everything attribution needs, read once, all known by `report_as_of`."""
    snap = live_snapshots(conn, report_as_of)
    published = load_factors(conn, report_as_of)
    if not snap or published.empty:
        return None
    stand_ins = stand_in_factors(conn, report_as_of, published)
    factors = pd.concat([published, stand_ins.returns]).sort_index() if stand_ins else published
    calendar = list(factors.index)
    cash = 0.0
    # The same security in two accounts is one holding: quantities are added up first.
    held: dict[int, tuple[str, float]] = {}
    for account_id, account_snap in snap.items():
        rows = conn.execute(
            text(
                """
                SELECT h.security_id, e.name, h.qty FROM holding h
                JOIN entity e ON e.id = h.security_id
                WHERE h.account_id = :a AND h.as_of = :snap AND h.known_at <= :t
                """
            ),
            {"a": account_id, "snap": account_snap, "t": report_as_of},
        ).all()
        amount = conn.execute(
            text(
                "SELECT amount FROM cash_balance "
                "WHERE account_id = :a AND as_of = :snap AND known_at <= :t"
            ),
            {"a": account_id, "snap": account_snap, "t": report_as_of},
        ).scalar_one_or_none()
        cash += float(amount or 0)
        for security_id, name, qty in rows:
            earlier = held.get(security_id)
            held[security_id] = (name, float(qty) + (earlier[1] if earlier else 0.0))
    holdings: list[HoldingData] = []
    unpriced: list[str] = []
    for security_id, (name, qty) in held.items():
        ticker = choose_ticker(conn, security_id, report_as_of)
        if ticker is None:
            unpriced.append(name)
            continue
        prices = load_price_series(conn, security_id, ticker, report_as_of)
        returns = total_returns(prices.closes, calendar, prices.dividends, prices.split_factors)
        excess = (returns - factors["RF"].reindex(returns.index)).dropna()
        holdings.append(HoldingData(security_id, name, ticker, qty, prices.closes, returns, excess))
    snapshot_as_of = max(snap.values())
    return AttributionData(
        report_as_of, snapshot_as_of, cash, factors, holdings, unpriced, stand_ins
    )


def attribute_day(data: AttributionData, day: date) -> DayAttribution | Unattributable:
    calendar = list(data.factors.index)
    if day not in data.factors.index:
        return Unattributable(
            day, "no factor returns known for that day (not a trading day, or too recent)"
        )
    position = calendar.index(day)
    if position == 0:
        return Unattributable(day, "no earlier trading day")
    previous = calendar[position - 1]
    factor_day = {k: float(data.factors.loc[day, k]) for k in FACTORS}
    rf = float(data.factors.loc[day, "RF"])
    if any(math.isnan(v) for v in factor_day.values()):
        return Unattributable(day, "no stand-in factor returns for that day (an ETF had no price)")

    exposure = dict.fromkeys(FACTORS, 0.0)  # dollars times beta, by factor
    total_dollars = dict.fromkeys(PARTS, 0.0)
    start_total = data.cash
    holdings: list[HoldingAttribution] = []
    skipped: list[tuple[str, str]] = [(name, "no price history") for name in data.unpriced]
    for h in data.holdings:
        if day not in h.returns.index or previous not in h.closes.index:
            skipped.append((h.name, "no price for the day or the day before"))
            continue
        history = beta_history(h.excess, day, data)
        if len(history) < MIN_OBS:
            skipped.append((h.name, f"only {len(history)} earlier days of history"))
            continue
        r_squared, betas, _ = fit(history, data.published[list(FACTORS)])
        parts = decompose(float(h.returns[day]), rf, betas["const"], betas, factor_day)
        start_value = h.qty * float(h.closes[previous])
        for k in FACTORS:
            exposure[k] += start_value * betas[k]
        dollars = {k: start_value * v for k, v in parts.items()}
        for k, v in dollars.items():
            total_dollars[k] += v
        start_total += start_value
        holdings.append(
            HoldingAttribution(
                h.name,
                h.ticker,
                start_value,
                float(h.returns[day]),
                dollars,
                len(history),
                r_squared,
            )
        )
    if not holdings:
        return Unattributable(day, "; ".join(f"{n}: {why}" for n, why in skipped) or "no holdings")
    return DayAttribution(
        day=day,
        start_value=start_total,
        change=sum(total_dollars.values()),
        dollars=total_dollars,
        holdings=holdings,
        skipped=skipped,
        pro_forma=data.snapshot_as_of.date() > day,
        estimated=day in data.estimated,
        factor_sd=_factor_sd(data, day, exposure),
    )


def _factor_sd(data: AttributionData, day: date, exposure: dict[str, float]) -> float | None:
    """One standard deviation, in dollars, of the factor parts on a stand-in day: each factor's
    stand-in error times the portfolio's dollar beta to it, the factors taken as independent."""
    if data.stand_ins is None or day not in data.estimated:
        return None
    calibrations = data.stand_ins.calibrations
    return math.sqrt(sum((exposure[k] * calibrations[k].residual_sd) ** 2 for k in FACTORS))


def attribute_range(data: AttributionData, start: date, end: date) -> list[DayAttribution]:
    """Every day in [start, end] that can be explained. Days that cannot are left out."""
    out: list[DayAttribution] = []
    for day in data.factors.index:
        if start <= day <= end:
            result = attribute_day(data, day)
            if isinstance(result, DayAttribution):
                out.append(result)
    return out
