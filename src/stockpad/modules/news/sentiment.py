"""Sentiment labels on news, per company tag (ADR 0020).

Two labellers write to `document_sentiment`, one row per article, company and labeller:

- **FinBERT** (`finbert.py`) labels every company tag on every article, from either source. It
  reads the headline and the summary sentences that name the company (by the surface text the
  tagger matched). When the company is named only in the summary the headline is left out: it may
  be about another company ("Ford wins contract from GM" is not about whoever the summary also
  names). Never hindsight: it sees only the text that was public.
- **Massive** sends its own label per ticker (`news_meta.vendor_sentiment`). A label is kept only
  for a ticker whose alias is valid at the article's date and names a company we tagged on it.
  Massive's reasons quote the share price's move after the news, so a label on an article we did
  not receive live (`backfilled`) may have been written with hindsight and is marked so.

The queue is the database: a company tag with no FinBERT row at the current version is pending.
Massive labels are written in the same pass, and `label_massive` fills them for articles whose
labels were read from raw after their FinBERT pass. Tone is not direction: nothing here predicts.
"""

import re
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import Connection, text

LABELS = ("positive", "negative", "neutral")
FINBERT = "finbert"
MASSIVE = "massive"
MASSIVE_VERSION = "insights"
TEXT_VERSION = "t1"  # bump when `scored_text` changes: every FinBERT row is then redone
MAX_SUMMARY_SENTENCES = 3
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Label:
    label: str  # one of LABELS
    score: float  # -1 to +1: P(positive) - P(negative)
    probability: float  # of the chosen label


class Classifier(Protocol):
    version: str

    def classify(self, texts: list[str]) -> list[Label]: ...


@dataclass(frozen=True)
class Labelled:
    finbert: int = 0
    massive: int = 0

    def __add__(self, other: "Labelled") -> "Labelled":
        return Labelled(self.finbert + other.finbert, self.massive + other.massive)


def scored_text(title: str, summary: str | None, surface: str) -> str:
    """The text that speaks about one company: its headline and summary sentences."""
    needle = surface.strip().lower()
    hits = [
        s.strip()
        for s in _SENTENCE.split(summary or "")
        if needle and needle in s.lower() and s.strip()
    ][:MAX_SUMMARY_SENTENCES]
    in_title = not needle or needle in title.lower()
    parts = [title] if in_title or not hits else []
    return " ".join(parts + hits)


_UPSERT = text(
    """
    INSERT INTO document_sentiment (doc_id, entity_id, labeller, version, label, score,
                                    probability, scored_text, reasoning, hindsight)
    VALUES (:doc_id, :entity_id, :labeller, :version, :label, :score, :probability,
            :scored_text, :reasoning, :hindsight)
    ON CONFLICT (doc_id, entity_id, labeller) DO UPDATE SET
        version = EXCLUDED.version, label = EXCLUDED.label, score = EXCLUDED.score,
        probability = EXCLUDED.probability, scored_text = EXCLUDED.scored_text,
        reasoning = EXCLUDED.reasoning, hindsight = EXCLUDED.hindsight, computed_at = now()
    """
)


# Massive's labels for the given articles, in one statement. A ticker counts when its alias is valid
# at the article's publication time (as the resolver's ticker step reads it) and names a company we
# tagged on that article: the tag already decided which company the article is about.
_MASSIVE = text(
    """
    INSERT INTO document_sentiment (doc_id, entity_id, labeller, version, label, score,
                                    reasoning, hindsight)
    SELECT DISTINCT ON (m.doc_id, de.entity_id)
           m.doc_id, de.entity_id, :lab, :ver, i ->> 'sentiment',
           CASE i ->> 'sentiment' WHEN 'positive' THEN 1 WHEN 'negative' THEN -1 ELSE 0 END,
           i ->> 'reasoning', m.backfilled
    FROM news_meta m
    JOIN document d ON d.id = m.doc_id
    CROSS JOIN LATERAL jsonb_array_elements(m.vendor_sentiment) AS i
    JOIN entity_alias a
      ON a.kind = 'ticker' AND a.alias = upper(i ->> 'ticker')
     AND a.valid_from <= d.published_at AND (a.valid_to IS NULL OR a.valid_to > d.published_at)
    JOIN document_entity de ON de.doc_id = m.doc_id AND de.entity_id = a.entity_id
    WHERE m.doc_id = ANY(:ids) AND jsonb_typeof(m.vendor_sentiment) = 'array'
      AND i ->> 'sentiment' IN ('positive', 'negative', 'neutral')
    ORDER BY m.doc_id, de.entity_id
    ON CONFLICT (doc_id, entity_id, labeller) DO UPDATE SET
        version = EXCLUDED.version, label = EXCLUDED.label, score = EXCLUDED.score,
        reasoning = EXCLUDED.reasoning, hindsight = EXCLUDED.hindsight, computed_at = now()
    """
)


def _write_massive(conn: Connection, doc_ids: list[int]) -> int:
    if not doc_ids:
        return 0
    result = conn.execute(_MASSIVE, {"lab": MASSIVE, "ver": MASSIVE_VERSION, "ids": doc_ids})
    return int(result.rowcount)


def label_pending(conn: Connection, classifier: Classifier, limit: int = 5000) -> Labelled:
    """Label up to `limit` company tags that have no FinBERT row at the classifier's version."""
    pending = conn.execute(
        text(
            """
            SELECT de.doc_id, de.entity_id, de.surface, d.title, d.summary, d.published_at,
                   m.backfilled, m.vendor_sentiment
            FROM document_entity de
            JOIN document d ON d.id = de.doc_id
            JOIN news_meta m ON m.doc_id = de.doc_id
            LEFT JOIN document_sentiment s
              ON s.doc_id = de.doc_id AND s.entity_id = de.entity_id AND s.labeller = :lab
            WHERE s.doc_id IS NULL OR s.version <> :v
            ORDER BY de.doc_id, de.entity_id
            LIMIT :n
            """
        ),
        {"lab": FINBERT, "v": classifier.version, "n": limit},
    ).all()
    if not pending:
        return Labelled()
    texts = [scored_text(p.title or "", p.summary, p.surface) for p in pending]
    labels = classifier.classify(texts)
    conn.execute(
        _UPSERT,
        [
            {
                "doc_id": p.doc_id,
                "entity_id": p.entity_id,
                "labeller": FINBERT,
                "version": classifier.version,
                "label": lab.label,
                "score": round(lab.score, 4),
                "probability": round(lab.probability, 4),
                "scored_text": t,
                "reasoning": None,
                "hindsight": False,
            }
            for p, t, lab in zip(pending, texts, labels, strict=True)
        ],
    )
    with_labels = sorted({p.doc_id for p in pending if p.vendor_sentiment})
    return Labelled(len(pending), _write_massive(conn, with_labels))


def label_massive(conn: Connection, after: int = 0, limit: int = 5000) -> tuple[int | None, int]:
    """Write Massive's labels for tagged articles after doc id `after`; (last doc id, rows)."""
    docs = conn.execute(
        text(
            """
            SELECT m.doc_id FROM news_meta m
            WHERE m.doc_id > :after AND jsonb_array_length(m.vendor_sentiment) > 0
              AND EXISTS (SELECT 1 FROM document_entity de WHERE de.doc_id = m.doc_id)
            ORDER BY m.doc_id LIMIT :n
            """
        ),
        {"after": after, "n": limit},
    ).all()
    if not docs:
        return None, 0
    return int(docs[-1].doc_id), _write_massive(conn, [int(d.doc_id) for d in docs])


def agreement(
    conn: Connection, min_confidence: float = 0.9, live_only: bool = False
) -> dict[tuple[str, str], int]:
    """How Massive's label (first) and FinBERT's (second) line up on the same company tags."""
    rows = conn.execute(
        text(
            """
            SELECT m.label AS massive, f.label AS finbert, count(*) AS n
            FROM document_sentiment m
            JOIN document_sentiment f
              ON f.doc_id = m.doc_id AND f.entity_id = m.entity_id AND f.labeller = :fin
            JOIN document_entity de ON de.doc_id = m.doc_id AND de.entity_id = m.entity_id
            WHERE m.labeller = :mas AND de.confidence >= :conf AND (NOT :live OR NOT m.hindsight)
            GROUP BY 1, 2
            """
        ),
        {"fin": FINBERT, "mas": MASSIVE, "conf": min_confidence, "live": live_only},
    ).all()
    return {(r.massive, r.finbert): int(r.n) for r in rows}


@dataclass(frozen=True)
class Tone:
    """FinBERT's label for one article and company, with Massive's beside it when it sent one."""

    label: str
    score: float
    version: str
    vendor_label: str | None = None
    vendor_reasoning: str | None = None
    vendor_hindsight: bool | None = None


def tones(conn: Connection, pairs: list[tuple[int, int]]) -> dict[tuple[int, int], Tone]:
    """The labels for (document id, entity id) pairs, for display; missing pairs are left out."""
    if not pairs:
        return {}
    rows = conn.execute(
        text(
            """
            SELECT f.doc_id, f.entity_id, f.label, f.score, f.version,
                   m.label AS vendor_label, m.reasoning AS vendor_reasoning,
                   m.hindsight AS vendor_hindsight
            FROM unnest(CAST(:docs AS bigint[]), CAST(:ents AS bigint[])) AS p (doc_id, entity_id)
            JOIN document_sentiment f
              ON f.doc_id = p.doc_id AND f.entity_id = p.entity_id AND f.labeller = :fin
            LEFT JOIN document_sentiment m
              ON m.doc_id = p.doc_id AND m.entity_id = p.entity_id AND m.labeller = :mas
            """
        ),
        {
            "docs": [d for d, _ in pairs],
            "ents": [e for _, e in pairs],
            "fin": FINBERT,
            "mas": MASSIVE,
        },
    ).all()
    return {
        (r.doc_id, r.entity_id): Tone(
            r.label,
            float(r.score),
            r.version,
            r.vendor_label,
            r.vendor_reasoning,
            r.vendor_hindsight,
        )
        for r in rows
    }
