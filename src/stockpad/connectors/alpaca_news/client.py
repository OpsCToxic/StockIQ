"""HTTP and WebSocket client for Alpaca's news (ADR 0018).

The keys come from a paper-trading account. Paper keys can place paper trades, so this client is
the only code that holds them, and it only reaches news: `get_news` (the REST endpoint) and
`stream` (the news WebSocket). Nothing here can call a trading endpoint.
"""

import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import websockets

from stockpad.connectors.base import RateLimitedClient

NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
STREAM_URL = "wss://stream.data.alpaca.markets/v1beta1/news"

# The free plan allows 200 calls a minute; stay under it with room for a manual test call.
RATE_PER_SECOND = 3.0

log = logging.getLogger("stockpad.alpaca_news.client")


class StreamRefused(Exception):
    """Alpaca said no: bad keys, no news on the plan, or too many connections."""

    def __init__(self, code: int | None, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        # 401 bad keys, 402 not authorized for the feed: retrying will not help.
        self.permanent = code in (401, 402, 403)


def _messages(frame: str | bytes) -> list[dict[str, Any]]:
    data = json.loads(frame)
    return data if isinstance(data, list) else [data]


def _raise_on_error(messages: list[dict[str, Any]]) -> None:
    for m in messages:
        if m.get("T") == "error":
            raise StreamRefused(m.get("code"), str(m.get("msg", "")))


class AlpacaNewsClient:
    def __init__(
        self,
        inner: Any,
        key: str = "",
        secret: str = "",
        connect: Callable[..., Any] = websockets.connect,
    ) -> None:
        self._inner = inner
        self._key = key
        self._secret = secret
        self._connect = connect

    async def get_news(self, params: dict[str, Any]) -> httpx.Response:
        response: httpx.Response = await self._inner.get(NEWS_URL, params=params)
        return response

    async def stream(self) -> AsyncIterator[list[dict[str, Any]]]:
        """Yield each batch of news articles as Alpaca pushes it, until the connection drops.

        Connect, authenticate, subscribe to every symbol, then read. Alpaca does not replay what
        was missed while disconnected; the REST poll fills that gap.
        """
        async with self._connect(STREAM_URL, open_timeout=30, ping_interval=20) as ws:
            _raise_on_error(_messages(await ws.recv()))  # [{"T":"success","msg":"connected"}]
            await ws.send(json.dumps({"action": "auth", "key": self._key, "secret": self._secret}))
            reply = _messages(await ws.recv())
            _raise_on_error(reply)
            if not any(m.get("msg") == "authenticated" for m in reply):
                raise StreamRefused(None, f"unexpected reply to auth: {reply}")
            await ws.send(json.dumps({"action": "subscribe", "news": ["*"]}))
            reply = _messages(await ws.recv())
            _raise_on_error(reply)
            log.info("news stream subscribed to every symbol")
            async for frame in ws:
                messages = _messages(frame)
                _raise_on_error(messages)
                news = [m for m in messages if m.get("T") == "n"]
                if news:
                    yield news

    async def aclose(self) -> None:
        await self._inner.aclose()


def alpaca_news_client(key: str, secret: str) -> AlpacaNewsClient:
    if not key.strip() or not secret.strip():
        raise ValueError("Set ALPACA_API_KEY and ALPACA_API_SECRET in .env")
    # Header auth keeps the keys out of URLs, and so out of logs and raw payload metadata.
    inner = RateLimitedClient(
        RATE_PER_SECOND,
        headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
        timeout=60.0,
    )
    return AlpacaNewsClient(inner, key, secret)
