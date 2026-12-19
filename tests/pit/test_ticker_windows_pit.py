"""A price bar belongs to the company that held the ticker that day.

Needs `make up` and `make migrate`.

Ticker X was company A's until 2023-01-01 and company B's afterwards. B's pre-2023 bars (stored
under X) must not be read as B's prices once the history is known.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.base import RawPayload, StoredPayload
from stockiq.connectors.massive.connector import KIND_GROUPED, MassivePricesConnector
from stockiq.connectors.massive.ticker_events import KIND, MassiveTickerEventsConnector
from stockiq.core.db import get_engine

pytestmark = [pytest.mark.integration, pytest.mark.pit]

NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, document CASCADE"))
        yield c
        trans.rollback()


def _entity(conn: Connection, name: str, ticker: str, valid_from: str) -> int:
    eid = conn.execute(
        text("INSERT INTO entity (name, type) VALUES (:n, 'company') RETURNING id"), {"n": name}
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, :t, 'ticker', 'test', :f)"
        ),
        {"e": eid, "t": ticker, "f": valid_from},
    )
    return int(eid)


def _doc(conn: Connection) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
                "VALUES ('massive', gen_random_uuid()::text, 'k', 's3://x', 'h') RETURNING id"
            )
        ).scalar_one()
    )


def _bar(conn: Connection, security_id: int, ticker: str, day: date) -> None:
    ts = datetime(day.year, day.month, day.day, 21, tzinfo=UTC)
    conn.execute(
        text(
            "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
            "VALUES (:s, :t, :ts, 1, 1, 1, 1, 1, 'test', :ts)"
        ),
        {"s": security_id, "t": ticker, "ts": ts},
    )


def _load_events(
    conn: Connection, entity_id: int, ticker: str, events: list[tuple[str, str]]
) -> None:
    body = {
        "entity_id": entity_id,
        "ticker": ticker,
        "http_status": 200,
        "response": {
            "results": {
                "events": [
                    {"type": "ticker_change", "date": d, "ticker_change": {"ticker": t}}
                    for t, d in events
                ]
            }
        },
    }
    raw = RawPayload("e", "json", json.dumps(body).encode(), NOW, kind=KIND)
    c = MassiveTickerEventsConnector(None, [])
    c.upsert(conn, StoredPayload(raw, "s3://x", "h", _doc(conn)), c.parse(raw))


def test_bars_before_the_ticker_reached_its_current_owner_are_not_its_prices(
    conn: Connection,
) -> None:
    b = _entity(conn, "Company B", "X", "1970-01-01")  # SEC says B owns X, with no history
    _bar(conn, b, "X", date(2022, 6, 1))  # really company A's bar
    _bar(conn, b, "X", date(2023, 6, 1))
    # Until the history is known both pass: the documented gap.
    assert conn.execute(text("SELECT count(*) FROM price_bar_valid")).scalar_one() == 2

    _load_events(conn, b, "X", [("X", "2023-01-01")])

    days = conn.execute(text("SELECT ts::date FROM price_bar_valid")).scalars().all()
    assert days == [date(2023, 6, 1)]
    assert conn.execute(text("SELECT count(*) FROM price_bar")).scalar_one() == 2  # nothing deleted


def test_a_rename_keeps_the_old_tickers_bars_with_the_same_company(conn: Connection) -> None:
    meta = _entity(conn, "Meta", "META", "1970-01-01")
    _bar(conn, meta, "FB", date(2022, 6, 8))  # last day as FB
    _bar(conn, meta, "META", date(2022, 6, 9))  # first day as META
    _bar(conn, meta, "META", date(2022, 6, 8))  # not META yet: must drop out
    _load_events(conn, meta, "META", [("META", "2022-06-09"), ("FB", "2012-05-18")])

    rows = conn.execute(
        text("SELECT ticker, ts::date FROM price_bar_valid ORDER BY ts, ticker")
    ).all()
    assert [(r[0], r[1]) for r in rows] == [("FB", date(2022, 6, 8)), ("META", date(2022, 6, 9))]


def test_loading_the_history_twice_changes_nothing(conn: Connection) -> None:
    meta = _entity(conn, "Meta", "META", "1970-01-01")
    for _ in range(2):
        _load_events(conn, meta, "META", [("META", "2022-06-09"), ("FB", "2012-05-18")])
    assert conn.execute(text("SELECT count(*) FROM entity_alias")).scalar_one() == 2
    status = conn.execute(text("SELECT status, n_events FROM ticker_lookup")).one()
    assert tuple(status) == ("ok", 2)


def test_new_bars_are_stored_only_inside_the_window(conn: Connection) -> None:
    b = _entity(conn, "Company B", "X", "2023-01-01")
    results = [
        {"T": "X", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1, "t": 1654041600000},  # 2022-06-01
        {"T": "X", "o": 2, "h": 2, "l": 2, "c": 2, "v": 2, "t": 1685649600000},  # 2023-06-01
    ]
    raw = RawPayload("g", "json", json.dumps({"results": results}).encode(), NOW, kind=KIND_GROUPED)
    c = MassivePricesConnector(None, date(2022, 1, 1))
    c.upsert(conn, StoredPayload(raw, "s3://x", "h", _doc(conn)), c.parse(raw))
    closes = conn.execute(text("SELECT c FROM price_bar WHERE security_id = :s"), {"s": b}).all()
    assert [r[0] for r in closes] == [Decimal("2")]
