"""ETF stand-in factors read only what was known at `as_of` (ADR 0023). Needs `make up` and
`make migrate`."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.modules.attribution.loadings import load_factors
from stockiq.modules.attribution.standin import stand_in_factors

pytestmark = [pytest.mark.integration, pytest.mark.pit]

N = 200
LAG = timedelta(days=30)  # the factor library publishes about a month late
ETFS = ("SPY", "VTI", "IWM", "VTV", "VUG", "MTUM")


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, document, factor_return CASCADE"))
        yield c
        trans.rollback()


def _weekdays(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _close(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 21, tzinfo=UTC)


def _seed(conn: Connection) -> list[date]:
    rng = np.random.default_rng(7)
    cal = _weekdays(N)
    rets = {t: rng.normal(0, 0.01, N) for t in ETFS}
    for ticker in ETFS:
        eid = conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, 'fund') RETURNING id"), {"n": ticker}
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
                "VALUES (:e, :t, 'ticker', 'test', '1970-01-01')"
            ),
            {"e": eid, "t": ticker},
        )
        price = 100.0
        for i, day in enumerate(cal):
            price *= 1 + rets[ticker][i] if i else 1
            conn.execute(
                text(
                    "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, "
                    "known_at) VALUES (:s, :t, :ts, :p, :p, :p, :p, 1, 'test', :ts)"
                ),
                {"s": eid, "t": ticker, "ts": _close(day), "p": price},
            )
    for i, day in enumerate(cal):
        rf = 0.0001
        values = {
            "Mkt-RF": rets["VTI"][i] - rf,
            "SMB": 0.8 * (rets["IWM"][i] - rets["SPY"][i]),
            "HML": 0.5 * (rets["VTV"][i] - rets["VUG"][i]),
            "MOM": 0.9 * (rets["MTUM"][i] - rets["VTI"][i]),
            "RF": rf,
        }
        for factor, value in values.items():
            conn.execute(
                text(
                    "INSERT INTO factor_return (factor, date, ret, source, known_at) "
                    "VALUES (:f, :d, :r, 'test', :k)"
                ),
                {"f": factor, "d": day, "r": float(value), "k": _close(day) + LAG},
            )
    return cal


def test_stand_ins_fill_the_days_whose_factors_were_not_published_yet(conn: Connection) -> None:
    cal = _seed(conn)
    as_of = _close(cal[-1]) + timedelta(hours=1)
    published = load_factors(conn, as_of)
    s = stand_in_factors(conn, as_of, published)
    assert s is not None
    # Factors for the last month are not known yet: exactly those days get stand-ins.
    assert list(s.returns.index) == [d for d in cal if d > max(published.index)]
    assert 15 <= len(s.returns) <= 25
    assert s.returns.index[-1] == cal[-1]


def test_a_bar_not_known_yet_gives_no_stand_in_for_its_day(conn: Connection) -> None:
    cal = _seed(conn)
    as_of = _close(cal[-1]) - timedelta(minutes=1)  # the last close is not in yet
    s = stand_in_factors(conn, as_of, load_factors(conn, as_of))
    assert s is not None and cal[-1] not in s.returns.index


def test_once_the_library_has_published_a_day_it_needs_no_stand_in(conn: Connection) -> None:
    cal = _seed(conn)
    later = _close(cal[-1]) + LAG + timedelta(days=1)  # every factor day is known by then
    assert stand_in_factors(conn, later, load_factors(conn, later)) is None


def test_the_calibration_uses_only_factors_known_at_as_of(conn: Connection) -> None:
    cal = _seed(conn)
    as_of = _close(cal[-1]) + timedelta(hours=1)
    published = load_factors(conn, as_of)
    s = stand_in_factors(conn, as_of, published)
    assert s is not None
    for c in s.calibrations.values():
        assert c.window_end == max(published.index) < s.returns.index[0]


def test_a_missing_etf_price_keeps_its_day_unexplainable_not_merged(conn: Connection) -> None:
    cal = _seed(conn)
    conn.execute(
        text("DELETE FROM price_bar WHERE ticker = 'VUG' AND ts = :ts"), {"ts": _close(cal[-3])}
    )
    as_of = _close(cal[-1]) + timedelta(hours=1)
    s = stand_in_factors(conn, as_of, load_factors(conn, as_of))
    assert s is not None
    # Both the day without a VUG bar and the day after it (no return without the bar before) stay
    # in the calendar with no value, so no later day silently spans two days.
    assert cal[-3] in s.returns.index and cal[-2] in s.returns.index
    assert s.returns.loc[cal[-3], "HML"] != s.returns.loc[cal[-3], "HML"]  # NaN
    assert s.returns.loc[cal[-2], "HML"] != s.returns.loc[cal[-2], "HML"]
    assert s.returns.loc[cal[-1]].notna().all()
