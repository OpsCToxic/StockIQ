"""Reddit social sentiment: which companies posts are about, their tone, and attention (ADR 0024).

Tagging uses the shared matcher (`entities.mentions`, `entities.tagging`): cashtags, exchange
tickers and company names, plus, for Reddit, bare tickers ("NVDA calls"). Invariant 6 allows a bare
ticker only with finance context nearby, and never one on the ambiguous list (AI, ALL, NOW, IT...);
a post that is mostly capitals is shouting, so it gives no bare tickers. Only tags at 0.9 or more
count anywhere below; unsure mentions of companies in the exposure graph go to the review queue.

Tone is FinBERT's label per post and company (the same model as news, ADR 0020): not checked by
hand, and not a forecast.

Attention is posts about a company in the latest 24 hours of data, against that company's own
average over the 30 days before, as a ratio and a z-score. The latest data is not "now": the
archive runs behind Reddit, so every result says when its data ends. Honest statistics
(invariant 5): every number carries its counts; callers show nothing under MIN_POSTS, mark a company
under FEW_POSTS as thin, and grey tone out under MIN_TONE.

Point in time (invariant 2): everything is read by `known_at <= as_of`.
"""

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Connection, text

from stockpad.entities.mentions import FINANCE_WORDS, NameIndex, SurfaceMention, extract
from stockpad.entities.resolver import ACCEPT
from stockpad.entities.tagging import Resolver, route_to_review, store_tags, tag_article

QUEUE_SOURCE = "reddit"
SOURCE = "reddit"
WINDOW = timedelta(hours=24)
BASELINE_DAYS = 30
MIN_POSTS = 3  # fewer posts than this about a company in the window: nothing is shown
FEW_POSTS = (
    5  # fewer than this: shown, but greyed as too few to read much into (Cameron 2026-12-20)
)
MIN_TONE = 8  # fewer labelled posts than this: tone is greyed out
TOP_POSTS = 3
SERIES_DAYS = 30  # the per-day post counts returned for a spark line
FINBERT = "finbert"
TEXT_VERSION = "reddit-1"  # what is scored: the title and the excerpt sentences naming the company
BARE = re.compile(r"(?<![A-Za-z0-9$])([A-Z]{2,5})(?![A-Za-z0-9])")
WORDS = re.compile(r"[A-Za-z]+")
SOCIAL_WORDS = FINANCE_WORDS | frozenset(
    "call calls put puts option options strike shares position positions yolo dd bought sold buy "
    "selling buying long short bullish bearish ticker earnings leaps contracts expiry dip rally "
    "price target valuation holding holdings portfolio gains loss losses bagholder squeeze".split()
)
AMBIGUOUS_TICKERS_FILE = Path(__file__).parents[2] / "entities" / "ambiguous_tickers.txt"
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def load_ambiguous_tickers(path: Path = AMBIGUOUS_TICKERS_FILE) -> frozenset[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(s.strip().upper() for s in lines if s.strip() and not s.startswith("#"))


AMBIGUOUS_TICKERS = load_ambiguous_tickers()


def shouting(text_: str) -> bool:
    """Mostly capitals: bare upper-case words there are emphasis, not tickers."""
    words = WORDS.findall(text_)
    long_words = [w for w in words if len(w) > 1]
    return bool(long_words) and sum(w.isupper() for w in long_words) / len(long_words) > 0.5


def extract_post(title: str, excerpt: str | None, index: NameIndex) -> list[SurfaceMention]:
    """The shared mentions, plus bare tickers where the post talks about trading or investing."""
    mentions = extract(title, excerpt, index)
    body = f"{title} {excerpt or ''}"
    finance = bool(SOCIAL_WORDS & {w.casefold() for w in WORDS.findall(body)})
    if not finance:
        return mentions
    seen = {m.key for m in mentions if m.kind != "name"}
    for part, in_headline in ((title, True), (excerpt or "", False)):
        if shouting(part):
            continue
        for m in BARE.finditer(part):
            key = m.group(1)
            if key in AMBIGUOUS_TICKERS or key in seen:
                continue
            seen.add(key)
            mentions.append(SurfaceMention("bare_ticker", key, key, in_headline))
    return mentions


def tag_pending(
    conn: Connection,
    resolver: Resolver,
    index: NameIndex,
    exposure_ids: set[int],
    limit: int = 2000,
) -> tuple[int, int, int]:
    """Tag up to `limit` untagged posts. Returns (posts read, tags stored, mentions queued)."""
    rows = conn.execute(
        text(
            """
            SELECT p.doc_id, d.title, d.summary, p.created_at FROM social_post p
            JOIN document d ON d.id = p.doc_id
            WHERE p.tagged_at IS NULL
            ORDER BY p.known_at, p.doc_id
            LIMIT :n
            """
        ),
        {"n": limit},
    ).all()
    stored = queued = 0
    for r in rows:
        mentions = extract_post(r.title or "", r.summary, index)
        tags, unsure = tag_article(
            resolver, index, r.title or "", r.summary, [], r.created_at, mentions=mentions
        )
        store_tags(conn, r.doc_id, tags)
        stored += len(tags)
        queued += route_to_review(conn, r.doc_id, unsure, exposure_ids, QUEUE_SOURCE)
    if rows:
        conn.execute(
            text("UPDATE social_post SET tagged_at = now() WHERE doc_id = ANY(:ids)"),
            {"ids": [r.doc_id for r in rows]},
        )
    return len(rows), stored, queued


class Classifier(Protocol):
    """FinBERT's shape (`modules.news.finbert.FinBert`), passed in by the caller."""

    version: str

    def classify(self, texts: list[str]) -> list[Any]: ...


def scored_text(title: str, excerpt: str | None, surface: str) -> str:
    """The title, and the excerpt's sentences that name the company (at most two)."""
    needle = surface.strip().lower()
    hits = [s for s in _SENTENCE.split(excerpt or "") if needle and needle in s.lower()][:2]
    return " ".join([title, *hits]).strip()


def label_pending(conn: Connection, classifier: Classifier, limit: int = 2000) -> int:
    """FinBERT labels for accepted Reddit tags that have none at the classifier's version."""
    pending = conn.execute(
        text(
            """
            SELECT de.doc_id, de.entity_id, de.surface, d.title, d.summary
            FROM document_entity de
            JOIN document d ON d.id = de.doc_id AND d.source = :src
            LEFT JOIN document_sentiment s
              ON s.doc_id = de.doc_id AND s.entity_id = de.entity_id AND s.labeller = :lab
            WHERE de.confidence >= :accept AND (s.doc_id IS NULL OR s.version <> :v)
            ORDER BY de.doc_id, de.entity_id
            LIMIT :n
            """
        ),
        {
            "src": SOURCE,
            "lab": FINBERT,
            "accept": ACCEPT,
            "v": f"{classifier.version}+{TEXT_VERSION}",
            "n": limit,
        },
    ).all()
    if not pending:
        return 0
    texts = [scored_text(p.title or "", p.summary, p.surface) for p in pending]
    labels = classifier.classify(texts)
    conn.execute(
        text(
            """
            INSERT INTO document_sentiment (doc_id, entity_id, labeller, version, label, score,
                                            probability, scored_text, hindsight)
            VALUES (:d, :e, :lab, :v, :label, :score, :p, :t, false)
            ON CONFLICT (doc_id, entity_id, labeller) DO UPDATE SET
                version = EXCLUDED.version, label = EXCLUDED.label, score = EXCLUDED.score,
                probability = EXCLUDED.probability, scored_text = EXCLUDED.scored_text,
                computed_at = now()
            """
        ),
        [
            {
                "d": p.doc_id,
                "e": p.entity_id,
                "lab": FINBERT,
                "v": f"{classifier.version}+{TEXT_VERSION}",
                "label": lab.label,
                "score": round(lab.score, 4),
                "p": round(lab.probability, 4),
                "t": t,
            }
            for p, t, lab in zip(pending, texts, labels, strict=True)
        ],
    )
    return len(pending)


@dataclass(frozen=True)
class Post:
    title: str
    subreddit: str
    url: str
    score: int | None
    created_at: datetime
    tone: str | None


@dataclass(frozen=True)
class Attention:
    entity_id: int
    name: str
    posts: int  # in the window
    authors: int  # distinct authors in the window
    usual: float  # average posts per window-length period over the baseline
    baseline_sd: float
    baseline_days: int  # days the baseline covers (whole window-length periods only)
    tone: dict[str, int]  # FinBERT labels in the window: positive, negative, neutral
    top: list[Post] = field(default_factory=list)
    subreddits: dict[str, int] = field(default_factory=dict)  # posts in the window, by subreddit
    # Posts per 24 hours over the latest SERIES_DAYS of data, oldest first, the last one ending
    # where the data ends; only days the archive covers, so a short history gives a short list.
    series: list[int] = field(default_factory=list)

    @property
    def ratio(self) -> float | None:
        return self.posts / self.usual if self.usual > 0 else None

    @property
    def z(self) -> float | None:
        return (self.posts - self.usual) / self.baseline_sd if self.baseline_sd > 0 else None

    @property
    def labelled(self) -> int:
        return sum(self.tone.values())


def data_end(conn: Connection, as_of: datetime) -> datetime | None:
    """The newest post known by `as_of`: where the latest window ends."""
    return conn.execute(
        text("SELECT max(created_at) FROM social_post WHERE known_at <= :t"), {"t": as_of}
    ).scalar_one_or_none()


def trending_ids(
    conn: Connection, as_of: datetime, window: timedelta = WINDOW, limit: int = 50
) -> list[int]:
    """Every company with MIN_POSTS or more posts in the latest `window` of data known by `as_of`,
    most posts first: what Reddit is talking about, whether you hold it or not."""
    end = data_end(conn, as_of)
    if end is None:
        return []
    rows = conn.execute(
        text(
            """
            SELECT de.entity_id FROM social_post p
            JOIN document_entity de ON de.doc_id = p.doc_id AND de.confidence >= :accept
            WHERE p.known_at <= :t AND p.created_at > :start AND p.created_at <= :end
            GROUP BY de.entity_id
            HAVING count(DISTINCT p.doc_id) >= :min
            ORDER BY count(DISTINCT p.doc_id) DESC, count(DISTINCT p.author) DESC, de.entity_id
            LIMIT :n
            """
        ),
        {
            "accept": ACCEPT,
            "t": as_of,
            "start": end - window,
            "end": end,
            "min": MIN_POSTS,
            "n": limit,
        },
    ).all()
    return [int(r.entity_id) for r in rows]


def attention(
    conn: Connection, as_of: datetime, entity_ids: list[int], window: timedelta = WINDOW
) -> tuple[datetime | None, dict[int, Attention]]:
    """Attention and tone for these companies in the latest `window` of data known by `as_of`
    (24 hours unless asked), each against its own 30-day baseline cut into periods of the same
    length. Returns (where the data ends, by company)."""
    end = data_end(conn, as_of)
    if end is None or not entity_ids:
        return end, {}
    start = end - window
    max_periods = max(1, timedelta(days=BASELINE_DAYS) // window)
    floor = min(start - max_periods * window, end - timedelta(days=SERIES_DAYS))
    rows = conn.execute(
        text(
            """
            SELECT de.entity_id, e.name, p.doc_id, p.author, p.created_at, p.score, p.subreddit,
                   d.title, d.url, s.label
            FROM social_post p
            JOIN document d ON d.id = p.doc_id
            JOIN document_entity de ON de.doc_id = p.doc_id AND de.confidence >= :accept
            JOIN entity e ON e.id = de.entity_id
            LEFT JOIN document_sentiment s
              ON s.doc_id = p.doc_id AND s.entity_id = de.entity_id AND s.labeller = :lab
            WHERE de.entity_id = ANY(:ids) AND p.known_at <= :t
              AND p.created_at > :floor AND p.created_at <= :end
            """
        ),
        {
            "accept": ACCEPT,
            "lab": FINBERT,
            "ids": entity_ids,
            "t": as_of,
            "floor": floor,
            "end": end,
        },
    ).all()
    oldest = conn.execute(
        text("SELECT min(created_at) FROM social_post WHERE known_at <= :t"), {"t": as_of}
    ).scalar_one()
    # Only whole periods the archive covers count in the baseline, so a short history is not
    # averaged as if the missing days had no posts.
    covered = max(0, min(max_periods, int((start - max(oldest, floor)) / window)))
    series_days = max(0, min(SERIES_DAYS, int((end - oldest) / timedelta(days=1))))
    by_entity: dict[int, list[Any]] = {}
    for r in rows:
        by_entity.setdefault(int(r.entity_id), []).append(r)
    out: dict[int, Attention] = {}
    for entity_id, items in by_entity.items():
        latest = [r for r in items if r.created_at > start]
        daily = [0] * covered
        for r in items:
            if start - max_periods * window < r.created_at <= start:
                period = int((start - r.created_at) / window)
                if period < covered:
                    daily[period] += 1
        usual = sum(daily) / covered if covered else 0.0
        sd = math.sqrt(sum((d - usual) ** 2 for d in daily) / (covered - 1)) if covered > 1 else 0.0
        tone = {"positive": 0, "negative": 0, "neutral": 0}
        for r in latest:
            if r.label in tone:
                tone[r.label] += 1
        subreddits: dict[str, int] = {}
        for r in latest:
            subreddits[r.subreddit] = subreddits.get(r.subreddit, 0) + 1
        top = sorted(latest, key=lambda r: (r.score or 0, r.created_at), reverse=True)[:TOP_POSTS]
        series = [0] * series_days
        for _doc, created_at in {(r.doc_id, r.created_at) for r in items}:
            back = int((end - created_at) / timedelta(days=1))
            if back < series_days:
                series[series_days - 1 - back] += 1
        out[entity_id] = Attention(
            entity_id=entity_id,
            name=items[0].name,
            posts=len({r.doc_id for r in latest}),
            authors=len({r.author for r in latest}),
            usual=usual,
            baseline_sd=sd,
            baseline_days=covered * (window // timedelta(days=1) or 1),
            tone=tone,
            top=[
                Post(r.title or "", r.subreddit, r.url or "", r.score, r.created_at, r.label)
                for r in top
            ],
            subreddits=dict(sorted(subreddits.items(), key=lambda kv: -kv[1])),
            series=series,
        )
    return end, out


@dataclass(frozen=True)
class PostPage:
    end: datetime | None  # where the data ends; the window is the `window` before it
    total: int  # every post about the company in the window, whatever the tone filter
    tone: dict[str, int]  # FinBERT labels among them: positive, negative, neutral
    posts: list[Post]  # newest first
    next_before: tuple[datetime, int] | None  # (created_at, doc_id) to pass for the next page


def company_posts(
    conn: Connection,
    as_of: datetime,
    entity_id: int,
    window: timedelta = timedelta(days=7),
    tone: str | None = None,
    limit: int = 50,
    before: tuple[datetime, int] | None = None,
) -> PostPage:
    """Every post about one company in the latest `window` of data known by `as_of`, newest first,
    a page at a time; `tone` keeps only posts FinBERT labelled so. Scores are as first fetched (the
    archive is not re-read), so posts are ordered by time, not by score."""
    end = data_end(conn, as_of)
    if end is None:
        return PostPage(None, 0, {"positive": 0, "negative": 0, "neutral": 0}, [], None)
    params: dict[str, Any] = {
        "accept": ACCEPT,
        "lab": FINBERT,
        "e": entity_id,
        "t": as_of,
        "start": end - window,
        "end": end,
    }
    base = """
        FROM social_post p
        JOIN document d ON d.id = p.doc_id
        JOIN document_entity de
          ON de.doc_id = p.doc_id AND de.entity_id = :e AND de.confidence >= :accept
        LEFT JOIN document_sentiment s
          ON s.doc_id = p.doc_id AND s.entity_id = de.entity_id AND s.labeller = :lab
        WHERE p.known_at <= :t AND p.created_at > :start AND p.created_at <= :end
    """
    counts = conn.execute(
        text(f"SELECT s.label, count(*) AS n {base} GROUP BY s.label"),  # noqa: S608
        params,
    ).all()
    tones = {"positive": 0, "negative": 0, "neutral": 0}
    for r in counts:
        if r.label in tones:
            tones[r.label] = int(r.n)
    total = sum(int(r.n) for r in counts)
    where = ""
    if tone is not None:
        where += " AND s.label = :tone"
        params["tone"] = tone
    if before is not None:
        where += " AND (p.created_at, p.doc_id) < (:b_at, :b_doc)"
        params["b_at"], params["b_doc"] = before
    params["n"] = limit + 1  # one more than asked: whether there is a next page
    rows = conn.execute(
        text(
            f"""
            SELECT p.doc_id, p.created_at, p.score, p.subreddit, d.title, d.url, s.label
            {base} {where}
            ORDER BY p.created_at DESC, p.doc_id DESC
            LIMIT :n
            """  # noqa: S608  (constant fragments, values bound)
        ),
        params,
    ).all()
    page = rows[:limit]
    more = len(rows) > limit
    return PostPage(
        end=end,
        total=total,
        tone=tones,
        posts=[
            Post(r.title or "", r.subreddit, r.url or "", r.score, r.created_at, r.label)
            for r in page
        ],
        next_before=(page[-1].created_at, int(page[-1].doc_id)) if more and page else None,
    )
