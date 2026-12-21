"""ETF stand-in factor returns for the days the factor library has not published yet (ADR 0023).

The Kenneth French library publishes about a month late, so the newest days could not be split into
market, size, value and momentum at all. For those days only, each factor is estimated from a
spread of ETF total returns, calibrated against the real factor on the days both are known:

    factor = a + b * spread         (OLS over the last 252 days known by `as_of`)

| Factor | Spread | Held-out R2, 2026-12-19 |
|---|---|---|
| Mkt-RF | VTI - RF | 0.99 |
| SMB | IWM - SPY | 0.78 |
| HML | VTV - VUG | 0.57 |
| MOM | MTUM - VTI | 0.46 |

RF on a stand-in day is the average of the last 20 published days (it barely moves).

Rules:
- Point in time (invariant 2): ETF bars, dividends and splits, and the published factors used for
  the calibration, are all read by known time `<= as_of`.
- Stand-ins are only ever used for days after the newest published day; a published day always
  uses the published value. Betas are fitted on published days only (`daily.beta_history`), so a
  stand-in never feeds an estimate.
- Honest statistics (invariant 5): each calibration carries n and R2, and a factor with fewer than
  MIN_CALIBRATION days of overlap has no stand-in, so its days stay unexplained.
"""

from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd
from sqlalchemy import Connection, text

from stockpad.modules.attribution.loadings import FACTORS, load_price_series, total_returns

# Factor -> (long leg, short leg). The market's short leg is the risk-free rate.
SPREADS: dict[str, tuple[str, str | None]] = {
    "Mkt-RF": ("VTI", None),
    "SMB": ("IWM", "SPY"),
    "HML": ("VTV", "VUG"),
    "MOM": ("MTUM", "VTI"),
}
CALENDAR_TICKER = "SPY"  # a day with a SPY bar is a trading day
CALIBRATION_DAYS = 252
MIN_CALIBRATION = 120
RF_DAYS = 20


@dataclass(frozen=True)
class Calibration:
    factor: str
    spread: str  # e.g. "IWM - SPY"
    intercept: float
    slope: float
    r_squared: float  # in sample, over the calibration window
    residual_sd: float  # typical daily error of the stand-in, as a decimal fraction
    n: int
    window_start: date
    window_end: date


@dataclass(frozen=True)
class StandIns:
    # One row per trading day after the newest published one: FACTORS plus RF, decimal fractions.
    # A day an ETF has no price for keeps its row, with NaN, so it stays in the calendar and
    # cannot be attributed, rather than vanishing and making the next day a two-day return.
    returns: pd.DataFrame
    calibrations: dict[str, Calibration]
    rf: float  # the risk-free rate used on every stand-in day
    published_to: date  # the newest day the factor library covers


def _security(conn: Connection, ticker: str, as_of: datetime) -> int | None:
    row = conn.execute(
        text(
            "SELECT security_id FROM price_bar_valid WHERE ticker = :t AND known_at <= :as_of "
            "ORDER BY ts DESC LIMIT 1"
        ),
        {"t": ticker, "as_of": as_of},
    ).first()
    return int(row[0]) if row else None


def etf_returns(conn: Connection, as_of: datetime) -> pd.DataFrame:
    """Daily total returns of the spread ETFs, by trading day, all known by `as_of`."""
    tickers = sorted({t for pair in SPREADS.values() for t in pair if t} | {CALENDAR_TICKER})
    series: dict[str, pd.Series] = {}
    calendar: list[date] | None = None
    for ticker in [CALENDAR_TICKER, *[t for t in tickers if t != CALENDAR_TICKER]]:
        security = _security(conn, ticker, as_of)
        if security is None:
            return pd.DataFrame()
        prices = load_price_series(conn, security, ticker, as_of)
        if calendar is None:
            calendar = sorted(prices.closes.index)
        series[ticker] = total_returns(
            prices.closes, calendar, prices.dividends, prices.split_factors
        )
    return pd.DataFrame(series)  # NaN where a ticker has no return that day


def _spread(etfs: pd.DataFrame, factor: str, rf: pd.Series) -> pd.Series:
    long, short = SPREADS[factor]
    base = rf if short is None else etfs[short]
    return (etfs[long] - base).dropna()


def calibrate(factor: str, spread: pd.Series, published: pd.Series) -> Calibration | None:
    """OLS of the published factor on the spread over their last CALIBRATION_DAYS common days."""
    both = pd.concat([spread.rename("x"), published.rename("y")], axis=1, join="inner").dropna()
    both = both.tail(CALIBRATION_DAYS)
    if len(both) < MIN_CALIBRATION:
        return None
    slope, intercept = np.polyfit(both["x"], both["y"], 1)
    fitted = intercept + slope * both["x"]
    residual = float(((both["y"] - fitted) ** 2).sum())
    total = float(((both["y"] - both["y"].mean()) ** 2).sum())
    dof = max(len(both) - 2, 1)
    long, short = SPREADS[factor]
    return Calibration(
        factor=factor,
        spread=f"{long} - {short or 'RF'}",
        intercept=float(intercept),
        slope=float(slope),
        r_squared=1 - residual / total if total else 0.0,
        residual_sd=float(np.sqrt(residual / dof)),
        n=len(both),
        window_start=both.index[0],
        window_end=both.index[-1],
    )


def stand_in_factors(conn: Connection, as_of: datetime, published: pd.DataFrame) -> StandIns | None:
    """Stand-in factor returns for the trading days after the newest published one, or None if
    there are none to make (the library is up to date, or the ETFs have no prices)."""
    if published.empty:
        return None
    published_to = max(published.index)
    etfs = etf_returns(conn, as_of)
    if etfs.empty or CALENDAR_TICKER not in etfs:
        return None
    # Trading days are the calendar ticker's; every one after the library's newest gets a row.
    later = [d for d in etfs.index if d > published_to and d <= as_of.date()]
    if not later:
        return None
    rf = float(published["RF"].tail(RF_DAYS).mean())
    rf_by_day = pd.concat([published["RF"], pd.Series(rf, index=later)])
    calibrations: dict[str, Calibration] = {}
    rows: dict[str, pd.Series] = {}
    for factor in FACTORS:
        spread = _spread(etfs, factor, rf_by_day)
        calibration = calibrate(factor, spread, published[factor])
        if calibration is None:
            return None  # a day is split into all four factors or not at all
        calibrations[factor] = calibration
        rows[factor] = calibration.intercept + calibration.slope * spread.reindex(later)
    frame = pd.DataFrame(rows, index=later)
    frame["RF"] = rf
    return StandIns(frame, calibrations, rf, published_to)
