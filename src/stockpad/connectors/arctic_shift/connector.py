"""Reddit posts from the Arctic Shift archive, for social sentiment (ADR 0004, ADR 0024).

`GET https://arctic-shift.photon-reddit.com/api/posts/search?subreddit=...&after=...&sort=asc`
returns up to 100 posts a page, oldest first. No key; the archive's rate limit is dynamic and a
heavy query answers 422 "Timeout. Maybe slow down a bit", so the client goes at one request a
second, and a refused subreddit keeps what it fetched and resumes from its cursor next run while
the others carry on.

Measured 2026-12-19: about 150 posts a day across the first six subreddits below; the archive ran
about 2.5 days behind Reddit (its newest post was from 2026-12-17 18:06 UTC). Comment queries on
r/wallstreetbets timed out, so posts only. Nine more added 2026-12-20 (Cameron) for more companies
per week; each starts 35 days back from its own empty cursor. r/stockstobuytoday was left out: it
is mostly stock promotion.

Rules:
- Raw first (invariant 4): each page is stored as sent before parsing.
- Reddit is personal and non-commercial (invariant 7): a post keeps its title, the first
  EXCERPT_CHARS of its text and its link, never the whole body.
- Removed and deleted posts are honoured: a post removed by moderators or Reddit, deleted, or with
  a deleted author is not stored or counted (its raw page stays, as every page does).
- Idempotent on Reddit's post id. Known time follows ADR 0015: first seen within two hours of
  creation means known when fetched; later means backfilled, its creation time standing in.
"""

import hashlib
import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import httpx
from sqlalchemy import Connection, text

from stockpad.connectors.arctic_shift.models import RedditPost
from stockpad.connectors.base import (
    BaseConnector,
    Cursor,
    RateLimitedClient,
    RawPayload,
    StoredPayload,
)

log = logging.getLogger(__name__)

SOURCE = "reddit"
KIND_PAGE = "arctic_shift_posts_page"
KIND_POST = "reddit_post"
POSTS_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"
SUBREDDITS = (
    "wallstreetbets",
    "stocks",
    "investing",
    "StockMarket",
    "options",
    "pennystocks",
    "ValueInvesting",
    "dividends",
    "smallstreetbets",
    "swingtrading",
    "investing_discussion",
    "Daytrading",
    "StocksAndTrading",
    "wallstreetbetsELITE",
    "SecurityAnalysis",
)
PAGE_LIMIT = 100
MAX_PAGES = 10  # per subreddit per run; the cursor resumes where a run stops
EXCERPT_CHARS = 500
LIVE_WINDOW = timedelta(hours=2)
REMOVED_TEXT = {"[removed]", "[deleted]"}
USER_AGENT = "StockPad personal research (non-commercial)"
RATE_PER_SECOND = 1.0


def arctic_client() -> RateLimitedClient:
    return RateLimitedClient(RATE_PER_SECOND, headers={"User-Agent": USER_AGENT}, timeout=60.0)


def is_removed(post: dict[str, Any]) -> bool:
    return (
        bool(post.get("removed_by_category"))
        or (post.get("selftext") or "").strip() in REMOVED_TEXT
        or post.get("author") in (None, "[deleted]")
    )


def excerpt(selftext: str | None) -> str:
    body = " ".join((selftext or "").split())
    return body[:EXCERPT_CHARS]


def parse_page(body: bytes) -> list[RedditPost]:
    """The kept posts of one page; removed and deleted ones are left out."""
    out = []
    for p in json.loads(body).get("data") or []:
        if is_removed(p) or not p.get("id") or not p.get("title") or not p.get("created_utc"):
            continue
        out.append(
            RedditPost(
                id=str(p["id"]),
                subreddit=str(p.get("subreddit") or ""),
                author=str(p["author"]),
                created_at=datetime.fromtimestamp(int(p["created_utc"]), UTC),
                title=str(p["title"]).strip(),
                excerpt=excerpt(p.get("selftext")),
                url="https://www.reddit.com" + str(p.get("permalink") or f"/comments/{p['id']}/"),
                score=p.get("score"),
                num_comments=p.get("num_comments"),
                upvote_ratio=p.get("upvote_ratio"),
                flair=p.get("link_flair_text"),
                digest=hashlib.sha256(
                    json.dumps(p, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest(),
            )
        )
    return out


class ArcticShiftPostsConnector(BaseConnector[RedditPost]):
    name = "arctic_shift_posts"
    schedule = "poller"

    def __init__(
        self,
        client: Any,
        start: date,
        subreddits: tuple[str, ...] = SUBREDDITS,
        max_pages: int = MAX_PAGES,
        now: datetime | None = None,
    ) -> None:
        self._client = client
        self._start = start  # used only for a subreddit with no cursor yet
        self._subreddits = subreddits
        self._max_pages = max_pages
        self._now = now
        self.caught_up = True
        self.stored = 0

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        floor = int(datetime.combine(self._start, time(0), tzinfo=UTC).timestamp())
        cursor = dict(since)
        payloads: list[RawPayload] = []
        self.caught_up = True
        for sub in self._subreddits:
            after = int(cursor.get(sub, floor))
            for page in range(self._max_pages):
                try:
                    response = await self._client.get(
                        POSTS_URL,
                        params={
                            "subreddit": sub,
                            "after": after,
                            "limit": PAGE_LIMIT,
                            "sort": "asc",
                        },
                    )
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code != 422:
                        raise
                    # "Timeout. Maybe slow down a bit": keep what this subreddit gave so far,
                    # leave the rest for the next run, and go on with the others.
                    log.warning("reddit: r/%s refused (422); resuming it next run", sub)
                    self.caught_up = False
                    break
                rows = response.json().get("data") or []
                if rows:
                    digest = hashlib.sha256(response.content).hexdigest()[:12]
                    payloads.append(
                        RawPayload(
                            source_id=f"posts-{sub}-{after}-p{page}-{digest}",
                            ext="json",
                            body=response.content,
                            fetched_at=now,
                            url=POSTS_URL,
                            published_at=now,
                            kind=KIND_PAGE,
                        )
                    )
                    # One second back, so posts sharing the newest second are not skipped; the
                    # repeat is absorbed by the upsert.
                    newest = max(int(r["created_utc"]) for r in rows)
                    if newest - 1 <= after and len(rows) >= PAGE_LIMIT:
                        newest = after + 2  # a full page inside one second: step past it
                    after = newest - 1
                if len(rows) < PAGE_LIMIT:
                    break
            else:
                self.caught_up = False
            cursor[sub] = after
        return payloads, cursor

    def parse(self, raw: RawPayload) -> list[RedditPost]:
        return parse_page(raw.body)

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[RedditPost]) -> None:
        fetched = stored.raw.fetched_at
        for p in records:
            doc_id = conn.execute(
                text(
                    """
                    INSERT INTO document (source, source_id, kind, url, published_at, raw_uri, hash,
                                          title, summary, publisher)
                    VALUES (:src, :id, :kind, :url, :pub, :uri, :hash, :title, :summary, :pubr)
                    ON CONFLICT (source, source_id) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "src": SOURCE,
                    "id": p.id,
                    "kind": KIND_POST,
                    "url": p.url,
                    "pub": p.created_at,
                    "uri": stored.uri,
                    "hash": p.digest,
                    "title": p.title,
                    "summary": p.excerpt or None,
                    "pubr": f"r/{p.subreddit}",
                },
            ).scalar_one_or_none()
            if doc_id is None:
                continue  # already stored
            live = fetched - p.created_at <= LIVE_WINDOW
            conn.execute(
                text(
                    """
                    INSERT INTO social_post (doc_id, source, subreddit, author, created_at,
                                             known_at, backfilled, score, num_comments,
                                             upvote_ratio, flair)
                    VALUES (:d, :src, :sub, :au, :created, :known, :back, :score, :nc, :ur, :fl)
                    """
                ),
                {
                    "d": doc_id,
                    "src": SOURCE,
                    "sub": p.subreddit,
                    "au": p.author,
                    "created": p.created_at,
                    "known": fetched if live else p.created_at,
                    "back": not live,
                    "score": p.score,
                    "nc": p.num_comments,
                    "ur": p.upvote_ratio,
                    "fl": p.flair,
                },
            )
            self.stored += 1
