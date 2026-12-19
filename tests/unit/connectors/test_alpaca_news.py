import asyncio
import gzip
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockiq.connectors.alpaca_news.client import alpaca_news_client
from stockiq.connectors.alpaca_news.connector import (
    KIND_WINDOW,
    OVERLAP,
    PAGE_LIMIT,
    AlpacaNewsConnector,
)
from stockiq.connectors.base import RawPayload

FIX = Path(__file__).parents[2] / "fixtures" / "alpaca_news"
PAGE1 = json.loads((FIX / "page1.json").read_text(encoding="utf-8"))
PAGE2 = json.loads((FIX / "page2.json").read_text(encoding="utf-8"))
MIXED = json.loads((FIX / "mixed_sources.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


def _raw(pages: list[dict[str, Any]]) -> RawPayload:
    body = json.dumps({"start": "s", "end": "e", "pages": pages}).encode()
    return RawPayload("x", "json.gz", gzip.compress(body), NOW, kind=KIND_WINDOW)


class FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._payload))  # a fresh copy, like a real response


class FakeClient:
    """Serves the two fixture pages for every window: page 1 links to page 2, which ends it."""

    def __init__(self, empty: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.empty = empty

    async def get_news(self, params: dict[str, Any]) -> FakeResponse:
        self.calls.append(params)
        if self.empty:
            return FakeResponse({"news": [], "next_page_token": None})
        if params.get("page_token"):
            return FakeResponse({**PAGE2, "next_page_token": None})
        return FakeResponse(PAGE1)

    async def aclose(self) -> None:
        pass


def _connector(
    client: Any = None, start: date = date(2026, 11, 7), **kw: Any
) -> AlpacaNewsConnector:
    return AlpacaNewsConnector(client, start, now=NOW, **kw)


def test_articles_keep_headline_summary_publisher_link_and_the_vendor_tags() -> None:
    articles = _connector().parse(_raw([PAGE1]))
    assert len(articles) == 4
    first = articles[0]
    assert first.id == "62918639"
    assert first.title.startswith("Trump Media Reportedly Moved $342M in Bitcoin")
    assert first.published_at.tzinfo is not None
    assert first.publisher == "Benzinga"  # spelled as Massive spelled it, so counts line up
    assert first.vendor_tickers == ["BTCUSD", "DJT"]
    assert first.url.startswith("https://www.benzinga.com/")
    assert len(first.digest) == 64


def test_an_empty_summary_is_stored_as_none_and_fiscal_ai_keeps_its_name() -> None:
    articles = {a.id: a for a in _connector().parse(_raw([MIXED]))}
    assert articles["62918693"].summary is None  # Benzinga's one-line rating changes
    assert articles["113915919"].publisher == "fiscal.ai" and articles["113915919"].summary


def test_only_a_headline_a_summary_and_a_link_are_kept_never_the_article_body() -> None:
    fields = set(type(_connector().parse(_raw([PAGE1]))[0]).model_fields)
    assert fields == {
        "id", "title", "summary", "published_at", "publisher", "url", "vendor_tickers", "digest",
    }  # fmt: skip


def test_the_body_is_never_asked_for_and_is_dropped_before_the_raw_object_is_written() -> None:
    page = json.loads(json.dumps(PAGE1))
    page["news"][0]["content"] = "<p>the whole article</p>"
    page["next_page_token"] = None

    class BodyClient(FakeClient):
        async def get_news(self, params: dict[str, Any]) -> FakeResponse:
            self.calls.append(params)
            return FakeResponse(page)

    client = BodyClient()
    payloads, _ = asyncio.run(_connector(client, start=date(2026, 11, 9)).fetch({}))
    assert all(c["include_content"] == "false" for c in client.calls)
    stored = gzip.decompress(payloads[0].body).decode()
    assert "the whole article" not in stored and '"content"' not in stored


def test_an_article_without_an_id_headline_time_or_link_is_skipped() -> None:
    page = json.loads(json.dumps(PAGE1))
    page["news"][0]["url"] = None
    page["news"][1]["headline"] = ""
    assert len(_connector().parse(_raw([page]))) == 2


def test_every_page_of_a_window_is_read_before_the_cursor_moves() -> None:
    client = FakeClient()
    connector = _connector(client, start=date(2026, 11, 9))
    payloads, cursor = asyncio.run(connector.fetch({}))
    assert [bool(c.get("page_token")) for c in client.calls] == [False, True]
    assert client.calls[0]["start"] == "2026-11-09T00:00:00Z"
    assert client.calls[0]["end"] == "2026-11-09T15:00:00Z"  # never past now
    assert client.calls[0]["limit"] == PAGE_LIMIT and client.calls[0]["sort"] == "asc"
    assert "symbols" not in client.calls[0]  # every article; our resolver matches companies
    assert len(payloads) == 1 and payloads[0].kind == KIND_WINDOW
    assert len(connector.parse(payloads[0])) == 8  # both pages in one raw object
    assert connector.caught_up is True
    # Caught up: the next poll starts a little before now, for articles indexed late.
    assert cursor == {"after": (NOW - OVERLAP).strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_a_backfill_moves_a_day_at_a_time_and_stops_at_the_window_cap() -> None:
    client = FakeClient()
    connector = _connector(client, start=date(2026, 11, 1), max_windows=3)
    payloads, cursor = asyncio.run(connector.fetch({}))
    starts = [c["start"] for c in client.calls if not c.get("page_token")]
    assert starts == ["2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z", "2026-11-03T00:00:00Z"]
    assert len(payloads) == 3 and connector.caught_up is False
    assert cursor == {"after": "2026-11-04T00:00:00Z"}  # the next run resumes here


def test_the_cursor_wins_over_the_start_date() -> None:
    client = FakeClient()
    asyncio.run(_connector(client, start=date(2020, 1, 1)).fetch({"after": "2026-11-09T14:00:00Z"}))
    assert client.calls[0]["start"] == "2026-11-09T14:00:00Z"


def test_an_empty_window_writes_no_raw_object_but_still_moves_on() -> None:
    connector = _connector(FakeClient(empty=True), start=date(2026, 11, 8))
    payloads, cursor = asyncio.run(connector.fetch({}))
    assert payloads == [] and connector.caught_up is True
    assert cursor["after"] == (NOW - OVERLAP).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_cursor_inside_the_overlap_is_not_moved_backwards_past_it() -> None:
    recent = NOW - timedelta(minutes=2)
    _, cursor = asyncio.run(
        _connector(FakeClient(empty=True)).fetch({"after": recent.strftime("%Y-%m-%dT%H:%M:%SZ")})
    )
    assert cursor["after"] == recent.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_client_refuses_to_start_without_both_keys() -> None:
    with pytest.raises(ValueError, match="ALPACA_API_KEY"):
        alpaca_news_client("PKX", "")


def test_a_bounded_backfill_stops_at_its_end_and_keeps_its_own_cursor() -> None:
    until = datetime(2026, 11, 2, 23, 59, 59, tzinfo=UTC)
    client = FakeClient()
    connector = _connector(
        client, start=date(2026, 11, 1), until=until, cursor_name="alpaca_news_backfill"
    )
    assert connector.name == "alpaca_news_backfill"  # never the live poll's cursor
    payloads, cursor = asyncio.run(connector.fetch({}))
    ends = [c["end"] for c in client.calls if not c.get("page_token")]
    assert ends == ["2026-11-02T00:00:00Z", "2026-11-02T23:59:59Z"]  # never past its end
    assert connector.caught_up and cursor == {"after": "2026-11-02T23:59:59Z"}  # no overlap
    rerun = FakeClient()
    asyncio.run(_connector(rerun, until=until, cursor_name="x").fetch(cursor))
    assert rerun.calls == []  # already finished: nothing fetched


def test_articles_from_a_backfill_are_still_stored_under_the_one_news_source() -> None:
    connector = _connector(cursor_name="alpaca_news_backfill")
    assert {a.publisher for a in connector.parse(_raw([PAGE1]))} == {"Benzinga"}
    from stockiq.connectors.alpaca_news.connector import SOURCE

    assert SOURCE == "alpaca_news"
