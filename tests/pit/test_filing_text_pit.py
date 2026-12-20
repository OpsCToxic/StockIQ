"""A filing's text counts only from its acceptance, and a fetched filing is not fetched again.
Needs `make up` and `make migrate`."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.sec_filing_text.connector import SOURCE, pending
from stockiq.core.db import get_engine
from stockiq.modules.attribution.explain import filing_texts

pytestmark = [pytest.mark.integration, pytest.mark.pit]

ACCEPTED = datetime(2026, 10, 21, 20, 41, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document CASCADE"))
        yield c
        trans.rollback()


def _filing(conn: Connection) -> int:
    eid = conn.execute(
        text("INSERT INTO entity (name, type) VALUES ('Tesla', 'company') RETURNING id")
    ).scalar_one()
    return int(
        conn.execute(
            text(
                "INSERT INTO filing (entity_id, accession, form, items, url, known_at) "
                "VALUES (:e, '0001628280-26-066738', '8-K', '{2.02}', "
                "'https://www.sec.gov/Archives/edgar/data/1318605/000162828026066738/t.htm', :k) "
                "RETURNING id"
            ),
            {"e": eid, "k": ACCEPTED},
        ).scalar_one()
    )


def test_the_text_is_not_read_before_the_filing_was_accepted(conn: Connection) -> None:
    fid = _filing(conn)
    conn.execute(
        text(
            "INSERT INTO filing_text (filing_id, filename, doc_type, text, known_at) "
            "VALUES (:f, 'ex99.htm', 'EX-99.1', 'Revenue up 12%', :k)"
        ),
        {"f": fid, "k": ACCEPTED},
    )
    assert filing_texts(conn, [fid], ACCEPTED - timedelta(minutes=1)) == {}
    assert filing_texts(conn, [fid], ACCEPTED) == {fid: [("EX-99.1", "Revenue up 12%")]}


def test_a_filing_whose_index_is_stored_is_not_fetched_again(conn: Connection) -> None:
    fid = _filing(conn)
    assert [f.filing_id for f in pending(conn, [fid])] == [fid]
    conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
            "VALUES (:s, 'index-0001628280-26-066738', 'k', 's3://x', 'h')"
        ),
        {"s": SOURCE},
    )
    assert pending(conn, [fid]) == []
