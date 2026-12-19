"""News sentiment labels: FinBERT per company tag, Massive's labels beside it (ADR 0020).

Needs `make up` and `make migrate`. Everything runs in a transaction that is rolled back. The
classifier is a stand-in: these tests are about what gets labelled and what is marked hindsight,
not about FinBERT.
"""

import gzip
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, text

from stockiq.connectors.massive_news.connector import reparse_insights
from stockiq.core.db import get_engine
from stockiq.modules.news.cluster import process_new
from stockiq.modules.news.sentiment import (
    FINBERT,
    MASSIVE,
    Label,
    agreement,
    label_massive,
    label_pending,
)
from tests.pit.test_news_pit import NOW, PUB, _article, _company, _ingest

pytestmark = [pytest.mark.integration, pytest.mark.pit]


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(
            text("TRUNCATE entity, entity_alias, document, review_queue, document_entity CASCADE")
        )
        yield c
        trans.rollback()


class FakeClassifier:
    def __init__(self, version: str = "fake/1") -> None:
        self.version = version
        self.seen: list[str] = []

    def classify(self, texts: list[str]) -> list[Label]:
        self.seen += texts
        return [
            Label("positive", 0.8, 0.9) if "jumps" in t else Label("negative", -0.7, 0.8)
            for t in texts
        ]


def _with_insights(article: dict[str, Any], *insights: tuple[str, str]) -> dict[str, Any]:
    article["insights"] = [
        {"ticker": t, "sentiment": s, "sentiment_reasoning": f"{t} is {s}; the stock moved after"}
        for t, s in insights
    ]
    return article


def _setup(conn: Connection) -> int:
    tsla = _company(conn, "Tesla, Inc.", "TSLA", "tesla")
    _company(conn, "Apple Inc.", "AAPL", "apple")
    live = NOW - timedelta(minutes=30)
    _ingest(
        conn,
        [
            # Backfilled: Massive's label may have been written after the move.
            _with_insights(
                _article(1, "Tesla misses on deliveries", ["TSLA", "AAPL"], PUB),
                ("TSLA", "negative"),
                ("AAPL", "positive"),  # Apple is not in the text, so not tagged: no label
            ),
            # Live: received within two hours of publication.
            _with_insights(
                _article(2, "Tesla stock jumps on record deliveries", ["TSLA"], live),
                ("TSLA", "positive"),
            ),
        ],
    )
    process_new(conn, set())
    return tsla


def _rows(conn: Connection, labeller: str) -> dict[str, Any]:
    return {
        r.title: r
        for r in conn.execute(
            text(
                "SELECT d.title, s.* FROM document_sentiment s JOIN document d ON d.id = s.doc_id "
                "WHERE s.labeller = :l"
            ),
            {"l": labeller},
        )
    }


def test_every_company_tag_gets_a_finbert_label_and_massive_labels_mark_hindsight(
    conn: Connection,
) -> None:
    tsla = _setup(conn)
    done = label_pending(conn, FakeClassifier())
    assert (done.finbert, done.massive) == (2, 2)

    finbert = _rows(conn, FINBERT)
    assert {t: (r.entity_id, r.label, r.hindsight) for t, r in finbert.items()} == {
        "Tesla misses on deliveries": (tsla, "negative", False),
        "Tesla stock jumps on record deliveries": (tsla, "positive", False),
    }
    assert finbert["Tesla misses on deliveries"].scored_text == "Tesla misses on deliveries"

    massive = _rows(conn, MASSIVE)
    old, live = (
        massive["Tesla misses on deliveries"],
        massive["Tesla stock jumps on record deliveries"],
    )
    assert (old.label, float(old.score), old.hindsight) == ("negative", -1.0, True)
    assert (live.label, float(live.score), live.hindsight) == ("positive", 1.0, False)
    assert old.reasoning.startswith("TSLA is negative")
    assert {r.entity_id for r in massive.values()} == {tsla}  # the untagged AAPL label is dropped


def test_labelling_is_idempotent_and_a_new_version_relabels(conn: Connection) -> None:
    _setup(conn)
    label_pending(conn, FakeClassifier())
    again = FakeClassifier()
    assert label_pending(conn, again).finbert == 0 and again.seen == []
    assert label_pending(conn, FakeClassifier("fake/2")).finbert == 2
    assert {r.version for r in _rows(conn, FINBERT).values()} == {"fake/2"}


def test_a_dropped_company_tag_takes_its_labels_with_it(conn: Connection) -> None:
    _setup(conn)
    label_pending(conn, FakeClassifier())
    conn.execute(text("DELETE FROM document_entity"))
    assert conn.execute(text("SELECT count(*) FROM document_sentiment")).scalar_one() == 0


def test_massive_labels_read_back_from_raw_need_no_fetch(conn: Connection) -> None:
    _setup(conn)
    label_pending(conn, FakeClassifier())
    conn.execute(text("DELETE FROM document_sentiment WHERE labeller = :l"), {"l": MASSIVE})
    conn.execute(text("UPDATE news_meta SET vendor_sentiment = NULL"))
    page = {"results": [_with_insights(_article(1, "x", [], PUB), ("TSLA", "negative"))]}

    class Store:
        def get(self, uri: str) -> bytes:
            assert uri == "s3://page"
            return gzip.compress(json.dumps(page).encode())

    assert reparse_insights(conn, Store()) == (1, 2)
    filled = dict(
        conn.execute(
            text(
                "SELECT d.source_id, m.vendor_sentiment FROM news_meta m "
                "JOIN document d ON d.id = m.doc_id"
            )
        ).all()
    )
    assert [i["sentiment"] for i in filled["a1"]] == ["negative"]
    assert filled["a2"] == []  # not on the page as read: none, so it is not read again
    assert reparse_insights(conn, Store()) == (0, 0)

    last, written = label_massive(conn)
    assert written == 1 and last is not None
    assert label_massive(conn, last) == (None, 0)


def test_agreement_compares_labels_on_the_same_tags_and_can_leave_out_hindsight(
    conn: Connection,
) -> None:
    _setup(conn)
    label_pending(conn, FakeClassifier())
    assert agreement(conn) == {("negative", "negative"): 1, ("positive", "positive"): 1}
    assert agreement(conn, live_only=True) == {("positive", "positive"): 1}
