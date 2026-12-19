"""Alpaca news in the database: known time, idempotency, overlap with Massive, shared stories.

Needs `make up` and `make migrate`. Everything runs in a transaction that is rolled back.
"""

import gzip
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.alpaca_news.connector import KIND_WINDOW, AlpacaNewsConnector
from stockiq.connectors.alpaca_news.stream import AlpacaNewsStream
from stockiq.connectors.base import RawPayload, StoredPayload
from stockiq.connectors.massive_news.connector import KIND_PAGE, MassiveNewsConnector
from stockiq.core.db import get_engine
from stockiq.core.storage import StoredRaw
from stockiq.modules.news.cluster import process_new

pytestmark = [pytest.mark.integration, pytest.mark.pit]

FIX = Path(__file__).parents[1] / "fixtures" / "alpaca_news"
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)
OLD = datetime(2026, 7, 22, 15, 15, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(
            text("TRUNCATE entity, entity_alias, document, review_queue, document_entity CASCADE")
        )
        yield c
        trans.rollback()


def _page_doc(conn: Connection, source: str, kind: str) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
                "VALUES (:s, gen_random_uuid()::text, :k, 's3://x', 'h') RETURNING id"
            ),
            {"s": source, "k": kind},
        ).scalar_one()
    )


def _alpaca(
    n: int, headline: str, symbols: list[str], created: datetime, **kw: Any
) -> dict[str, Any]:
    stamp = created.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": n,
        "headline": headline,
        "summary": kw.get("summary", ""),
        "author": "Benzinga Newsdesk",
        "created_at": stamp,
        "updated_at": stamp,
        "url": kw.get("url", f"https://www.benzinga.com/news/{n}"),
        "symbols": symbols,
        "source": "benzinga",
        "images": [],
    }


def _ingest_alpaca(
    conn: Connection, articles: list[dict[str, Any]], fetched: datetime = NOW
) -> AlpacaNewsConnector:
    body = json.dumps({"start": "s", "end": "e", "pages": [{"news": articles}]}).encode()
    raw = RawPayload("w", "json.gz", gzip.compress(body), fetched, kind=KIND_WINDOW)
    c = AlpacaNewsConnector(None, OLD.date())
    stored = StoredPayload(raw, "s3://window", "h", _page_doc(conn, "alpaca_news", KIND_WINDOW))
    c.upsert(conn, stored, c.parse(raw))
    return c


def _ingest_massive(
    conn: Connection, title: str, url: str, tickers: list[str], when: datetime
) -> None:
    article = {
        "id": f"m-{url}",
        "title": title,
        "description": None,
        "published_utc": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "article_url": url,
        "publisher": {"name": "GlobeNewswire Inc."},
        "tickers": tickers,
        "keywords": [],
    }
    raw = RawPayload(
        "p",
        "json.gz",
        gzip.compress(json.dumps({"results": [article]}).encode()),
        NOW,
        kind=KIND_PAGE,
    )
    c = MassiveNewsConnector(None, OLD.date())
    stored = StoredPayload(raw, "s3://page", "h", _page_doc(conn, "massive_news", KIND_PAGE))
    c.upsert(conn, stored, c.parse(raw))


def _company(conn: Connection, name: str, ticker: str, norm: str) -> int:
    eid = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, 'company') RETURNING id"), {"n": name}
        ).scalar_one()
    )
    for alias, kind, source in (
        (ticker, "ticker", "test"),
        (norm, "name", "normalized_entity_name:v4"),
    ):
        conn.execute(
            text(
                "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
                "VALUES (:e, :a, :k, :s, '1970-01-01')"
            ),
            {"e": eid, "a": alias, "k": kind, "s": source},
        )
    return eid


def _news(conn: Connection) -> dict[str, Any]:
    return {
        r.title: r
        for r in conn.execute(
            text(
                "SELECT d.id, d.source, d.title, d.summary, d.publisher, d.raw_uri, m.known_at, "
                "m.backfilled, m.vendor_tickers, m.cluster_id FROM document d "
                "JOIN news_meta m ON m.doc_id = d.id WHERE d.kind = 'news'"
            )
        )
    }


def test_articles_are_stored_once_with_the_right_known_time(conn: Connection) -> None:
    live = NOW - timedelta(minutes=20)
    articles = [
        _alpaca(1, "Old Benzinga story", ["TSLA"], OLD),
        _alpaca(2, "Live Benzinga story", ["AAPL"], live, summary="A short summary."),
    ]
    _ingest_alpaca(conn, articles)
    again = _ingest_alpaca(conn, articles)  # the overlap re-reads the last minutes: no repeats
    assert again.stored == 0
    rows = _news(conn)
    assert len(rows) == 2
    old, fresh = rows["Old Benzinga story"], rows["Live Benzinga story"]
    assert (old.known_at, old.backfilled) == (OLD, True)  # backfill: publication time stands in
    assert (fresh.known_at, fresh.backfilled) == (NOW, False)  # live: known when fetched
    assert old.source == "alpaca_news" and old.publisher == "Benzinga"
    assert old.summary is None and fresh.summary == "A short summary."
    assert old.vendor_tickers == ["TSLA"] and old.raw_uri == "s3://window"


def test_an_article_massive_already_stored_is_not_stored_again(conn: Connection) -> None:
    url = "https://www.benzinga.com/news/26/06/1/tesla-story"
    _ingest_massive(conn, "Tesla story from Massive", url, ["TSLA"], OLD)
    c = _ingest_alpaca(conn, [_alpaca(9, "Tesla story from Alpaca", ["TSLA"], OLD, url=url)])
    assert (c.stored, c.duplicates) == (0, 1)
    assert set(_news(conn)) == {"Tesla story from Massive"}


def test_the_real_fixture_pages_load_every_article(conn: Connection) -> None:
    pages = [
        json.loads((FIX / f).read_text(encoding="utf-8")) for f in ("page1.json", "page2.json")
    ]
    c = _ingest_alpaca(conn, [a for p in pages for a in p["news"]])
    assert c.stored == 8
    publishers = {r.publisher for r in _news(conn).values()}
    assert publishers == {"Benzinga", "fiscal.ai"}


def test_a_story_from_one_source_joins_the_same_story_from_the_other(conn: Connection) -> None:
    _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    t0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    _ingest_massive(
        conn, "Tesla stock jumps after earnings beat", "https://example.com/m1", ["TSLA"], t0
    )
    _ingest_alpaca(
        conn,
        [
            _alpaca(
                5, "Tesla stock jumps after earnings beat today", ["TSLA"], t0 + timedelta(hours=2)
            )
        ],
    )
    done = process_new(conn, set())
    assert done.articles == 2 and done.tagged == 2 and done.joined_a_story == 1
    rows = _news(conn)
    first = rows["Tesla stock jumps after earnings beat"]
    assert rows["Tesla stock jumps after earnings beat today"].cluster_id == first.id


class _Engine:
    """Lets the stream's own transactions run inside the test's rolled-back one."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    @contextmanager
    def begin(self) -> Iterator[Connection]:
        with self._conn.begin_nested():
            yield self._conn


class _Store:
    def put(
        self, source: str, source_id: str, ext: str, body: bytes, fetched_at: datetime
    ) -> StoredRaw:
        return StoredRaw(uri=f"mem://{source}/{source_id}.{ext}", hash="h")

    def get(self, uri: str) -> bytes:
        raise NotImplementedError


def test_a_streamed_article_is_live_and_the_poll_repeating_it_adds_nothing(
    conn: Connection,
) -> None:
    received = NOW
    article = {
        **_alpaca(77, "Streamed Benzinga story", ["TSLA"], NOW - timedelta(seconds=4)),
        "T": "n",
    }
    connector = AlpacaNewsConnector(None, OLD.date())
    stream = AlpacaNewsStream(connector, _Engine(conn), _Store(), now=lambda: received)  # type: ignore[arg-type]
    assert stream.handle([article]) == 1
    assert stream.handle([article]) == 0  # Alpaca resending it changes nothing
    poll = _ingest_alpaca(conn, [_alpaca(77, "Streamed Benzinga story", ["TSLA"], NOW)])
    assert poll.stored == 0  # the REST gap filler sees it again: absorbed
    row = _news(conn)["Streamed Benzinga story"]
    assert (row.known_at, row.backfilled) == (received, False)  # known when it arrived
    assert row.raw_uri.startswith("mem://alpaca_news/stream-")
    raw_kind = (
        conn.execute(
            text("SELECT kind FROM document WHERE source = 'alpaca_news' AND raw_uri = :u"),
            {"u": row.raw_uri},
        )
        .scalars()
        .all()
    )
    assert set(raw_kind) == {"alpaca_news_stream", "news"}
