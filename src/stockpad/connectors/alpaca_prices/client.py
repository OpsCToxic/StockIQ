"""HTTP and WebSocket client for Alpaca's stock minute bars (ADR 0022).

The keys come from a paper-trading account and can place paper trades, so, like the news client,
this client only reaches market data: `get_bars` (historical minute bars over REST) and `stream`
(the 15-minute-delayed consolidated feed). Both hosts are Alpaca's data hosts; nothing here can
reach a trading endpoint, and `tests/unit/connectors/test_alpaca_prices.py` fails if one appears.

Free plan, verified 2026-12-19: the `delayed_sip` stream authenticates and subscribes; the real-time
`sip` stream answers "insufficient subscription". REST bars take `feed=sip` for anything older
than 15 minutes (`delayed_sip` is not a REST feed). One stream connection per feed.
"""

import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

import httpx
import websockets

from stockpad.connectors.alpaca_news.client import StreamRefused
from stockpad.connectors.base import RateLimitedClient

BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
STREAM_URL = "wss://stream.data.alpaca.markets/v2/delayed_sip"

# 200 calls a minute on the free plan, shared with the news client's polls.
RATE_PER_SECOND = 1.0

log = logging.getLogger("stockpad.alpaca_prices.client")


def _messages(frame: str | bytes) -> list[dict[str, Any]]:
    data = json.loads(frame)
    return data if isinstance(data, list) else [data]


def _raise_on_error(messages: list[dict[str, Any]]) -> None:
    for m in messages:
        if m.get("T") == "error":
            raise StreamRefused(m.get("code"), str(m.get("msg", "")))


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class AlpacaPricesClient:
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

    async def get_bars(
        self, symbols: list[str], start: datetime, end: datetime, page_token: str | None = None
    ) -> httpx.Response:
        """One page of one-minute bars for these symbols, `start` to `end` (UTC)."""
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Min",
            "start": _iso(start),
            "end": _iso(end),
            "feed": "sip",
            "adjustment": "raw",
            "limit": "10000",
        }
        if page_token:
            params["page_token"] = page_token
        response: httpx.Response = await self._inner.get(BARS_URL, params=params)
        return response

    async def stream(self, symbols: list[str]) -> AsyncIterator[list[dict[str, Any]]]:
        """Yield each frame of bars (`b`) and late-trade corrections (`u`) for these symbols,
        until the connection drops."""
        async with self._connect(STREAM_URL, open_timeout=30, ping_interval=20) as ws:
            _raise_on_error(_messages(await ws.recv()))  # [{"T":"success","msg":"connected"}]
            await ws.send(json.dumps({"action": "auth", "key": self._key, "secret": self._secret}))
            reply = _messages(await ws.recv())
            _raise_on_error(reply)
            if not any(m.get("msg") == "authenticated" for m in reply):
                raise StreamRefused(None, f"unexpected reply to auth: {reply}")
            await ws.send(
                json.dumps({"action": "subscribe", "bars": symbols, "updatedBars": symbols})
            )
            _raise_on_error(_messages(await ws.recv()))
            log.info("price stream subscribed to %s", ",".join(symbols))
            async for frame in ws:
                messages = _messages(frame)
                _raise_on_error(messages)
                bars = [m for m in messages if m.get("T") in ("b", "u")]
                if bars:
                    yield bars

    async def aclose(self) -> None:
        await self._inner.aclose()


def alpaca_prices_client(key: str, secret: str) -> AlpacaPricesClient:
    if not key.strip() or not secret.strip():
        raise ValueError("Set ALPACA_API_KEY and ALPACA_API_SECRET in .env")
    # Header auth keeps the keys out of URLs, and so out of logs and raw payload metadata.
    inner = RateLimitedClient(
        RATE_PER_SECOND,
        headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
        timeout=60.0,
    )
    return AlpacaPricesClient(inner, key, secret)
