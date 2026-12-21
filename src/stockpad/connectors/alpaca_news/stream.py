"""Alpaca's news WebSocket: articles stored seconds after Alpaca has them (ADR 0018).

Each batch Alpaca pushes is handled like a polled window: raw first (the batch as received, with
any article body removed), then one `document` and `news_meta` row per article through the same
`parse` and `upsert` as the REST poll, so a repeat from either path is absorbed. Articles from the
stream are live, known when they arrived.

The stream does not replay what was missed while disconnected, so the REST poll keeps running
beside it as the gap filler. A dropped connection is retried with backoff; refused keys stop the
stream for good (the poll then reports the same problem).
"""

import asyncio
import gzip
import hashlib
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine

from stockpad.connectors.alpaca_news.client import STREAM_URL, StreamRefused
from stockpad.connectors.alpaca_news.connector import SOURCE, AlpacaNewsConnector
from stockpad.connectors.base import RawPayload, StoredPayload, record_document
from stockpad.core.storage import RawStore

KIND_STREAM = "alpaca_news_stream"
MAX_BACKOFF_SECONDS = 300.0

log = logging.getLogger("stockpad.alpaca_news.stream")


def batch_payload(batch: list[dict[str, Any]], received_at: datetime) -> RawPayload:
    """One pushed batch as a raw payload, in the same shape as a polled window."""
    news = [{k: v for k, v in m.items() if k != "content"} for m in batch]
    body = json.dumps(
        {"received_at": received_at.isoformat(), "pages": [{"news": news}]}, ensure_ascii=False
    ).encode()
    ids = ",".join(str(m.get("id")) for m in news)
    digest = hashlib.sha256(body).hexdigest()[:12]
    return RawPayload(
        source_id=f"stream-{received_at.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}-{digest}",
        ext="json.gz",
        body=gzip.compress(body),
        fetched_at=received_at,
        url=f"{STREAM_URL}#{ids[:200]}",
        published_at=received_at,
        kind=KIND_STREAM,
    )


class AlpacaNewsStream:
    def __init__(
        self,
        connector: AlpacaNewsConnector,
        engine: Engine,
        store: RawStore,
        on_stored: Callable[[int], None] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._connector = connector
        self._engine = engine
        self._store = store
        self._on_stored = on_stored  # told how many new articles each batch stored
        self._now = now
        self._sleep = sleep
        self.received = 0  # articles pushed to us
        self.connections = 0
        self.stopped: str | None = None  # why the stream gave up for good

    def handle(self, batch: list[dict[str, Any]]) -> int:
        """Store one pushed batch, raw first. Returns how many articles were new."""
        raw = batch_payload(batch, self._now())
        before = self._connector.stored
        with self._engine.begin() as conn:
            put = self._store.put(SOURCE, raw.source_id, raw.ext, raw.body, raw.fetched_at)
            doc_id = record_document(conn, SOURCE, raw, put.uri, put.hash)
            stored = StoredPayload(raw, put.uri, put.hash, doc_id)
            self._connector.upsert(conn, stored, self._connector.parse(raw))
        self.received += len(batch)
        return self._connector.stored - before

    async def run(self, max_connections: int | None = None) -> None:
        """Stay connected, reconnecting with backoff, until refused for good."""
        client = self._connector.client
        if client is None:
            raise ValueError("the stream needs a client with keys")
        backoff = 1.0
        while max_connections is None or self.connections < max_connections:
            self.connections += 1
            try:
                async for batch in client.stream():
                    backoff = 1.0  # a working connection resets the wait
                    new = self.handle(batch)
                    if new and self._on_stored is not None:
                        self._on_stored(new)
                log.warning("news stream closed by Alpaca; reconnecting")
            except StreamRefused as refused:
                if refused.permanent:
                    self.stopped = str(refused)
                    log.error(
                        "news stream refused for good (%s); the REST poll carries on", refused
                    )
                    return
                log.warning("news stream refused (%s); retrying in %.0f s", refused, backoff)
            except Exception:
                log.exception("news stream dropped; retrying in %.0f s", backoff)
            await self._sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
