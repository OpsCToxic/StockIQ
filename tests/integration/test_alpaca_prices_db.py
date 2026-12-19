"""Needs `make up` and `make migrate`. Runs inside a transaction that is rolled back."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.alpaca_prices.connector import stream_payload, upsert_bars
from stockiq.connectors.alpaca_prices.models import MinuteBar
from stockiq.orchestration.prices_worker import held_tickers

pytestmark = pytest.mark.integration

MINUTE = datetime(2026, 12, 18, 20, 59, tzinfo=UTC)
RECEIVED = MINUTE + timedelta(minutes=16)


@pytest.fixture
def conn() -> Iterator[Connection]:
    from stockiq.core.db import get_engine

    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document, account CASCADE"))
        yield c
        trans.rollback()


def _entity(conn: Connection, name: str) -> int:
    return int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, 'fund') RETURNING id"), {"n": name}
        ).scalar_one()
    )


def _doc(conn: Connection) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
                "VALUES ('alpaca_prices', gen_random_uuid()::text, 'k', 's3://x', 'h') RETURNING id"
            )
        ).scalar_one()
    )


def _bar(close: str, ticker: str = "VOO") -> MinuteBar:
    c = Decimal(close)
    return MinuteBar(ticker=ticker, ts=MINUTE, open=c, high=c, low=c, close=c, volume=Decimal(100))


def _row(conn: Connection) -> tuple[Decimal, datetime]:
    return conn.execute(text("SELECT c, known_at FROM intraday_bar")).one()._tuple()


def test_a_bar_is_stored_once_and_a_correction_replaces_it(conn: Connection) -> None:
    voo = _entity(conn, "Vanguard S&P 500 ETF")
    securities = {"VOO": voo}
    assert upsert_bars(conn, [_bar("671.06")], securities, "s", RECEIVED, _doc(conn)) == 1
    later = RECEIVED + timedelta(minutes=1)
    assert upsert_bars(conn, [_bar("671.06")], securities, "s", later, _doc(conn)) == 0
    assert _row(conn) == (Decimal("671.06"), RECEIVED)  # unchanged: the first arrival stands
    assert upsert_bars(conn, [_bar("671.10")], securities, "s", later, _doc(conn)) == 1
    assert _row(conn) == (Decimal("671.10"), later)  # a correction is known when it arrived


def test_bars_for_tickers_not_held_are_ignored(conn: Connection) -> None:
    voo = _entity(conn, "Vanguard S&P 500 ETF")
    bars = [_bar("1", "SPY"), _bar("671.06")]
    assert upsert_bars(conn, bars, {"VOO": voo}, "s", RECEIVED, _doc(conn)) == 1
    assert stream_payload([], RECEIVED).fetched_at == RECEIVED


def test_held_tickers_come_from_every_live_accounts_newest_snapshot(conn: Connection) -> None:
    voo, tsll, old = (_entity(conn, n) for n in ("VOO", "TSLL", "Sold"))
    account = conn.execute(
        text("INSERT INTO account (broker, name) VALUES ('etrade', 'a') RETURNING id")
    ).scalar_one()
    before, after = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 8, tzinfo=UTC)
    for security, ticker, as_of in (
        (old, "OLD", before),
        (voo, "VOO", after),
        (tsll, "TSLL", after),
    ):
        conn.execute(
            text(
                "INSERT INTO holding (account_id, security_id, as_of, qty, ticker, known_at) "
                "VALUES (:a, :s, :t, 1, :k, :t)"
            ),
            {"a": account, "s": security, "t": as_of, "k": ticker},
        )
    assert held_tickers(conn, datetime(2026, 12, 19, tzinfo=UTC)) == {"VOO": voo, "TSLL": tsll}
    assert held_tickers(conn, datetime(2026, 11, 2, tzinfo=UTC)) == {"OLD": old}
