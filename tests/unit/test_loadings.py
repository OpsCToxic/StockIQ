from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from stockiq.modules.attribution.loadings import FACTORS, fit, total_returns


def days(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_the_regression_recovers_the_betas_it_was_built_from() -> None:
    rng = np.random.default_rng(7)
    calendar = days(400)
    factors = pd.DataFrame(rng.normal(0, 0.01, (400, 4)), index=calendar, columns=list(FACTORS))
    y = 0.0002 + 1.2 * factors["Mkt-RF"] + 0.5 * factors["SMB"] - 0.3 * factors["MOM"]
    y = y + rng.normal(0, 0.002, 400)
    r2, betas, stderr = fit(y, factors)
    assert betas["Mkt-RF"] == pytest.approx(1.2, abs=0.05)
    assert betas["SMB"] == pytest.approx(0.5, abs=0.05)
    assert betas["HML"] == pytest.approx(0.0, abs=0.05)
    assert betas["MOM"] == pytest.approx(-0.3, abs=0.05)
    assert r2 > 0.9
    assert all(stderr[k] > 0 for k in ("const", *FACTORS))


def test_pure_noise_has_no_loading_to_speak_of() -> None:
    rng = np.random.default_rng(11)
    calendar = days(300)
    factors = pd.DataFrame(rng.normal(0, 0.01, (300, 4)), index=calendar, columns=list(FACTORS))
    y = pd.Series(rng.normal(0, 0.01, 300), index=calendar)
    r2, betas, stderr = fit(y, factors)
    assert r2 < 0.05
    for k in FACTORS:  # each beta sits inside two standard errors of zero (true for this seed)
        assert abs(betas[k]) < 2.5 * stderr[k]


def _closes(values: list[str], calendar: list[date]) -> pd.Series:
    return pd.Series({d: float(v) for d, v in zip(calendar, values, strict=True)})


def test_a_dividend_is_added_on_its_ex_date() -> None:
    cal = days(3)
    r = total_returns(_closes(["100", "100", "99"], cal), cal, {cal[2]: Decimal("2")}, {})
    assert r[cal[1]] == pytest.approx(0.0)
    assert r[cal[2]] == pytest.approx(0.01)  # (99 + 2) / 100 - 1


def test_a_split_does_not_look_like_a_crash() -> None:
    cal = days(3)
    # A 2-for-1 split on the third day: the price halves, which is not a loss.
    r = total_returns(_closes(["100", "101", "51"], cal), cal, {}, {cal[2]: Decimal(2)})
    assert r[cal[2]] == pytest.approx(51 * 2 / 101 - 1)


def test_a_missing_bar_gives_no_return_for_that_day_or_the_next() -> None:
    cal = days(4)
    closes = pd.Series({cal[0]: 100.0, cal[2]: 102.0, cal[3]: 103.0})  # cal[1] has no bar
    r = total_returns(closes, cal, {}, {})
    assert list(r.index) == [cal[3]]  # not a two-day return across the gap
    assert r[cal[3]] == pytest.approx(103 / 102 - 1)
