"""News: ingest, matching by our resolver, review routing, stories and scoring (ADR 0015).

Needs `make up` and `make migrate`. Everything runs in a transaction that is rolled back.
"""

import gzip
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.base import RawPayload, StoredPayload
from stockiq.connectors.massive_news.connector import KIND_PAGE, MassiveNewsConnector
from stockiq.core.db import get_engine
from stockiq.graph.exposure import MaterialCompany
from stockiq.modules.news.cluster import process_new
from stockiq.modules.news.mentions import NameIndex
from stockiq.modules.news.scoring import score_stories
from stockiq.modules.news.tagging import Resolver, route_to_review, tag_article

pytestmark = [pytest.mark.integration, pytest.mark.pit]

FIXTURE = (Path(__file__).parents[1] / "fixtures" / "massive_news" / "news_TSLA.json").read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)
PUB = datetime(2026, 7, 22, 15, 15, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(
            text("TRUNCATE entity, entity_alias, document, review_queue, document_entity CASCADE")
        )
        yield c
        trans.rollback()


def _company(
    conn: Connection,
    name: str,
    ticker: str,
    norm: str,
    ticker_from: str = "1970-01-01",
    ticker_to: str | None = None,
) -> int:
    eid = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, 'company') RETURNING id"), {"n": name}
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from, valid_to) "
            "VALUES (:e, :t, 'ticker', 'test', :f, :to)"
        ),
        {"e": eid, "t": ticker, "f": ticker_from, "to": ticker_to},
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, :n, 'name', 'normalized_entity_name:v4', '1970-01-01')"
        ),
        {"e": eid, "n": norm},
    )
    return eid


def _article(
    n: int, title: str, tickers: list[str], published: datetime, summary: str = ""
) -> dict[str, Any]:
    return {
        "id": f"a{n}",
        "title": title,
        "description": summary or None,
        "published_utc": published.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "article_url": f"https://example.com/{n}",
        "publisher": {"name": "Test Wire"},
        "tickers": tickers,
        "keywords": ["k"],
    }


def _ingest(conn: Connection, articles: list[dict[str, Any]], fetched: datetime = NOW) -> None:
    doc = conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, raw_uri, hash) "
            "VALUES ('massive_news', gen_random_uuid()::text, 'massive_news_page', 's3://x', 'h') "
            "RETURNING id"
        )
    ).scalar_one()
    body = json.dumps({"results": articles}).encode()
    raw = RawPayload("p", "json.gz", gzip.compress(body), fetched, kind=KIND_PAGE)
    c = MassiveNewsConnector(None, PUB.date())
    c.upsert(conn, StoredPayload(raw, "s3://page", "h", int(doc)), c.parse(raw))


def _count(conn: Connection, sql: str) -> int:
    return int(conn.execute(text(sql)).scalar_one())


def test_articles_become_document_rows_once_with_the_right_known_time(conn: Connection) -> None:
    live = NOW - timedelta(minutes=30)
    articles = [_article(1, "Old story", ["TSLA"], PUB), _article(2, "Live story", [], live)]
    _ingest(conn, articles)
    _ingest(conn, articles)  # idempotent
    assert _count(conn, "SELECT count(*) FROM document WHERE kind = 'news'") == 2
    rows = {
        r.title: r
        for r in conn.execute(
            text(
                "SELECT d.title, d.url, d.publisher, d.raw_uri, m.known_at, m.backfilled, "
                "m.vendor_tickers FROM document d JOIN news_meta m ON m.doc_id = d.id "
                "WHERE d.kind = 'news'"
            )
        )
    }
    old, fresh = rows["Old story"], rows["Live story"]
    assert (old.known_at, old.backfilled) == (PUB, True)  # no true availability time: stand-in
    assert (fresh.known_at, fresh.backfilled) == (NOW, False)  # live: known when we fetched it
    assert old.vendor_tickers == ["TSLA"] and old.publisher == "Test Wire"
    assert old.raw_uri == "s3://page" and old.url == "https://example.com/1"


def test_the_real_fixture_page_loads_every_article(conn: Connection) -> None:
    body = json.loads(FIXTURE)["results"]
    _ingest(conn, body)
    assert _count(conn, "SELECT count(*) FROM document WHERE kind = 'news'") == len(body)


def _tag(
    conn: Connection,
    title: str,
    vendor: list[str],
    summary: str | None = None,
    at: datetime = PUB,
    names: set[str] | None = None,
) -> Any:  # noqa: ANN401
    index = NameIndex(names or {"tesla", "apple", "meta platforms"})
    return tag_article(Resolver(conn), index, title, summary, vendor, at)


def test_vendor_and_text_agreeing_is_two_independent_signals(conn: Connection) -> None:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    tags, unsure = _tag(conn, "Tesla Beat Wall Street's Delivery Estimate", ["TSLA"])
    (tag,) = tags
    assert tag.entity_id == tsla and float(tag.confidence) == 0.97 and tag.vendor_agrees is True
    assert float(tag.relevance) == 1.0 and unsure == []


def test_a_multi_word_name_with_no_vendor_tags_is_accepted_on_the_text_alone(
    conn: Connection,
) -> None:
    _company(conn, "Meta Platforms, Inc.", "META", "meta platforms")
    (tag,), _ = _tag(conn, "Meta Platforms plans a new data centre", [])
    assert float(tag.confidence) == 0.95 and tag.vendor_agrees is None


def test_a_one_word_name_alone_is_only_provisional(conn: Connection) -> None:
    _company(conn, "Apple Inc.", "AAPL", "apple")
    tags, unsure = _tag(conn, "Apple stock rises after earnings", [])
    (tag,) = tags
    assert float(tag.confidence) == 0.85  # could be ordinary English: needs a second signal
    ((_, queued),) = unsure
    assert float(queued.confidence) == 0.85  # the reviewer sees what we gave, not 0.95


def test_a_one_word_name_with_no_finance_words_and_no_vendor_is_dropped(conn: Connection) -> None:
    _company(conn, "Apple Inc.", "AAPL", "apple")
    tags, unsure = _tag(conn, "Apple pie is the best", [])
    assert tags == [] and unsure == []  # not a mention, so nothing for a reviewer either


def test_a_cashtag_confirms_a_one_word_name(conn: Connection) -> None:
    _company(conn, "Apple Inc.", "AAPL", "apple")
    (tag,), unsure = _tag(conn, "Apple stock rises after earnings", [], "Buyers piled into $AAPL")
    assert float(tag.confidence) == 0.95 and unsure == []


def test_when_the_vendor_tags_other_companies_the_mention_is_capped_for_review(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    _company(conn, "Apple Inc.", "AAPL", "apple")
    tags, unsure = _tag(conn, "Tesla stock jumps", ["AAPL"])
    (tag,) = tags
    assert tag.entity_id == tsla and float(tag.confidence) == 0.85 and tag.vendor_agrees is False
    assert len(unsure) == 1


def test_a_vendor_tag_with_no_mention_in_the_text_is_not_stored(conn: Connection) -> None:
    _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    _company(conn, "Apple Inc.", "AAPL", "apple")
    tags, _ = _tag(conn, "Markets close higher on Wednesday", ["TSLA", "AAPL"])
    assert tags == []  # a recap that lists tickers is not about each of them


def test_a_mention_in_the_summary_only_is_too_weak_to_count_as_the_subject(
    conn: Connection,
) -> None:
    _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    (tag,), _ = _tag(conn, "Shares jump", [], "Buyers piled into $TSLA")
    assert float(tag.relevance) == 0.4 and tag.method.startswith("cashtag")
    assert float(tag.relevance) < 0.5  # below what the feed and explanations require


def test_a_ticker_is_resolved_as_of_the_day_the_article_was_published(conn: Connection) -> None:
    old = _company(conn, "Old Holder", "TSLA", "old holder", "2010-01-01", "2026-01-01")
    new = _company(conn, "Tesla, Inc.", "TSLA", "tesla", "2026-01-01")
    before, _ = _tag(conn, "Shares jump on $TSLA news", [], at=datetime(2025, 7, 1, tzinfo=UTC))
    after, _ = _tag(conn, "Shares jump on $TSLA news", [], at=PUB)
    assert [t.entity_id for t in before] == [old] and [t.entity_id for t in after] == [new]


def test_a_bare_word_ticker_is_never_matched(conn: Connection) -> None:
    _company(conn, "Some Co", "NOW", "some co")
    tags, _ = _tag(conn, "Why NOW is the time for AI and ALL of IT", [])
    assert tags == []


def test_only_unsure_mentions_in_my_exposure_graph_go_to_review(conn: Connection) -> None:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    _company(conn, "Apple Inc.", "AAPL", "apple")
    _ingest(conn, [_article(1, "Tesla stock jumps", [], PUB)])
    doc = _count(conn, "SELECT id FROM document WHERE kind = 'news'")
    _, unsure = _tag(conn, "Tesla stock jumps", [])  # one-word name, vendor silent: 0.85
    assert (
        route_to_review(conn, doc, unsure, exposure_ids=set()) == 0
    )  # not an exposure: not queued
    assert route_to_review(conn, doc, unsure, exposure_ids={tsla}) == 1
    row = conn.execute(text("SELECT source, source_ref, status FROM review_queue")).one()
    assert tuple(row) == ("news", "name:tesla", "pending")  # one item per surface text
    # The same surface in another article is the same item, not a new one.
    assert route_to_review(conn, doc + 1, unsure, exposure_ids={tsla}) == 1
    assert _count(conn, "SELECT count(*) FROM review_queue") == 1


def _processed_docs(conn: Connection) -> dict[str, Any]:
    rows = conn.execute(
        text(
            "SELECT d.title, d.id, m.cluster_id, m.tagged_at, m.event_type FROM document d "
            "JOIN news_meta m ON m.doc_id = d.id WHERE d.kind = 'news' ORDER BY m.known_at, d.id"
        )
    ).all()
    return {f"{i}": r for i, r in enumerate(rows)}


def test_near_duplicate_headlines_about_the_same_company_form_one_story(conn: Connection) -> None:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    _company(conn, "Apple Inc.", "AAPL", "apple")
    t0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    _ingest(
        conn,
        [
            _article(1, "Tesla stock jumps after earnings beat", ["TSLA"], t0),
            _article(
                2, "Tesla stock jumps after earnings beat today", ["TSLA"], t0 + timedelta(hours=10)
            ),
            _article(
                3, "Tesla stock jumps after earnings beat", ["TSLA"], t0 + timedelta(hours=60)
            ),
            _article(
                4, "Apple stock jumps after earnings beat", ["AAPL"], t0 + timedelta(hours=11)
            ),
        ],
    )
    done = process_new(conn, {tsla})
    assert done.articles == 4 and done.tagged == 4 and done.joined_a_story == 1
    d = _processed_docs(conn)
    # Order by time: 0 Tesla, 1 Tesla repost (+10h), 2 Apple (+11h), 3 Tesla again (+60h).
    assert d["1"].cluster_id == d["0"].id  # a repost within 48 hours joins the first story
    assert d["2"].cluster_id == d["2"].id  # another company's near-identical headline: own story
    assert d["3"].cluster_id == d["3"].id  # 60 hours later is a new story, not a repost
    assert all(r.tagged_at is not None for r in d.values())
    assert all(r.event_type == "guidance" for r in d.values())  # "earnings" in each headline


def test_processing_is_idempotent_and_an_untagged_article_is_its_own_story(
    conn: Connection,
) -> None:
    _ingest(conn, [_article(1, "A quiet day on the markets", [], PUB)])
    assert process_new(conn, set()).articles == 1
    assert process_new(conn, set()).articles == 0  # nothing left to do
    row = conn.execute(
        text("SELECT doc_id, cluster_id, event_type, event_rule FROM news_meta")
    ).one()
    assert row.cluster_id == row.doc_id and row.event_type is None and row.event_rule == "none"


def test_scoring_counts_accepted_relevant_tags_and_respects_the_known_time(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    t0 = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)
    _ingest(
        conn,
        [
            _article(1, "Tesla stock jumps after earnings beat", ["TSLA"], t0),
            _article(
                2, "Tesla stock jumps after earnings beat again", ["TSLA"], t0 + timedelta(hours=3)
            ),
            _article(3, "Tesla stock slips", [], t0 + timedelta(hours=4)),  # only 0.85: not counted
        ],
    )
    process_new(conn, set())
    companies = {tsla: MaterialCompany("Tesla, Inc.", 0.9, ("TSLL",))}
    start, end = t0 - timedelta(hours=1), t0 + timedelta(days=1)
    stories = score_stories(conn, companies, 20000.0, start, end, end)
    assert len(stories) == 1  # the repost is the same story, the provisional tag is not counted
    s = stories[0]
    assert (s.novelty, s.severity, s.event_type) == (1.0, 1.0, "guidance")
    assert s.impact == pytest.approx(0.9 * 20000 * 1.0 * 1.0 * 0.7)
    assert s.via == ("TSLL",)
    # A reader at an earlier time sees nothing that was not yet known.
    assert score_stories(conn, companies, 20000.0, start, end, t0 - timedelta(minutes=1)) == []


def test_the_vendors_ticker_agrees_even_when_it_only_resolves_as_assumed_history(
    conn: Connection,
) -> None:
    """Aliases are known from 2026, so an older ticker resolves at 0.85: still an agreement."""
    eid = _company(conn, "Super Micro Computer, Inc.", "SMCI", "super micro computer")
    conn.execute(
        text("UPDATE entity_alias SET known_at = '2026-11-08' WHERE alias = 'SMCI'"),
    )
    old = datetime(2025, 1, 15, 15, 0, tzinfo=UTC)  # more than a year before the alias was known
    tags, _ = _tag(
        conn, "Why Super Micro Computer Stock Is Soaring Today", ["SMCI"], at=old,
        names={"super micro computer"},
    )  # fmt: skip
    (tag,) = tags
    assert tag.entity_id == eid and float(tag.confidence) == 0.97 and tag.vendor_agrees is True


def test_an_exchange_or_index_name_is_never_a_company_mention(conn: Connection) -> None:
    _company(conn, "NASDAQ, INC.", "NDAQ", "nasdaq")
    _company(conn, "News Corp", "NWSA", "news")
    index = NameIndex.load(conn)
    assert "nasdaq" not in index.names and "news" not in index.names  # on the stop-list
    tags, _ = tag_article(
        Resolver(conn), index, "SHAREHOLDER ALERT: NASDAQ BEN INVESTOR NEWS", None, [], PUB
    )
    assert tags == []
