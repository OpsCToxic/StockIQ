"""Alpaca's news WebSocket: the sign-on handshake, errors, reconnects, and the raw batch."""

import asyncio
import gzip
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import pytest

from stockiq.connectors.alpaca_news.client import STREAM_URL, AlpacaNewsClient, StreamRefused
from stockiq.connectors.alpaca_news.connector import AlpacaNewsConnector
from stockiq.connectors.alpaca_news.stream import KIND_STREAM, AlpacaNewsStream, batch_payload

NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)
ARTICLE = {
    "T": "n",
    "id": 62918693,
    "headline": "Susquehanna Downgrades Melco Resorts",
    "summary": "",
    "author": "Benzinga Newsdesk",
    "created_at": "2026-11-09T14:59:58Z",
    "updated_at": "2026-11-09T14:59:58Z",
    "url": "https://www.benzinga.com/news/26/11/62918693/x",
    "content": "<p>the whole article</p>",
    "symbols": ["MLCO"],
    "source": "benzinga",
}
CONNECTED = '[{"T":"success","msg":"connected"}]'
AUTHENTICATED = '[{"T":"success","msg":"authenticated"}]'
SUBSCRIBED = '[{"T":"subscription","news":["*"]}]'


class FakeSocket:
    def __init__(self, replies: list[str], pushed: list[str]) -> None:
        self.replies = list(replies)
        self.pushed = list(pushed)
        self.sent: list[dict[str, Any]] = []

    async def __aenter__(self) -> "FakeSocket":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def recv(self) -> str:
        return self.replies.pop(0)

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self) -> AsyncIterator[str]:
        async def frames() -> AsyncIterator[str]:
            for frame in self.pushed:
                yield frame

        return frames()


def _client(socket: FakeSocket, urls: list[str] | None = None) -> AlpacaNewsClient:
    def connect(url: str, **kw: Any) -> FakeSocket:
        if urls is not None:
            urls.append(url)
        return socket

    return AlpacaNewsClient(None, "PKKEY", "SECRET", connect=connect)


async def _collect(client: AlpacaNewsClient) -> list[list[dict[str, Any]]]:
    return [batch async for batch in client.stream()]


def test_the_stream_signs_on_subscribes_to_everything_and_yields_only_news() -> None:
    other = json.dumps([{"T": "subscription", "news": ["*"]}])
    socket = FakeSocket([CONNECTED, AUTHENTICATED, SUBSCRIBED], [json.dumps([ARTICLE]), other])
    urls: list[str] = []
    batches = asyncio.run(_collect(_client(socket, urls)))
    assert urls == [STREAM_URL]
    assert socket.sent == [
        {"action": "auth", "key": "PKKEY", "secret": "SECRET"},
        {"action": "subscribe", "news": ["*"]},
    ]
    assert batches == [[ARTICLE]]  # the non-news frame is not passed on


def test_bad_keys_are_a_permanent_refusal() -> None:
    socket = FakeSocket([CONNECTED, '[{"T":"error","code":402,"msg":"auth failed"}]'], [])
    with pytest.raises(StreamRefused) as refused:
        asyncio.run(_collect(_client(socket)))
    assert refused.value.permanent and refused.value.code == 402


def test_too_many_connections_is_worth_retrying() -> None:
    reply = '[{"T":"error","code":406,"msg":"connection limit exceeded"}]'
    with pytest.raises(StreamRefused) as refused:
        asyncio.run(_collect(_client(FakeSocket([reply], []))))
    assert not refused.value.permanent


def test_a_pushed_batch_is_stored_raw_without_the_article_body() -> None:
    raw = batch_payload([ARTICLE], NOW)
    assert raw.kind == KIND_STREAM and raw.fetched_at == NOW and raw.ext == "json.gz"
    body = gzip.decompress(raw.body).decode()
    assert "the whole article" not in body and '"content"' not in body
    parsed = AlpacaNewsConnector(None, date(2026, 11, 9)).parse(raw)  # same parse as the poll
    assert [a.id for a in parsed] == ["62918693"] and parsed[0].publisher == "Benzinga"


class ScriptedClient:
    """Each connection plays one script: a list of batches, then an exception or a clean close."""

    def __init__(self, scripts: list[tuple[list[list[dict[str, Any]]], Exception | None]]) -> None:
        self.scripts = list(scripts)

    async def stream(self) -> AsyncIterator[list[dict[str, Any]]]:
        batches, error = self.scripts.pop(0)
        for b in batches:
            yield b
        if error is not None:
            raise error


class RecordingStream(AlpacaNewsStream):
    def __init__(self, client: Any) -> None:
        connector = AlpacaNewsConnector(client, date(2026, 11, 9))
        self.waits: list[float] = []

        async def sleep(seconds: float) -> None:
            self.waits.append(seconds)

        super().__init__(connector, engine=None, store=None, on_stored=self.note, sleep=sleep)  # type: ignore[arg-type]
        self.handled: list[int] = []
        self.noted: list[int] = []

    def note(self, n: int) -> None:
        self.noted.append(n)

    def handle(self, batch: list[dict[str, Any]]) -> int:
        self.handled.append(len(batch))
        return len(batch)


def test_a_dropped_stream_reconnects_with_growing_waits_and_a_working_one_resets_them() -> None:
    client = ScriptedClient(
        [
            ([], OSError("network down")),
            ([], OSError("still down")),
            ([[ARTICLE], [ARTICLE, ARTICLE]], None),  # works, then Alpaca closes it
            ([], OSError("down again")),
        ]
    )
    s = RecordingStream(client)
    asyncio.run(s.run(max_connections=4))
    assert s.connections == 4 and s.handled == [1, 2] and s.noted == [1, 2]
    assert s.waits == [1.0, 2.0, 1.0, 2.0]  # reset to 1 after the working connection
    assert s.stopped is None


def test_a_permanent_refusal_stops_the_stream_and_says_why() -> None:
    s = RecordingStream(ScriptedClient([([], StreamRefused(401, "unauthorized"))]))
    asyncio.run(s.run(max_connections=3))
    assert s.connections == 1 and s.stopped and "401" in s.stopped
