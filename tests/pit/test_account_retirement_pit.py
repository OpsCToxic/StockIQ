"""Which accounts count is a known-time question (ADR 0017): an account retired at T still counts
in every read as of a time before T. Needs `make up` and `make migrate`."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text

from stockiq.api.positions import snapshot_positions
from stockiq.core.db import get_engine
from stockiq.graph.exposure import look_through
from stockiq.graph.snapshots import live_snapshots

pytestmark = [pytest.mark.integration, pytest.mark.pit]


def utc(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, account, document CASCADE"))
        yield c
        trans.rollback()


def _account(conn: Connection, name: str, retired_at: datetime | None = None) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO account (broker, name, retired_at, retired_reason) "
                "VALUES ('t', :n, :r, 'replaced') RETURNING id"
            ),
            {"n": name, "r": retired_at},
        ).scalar_one()
    )


def _snapshot(conn: Connection, acct: int, sec: int, qty: int, value: int, at: datetime) -> None:
    conn.execute(
        text(
            "INSERT INTO holding (account_id, security_id, as_of, qty, ticker, market_value, "
            "cost_basis, known_at) VALUES (:a, :s, :t, :q, 'ACME', :v, :v, :t)"
        ),
        {"a": acct, "s": sec, "t": at, "q": qty, "v": value},
    )
    conn.execute(
        text(
            "INSERT INTO cash_balance (account_id, as_of, amount, known_at) VALUES (:a, :t, 0, :t)"
        ),
        {"a": acct, "t": at},
    )


def _replaced(conn: Connection) -> tuple[int, int, int]:
    """An old account (known 1 June) replaced on 10 July by a new one reporting the same money."""
    acme = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('ACME', 'company') RETURNING id")
        ).scalar_one()
    )
    old = _account(conn, "old", retired_at=utc(2026, 7, 10))
    new = _account(conn, "new")
    _snapshot(conn, old, acme, 10, 1000, utc(2026, 6, 1))
    _snapshot(conn, new, acme, 11, 1100, utc(2026, 7, 10))
    return old, new, acme


def test_a_retired_account_stops_counting_from_its_retirement(conn: Connection) -> None:
    old, new, _ = _replaced(conn)
    assert set(live_snapshots(conn, utc(2026, 7, 10))) == {new}
    assert look_through(conn, utc(2026, 8, 1)).total_value == Decimal(1100)
    (position,) = snapshot_positions(conn, utc(2026, 8, 1))
    assert (position.qty, position.market_value) == (11, Decimal(1100))


def test_before_the_retirement_was_known_the_old_account_still_counts(conn: Connection) -> None:
    old, _, _ = _replaced(conn)
    assert set(live_snapshots(conn, utc(2026, 7, 1))) == {old}
    assert look_through(conn, utc(2026, 7, 1)).total_value == Decimal(1000)
    (position,) = snapshot_positions(conn, utc(2026, 7, 1))
    assert (position.qty, position.market_value) == (10, Decimal(1000))


def test_two_live_accounts_holding_one_security_are_added_up(conn: Connection) -> None:
    _, _, acme = _replaced(conn)
    conn.execute(text("UPDATE account SET retired_at = NULL"))  # both live: genuinely two accounts
    x = look_through(conn, utc(2026, 8, 1))
    assert x.total_value == Decimal(2100)
    assert [(p.holding_id, p.value) for p in x.paths] == [(acme, Decimal(2100))]
    (position,) = snapshot_positions(conn, utc(2026, 8, 1))
    assert (position.qty, position.market_value, position.cost_basis) == (
        21,
        Decimal(2100),
        Decimal(2100),
    )


def test_cost_is_unknown_if_any_account_has_none(conn: Connection) -> None:
    _, new, _ = _replaced(conn)
    conn.execute(text("UPDATE account SET retired_at = NULL"))
    conn.execute(text("UPDATE holding SET cost_basis = NULL WHERE account_id = :a"), {"a": new})
    (position,) = snapshot_positions(conn, utc(2026, 8, 1))
    assert position.cost_basis is None and position.market_value == Decimal(2100)
