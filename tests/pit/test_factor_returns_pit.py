"""Factor returns are read by known time. Needs `make up` and `make migrate`."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.base import RawPayload, StoredPayload
from stockiq.connectors.french.connector import KIND, FrenchFactorsConnector
from stockiq.core.db import get_engine

pytestmark = [pytest.mark.integration, pytest.mark.pit]

FIX = Path(__file__).parents[1] / "fixtures" / "french"
MOM = (FIX / "F-F_Momentum_Factor_daily_CSV.zip").read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE factor_return, document CASCADE"))
        yield c
        trans.rollback()


def _load(conn: Connection, body: bytes = MOM, at: datetime = NOW) -> FrenchFactorsConnector:
    doc = conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
            "VALUES ('french_factors', gen_random_uuid()::text, 'k', 's3://x', 'h') RETURNING id"
        )
    ).scalar_one()
    raw = RawPayload("m", "zip", body, at, kind=KIND)
    c = FrenchFactorsConnector(None, now=at)
    c.upsert(conn, StoredPayload(raw, "s3://x", "h", int(doc)), c.parse(raw))
    return c


def test_loading_twice_stores_each_day_once(conn: Connection) -> None:
    _load(conn)
    again = _load(conn)
    assert conn.execute(text("SELECT count(*) FROM factor_return")).scalar_one() == 8
    assert again.revised == 0


def test_a_day_from_the_current_month_is_not_known_before_we_fetched_it(conn: Connection) -> None:
    _load(conn)
    as_of = datetime(2026, 10, 15, tzinfo=UTC)  # before the fetch, and before the 45-day lag ended
    known = conn.execute(
        text("SELECT count(*) FROM factor_return WHERE known_at <= :t"), {"t": as_of}
    ).scalar_one()
    assert known == 0
    later = conn.execute(
        text("SELECT count(*) FROM factor_return WHERE known_at <= :t"), {"t": NOW}
    ).scalar_one()
    assert later == 8


def test_a_changed_value_is_counted_and_the_stored_one_is_kept(conn: Connection) -> None:
    _load(conn)
    conn.execute(text("UPDATE factor_return SET ret = ret + 0.01 WHERE date = '2026-09-30'"))
    again = _load(conn)
    assert again.revised == 1
    ret = conn.execute(text("SELECT ret FROM factor_return WHERE date = '2026-09-30'")).scalar_one()
    assert ret == Decimal("0.0132")  # 0.0032 + 0.01: the library's number did not overwrite it
