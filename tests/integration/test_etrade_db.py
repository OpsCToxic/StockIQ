"""The E*TRADE API sync against the database (ADR 0017). Needs `make up` and `make migrate`.
Runs inside a transaction that is rolled back."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text
from tests.unit.connectors.test_etrade import FETCHED_AT, bundle

from stockiq.api.positions import snapshot_positions
from stockiq.connectors.base import StoredPayload
from stockiq.connectors.etrade.connector import EtradeConnector, account_key
from stockiq.connectors.snapshot import Position, write_snapshot
from stockiq.core.db import get_engine
from stockiq.graph.exposure import look_through

pytestmark = pytest.mark.integration

CSV_KNOWN = datetime(2026, 11, 8, 1, 0, tzinfo=UTC)  # the old CSV import, before the first sync


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, account, document CASCADE"))
        yield c
        trans.rollback()


def _seed(conn: Connection, tickers: list[str]) -> dict[str, int]:
    ids = {}
    for t in tickers:
        eid = conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, 'company') RETURNING id"), {"n": t}
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
                "VALUES (:e, :t, 'ticker', 'test', '2020-01-01')"
            ),
            {"e": eid, "t": t},
        )
        ids[t] = int(eid)
    return ids


def _doc(conn: Connection, source: str, source_id: str) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
                "VALUES (:s, :i, 'k', 's3://x', 'h') "
                "ON CONFLICT (source, source_id) DO UPDATE SET hash = 'h' RETURNING id"
            ),
            {"s": source, "i": source_id},
        ).scalar_one()
    )


def _sync(conn: Connection) -> EtradeConnector:
    connector = EtradeConnector(bundle())
    (raw,), _ = asyncio.run(connector.fetch({}))
    stored = StoredPayload(raw, "s3://x", "h", _doc(conn, "etrade", raw.source_id))
    connector.upsert(conn, stored, connector.parse(raw))
    return connector


def _csv_account(conn: Connection, aapl: int) -> None:
    """What the CSV import left behind: one combined account worth 5,500."""
    write_snapshot(
        conn,
        broker="etrade",
        account_name="All brokerage accounts",
        as_of=CSV_KNOWN - timedelta(hours=1),
        known_at=CSV_KNOWN,
        doc_id=_doc(conn, "etrade_csv", "old"),
        positions=[Position("AAPL", Decimal(27), Decimal(5400), Decimal(4000))],
        cash=Decimal(100),
        resolved={"AAPL": aapl},
    )


def _count(conn: Connection, table: str) -> int:
    return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def test_a_sync_writes_every_open_account_idempotently(conn: Connection) -> None:
    _seed(conn, ["AAPL", "MSFT", "VOO"])
    _sync(conn)
    _sync(conn)
    assert _count(conn, "account") == 2
    assert _count(conn, "holding") == 4  # AAPL and VOO in one account, MSFT and AAPL in the other
    assert _count(conn, "cash_balance") == 2
    assert _count(conn, "lot") == 2
    accounts = conn.execute(text("SELECT name, external_id FROM account ORDER BY name")).all()
    assert [tuple(a) for a in accounts] == [
        ("Individual Brokerage ...0001", account_key("84010001")),
        ("Rollover IRA ...0002", account_key("84010002")),
    ]
    times = conn.execute(text("SELECT DISTINCT as_of, known_at FROM holding")).all()
    assert [tuple(t) for t in times] == [(FETCHED_AT, FETCHED_AT)]  # known when we asked


def test_the_first_sync_retires_the_csv_account_point_in_time(conn: Connection) -> None:
    ids = _seed(conn, ["AAPL", "MSFT", "VOO"])
    _csv_account(conn, ids["AAPL"])
    connector = _sync(conn)
    assert connector.retired == ["All brokerage accounts"]
    retired_at = conn.execute(
        text("SELECT retired_at FROM account WHERE name = 'All brokerage accounts'")
    ).scalar_one()
    assert retired_at == FETCHED_AT

    # After the sync only the API accounts count: no money is counted twice.
    assert look_through(conn, FETCHED_AT).total_value == Decimal("6750.25")
    # Before the sync was known, the portfolio is what the CSV import said it was.
    assert look_through(conn, FETCHED_AT - timedelta(minutes=1)).total_value == Decimal(5500)

    # A replay retires nothing new and does not move the retirement.
    assert _sync(conn).retired == []
    assert look_through(conn, FETCHED_AT).total_value == Decimal("6750.25")


def test_the_same_security_in_two_accounts_is_one_holding(conn: Connection) -> None:
    ids = _seed(conn, ["AAPL", "MSFT", "VOO"])
    _sync(conn)
    positions = {p.ticker: p for p in snapshot_positions(conn, FETCHED_AT)}
    assert set(positions) == {"AAPL", "MSFT", "VOO"}
    aapl = positions["AAPL"]
    assert (aapl.qty, aapl.market_value, aapl.cost_basis) == (12, Decimal(2400), Decimal(1880))
    paths = [p for p in look_through(conn, FETCHED_AT).paths if p.holding_id == ids["AAPL"]]
    assert [(p.kind, p.value) for p in paths] == [("direct", Decimal(2400))]


def test_a_file_import_is_refused_once_the_api_syncs(conn: Connection) -> None:
    ids = _seed(conn, ["AAPL", "MSFT", "VOO"])
    _csv_account(conn, ids["AAPL"])
    _sync(conn)
    for name in ("All brokerage accounts", "Another export"):
        with pytest.raises(ValueError, match="synced from its API"):
            write_snapshot(
                conn,
                broker="etrade",
                account_name=name,
                as_of=FETCHED_AT + timedelta(days=1),
                known_at=FETCHED_AT + timedelta(days=1),
                doc_id=_doc(conn, "etrade_csv", "new"),
                positions=[],
                cash=Decimal(1),
                resolved={},
            )
    # Another broker's file import is not affected.
    write_snapshot(
        conn,
        broker="manual",
        account_name="Elsewhere",
        as_of=FETCHED_AT,
        known_at=FETCHED_AT,
        doc_id=_doc(conn, "positions_csv", "m"),
        positions=[],
        cash=Decimal(1),
        resolved={},
    )


def test_an_account_etrade_reports_closed_stops_counting(conn: Connection) -> None:
    _seed(conn, ["AAPL", "MSFT", "VOO"])
    write_snapshot(
        conn,
        broker="etrade",
        account_name="Old Brokerage ...0003",
        external_id=account_key("84010003"),
        as_of=CSV_KNOWN,
        known_at=CSV_KNOWN,
        doc_id=_doc(conn, "etrade", "earlier"),
        positions=[],
        cash=Decimal(900),
        resolved={},
    )
    assert look_through(conn, CSV_KNOWN).total_value == Decimal(900)
    assert _sync(conn).retired == ["Old Brokerage ...0003"]
    assert look_through(conn, FETCHED_AT).total_value == Decimal("6750.25")


def test_an_unresolved_symbol_aborts_the_whole_sync(conn: Connection) -> None:
    _seed(conn, ["AAPL", "MSFT"])  # VOO missing
    connector = EtradeConnector(bundle())
    (raw,), _ = asyncio.run(connector.fetch({}))
    stored = StoredPayload(raw, "s3://x", "h", _doc(conn, "etrade", raw.source_id))
    with pytest.raises(ValueError, match="VOO"):
        connector.upsert(conn, stored, connector.parse(raw))
    assert [m.ticker for m, _ in connector.unresolved] == ["VOO"]
    assert _count(conn, "holding") == 0 and _count(conn, "account") == 0


def test_the_hand_over_reports_what_it_replaces_and_what_etrade_left_out(
    conn: Connection,
) -> None:
    ids = _seed(conn, ["AAPL", "MSFT", "VOO"])
    _csv_account(conn, ids["AAPL"])
    write_snapshot(
        conn,
        broker="etrade",
        account_name="Stock Plan ...0009",
        external_id=account_key("84010009"),  # linked earlier; not in this sync's accounts list
        as_of=CSV_KNOWN,
        known_at=CSV_KNOWN,
        doc_id=_doc(conn, "etrade", "earlier"),
        positions=[],
        cash=Decimal(300),
        resolved={},
    )
    conn.execute(text("UPDATE account SET retired_at = NULL"))  # as if both were live before
    connector = _sync(conn)
    assert [(name, total) for name, _, total in connector.replaced] == [
        ("All brokerage accounts", Decimal(5500))
    ]
    # Not listed and not closed: it keeps counting, and the run says so.
    assert [name for name, _ in connector.missing] == ["Stock Plan ...0009"]
    assert look_through(conn, FETCHED_AT).total_value == Decimal("7050.25")


def test_replaying_a_sync_older_than_a_file_import_is_refused(conn: Connection) -> None:
    ids = _seed(conn, ["AAPL", "MSFT", "VOO"])
    write_snapshot(
        conn,
        broker="etrade",
        account_name="All brokerage accounts",
        as_of=FETCHED_AT + timedelta(hours=2),
        known_at=FETCHED_AT + timedelta(hours=2),  # imported after the bundle was fetched
        doc_id=_doc(conn, "etrade_csv", "later"),
        positions=[Position("AAPL", Decimal(27), Decimal(5400), None)],
        cash=Decimal(100),
        resolved={"AAPL": ids["AAPL"]},
    )
    with pytest.raises(ValueError, match="Run a new sync"):
        _sync(conn)
    assert _count(conn, "account") == 1
