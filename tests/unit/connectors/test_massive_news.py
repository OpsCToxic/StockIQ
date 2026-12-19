import asyncio
import gzip
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from stockiq.connectors.base import RawPayload
from stockiq.connectors.massive_news.connector import (
    KIND_PAGE,
    NEWS_URL,
    PAGE_LIMIT,
    MassiveNewsConnector,
)

FIX = Path(__file__).parents[2] / "fixtures" / "massive_news"
BODY = (FIX / "news_TSLA.json").read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


def _raw(body: bytes = BODY, compress: bool = False) -> RawPayload:
    return RawPayload("x", "json", gzip.compress(body) if compress else body, NOW, kind=KIND_PAGE)


def _connector() -> MassiveNewsConnector:
    return MassiveNewsConnector(None, date(2026, 1, 1))


def test_articles_keep_headline_summary_publisher_link_and_the_vendor_tags() -> None:
    articles = _connector().parse(_raw())
    assert len(articles) == 4
    first = articles[0]
    assert first.title.startswith("Tesla Beat Wall Street's Delivery Estimate")
    assert first.published_at == datetime(2026, 7, 22, 15, 15, tzinfo=UTC)
    assert first.publisher == "The Motley Fool" and first.vendor_tickers == ["TSLA"]
    assert first.url.startswith("https://www.fool.com/")
    assert first.summary and len(first.keywords) > 0
    assert len(first.id) == 64 and len(first.digest) == 64


def test_plain_and_gzipped_pages_parse_the_same() -> None:
    assert _connector().parse(_raw()) == _connector().parse(_raw(compress=True))


def test_only_a_headline_a_summary_and_a_link_are_kept_never_the_article_body() -> None:
    fields = set(type(_connector().parse(_raw())[0]).model_fields)
    assert fields == {
        "id", "title", "summary", "published_at", "publisher", "url", "vendor_tickers",
        "keywords", "insights", "digest",
    }  # fmt: skip


def test_massives_own_sentiment_labels_are_kept_per_ticker_with_the_reason() -> None:
    first = _connector().parse(_raw())[0]
    assert [(i.ticker, i.sentiment) for i in first.insights] == [("TSLA", "neutral")]
    assert first.insights[0].reasoning and "delivery" in first.insights[0].reasoning


def test_an_insight_with_an_unknown_label_or_no_ticker_is_dropped() -> None:
    data = json.loads(BODY)
    data["results"][0]["insights"] = [
        {"ticker": "tsla", "sentiment": "Positive"},
        {"ticker": "F", "sentiment": "mixed"},
        {"sentiment": "negative"},
    ]
    first = _connector().parse(_raw(json.dumps(data).encode()))[0]
    assert [(i.ticker, i.sentiment, i.reasoning) for i in first.insights] == [
        ("TSLA", "positive", None)
    ]


def test_an_article_without_an_id_title_time_or_link_is_skipped() -> None:
    data = json.loads(BODY)
    data["results"][0].pop("article_url")
    data["results"][1]["title"] = ""
    assert len(_connector().parse(_raw(json.dumps(data).encode()))) == 2


class FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.content = json.dumps(payload).encode()

    def json(self) -> dict[str, Any]:
        return self._payload


def _article(n: int) -> dict[str, Any]:
    base = json.loads(BODY)["results"][0]
    return {
        **base,
        "id": f"id{n}",
        "published_utc": f"2026-07-22T{n // 60 % 24:02d}:{n % 60:02d}:00Z",
    }


class FeedClient:
    """A feed whose first page is full (so it has a next page) and whose second page is short."""

    def __init__(self, first_page: int = PAGE_LIMIT) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.first_page = first_page

    async def get(self, url: str, params: dict[str, Any] | None = None) -> FakeResponse:
        self.calls.append((url, params or {}))
        if params:
            results = [_article(n) for n in range(self.first_page)]
            return FakeResponse({"results": results, "next_url": f"{NEWS_URL}?cursor=abc"})
        return FakeResponse({"results": [_article(2000)]})


def test_the_unfiltered_feed_is_asked_for_in_order_with_no_ticker() -> None:
    client = FeedClient(first_page=3)
    connector = MassiveNewsConnector(client, date(2026, 1, 1), now=NOW)
    asyncio.run(connector.fetch({}))
    url, params = client.calls[0]
    assert url == NEWS_URL
    assert "ticker" not in params  # the point of ADR 0015: every article, matched by our resolver
    assert params["published_utc.gte"] == "2026-01-01T00:00:00Z"
    assert params["order"] == "asc" and params["sort"] == "published_utc"
    assert params["limit"] == PAGE_LIMIT


def test_next_url_is_followed_only_when_a_page_is_full() -> None:
    short = FeedClient(first_page=3)
    payloads, _ = asyncio.run(MassiveNewsConnector(short, date(2026, 1, 1), now=NOW).fetch({}))
    assert len(short.calls) == 1 and len(payloads) == 1  # a short page ends the feed
    full = FeedClient()
    payloads, _ = asyncio.run(MassiveNewsConnector(full, date(2026, 1, 1), now=NOW).fetch({}))
    assert len(full.calls) == 2 and len(payloads) == 2  # the full page led to the next
    assert all(p.ext == "json.gz" and p.kind == KIND_PAGE for p in payloads)


def test_the_cursor_is_the_last_article_and_the_next_run_asks_from_there() -> None:
    connector = MassiveNewsConnector(FeedClient(first_page=3), date(2026, 1, 1), now=NOW)
    _, cursor = asyncio.run(connector.fetch({}))
    assert cursor == {"after": "2026-07-22T00:02:00Z"} and connector.caught_up is True
    client = FeedClient(first_page=3)
    asyncio.run(MassiveNewsConnector(client, date(2026, 1, 1), now=NOW).fetch(cursor))
    assert client.calls[0][1]["published_utc.gte"] == "2026-07-22T00:02:00Z"  # gte, not gt


def test_a_page_cap_means_not_caught_up() -> None:
    connector = MassiveNewsConnector(FeedClient(), date(2026, 1, 1), max_pages=1, now=NOW)
    asyncio.run(connector.fetch({}))
    assert connector.caught_up is False
