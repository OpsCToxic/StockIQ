"""Massive news: the unfiltered feed, every article, stored as documents (ADR 0015, option C).

`GET /v2/reference/news` without a `ticker` returns every article, oldest first when asked, paged by
`next_url`. Verified live on the free plan on 2026-11-08: about 170 articles a day from two
publishers (GlobeNewswire and The Motley Fool), history back to at least 2024-01-01.

This connector only ingests. It does not decide which company an article is about: the vendor's
`tickers` are kept as a hint, and the matching stage (`modules/news`) resolves mentions with our own
resolver. Raw first: each page is stored as returned, then each article becomes a `document` row
(headline, short summary, publisher, link; never the body, invariant 7), idempotent on Massive's
article id.

Known time: an article seen within two hours of its publication was live, so it is known when we
fetched it. An older one is a backfill with no true availability time; its publication time stands
in and `news_meta.backfilled` says so.

Massive's `insights` (a sentiment label and a reason per ticker, written by Massive's model) are
kept as sent in `news_meta.vendor_sentiment`; mapping them onto our company tags is the sentiment
stage's job (ADR 0020). `reparse_insights` fills them in from raw for articles stored before that.
"""

import gzip
import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.massive.client import BASE_URL, massive_client
from stockpad.core.config import Settings

SOURCE = "massive_news"
KIND_PAGE = "massive_news_page"
KIND_ARTICLE = "news"
NEWS_URL = BASE_URL + "/v2/reference/news"
PAGE_LIMIT = 1000
LIVE_WINDOW = timedelta(hours=2)


class VendorSentiment(BaseModel):
    ticker: str
    sentiment: str  # positive | negative | neutral, as Massive sends it
    reasoning: str | None = None


class NewsArticle(BaseModel):
    id: str
    title: str
    summary: str | None = None
    published_at: datetime
    publisher: str | None = None
    url: str
    vendor_tickers: list[str] = []
    keywords: list[str] = []
    insights: list[VendorSentiment] = []
    digest: str  # sha256 of the article exactly as the vendor sent it


def _body(raw: RawPayload) -> dict[str, Any]:
    body = gzip.decompress(raw.body) if raw.body[:2] == b"\x1f\x8b" else raw.body
    data: dict[str, Any] = json.loads(body)
    return data


def _insights(r: dict[str, Any]) -> list[VendorSentiment]:
    out = []
    for i in r.get("insights") or []:
        label = str(i.get("sentiment") or "").lower()
        if i.get("ticker") and label in {"positive", "negative", "neutral"}:
            out.append(
                VendorSentiment(
                    ticker=str(i["ticker"]).upper(),
                    sentiment=label,
                    reasoning=i.get("sentiment_reasoning"),
                )
            )
    return out


def _insights_json(insights: list[VendorSentiment]) -> str:
    return json.dumps([i.model_dump() for i in insights])


class MassiveNewsConnector(BaseConnector[NewsArticle]):
    name = SOURCE
    schedule = "poller"

    def __init__(
        self, client: Any, start: date, max_pages: int = 20, now: datetime | None = None
    ) -> None:
        self._client = client
        self._start = start
        self._max_pages = max_pages  # per run; the cursor resumes where the run stopped
        self._now = now
        self.caught_up = False

    @classmethod
    def from_settings(
        cls, settings: Settings, start: date, max_pages: int = 20
    ) -> "MassiveNewsConnector":
        return cls(massive_client(settings.massive_api_key.get_secret_value()), start, max_pages)

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        floor = datetime.combine(self._start, time(0, 0), tzinfo=UTC).isoformat()
        after = since.get("after") or floor.replace("+00:00", "Z")
        # `gte`, not `gt`: a page boundary can fall between articles that share a timestamp, and
        # `gt` would skip the rest. The repeat of the last article is absorbed by the upsert.
        params: dict[str, Any] = {
            "published_utc.gte": after,
            "order": "asc",
            "sort": "published_utc",
            "limit": PAGE_LIMIT,
        }
        payloads: list[RawPayload] = []
        next_url: str | None = None
        last_seen = after
        self.caught_up = True
        for page in range(self._max_pages):
            response = await (
                self._client.get(next_url)
                if next_url
                else self._client.get(NEWS_URL, params=params)
            )
            data = response.json()
            results = data.get("results", [])
            if results:
                last_seen = results[-1]["published_utc"]
                digest = hashlib.sha256(response.content).hexdigest()[:12]
                payloads.append(
                    RawPayload(
                        source_id=f"page-{after[:19]}-p{page}-{digest}",
                        ext="json.gz",
                        body=gzip.compress(response.content),
                        fetched_at=now,
                        url=NEWS_URL,
                        published_at=now,
                        kind=KIND_PAGE,
                    )
                )
            # Follow next_url only when the page was full; a short page is the end of the feed.
            next_url = data.get("next_url") if len(results) >= PAGE_LIMIT else None
            if not next_url:
                break
        else:
            self.caught_up = False  # hit the page cap with more to fetch
        return payloads, {"after": last_seen}

    def parse(self, raw: RawPayload) -> list[NewsArticle]:
        out: list[NewsArticle] = []
        for r in _body(raw).get("results", []):
            if not all(r.get(k) for k in ("id", "title", "published_utc", "article_url")):
                continue
            out.append(
                NewsArticle(
                    id=str(r["id"]),
                    title=str(r["title"]),
                    summary=r.get("description"),
                    published_at=datetime.fromisoformat(r["published_utc"].replace("Z", "+00:00")),
                    publisher=(r.get("publisher") or {}).get("name"),
                    url=str(r["article_url"]),
                    vendor_tickers=[str(t).upper() for t in r.get("tickers", [])],
                    keywords=[str(k) for k in r.get("keywords", [])],
                    insights=_insights(r),
                    digest=hashlib.sha256(
                        json.dumps(r, sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest(),
                )
            )
        return out

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[NewsArticle]) -> None:
        fetched = stored.raw.fetched_at
        for a in records:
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
            live = fetched - a.published_at <= LIVE_WINDOW
            conn.execute(
                text(
                    """
                    INSERT INTO news_meta
                        (doc_id, known_at, backfilled, vendor_tickers, keywords, vendor_sentiment)
                    VALUES (:d, :known, :back, :tk, :kw, CAST(:vs AS jsonb))
                    """
                ),
                {
                    "d": doc_id,
                    "known": fetched if live else a.published_at,
                    "back": not live,
                    "tk": a.vendor_tickers,
                    "kw": a.keywords,
                    "vs": _insights_json(a.insights),
                },
            )


def reparse_insights(conn: Connection, store: Any, limit: int = 200) -> tuple[int, int]:
    """Fill `vendor_sentiment` for stored articles that predate it, from their raw pages.

    Raw first (invariant 4): nothing is fetched from Massive. Reads up to `limit` raw pages; returns
    (pages read, articles filled). An article missing from its page gets `[]`, so it is not retried.
    """
    pages = conn.execute(
        text(
            """
            SELECT DISTINCT d.raw_uri FROM document d JOIN news_meta m ON m.doc_id = d.id
            WHERE d.source = :src AND d.kind = :kind AND m.vendor_sentiment IS NULL
            LIMIT :n
            """
        ),
        {"src": SOURCE, "kind": KIND_ARTICLE, "n": limit},
    ).scalars()
    read = filled = 0
    for uri in list(pages):
        raw = RawPayload("reparse", "json.gz", store.get(uri), datetime.now(UTC), kind=KIND_PAGE)
        found = {r["id"]: _insights(r) for r in _body(raw).get("results", []) if r.get("id")}
        docs = conn.execute(
            text(
                """
                SELECT d.id, d.source_id FROM document d JOIN news_meta m ON m.doc_id = d.id
                WHERE d.raw_uri = :uri AND d.source = :src AND m.vendor_sentiment IS NULL
                """
            ),
            {"uri": uri, "src": SOURCE},
        ).all()
        for doc in docs:
            conn.execute(
                text(
                    "UPDATE news_meta SET vendor_sentiment = CAST(:vs AS jsonb) WHERE doc_id = :d"
                ),
                {"vs": _insights_json(found.get(doc.source_id, [])), "d": doc.id},
            )
        read += 1
        filled += len(docs)
    return read, filled
