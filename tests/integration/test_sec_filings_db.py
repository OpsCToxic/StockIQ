"""Needs `make up` and `make migrate`. Runs inside a transaction that is rolled back."""

import gzip
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.base import RawPayload, StoredPayload
from stockiq.connectors.sec_filings.connector import KIND, SecFilingsConnector
from stockiq.core.db import get_engine

pytestmark = pytest.mark.integration

BODY = (
    Path(__file__).parents[1] / "fixtures" / "sec_filings" / "submissions_TSLA_trimmed.json"
).read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document CASCADE"))
        yield c
        trans.rollback()


def _load(conn: Connection, cik: str | None = "0001318605") -> SecFilingsConnector:
    if cik is not None:
        conn.execute(
            text(
                "INSERT INTO entity (name, type, cik) SELECT 'Tesla', 'company', :c "
                "WHERE NOT EXISTS (SELECT 1 FROM entity WHERE cik = :c)"
            ),
            {"c": cik},
        )
    doc = conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
            "VALUES ('sec_filings', gen_random_uuid()::text, 'k', 's3://x', 'h') RETURNING id"
        )
    ).scalar_one()
    raw = RawPayload("f", "json.gz", gzip.compress(BODY), NOW, kind=KIND)
    c = SecFilingsConnector(None, [])
    c.upsert(conn, StoredPayload(raw, "s3://x", "h", int(doc)), c.parse(raw))
    return c


def test_filings_load_once_with_their_acceptance_time_as_known_time(conn: Connection) -> None:
    _load(conn)
    first = conn.execute(text("SELECT count(*) FROM filing")).scalar_one()
    _load(conn)
    assert conn.execute(text("SELECT count(*) FROM filing")).scalar_one() == first > 0
    row = conn.execute(
        text(
            "SELECT form, items, known_at, url FROM filing WHERE accession = '0001628280-26-066738'"
        )
    ).one()
    assert row.form == "8-K" and row.items == ["2.02", "9.01"]
    assert row.known_at == datetime(2026, 10, 21, 20, 41, 42, tzinfo=UTC)
    assert row.url.endswith("/000162828026066738/tsla-20261021.htm")


def test_only_filings_not_stored_before_count_as_new(conn: Connection) -> None:
    first = _load(conn)
    assert first.new == conn.execute(text("SELECT count(*) FROM filing")).scalar_one() > 0
    assert _load(conn).new == 0


def test_a_reader_at_an_earlier_time_does_not_see_a_later_filing(conn: Connection) -> None:
    _load(conn)
    seen = conn.execute(
        text("SELECT count(*) FROM filing WHERE known_at <= :t"),
        {"t": datetime(2026, 10, 21, 20, 0, tzinfo=UTC)},  # before the 20:41 results 8-K
    ).scalar_one()
    later = conn.execute(
        text("SELECT count(*) FROM filing WHERE known_at > :t"),
        {"t": datetime(2026, 10, 21, 20, 0, tzinfo=UTC)},
    ).scalar_one()
    assert later >= 2 and seen > 0  # the 8-K and the 10-Q that followed it


def test_a_company_we_do_not_know_stores_nothing_and_says_so(conn: Connection) -> None:
    c = _load(conn, cik=None)
    assert conn.execute(text("SELECT count(*) FROM filing")).scalar_one() == 0
    assert c.skipped == ["0001318605 (no entity)"]
