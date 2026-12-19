"""Loadings use only what was known at `as_of`. Needs `make up` and `make migrate`."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.modules.attribution.loadings import estimate_loadings, store_loadings

pytestmark = [pytest.mark.integration, pytest.mark.pit]

N = 300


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


def _seed(conn: Connection) -> tuple[int, list[date]]:
    """A security whose daily return is 1.5 x the market factor, with everything known on time."""
    rng = np.random.default_rng(3)
    cal = _weekdays(N)
    eid = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('Test Co', 'company') RETURNING id")
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, 'TST', 'ticker', 'test', '1970-01-01')"
        ),
        {"e": eid},
    )
    mkt = rng.normal(0, 0.01, N)
    price = 100.0
    for i, day in enumerate(cal):
        price *= 1 + 1.5 * mkt[i] + rng.normal(0, 0.001) if i else 1
        ts = datetime(day.year, day.month, day.day, 21, tzinfo=UTC)
        conn.execute(
            text(
                "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
                "VALUES (:s, 'TST', :ts, :p, :p, :p, :p, 1, 'test', :ts)"
            ),
            {"s": eid, "ts": ts, "p": price},
        )
        for factor, value in (
            ("Mkt-RF", mkt[i]),
            ("SMB", rng.normal(0, 0.005)),
            ("HML", rng.normal(0, 0.005)),
            ("MOM", rng.normal(0, 0.005)),
            ("RF", 0.0),
        ):
            conn.execute(
                text(
                    "INSERT INTO factor_return (factor, date, ret, source, known_at) "
                    "VALUES (:f, :d, :r, 'test', :k)"
                ),
                {"f": factor, "d": day, "r": float(value), "k": ts},
            )
    return eid, cal


def test_the_market_beta_is_recovered_from_stored_data(conn: Connection) -> None:
    eid, cal = _seed(conn)
    result = estimate_loadings(conn, eid, datetime(2030, 1, 1, tzinfo=UTC))
    assert result is not None
    assert result.betas["Mkt-RF"] == pytest.approx(1.5, abs=0.1)
    assert result.n == 252 and result.window_end == cal[-1]


def test_nothing_after_as_of_enters_the_estimate(conn: Connection) -> None:
    eid, cal = _seed(conn)
    as_of = datetime(cal[199].year, cal[199].month, cal[199].day, 22, tzinfo=UTC)
    result = estimate_loadings(conn, eid, as_of)
    assert result is not None
    assert result.window_end == cal[199]  # the 200th day, not the 300th
    assert result.n == 199  # one day lost: the first bar has no previous close
    assert result.as_of == as_of


def test_a_factor_day_published_late_cuts_the_window_short(conn: Connection) -> None:
    eid, cal = _seed(conn)
    # The library publishes the last 50 days only after as_of, though the prices are all known.
    late = datetime(2031, 1, 1, tzinfo=UTC)
    conn.execute(
        text("UPDATE factor_return SET known_at = :late WHERE date > :d"),
        {"late": late, "d": cal[N - 51]},
    )
    result = estimate_loadings(conn, eid, datetime(2030, 1, 1, tzinfo=UTC))
    assert result is not None
    assert result.window_end == cal[N - 51]


def test_too_little_history_is_refused_not_estimated(conn: Connection) -> None:
    eid, cal = _seed(conn)
    as_of = datetime(cal[60].year, cal[60].month, cal[60].day, 22, tzinfo=UTC)
    assert estimate_loadings(conn, eid, as_of) is None  # 60 days is under the 120 minimum


def test_stored_loadings_carry_n_and_precision(conn: Connection) -> None:
    eid, _ = _seed(conn)
    result = estimate_loadings(conn, eid, datetime(2030, 1, 1, tzinfo=UTC))
    assert result is not None
    store_loadings(conn, result)
    store_loadings(conn, result)  # idempotent
    rows = conn.execute(
        text("SELECT factor, n, stderr, r_squared FROM factor_loading WHERE security_id = :s"),
        {"s": eid},
    ).all()
    assert {r[0] for r in rows} == {"const", "Mkt-RF", "SMB", "HML", "MOM"}
    assert all(r[1] == 252 and r[2] > 0 for r in rows)
