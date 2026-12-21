"""Live updates: `GET /feed/stream`, Server-Sent Events, for news, prices, filings and Reddit.

The news worker sends `NOTIFY news_updated` after a sweep that tagged or labelled articles; the
prices worker sends `NOTIFY prices_updated` after storing minute bars (ADR 0022); the filings
worker sends `NOTIFY filings_updated` after storing new filings (ADR 0021); the social worker sends
`NOTIFY social_updated` after storing or tagging Reddit posts (ADR 0024); the calendar worker
sends `NOTIFY calendar_updated` after dates change (ADR 0025). Each open page holds one of these
streams and, on the matching event (`news`, `prices`, `filings`, `social`, `calendar`), fetches that
data again. The stream carries only the signal, never the data, so the endpoints stay the one
place that ranks, filters and values.

Server-Sent Events rather than the WebSocket the architecture sketches: updates flow one way, and
the browser's EventSource reconnects by itself. One database connection per open page, waiting in
a thread (async psycopg cannot run on Windows' default event loop), which is fine for a personal
instance. A comment line every 15 seconds keeps proxies from closing the stream and lets the server
notice a closed page.
"""

import asyncio
from collections.abc import AsyncIterator

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from stockpad.core.config import get_settings

router = APIRouter()

CHANNEL = "news_updated"
PRICES_CHANNEL = "prices_updated"
FILINGS_CHANNEL = "filings_updated"
SOCIAL_CHANNEL = "social_updated"
CALENDAR_CHANNEL = "calendar_updated"
# channel -> event name sent to the page
EVENTS = {
    CHANNEL: "news",
    PRICES_CHANNEL: "prices",
    FILINGS_CHANNEL: "filings",
    SOCIAL_CHANNEL: "social",
    CALENDAR_CHANNEL: "calendar",
}
HEARTBEAT_SECONDS = 15
RETRY_MS = 5000


def _dsn() -> str:
    url = get_settings().database_url.set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


def _listen() -> psycopg.Connection:
    conn = psycopg.connect(_dsn(), autocommit=True)
    for channel in EVENTS:
        conn.execute(f"LISTEN {channel}")
    return conn


def _wait(conn: psycopg.Connection) -> list[tuple[str, str]]:
    """The notices, as (event name, payload), that arrive within one heartbeat (often none)."""
    return [
        (EVENTS.get(n.channel, "news"), n.payload) for n in conn.notifies(timeout=HEARTBEAT_SECONDS)
    ]


async def _events(request: Request) -> AsyncIterator[str]:
    conn = await asyncio.to_thread(_listen)
    try:
        yield f"retry: {RETRY_MS}\nevent: ready\ndata: {{}}\n\n"
        while not await request.is_disconnected():
            for event, payload in await asyncio.to_thread(_wait, conn):
                yield f"event: {event}\ndata: {payload or '{}'}\n\n"
            yield ": ping\n\n"
    finally:
        await asyncio.to_thread(conn.close)


@router.get("/feed/stream")
async def feed_stream(request: Request) -> StreamingResponse:
    """Tells an open page when new news is ready, so it can fetch the feed again."""
    return StreamingResponse(
        _events(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
