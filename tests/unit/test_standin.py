"""ETF stand-in factors (ADR 0023): calibration, which days get one, and that betas ignore them."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
import pytest

from stockiq.modules.attribution import standin
from stockiq.modules.attribution.daily import AttributionData, beta_history
from stockiq.modules.attribution.loadings import FACTORS
from stockiq.modules.attribution.standin import (
    MIN_CALIBRATION,
    RF_DAYS,
    StandIns,
    calibrate,
    stand_in_factors,
)


def _days(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_calibration_recovers_the_relationship_and_reports_its_fit() -> None:
    days = _days(300)
    rng = np.random.default_rng(1)
    x = pd.Series(rng.normal(0, 0.01, 300), index=days)
    y = 0.0002 + 0.8 * x + pd.Series(rng.normal(0, 0.001, 300), index=days)
    c = calibrate("SMB", x, y)
    assert c is not None
    assert c.slope == pytest.approx(0.8, abs=0.02) and c.r_squared > 0.95
    assert c.n == 252 and c.window_end == days[-1]  # the newest 252 common days
    assert c.spread == "IWM - SPY"


def test_too_little_overlap_gives_no_calibration() -> None:
    days = _days(MIN_CALIBRATION - 1)
    x = pd.Series(np.linspace(0, 1, len(days)), index=days)
    assert calibrate("HML", x, x) is None


def _published_and_etfs(n_published: int, n_after: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    days = _days(n_published + n_after)
    rng = np.random.default_rng(2)
    etfs = pd.DataFrame(
        {t: rng.normal(0, 0.01, len(days)) for t in ("SPY", "VTI", "IWM", "VTV", "VUG", "MTUM")},
        index=days,
    )
    rf = 0.0001
    published = pd.DataFrame(
        {
            "Mkt-RF": etfs["VTI"] - rf,
            "SMB": 0.8 * (etfs["IWM"] - etfs["SPY"]),
            "HML": 0.5 * (etfs["VTV"] - etfs["VUG"]),
            "MOM": 0.9 * (etfs["MTUM"] - etfs["VTI"]),
            "RF": rf,
        },
        index=days,
    ).iloc[:n_published]
    return published, etfs


def test_stand_ins_cover_only_the_days_after_the_newest_published_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published, etfs = _published_and_etfs(200, 5)
    monkeypatch.setattr(standin, "etf_returns", lambda conn, as_of: etfs)
    as_of = datetime(2030, 1, 1, tzinfo=UTC)
    s = stand_in_factors(None, as_of, published)  # type: ignore[arg-type]
    assert s is not None
    assert list(s.returns.index) == list(etfs.index[200:])
    assert s.published_to == published.index[-1]
    assert s.rf == pytest.approx(published["RF"].tail(RF_DAYS).mean())
    # The synthetic factors are exact spreads, so the stand-ins reproduce them.
    expected_smb = 0.8 * (etfs["IWM"] - etfs["SPY"]).iloc[200:]
    assert np.allclose(s.returns["SMB"], expected_smb, atol=1e-9)
    assert all(c.r_squared > 0.99 for c in s.calibrations.values())


def test_no_stand_ins_when_the_library_is_up_to_date(monkeypatch: pytest.MonkeyPatch) -> None:
    published, etfs = _published_and_etfs(200, 0)
    monkeypatch.setattr(standin, "etf_returns", lambda conn, as_of: etfs)
    assert stand_in_factors(None, datetime(2030, 1, 1, tzinfo=UTC), published) is None  # type: ignore[arg-type]


def test_no_stand_ins_without_etf_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    published, _ = _published_and_etfs(200, 0)
    monkeypatch.setattr(standin, "etf_returns", lambda conn, as_of: pd.DataFrame())
    assert stand_in_factors(None, datetime(2030, 1, 1, tzinfo=UTC), published) is None  # type: ignore[arg-type]


def test_betas_are_fitted_on_published_days_only() -> None:
    days = _days(10)
    stand_in_rows = pd.DataFrame({k: 0.0 for k in [*FACTORS, "RF"]}, index=days[7:])
    stand_ins = StandIns(stand_in_rows, {}, 0.0, days[6])
    data: Any = AttributionData(
        datetime(2030, 1, 1, tzinfo=UTC),
        datetime(2030, 1, 1, tzinfo=UTC),
        0.0,
        pd.DataFrame(index=days),
        [],
        stand_ins=stand_ins,
    )
    excess = pd.Series(range(10), index=days, dtype=float)
    history = beta_history(excess, days[9], data)  # the third stand-in day
    assert list(history.index) == days[:7]  # the two earlier stand-in days are left out
    assert data.estimated == frozenset(days[7:])
