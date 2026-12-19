from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from stockiq.modules.attribution.daily import PARTS, AttributionData, HoldingData, Unattributable
from stockiq.modules.attribution.lookthrough import (
    CompanyData,
    LookThroughData,
    LookThroughDay,
    attribute_day_lookthrough,
)

REPORT = datetime(2030, 1, 1, tzinfo=UTC)
N = 300


def weekdays(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def build(
    company_days: int = N, leverage_error: float = 0.0, company_priced: bool = True
) -> tuple[LookThroughData, list[date]]:
    """A fund that is 2x one company, whose last day has a big move the factors do not explain."""
    rng = np.random.default_rng(1)
    cal = weekdays(N)
    factors = pd.DataFrame(
        rng.normal(0, 0.01, (N, 4)), index=cal, columns=["Mkt-RF", "SMB", "HML", "MOM"]
    )
    factors["RF"] = 0.0001
    company_r = pd.Series(
        1.1 * factors["Mkt-RF"].to_numpy() + rng.normal(0, 0.003, N), index=cal, dtype=float
    )
    company_r.iloc[-1] = -0.15  # the day to explain: far outside what the factors predict
    fund_r = (2.0 + leverage_error) * company_r

    def closes(r: pd.Series) -> pd.Series:
        return pd.Series(50.0 * (1 + r.fillna(0)).cumprod().to_numpy(), index=cal)

    def holding() -> HoldingData:
        r = fund_r.iloc[1:]
        return HoldingData(
            10, "Test 2x Fund", "TWOX", 100.0, closes(fund_r), r, r - factors["RF"].iloc[1:]
        )

    c_r = company_r.iloc[N - company_days :].iloc[1:]
    company = CompanyData(1, "Test Co", "TST", c_r, c_r - factors["RF"].reindex(c_r.index))
    base = AttributionData(REPORT, REPORT, 0.0, factors, [holding()])
    companies = {1: company} if company_priced else {}
    return LookThroughData(base, companies, {10: [(1, 2.0, "swap")]}), cal


def run(data: LookThroughData, day: date) -> LookThroughDay:
    result = attribute_day_lookthrough(data, day)
    assert isinstance(result, LookThroughDay)
    return result


def test_a_2x_fund_reaches_its_company_at_twice_the_fund_value() -> None:
    data, cal = build()
    h = run(data, cal[-1]).holdings[0]
    (c,) = h.companies
    assert c.exposure == pytest.approx(2.0 * h.start_value)
    assert c.kind == "swap" and c.has_loadings is True
    assert c.day_return == pytest.approx(-0.15)


def test_the_companys_parts_add_up_to_exposure_times_its_return() -> None:
    data, cal = build()
    (c,) = run(data, cal[-1]).holdings[0].companies
    assert sum(c.dollars.values()) == pytest.approx(c.exposure * c.day_return)
    assert set(c.dollars) == set(PARTS)
    # The move far outside what the factors predict lands in the specific part.
    assert abs(c.dollars["specific"]) > 0.8 * abs(sum(c.dollars.values()))


def test_when_the_fund_is_exactly_the_companies_there_is_no_fund_difference() -> None:
    data, cal = build()
    day = run(data, cal[-1])
    assert day.holdings[0].fund_difference == pytest.approx(0.0, abs=1e-6)
    assert day.change == pytest.approx(
        sum(sum(c.dollars.values()) for c in day.holdings[0].companies)
    )


def test_what_the_companies_do_not_account_for_is_the_fund_difference_not_hidden() -> None:
    data, cal = build(leverage_error=0.1)  # the fund really ran at 2.1x, the weight says 2.0x
    h = run(data, cal[-1]).holdings[0]
    implied = sum(sum(c.dollars.values()) for c in h.companies)
    assert h.fund_difference == pytest.approx(h.actual_change - implied)
    assert h.fund_difference == pytest.approx(0.1 * h.start_value * -0.15)  # the 0.1x it missed


def test_a_company_with_no_price_leaves_its_weight_uncovered_and_the_move_in_the_difference() -> (
    None
):
    data, cal = build(company_priced=False)
    h = run(data, cal[-1]).holdings[0]
    assert h.companies == [] and h.uncovered_weight == pytest.approx(2.0)
    assert h.fund_difference == pytest.approx(h.actual_change)


def test_a_company_with_too_little_history_has_no_loadings_so_all_is_specific() -> None:
    data, cal = build(company_days=60)
    (c,) = run(data, cal[-1]).holdings[0].companies
    assert c.has_loadings is False
    assert c.dollars["specific"] == pytest.approx(c.exposure * c.day_return)
    assert c.dollars["market"] == 0.0


def test_the_betas_for_a_day_use_only_days_before_it() -> None:
    data, cal = build()
    day = cal[200]
    first = run(data, day).holdings[0].companies[0].dollars["market"]
    company = data.companies[1]
    wrecked = pd.Series(
        [9.0 if d >= day else v for d, v in company.excess.items()], index=company.excess.index
    )
    changed = LookThroughData(
        data.base,
        {1: CompanyData(1, "Test Co", "TST", company.returns, wrecked)},
        data.weights,
    )
    assert run(changed, day).holdings[0].companies[0].dollars["market"] == pytest.approx(first)


def test_a_day_without_factor_returns_cannot_be_rolled_up() -> None:
    data, cal = build()
    result = attribute_day_lookthrough(data, cal[-1] + timedelta(days=30))
    assert isinstance(result, Unattributable) and "no factor returns" in result.reason


def test_the_same_company_through_two_holdings_is_one_line_in_the_top_list() -> None:
    data, cal = build()
    day = run(data, cal[-1])
    doubled = LookThroughDay(
        day.day, [day.holdings[0], day.holdings[0]], day.dollars, 0.0, day.change, False
    )
    (top,) = doubled.top_companies(5)
    assert top.exposure == pytest.approx(2 * day.holdings[0].companies[0].exposure)
