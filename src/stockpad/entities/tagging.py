"""Decide which companies a text is about, with a confidence (ADR 0015, "Matching").

Shared by news and Reddit posts (ADR 0024); it lives in `entities` so both modules can use it.

The resolver decides, not the vendor. Each surface mention from `mentions.py` goes through the
existing resolver cascade with the article's publication time as the document date, so ticker
aliases are checked as of that day. Massive's own ticker tags are a hint:

- the vendor tagged the same company: two independent signals, so confidence rises to 0.97. The
  vendor's ticker only has to resolve at 0.6 or more, because ticker aliases are known only from
  2026 and an older article's ticker resolves as "assumed history" at 0.85;
- the vendor tagged other companies but not this one: they disagree, so confidence is capped at
  0.85 (provisional);
- a one-word company name with nothing else behind it is capped at 0.85: it may be ordinary
  English (a cashtag or exchange ticker for the same company, or the vendor, can confirm it), and
  with no finance words in the text and no vendor agreement it is dropped;
- a vendor tag with no mention in the text is not stored: a recap article listing ten tickers is
  not about all ten.

Invariant 6: 0.9 and above is accepted; 0.6 to 0.9 is kept as provisional; below that nothing is
stored. A mention under 0.9 goes to the review queue only if its company, or a candidate for it, is
in the exposure graph (Cameron's decision on ADR 0015); the rest is not queued and can be
re-resolved from the stored raw payload later.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from stockpad.entities.mentions import NameIndex, SurfaceMention, extract
from stockpad.entities.resolver import ACCEPT, PROVISIONAL, Mention, Resolution, resolve
from stockpad.entities.review import enqueue

CONF_AGREE = Decimal("0.97")
CONF_CAP = Decimal("0.85")  # provisional: needs a second signal or a reviewer
HEADLINE_RELEVANCE = Decimal("1.0")
SUMMARY_RELEVANCE = Decimal("0.4")  # a mention only in the summary is usually in passing
QUEUE_SOURCE = "news"


@dataclass(frozen=True)
class Tag:
    entity_id: int
    confidence: Decimal
    relevance: Decimal
    method: str
    surface: str
    vendor_agrees: bool | None  # None when the vendor gave no tickers


class Resolver:
    """The resolver cascade with a per-day cache: the same surface on the same day is one lookup."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn
        self._cache: dict[tuple[str, str, str], Resolution] = {}

    def resolve(self, kind: str, key: str, as_of: datetime) -> Resolution:
        cache_key = (kind, key, as_of.date().isoformat())
        if cache_key not in self._cache:
            mention = Mention(name=key) if kind == "name" else Mention(ticker=key)
            self._cache[cache_key] = resolve(self._conn, mention, as_of)
        return self._cache[cache_key]


def tag_article(
    resolver: Resolver,
    index: NameIndex,
    title: str,
    summary: str | None,
    vendor_tickers: list[str],
    published_at: datetime,
    mentions: list[SurfaceMention] | None = None,
) -> tuple[list[Tag], list[tuple[SurfaceMention, Resolution]]]:
    """The tags to store, and the resolutions that are under 0.9 and might need review.

    `mentions` replaces the default extraction (Reddit adds bare tickers with finance context)."""
    vendor_entities = {
        r.entity_id
        for t in vendor_tickers
        if (r := resolver.resolve("ticker", t.upper(), published_at)).confidence >= PROVISIONAL
    }
    resolved: list[tuple[SurfaceMention, Resolution]] = []
    for mention in mentions if mentions is not None else extract(title, summary, index):
        kind = "name" if mention.kind == "name" else "ticker"
        result = resolver.resolve(kind, mention.key, published_at)
        if result.entity_id is not None or result.candidates:
            resolved.append((mention, result))

    ticker_confirmed = {
        r.entity_id
        for m, r in resolved
        if m.kind != "name" and r.entity_id and r.confidence >= ACCEPT
    }
    best: dict[int, Tag] = {}
    dropped: set[tuple[str, str]] = set()  # bare common words: not mentions
    for mention, result in resolved:
        if result.entity_id is None:
            continue
        conf = result.confidence
        agrees: bool | None = None
        if vendor_tickers:
            agrees = result.entity_id in vendor_entities
        if agrees:
            conf = max(conf, CONF_AGREE)
        else:
            if agrees is False:
                conf = min(conf, CONF_CAP)
            if mention.single_word and result.entity_id not in ticker_confirmed:
                conf = min(conf, CONF_CAP)
        if mention.single_word and not mention.finance_context and not agrees:
            dropped.add((mention.kind, mention.key))
            continue  # a bare common word with nothing in the text or the vendor to back it
        if conf < PROVISIONAL:
            continue
        relevance = HEADLINE_RELEVANCE if mention.in_headline else SUMMARY_RELEVANCE
        tag = Tag(
            result.entity_id,
            conf,
            relevance,
            f"{mention.kind}:{result.method}",
            mention.surface,
            agrees,
        )
        old = best.get(result.entity_id)
        if old is None or (tag.confidence, tag.relevance) > (old.confidence, old.relevance):
            best[result.entity_id] = tag
    # Anything under 0.9 may need a reviewer, with the confidence we actually gave it (the
    # capped one, not the resolver's), so the queue does not say 95% about a 0.85 match. A
    # bare common word that was dropped is not a mention at all, so it is not queued.
    unsure: list[tuple[SurfaceMention, Resolution]] = []
    for m, r in resolved:
        if (m.kind, m.key) in dropped:
            continue
        given = best.get(r.entity_id) if r.entity_id is not None else None
        if given is not None and given.confidence >= ACCEPT:
            continue
        unsure.append((m, replace(r, confidence=given.confidence) if given else r))
    return list(best.values()), unsure


def store_tags(conn: Connection, doc_id: int, tags: list[Tag]) -> None:
    for t in tags:
        conn.execute(
            text(
                """
                INSERT INTO document_entity
                    (doc_id, entity_id, confidence, relevance, method, surface, vendor_agrees)
                VALUES (:d, :e, :c, :r, :m, :s, :v)
                ON CONFLICT (doc_id, entity_id) DO UPDATE SET
                    confidence = EXCLUDED.confidence, relevance = EXCLUDED.relevance,
                    method = EXCLUDED.method, surface = EXCLUDED.surface,
                    vendor_agrees = EXCLUDED.vendor_agrees
                """
            ),
            {
                "d": doc_id,
                "e": t.entity_id,
                "c": t.confidence,
                "r": t.relevance,
                "m": t.method,
                "s": t.surface,
                "v": t.vendor_agrees,
            },
        )


def route_to_review(
    conn: Connection,
    doc_id: int,
    unsure: list[tuple[SurfaceMention, Resolution]],
    exposure_ids: set[int],
    queue_source: str = QUEUE_SOURCE,
) -> int:
    """Queue the unsure mentions whose company (or a candidate) is in the exposure graph."""
    queued = 0
    for mention, result in unsure:
        ids = {c.entity_id for c in result.candidates}
        if result.entity_id is not None:
            ids.add(result.entity_id)
        if not ids & exposure_ids:
            continue
        item = Mention(name=mention.key) if mention.kind == "name" else Mention(ticker=mention.key)
        # One queue item per surface text, not per article: a decision teaches an alias that
        # applies to every article, so asking again for each one would only bury the queue.
        enqueue(conn, queue_source, f"{mention.kind}:{mention.key}", item, result)
        queued += 1
    return queued
