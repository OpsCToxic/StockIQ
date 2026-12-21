"""Massive ticker events: when each company started and stopped using each ticker (ADR 0006).

`GET /vX/reference/tickers/{ticker}/events` returns the company's whole ticker timeline, for
example FB from 2012-05-18 and META from 2022-06-09. We turn that into dated `entity_alias`
windows, so a price bar is only attached to the company that held the ticker on that day.

The endpoint is marked experimental by Massive. Verified live on 2026-11-08 on the free plan: HTTP
200, events carry `type` ("ticker_change") and `date`. One call per ticker, 5 calls a minute.

Raw first: the stored payload is a small envelope around Massive's answer (which entity and ticker
we asked about, the HTTP status, the response), so a re-parse needs nothing else.
"""

import json
import re
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.massive.client import BASE_URL, massive_client
from stockpad.core.config import Settings

NY = ZoneInfo("America/New_York")
KIND = "massive_ticker_events"
EVENTS_URL = BASE_URL + "/vX/reference/tickers/{ticker}/events"
TICKER_CHANGE = "ticker_change"
# A share class: SEC files write "BRK-B", Massive writes "BRK.B". Preferred shares
# ("BAC-PB") are not share classes and are not retried.
SHARE_CLASS = re.compile(r"^[A-Z]+-[A-Z]$")


class TickerChange(BaseModel):
    ticker: str
    effective: date  # the first day the company traded under this ticker


class TickerHistory(BaseModel):
    entity_id: int
    ticker: str  # the ticker we asked about
    http_status: int
    changes: list[TickerChange]
    checked_at: datetime

    @property
    def status(self) -> str:
        if self.http_status == 404:
            return "not_found"
        return "ok" if self.changes else "no_events"


def _midnight_ny(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=NY)


class MassiveTickerEventsConnector(BaseConnector[TickerHistory]):
    name = "massive_ticker_events"
    schedule = "batch"

    def __init__(
        self,
        client: Any,
        targets: list[tuple[int, str]],
        batch_size: int = 20,
        now: datetime | None = None,
    ) -> None:
        self._client = client
        self._targets = targets  # (entity_id, ticker) still to look up
        self._batch = batch_size
        self._now = now
        self.remaining = len(targets)

    @classmethod
    def from_settings(
        cls, settings: Settings, targets: list[tuple[int, str]], batch_size: int = 20
    ) -> "MassiveTickerEventsConnector":
        client = massive_client(settings.massive_api_key.get_secret_value())
        return cls(client, targets, batch_size)

    async def _lookup(self, url: str) -> tuple[int, Any]:
        try:
            response = await self._client.get(url)
            return response.status_code, response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise  # a 403 (plan) or a persistent 5xx should stop the run, not be hidden
            return 404, None

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        batch, self._targets = self._targets[: self._batch], self._targets[self._batch :]
        self.remaining = len(self._targets)
        payloads = []
        for entity_id, ticker in batch:
            url = EVENTS_URL.format(ticker=ticker)
            status, answer = await self._lookup(url)
            if status == 404 and SHARE_CLASS.match(ticker):
                url = EVENTS_URL.format(ticker=ticker.replace("-", "."))
                status, answer = await self._lookup(url)
            envelope = {
                "entity_id": entity_id,
                "ticker": ticker,
                "http_status": status,
                "response": answer,
            }
            payloads.append(
                RawPayload(
                    source_id=f"ticker-events-{entity_id}-{ticker}-{now:%Y-%m-%d}",
                    ext="json",
                    body=json.dumps(envelope, sort_keys=True).encode(),
                    fetched_at=now,
                    url=url,
                    published_at=now,
                    kind=KIND,
                )
            )
        return payloads, {"remaining": self.remaining}

    def parse(self, raw: RawPayload) -> list[TickerHistory]:
        env = json.loads(raw.body)
        results = (env.get("response") or {}).get("results") or {}
        seen: set[date] = set()
        changes: list[TickerChange] = []
        for event in results.get("events", []):
            if event.get("type") != TICKER_CHANGE:
                continue  # delistings, mergers and the like are not ticker windows
            day = date.fromisoformat(event["date"])
            symbol = str(event.get("ticker_change", {}).get("ticker", "")).upper()
            if SHARE_CLASS.match(str(env["ticker"])):
                symbol = symbol.replace(".", "-")  # back to the SEC form our aliases use
            if symbol and day not in seen:
                seen.add(day)
                changes.append(TickerChange(ticker=symbol, effective=day))
        changes.sort(key=lambda c: c.effective, reverse=True)  # newest first
        return [
            TickerHistory(
                entity_id=env["entity_id"],
                ticker=env["ticker"],
                http_status=env["http_status"],
                changes=changes,
                checked_at=raw.fetched_at,
            )
        ]

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[TickerHistory]) -> None:
        for h in records:
            conn.execute(
                text(
                    """
                    INSERT INTO ticker_lookup
                        (entity_id, ticker, status, n_events, checked_at, doc_id)
                    VALUES (:e, :t, :s, :n, :at, :doc)
                    ON CONFLICT (entity_id, ticker) DO UPDATE SET
                        status = EXCLUDED.status, n_events = EXCLUDED.n_events,
                        checked_at = EXCLUDED.checked_at, doc_id = EXCLUDED.doc_id
                    """
                ),
                {
                    "e": h.entity_id,
                    "t": h.ticker,
                    "s": h.status,
                    "n": len(h.changes),
                    "at": h.checked_at,
                    "doc": stored.doc_id,
                },
            )
            for i, change in enumerate(h.changes):
                start = _midnight_ny(change.effective)
                if i == 0:
                    # The current ticker: its window starts at the change, not at "unknown".
                    conn.execute(
                        text(
                            """
                            UPDATE entity_alias SET valid_from = :start
                            WHERE entity_id = :e AND kind = 'ticker' AND alias = :t
                              AND valid_to IS NULL AND valid_from < :start
                            """
                        ),
                        {"e": h.entity_id, "t": change.ticker, "start": start},
                    )
                else:
                    # An earlier ticker: it ended when the next newer change took effect.
                    conn.execute(
                        text(
                            """
                            INSERT INTO entity_alias
                                (entity_id, alias, kind, source, valid_from, valid_to, known_at)
                            VALUES (:e, :t, 'ticker', 'massive_ticker_events', :start, :end, :known)
                            ON CONFLICT (entity_id, alias, kind, valid_from) DO NOTHING
                            """
                        ),
                        {
                            "e": h.entity_id,
                            "t": change.ticker,
                            "start": start,
                            "end": _midnight_ny(h.changes[i - 1].effective),
                            "known": h.checked_at,
                        },
                    )
