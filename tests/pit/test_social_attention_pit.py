"""Reddit attention reads only what was known at `as_of` (ADR 0024). Needs `make up` and
`make migrate`."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.modules.sentiment.social import attention

pytestmark = [pytest.mark.integration, pytest.mark.pit]

END = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document CASCADE"))
        yield c
        trans.rollback()


def _company(conn: Connection) -> int:
    return int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('NVIDIA CORP', 'company') RETURNING id")
        ).scalar_one()
    )


def _post(
    conn: Connection,
    eid: int | None,
    created: datetime,
    author: str,
    known: datetime | None = None,
    label: str | None = None,
) -> None:
    doc = conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, raw_uri, hash, title, url, "
            "published_at) VALUES ('reddit', gen_random_uuid()::text, 'reddit_post', 's3://x', "
            "'h', 'NVDA calls', 'https://www.reddit.com/r/stocks/x', :c) RETURNING id"
        ),
        {"c": created},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO social_post (doc_id, source, subreddit, author, created_at, known_at, "
            "backfilled, score) VALUES (:d, 'reddit', 'stocks', :a, :c, :k, true, 1)"
        ),
        {"d": doc, "a": author, "c": created, "k": known or created},
    )
    if eid is None:
        return
    conn.execute(
        text(
            "INSERT INTO document_entity (doc_id, entity_id, confidence, relevance, method, "
            "surface) VALUES (:d, :e, 0.95, 1, 'bare_ticker:ticker', 'NVDA')"
        ),
        {"d": doc, "e": eid},
    )
    if label:
        conn.execute(
            text(
                "INSERT INTO document_sentiment (doc_id, entity_id, labeller, version, label, "
                "score, hindsight) VALUES (:d, :e, 'finbert', 'v', :l, 0.5, false)"
            ),
            {"d": doc, "e": eid, "l": label},
        )


def _seed(conn: Connection) -> int:
    eid = _company(conn)
    for day in range(1, 11):  # ten earlier days of 2 posts each: the baseline
        for i in range(2):
            _post(conn, eid, END - timedelta(days=day, hours=1 + i), f"old{day}{i}")
    for i in range(6):  # the latest 24 hours: 6 posts by 4 authors
        _post(conn, eid, END - timedelta(hours=i + 1), f"a{i % 4}", label="positive")
    _post(conn, None, END, "someone")  # the newest post in the archive, about nothing we know
    return eid


def test_attention_is_the_latest_day_against_the_companys_own_baseline(conn: Connection) -> None:
    eid = _seed(conn)
    end, out = attention(conn, END + timedelta(days=1), [eid])
    a = out[eid]
    assert end == END  # where the data ends, not when we asked
    assert (a.posts, a.authors) == (6, 4)
    # Only whole 24-hour periods the archive covers: the oldest one is partial, so 9, not 30.
    assert a.baseline_days == 9
    assert a.usual == pytest.approx(2.0) and a.ratio == pytest.approx(3.0)
    assert a.tone == {"positive": 6, "negative": 0, "neutral": 0}


def test_a_post_not_known_yet_does_not_count(conn: Connection) -> None:
    eid = _seed(conn)
    _post(conn, eid, END - timedelta(hours=2), "late", known=END + timedelta(days=3))
    _, before = attention(conn, END + timedelta(days=1), [eid])
    _, after = attention(conn, END + timedelta(days=4), [eid])
    assert before[eid].posts == 6 and after[eid].posts == 7


def test_nothing_known_gives_nothing(conn: Connection) -> None:
    eid = _seed(conn)
    end, out = attention(conn, END - timedelta(days=30), [eid])
    assert end is None and out == {}
