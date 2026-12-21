"""Match news to companies, group near-duplicates into stories, and type each article (Phase 3).

The pipeline stage after ingest, in this order for every article not yet processed, oldest first:
1. tag: which companies it is about (`tagging.py`: our resolver, the vendor's tags as a hint);
2. cluster: join the story of an earlier article that shares a tagged company, was published within
   48 hours and has a close headline (trigram similarity, `pg_trgm`). A story's id is the document
   id of its first article. This is the cheap version of the spec's embedding window: it catches
   reposts and near-identical headlines, not paraphrases, and embeddings can replace the similarity
   test later without changing anything else. Every news source counts (ADR 0018), so a Benzinga
   story and a wire release can join. Candidates are found from the companies the article shares,
   an indexed join, not by comparing every headline in the window;
3. type: keyword rules, not the LLM (`events.py`).

Idempotent: only articles with `tagged_at` NULL are processed, so each sees every earlier article
and never a later one. Articles with no company tag form a story of their own.
"""

from dataclasses import dataclass

from sqlalchemy import Connection, text

from stockpad.modules.news.events import classify
from stockpad.modules.news.mentions import NameIndex
from stockpad.modules.news.tagging import Resolver, route_to_review, store_tags, tag_article

WINDOW_HOURS = 48
MIN_SIMILARITY = 0.5
MIN_TAG_CONFIDENCE = 0.6  # a provisional tag is enough to say two articles share a company


@dataclass(frozen=True)
class Processed:
    articles: int = 0
    tagged: int = 0  # articles with at least one accepted company tag
    queued: int = 0  # mentions sent to the review queue
    joined_a_story: int = 0
    typed: int = 0

    def __add__(self, other: "Processed") -> "Processed":
        return Processed(
            self.articles + other.articles,
            self.tagged + other.tagged,
            self.queued + other.queued,
            self.joined_a_story + other.joined_a_story,
            self.typed + other.typed,
        )


def process_new(conn: Connection, exposure_ids: set[int], limit: int | None = None) -> Processed:
    """Tag, cluster and type the articles that have not been processed yet."""
    pending = conn.execute(
        text(
            """
            SELECT d.id, d.title, d.summary, d.published_at, m.known_at, m.vendor_tickers
            FROM document d JOIN news_meta m ON m.doc_id = d.id
            WHERE m.tagged_at IS NULL ORDER BY m.known_at, d.id LIMIT :n
            """
        ),
        {"n": limit or 1_000_000},
    ).all()
    if not pending:
        return Processed()
    index = NameIndex.load(conn)
    resolver = Resolver(conn)
    tagged = queued = joined = typed = 0
    for a in pending:
        tags, unsure = tag_article(
            resolver, index, a.title, a.summary, list(a.vendor_tickers), a.published_at
        )
        store_tags(conn, a.id, tags)
        queued += route_to_review(conn, a.id, unsure, exposure_ids)
        tagged += any(t.confidence >= 0.9 for t in tags)

        match = conn.execute(
            text(
                """
                SELECT COALESCE(m.cluster_id, d.id) FROM document_entity x
                JOIN document_entity y
                  ON y.entity_id = x.entity_id AND y.confidence >= :minconf AND y.doc_id <> :id
                JOIN news_meta m ON m.doc_id = y.doc_id
                JOIN document d ON d.id = y.doc_id AND d.kind = 'news'
                WHERE x.doc_id = :id AND x.confidence >= :minconf
                  AND (m.known_at, d.id) < (CAST(:known AS timestamptz), CAST(:id AS bigint))
                  AND m.known_at > CAST(:known AS timestamptz) - make_interval(hours => :hours)
                  AND similarity(d.title, :title) >= :thr
                ORDER BY similarity(d.title, :title) DESC, m.known_at, d.id LIMIT 1
                """
            ),
            {
                "id": a.id,
                "known": a.known_at,
                "title": a.title,
                "hours": WINDOW_HOURS,
                "thr": MIN_SIMILARITY,
                "minconf": MIN_TAG_CONFIDENCE,
            },
        ).first()
        cluster = match[0] if match else a.id
        joined += match is not None
        event_type, rule = classify(a.title, a.summary)
        typed += event_type is not None
        conn.execute(
            text(
                "UPDATE news_meta SET cluster_id = :c, event_type = :t, event_rule = :r, "
                "tagged_at = now() WHERE doc_id = :id"
            ),
            {"c": cluster, "t": event_type, "r": rule, "id": a.id},
        )
    return Processed(len(pending), tagged, queued, joined, typed)
