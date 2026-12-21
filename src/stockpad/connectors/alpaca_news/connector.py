"""Alpaca news: Benzinga's newsroom and fiscal.ai summaries, stored as documents (ADR 0018).

`GET /v1beta1/news` with no `symbols` returns every article between `start` and `end`, 50 a page,
paged by `next_page_token`. Alpaca sorts by update time, not publication time, so the cursor only
moves after every page of a time window has been read: a day per window while backfilling, then
from the cursor to now. Each poll restarts `OVERLAP` before now, so an article indexed a few minutes
after its publication time is still picked up; repeats are absorbed by the upsert.

Raw first: a window's pages are stored as one raw object. The article body is never requested
(`include_content=false`) and any `content` field is dropped before the raw object is written,
because we keep headlines, summaries and links, not articles (invariant 7). Each article becomes
one `document` row plus `news_meta`, idempotent on Alpaca's id. An article whose link another news
source already stored (Massive carried Benzinga until 2026-06-18) is skipped.

Known time follows ADR 0015: an article first seen within two hours of its publication was live
and is known when we fetched it; an older one is a backfill whose publication time stands in.
"""

import gzip
import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import Connection, text

from stockpad.connectors.alpaca_news.client import NEWS_URL, AlpacaNewsClient, alpaca_news_client
from stockpad.connectors.alpaca_news.models import NewsArticle
from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.core.config import Settings

SOURCE = "alpaca_news"
BACKFILL = "alpaca_news_backfill"  # the backfill's own cursor, so it never fights the live poll
KIND_WINDOW = "alpaca_news_window"
KIND_ARTICLE = "news"
PAGE_LIMIT = 50  # Alpaca's maximum
WINDOW = timedelta(days=1)
OVERLAP = timedelta(minutes=10)
LIVE_WINDOW = timedelta(hours=2)
MAX_PAGES_PER_WINDOW = 1000  # 50,000 articles; the busiest day seen had about 6,000

# Alpaca's source names, spelled the way the other news source spells the same publisher.
PUBLISHERS = {"benzinga": "Benzinga", "fiscal.ai": "fiscal.ai"}


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _body(raw: RawPayload) -> dict[str, Any]:
    body = gzip.decompress(raw.body) if raw.body[:2] == b"\x1f\x8b" else raw.body
    data: dict[str, Any] = json.loads(body)
    return data


def _publisher(source: str | None) -> str | None:
    if not source:
        return None
    return PUBLISHERS.get(source, source)


class AlpacaNewsConnector(BaseConnector[NewsArticle]):
    name = SOURCE
    schedule = "poller"

    def __init__(
        self,
        client: AlpacaNewsClient | None,
        start: date,
        max_windows: int = 7,
        now: datetime | None = None,
        until: datetime | None = None,
        cursor_name: str = SOURCE,
    ) -> None:
        self.name = cursor_name  # names the cursor and the raw objects; articles are always SOURCE
        self._until = until  # a backfill stops here instead of following the present
        self._client = client
        self._start = start  # used only when there is no cursor yet
        self._max_windows = max_windows  # per run; the cursor resumes where the run stopped
        self._now = now
        self.caught_up = False
        self.stored = 0  # articles written, across runs of this instance
        self.duplicates = 0  # articles skipped because another source already stored the link

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        start: date,
        max_windows: int = 7,
        until: datetime | None = None,
        cursor_name: str = SOURCE,
    ) -> "AlpacaNewsConnector":
        client = alpaca_news_client(
            settings.alpaca_api_key.get_secret_value(),
            settings.alpaca_api_secret.get_secret_value(),
        )
        return cls(client, start, max_windows, until=until, cursor_name=cursor_name)

    @property
    def client(self) -> AlpacaNewsClient | None:
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def _window(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Every page between start and end, oldest update first, with article bodies removed."""
        assert self._client is not None
        params: dict[str, Any] = {
            "start": _iso(start),
            "end": _iso(end),
            "limit": PAGE_LIMIT,
            "sort": "asc",
            "include_content": "false",
        }
        pages: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES_PER_WINDOW):
            response = await self._client.get_news(
                {**params, "page_token": token} if token else params
            )
            page: dict[str, Any] = response.json()
            for article in page.get("news", []):
                article.pop("content", None)  # never keep the body, even if one is sent
            pages.append(page)
            token = page.get("next_page_token")
            if not token:
                return pages
        # Moving the cursor past a window that was not read to the end would lose articles.
        raise RuntimeError(f"more than {MAX_PAGES_PER_WINDOW} pages between {start} and {end}")

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        after = (
            _parse_time(since["after"])
            if since.get("after")
            else datetime.combine(self._start, time(0, 0), tzinfo=UTC)
        )
        stop = min(now, self._until) if self._until else now
        payloads: list[RawPayload] = []
        self.caught_up = after >= stop
        for _ in range(self._max_windows if not self.caught_up else 0):
            end = min(after + WINDOW, stop)
            pages = await self._window(after, end)
            if any(p.get("news") for p in pages):
                body = json.dumps(
                    {"start": _iso(after), "end": _iso(end), "pages": pages}, ensure_ascii=False
                ).encode()
                digest = hashlib.sha256(body).hexdigest()[:12]
                payloads.append(
                    RawPayload(
                        source_id=f"window-{_iso(after)}-{_iso(end)}-{digest}",
                        ext="json.gz",
                        body=gzip.compress(body),
                        fetched_at=now,
                        url=NEWS_URL,
                        published_at=now,
                        kind=KIND_WINDOW,
                    )
                )
            if end >= stop:
                self.caught_up = True
                if stop < now:
                    after = stop  # a bounded backfill ends exactly at its end
                    break
                # The next poll starts a little before now, for articles indexed late.
                after = max(min(after, end), now - OVERLAP)
                break
            after = end
        return payloads, {"after": _iso(after)}

    def parse(self, raw: RawPayload) -> list[NewsArticle]:
        out: list[NewsArticle] = []
        for page in _body(raw).get("pages", []):
            for r in page.get("news", []):
                if not all(r.get(k) for k in ("id", "headline", "created_at", "url")):
                    continue
                r = {k: v for k, v in r.items() if k != "content"}
                out.append(
                    NewsArticle(
                        id=str(r["id"]),
                        title=str(r["headline"]).strip(),
                        summary=(r.get("summary") or "").strip() or None,
                        published_at=_parse_time(r["created_at"]),
                        publisher=_publisher(r.get("source")),
                        url=str(r["url"]),
                        vendor_tickers=[str(t).upper() for t in r.get("symbols") or []],
                        digest=hashlib.sha256(
                            json.dumps(r, sort_keys=True, ensure_ascii=False).encode()
                        ).hexdigest(),
                    )
                )
        return out

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[NewsArticle]) -> None:
        fetched = stored.raw.fetched_at
        for a in records:
            elsewhere = conn.execute(
                text(
                    "SELECT 1 FROM document WHERE kind = 'news' AND url = :url "
                    "AND source <> :src LIMIT 1"
                ),
                {"url": a.url, "src": SOURCE},
            ).first()
            if elsewhere:
                self.duplicates += 1
                continue
            doc_id = conn.execute(
                text(
                    """
                    INSERT INTO document (source, source_id, kind, url, published_at, raw_uri, hash,
                                          title, summary, publisher)
                    VALUES (:src, :id, :kind, :url, :pub, :uri, :hash, :title, :summary, :publisher)
                    ON CONFLICT (source, source_id) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "src": SOURCE,
                    "id": a.id,
                    "kind": KIND_ARTICLE,
                    "url": a.url,
                    "pub": a.published_at,
                    "uri": stored.uri,
                    "hash": a.digest,
                    "title": a.title,
                    "summary": a.summary,
                    "publisher": a.publisher,
                },
            ).scalar_one_or_none()
            if doc_id is None:
                continue  # already stored
            self.stored += 1
            live = fetched - a.published_at <= LIVE_WINDOW
            conn.execute(
                text(
                    """
                    INSERT INTO news_meta (doc_id, known_at, backfilled, vendor_tickers)
                    VALUES (:d, :known, :back, :tk)
                    """
                ),
                {
                    "d": doc_id,
                    "known": fetched if live else a.published_at,
                    "back": not live,
                    "tk": a.vendor_tickers,
                },
            )
