"""Alpaca minute bars: parsing, the stream handshake, and that the keys only reach market data."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from stockiq.connectors.alpaca_news.client import StreamRefused
from stockiq.connectors.alpaca_prices.client import STREAM_URL, AlpacaPricesClient
from stockiq.connectors.alpaca_prices.connector import (
    KIND_REST,
    KIND_STREAM,
    parse,
    parse_rest,
    parse_stream,
    rest_payload,
    stream_payload,
)

FIX = Path(__file__).parents[2] / "fixtures" / "alpaca_prices"
NOW = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
CONNECTORS = Path(__file__).parents[3] / "src" / "stockiq" / "connectors"
# A bar and a late-trade correction as documented by Alpaca (the stream has not been seen live
# during market hours yet; the REST fixture is real).
BAR = {"T": "b", "S": "VOO", "o": 670.72, "h": 671.06, "l": 670.7, "c": 671.06, "v": 415586,
       "t": "2026-12-18T20:59:00Z", "n": 127, "vw": 670.702537}  # fmt: skip
CORRECTION = {**BAR, "T": "u", "c": 671.1, "v": 415600}


def test_parse_real_rest_bars() -> None:
    bars = parse_rest(json.loads((FIX / "rest_bars_VOO_TSLL.json").read_text()))
    assert {b.ticker for b in bars} == {"VOO", "TSLL"} and len(bars) == 12
    last = max((b for b in bars if b.ticker == "VOO"), key=lambda b: b.ts)
    assert last.ts == datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
    assert last.close == Decimal("671.06") and last.trades == 127


def test_parse_stream_keeps_bars_and_corrections_only() -> None:
    bars = parse_stream([BAR, CORRECTION, {"T": "subscription", "bars": ["VOO"]}])
    assert [b.close for b in bars] == [Decimal("671.06"), Decimal("671.1")]


def test_both_payload_kinds_reparse_from_raw() -> None:
    assert stream_payload([BAR], NOW).kind == KIND_STREAM
    assert parse(stream_payload([BAR], NOW)) == parse_stream([BAR])
    body = (FIX / "rest_bars_VOO_TSLL.json").read_bytes()
    raw = rest_payload(body, NOW, 0)
    assert raw.kind == KIND_REST and parse(raw) == parse_rest(json.loads(body))


def test_the_alpaca_keys_only_reach_market_data() -> None:
    """Paper keys can place paper trades (ADR 0018, 0022): no trading host or path, ever."""
    for package in ("alpaca_news", "alpaca_prices"):
        source = "\n".join(p.read_text("utf-8") for p in (CONNECTORS / package).glob("*.py"))
        hosts = set(re.findall(r"(?:https|wss)://([\w.-]+)", source))
        assert hosts <= {"data.alpaca.markets", "stream.data.alpaca.markets"}, package
        assert "/orders" not in source and "/positions" not in source, package


class FakeSocket:
    def __init__(self, replies: list[str], pushed: list[str]) -> None:
        self.replies, self.pushed = list(replies), list(pushed)
        self.sent: list[dict[str, Any]] = []

    async def recv(self) -> str:
        return self.replies.pop(0)

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> AsyncIterator[str]:
        async def frames() -> AsyncIterator[str]:
            for f in self.pushed:
                yield f

        return frames()

    async def __aenter__(self) -> "FakeSocket":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _client(socket: FakeSocket, urls: list[str]) -> AlpacaPricesClient:
    def connect(url: str, **kwargs: Any) -> FakeSocket:
        urls.append(url)
        return socket

    return AlpacaPricesClient(None, "k", "s", connect=connect)


async def _collect(client: AlpacaPricesClient) -> list[list[dict[str, Any]]]:
    return [frame async for frame in client.stream(["TSLL", "VOO"])]


def test_the_stream_subscribes_to_bars_and_corrections_on_the_delayed_feed() -> None:
    socket = FakeSocket(
        [
            '[{"T":"success","msg":"connected"}]',
            '[{"T":"success","msg":"authenticated"}]',
            '[{"T":"subscription","bars":["TSLL","VOO"],"updatedBars":["TSLL","VOO"]}]',
        ],
        [json.dumps([BAR]), json.dumps([{"T": "d", "S": "VOO"}]), json.dumps([CORRECTION])],
    )
    urls: list[str] = []
    frames = asyncio.run(_collect(_client(socket, urls)))
    assert urls == [STREAM_URL] and STREAM_URL.endswith("/v2/delayed_sip")
    assert socket.sent[1] == {
        "action": "subscribe",
        "bars": ["TSLL", "VOO"],
        "updatedBars": ["TSLL", "VOO"],
    }
    assert frames == [[BAR], [CORRECTION]]  # the daily bar is not asked for and is dropped


def test_a_feed_not_on_the_plan_is_refused() -> None:
    socket = FakeSocket(
        [
            '[{"T":"success","msg":"connected"}]',
            '[{"T":"error","code":409,"msg":"insufficient subscription"}]',
        ],
        [],
    )
    with pytest.raises(StreamRefused) as refused:
        asyncio.run(_collect(_client(socket, [])))
    assert refused.value.code == 409


def test_rest_bars_ask_the_consolidated_feed_unadjusted() -> None:
    asked: list[httpx.Request] = []

    class Inner:
        async def get(self, url: str, params: dict[str, str]) -> httpx.Response:
            asked.append(httpx.Request("GET", url, params=params))
            return httpx.Response(200, json={"bars": {}})

    client = AlpacaPricesClient(Inner())
    start, end = datetime(2026, 12, 18, 14, 30, tzinfo=UTC), datetime(2026, 12, 18, 21, tzinfo=UTC)
    asyncio.run(client.get_bars(["VOO"], start, end, "tok"))
    params = asked[0].url.params
    assert params["feed"] == "sip" and params["adjustment"] == "raw"
    assert params["timeframe"] == "1Min" and params["page_token"] == "tok"
    assert params["start"] == "2026-12-18T14:30:00Z"
