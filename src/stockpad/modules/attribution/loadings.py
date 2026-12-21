"""Rolling factor loadings (Phase 3, step 1 of attribution).

For one security, regress its daily excess return on the market, size, value and momentum factors
over the last 252 trading days that were known by `as_of`:

    r - RF = alpha + b_mkt (Mkt-RF) + b_smb SMB + b_hml HML + b_mom MOM + error

Everything is read by known time (invariant 2). A bar is known at its close, a factor return when
the library could have published it, a split or dividend when it was announced. The newest factor
day therefore trails the newest price day by the publication lag, and the window ends there.

Honest statistics (invariant 5): every estimate carries n, standard errors and R squared, and an
estimate with fewer than MIN_OBS days is refused, not shown.

Not done yet: a sector factor (the spec names one), and the look-through roll-up to the portfolio.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import statsmodels.api as sm
from sqlalchemy import Connection, text

FACTORS = ("Mkt-RF", "SMB", "HML", "MOM")
WINDOW = 252
MIN_OBS = 120


@dataclass(frozen=True)
class Loadings:
    security_id: int
    ticker: str
    as_of: datetime
    window_start: date
    window_end: date
    n: int
    r_squared: float
    betas: dict[str, float]  # by factor, plus "const" for the daily intercept
    stderr: dict[str, float]


def total_returns(
    closes: pd.Series,
    calendar: list[date],
    dividends: dict[date, Decimal],
    split_factors: dict[date, Decimal],
) -> pd.Series:
    """Total daily return on each trading day in `calendar` that has a bar the day before too.

    `closes` is unadjusted, indexed by trading date. On an ex-date the close is after the split, so
    it is scaled back by the split factor (new shares per old share) and the dividend, per share
    after the split, is added. A day with no bar, and the day after it, give no return rather than
    a multi-day return in a daily regression.
    """
    out: dict[date, float] = {}
    previous: date | None = None
    for day in calendar:
        if day in closes.index and previous is not None and previous in closes.index:
            factor = float(split_factors.get(day, Decimal(1)))
            dividend = float(dividends.get(day, Decimal(0)))
            out[day] = (float(closes[day]) + dividend) * factor / float(closes[previous]) - 1
        previous = day
    return pd.Series(out, dtype=float)


def fit(
    excess: pd.Series, factors: pd.DataFrame
) -> tuple[float, dict[str, float], dict[str, float]]:
    """OLS of excess returns on the factors. Returns (R squared, betas, standard errors)."""
    frame = pd.concat([excess.rename("y"), factors], axis=1, join="inner").dropna()
    x = sm.add_constant(frame[list(FACTORS)])
    result = sm.OLS(frame["y"], x).fit()
    names = ["const", *FACTORS]
    return (
        float(result.rsquared),
        {k: float(result.params[k]) for k in names},
        {k: float(result.bse[k]) for k in names},
    )


def load_factors(conn: Connection, as_of: datetime) -> pd.DataFrame:
    """Factor returns known by `as_of`, one column per factor plus RF, as decimal fractions."""
    rows = conn.execute(
        text(
            "SELECT factor, date, ret FROM factor_return "
            "WHERE factor = ANY(:f) AND known_at <= :as_of"
        ),
        {"f": [*FACTORS, "RF"], "as_of": as_of},
    ).all()
    if not rows:
        return pd.DataFrame(columns=[*FACTORS, "RF"], dtype=float)
    frame = pd.DataFrame(rows, columns=["factor", "date", "ret"])
    frame["ret"] = frame["ret"].astype(float)
    wide = frame.pivot(index="date", columns="factor", values="ret").sort_index()
    return wide.dropna()


def choose_ticker(conn: Connection, security_id: int, as_of: datetime) -> str | None:
    """The ticker with the most valid bars. A company with two share classes needs a choice."""
    row = conn.execute(
        text(
            """
            SELECT ticker FROM price_bar_valid
            WHERE security_id = :s AND known_at <= :as_of
            GROUP BY ticker ORDER BY count(*) DESC, ticker LIMIT 1
            """
        ),
        {"s": security_id, "as_of": as_of},
    ).first()
    return str(row[0]) if row else None


@dataclass(frozen=True)
class PriceSeries:
    closes: pd.Series  # unadjusted, indexed by trading date
    dividends: dict[date, Decimal]
    split_factors: dict[date, Decimal]  # new shares per old share, by ex date


def load_price_series(
    conn: Connection, security_id: int, ticker: str, as_of: datetime
) -> PriceSeries:
    """Bars, dividends and splits for one ticker of one security, all known by `as_of`."""
    bars = conn.execute(
        text(
            """
            SELECT (ts AT TIME ZONE 'America/New_York')::date AS d, c
            FROM price_bar_valid
            WHERE security_id = :s AND ticker = :t AND known_at <= :as_of
            """
        ),
        {"s": security_id, "t": ticker, "as_of": as_of},
    ).all()
    dividends: dict[date, Decimal] = {}
    splits: dict[date, Decimal] = {}
    for kind, ex, split_from, split_to, cash in conn.execute(
        text(
            """
            SELECT kind, ex_date, split_from, split_to, cash_amount FROM corporate_action_valid
            WHERE security_id = :s AND ticker = :t AND known_at <= :as_of
            """
        ),
        {"s": security_id, "t": ticker, "as_of": as_of},
    ).all():
        if kind == "dividend" and cash is not None:
            dividends[ex] = dividends.get(ex, Decimal(0)) + cash
        elif kind == "split" and split_from and split_to:
            splits[ex] = Decimal(split_to) / Decimal(split_from)
    return PriceSeries(pd.Series({d: float(c) for d, c in bars}, dtype=float), dividends, splits)


def estimate_loadings(
    conn: Connection,
    security_id: int,
    as_of: datetime,
    window: int = WINDOW,
    before: date | None = None,
) -> Loadings | None:
    """Loadings from the last `window` days known by `as_of`, optionally only days before `before`.

    `before` is for explaining a day: the loadings that explain 2026-09-15 are estimated on days
    strictly earlier than it, so the day cannot explain itself.
    """
    ticker = choose_ticker(conn, security_id, as_of)
    factors = load_factors(conn, as_of)
    if ticker is None or factors.empty:
        return None
    prices = load_price_series(conn, security_id, ticker, as_of)
    # Trading days are the ones the factor library has. Bars after its last day cannot be used.
    returns = total_returns(
        prices.closes, list(factors.index), prices.dividends, prices.split_factors
    )
    excess = (returns - factors["RF"].reindex(returns.index)).dropna()
    if before is not None:
        excess = excess[[d < before for d in excess.index]]
    excess = excess.tail(window)
    if len(excess) < MIN_OBS:
        return None
    r_squared, betas, stderr = fit(excess, factors[list(FACTORS)])
    return Loadings(
        security_id=security_id,
        ticker=ticker,
        as_of=as_of,
        window_start=excess.index[0],
        window_end=excess.index[-1],
        n=len(excess),
        r_squared=r_squared,
        betas=betas,
        stderr=stderr,
    )


def store_loadings(conn: Connection, loadings: Loadings) -> None:
    for factor, beta in loadings.betas.items():
        conn.execute(
            text(
                """
                INSERT INTO factor_loading
                    (security_id, ticker, factor, beta, stderr, n, r_squared,
                     window_start, window_end, as_of)
                VALUES (:s, :t, :f, :b, :se, :n, :r2, :ws, :we, :as_of)
                ON CONFLICT (security_id, factor, window_end, as_of) DO NOTHING
                """
            ),
            {
                "s": loadings.security_id,
                "t": loadings.ticker,
                "f": factor,
                "b": beta,
                "se": loadings.stderr[factor],
                "n": loadings.n,
                "r2": loadings.r_squared,
                "ws": loadings.window_start,
                "we": loadings.window_end,
                "as_of": loadings.as_of,
            },
        )
