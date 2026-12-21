"""Expected company earnings dates from Alpha Vantage's earnings calendar (ADR 0025).

`GET https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=6month&apikey=...`
returns one CSV of every expected US company report in the next six months: symbol, name,
reportDate, fiscalDateEnding, estimate, currency, timeOfTheDay (pre-market, post-market or empty).
One call a day covers everything, well inside the free plan. Checked 2026-12-20 with the public
demo key: 1,713 rows for the next three months; Tesla, Microsoft and Meta on 2027-01-27.

The key comes from `ALPHA_VANTAGE_API_KEY`; without it the connector says so and stores nothing.
When the plan's limit is hit, or the key is wrong, Alpha Vantage answers with a JSON note instead
of CSV; that is an error, not an empty calendar. Raw first (invariant 4): the CSV is stored before
it is parsed. A date is Alpha Vantage's expectation, not a company announcement, so events are
not marked confirmed.
"""

import csv
import hashlib
import io
from datetime import UTC, date, datetime
from typing import Any

import httpx
from sqlalchemy import Connection

from stockpad.connectors.base import (
    BaseConnector,
    Cursor,
    RateLimitedClient,
    RawPayload,
    StoredPayload,
)
from stockpad.connectors.calendar_events import CalendarEvent, store_events

SOURCE = "alpha_vantage"
KIND = "alpha_vantage_earnings_calendar"
URL = "https://www.alphavantage.co/query"
HORIZON = "6month"
HEADER = "symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay"


class AlphaVantageRefused(RuntimeError):
    """Alpha Vantage answered with a note (limit reached, bad key) instead of the calendar."""


def alpha_vantage_client(api_key: str) -> "AlphaVantageClient":
    if not api_key.strip():
        raise ValueError("Set ALPHA_VANTAGE_API_KEY in .env (free key from alphavantage.co)")
    return AlphaVantageClient(RateLimitedClient(1.0, timeout=60.0), api_key)


class AlphaVantageClient:
    """Holds the key so it never sits in a URL we log or store: it is added per request."""

    def __init__(self, inner: Any, api_key: str) -> None:
        self._inner = inner
        self._key = api_key

    async def earnings_calendar(self, horizon: str = HORIZON) -> bytes:
        # The key can only go in the query string, so an HTTP error is re-raised without the URL:
        # httpx puts the full URL, key included, in its message (invariant 7: no secrets in logs).
        try:
            response = await self._inner.get(
                URL,
                params={"function": "EARNINGS_CALENDAR", "horizon": horizon, "apikey": self._key},
            )
        except httpx.HTTPStatusError as exc:
            raise AlphaVantageRefused(f"HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            raise AlphaVantageRefused(type(exc).__name__) from None
        body: bytes = response.content
        if not body.lstrip().startswith(HEADER.encode()):
            raise AlphaVantageRefused(body[:300].decode("utf-8", errors="replace"))
        return body

    async def aclose(self) -> None:
        await self._inner.aclose()


def parse_calendar(body: bytes) -> list[CalendarEvent]:
    out = []
    for r in csv.DictReader(io.StringIO(body.decode("utf-8"))):
        symbol, report = (
            (r.get("symbol") or "").strip().upper(),
            (r.get("reportDate") or "").strip(),
        )
        if not symbol or not report:
            continue
        fiscal = (r.get("fiscalDateEnding") or "").strip()
        estimate = (r.get("estimate") or "").strip()
        when = (r.get("timeOfTheDay") or "").strip() or None
        out.append(
            CalendarEvent(
                source=SOURCE,
                source_ref=f"{symbol}:{fiscal or report}",
                kind="earnings",
                title=f"{(r.get('name') or symbol).strip()} earnings",
                scheduled_date=date.fromisoformat(report),
                scheduled_time=when,
                ticker=symbol,
                detail={
                    "fiscal_period_end": fiscal or None,
                    "eps_estimate": float(estimate) if estimate else None,
                    "currency": (r.get("currency") or "").strip() or None,
                },
            )
        )
    return out


class AlphaVantageEarningsConnector(BaseConnector[CalendarEvent]):
    name = "alpha_vantage_earnings"
    schedule = "batch"

    def __init__(self, client: Any, now: datetime | None = None) -> None:
        self._client = client
        self._now = now
        self.changed = 0

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        body = await self._client.earnings_calendar()
        digest = hashlib.sha256(body).hexdigest()[:12]
        raw = RawPayload(
            source_id=f"earnings-{now:%Y-%m-%d}-{digest}",
            ext="csv",
            body=body,
            fetched_at=now,
            url=f"{URL}?function=EARNINGS_CALENDAR&horizon={HORIZON}",  # no key in what we store
            published_at=now,
            kind=KIND,
        )
        return [raw], {"last_run": now.isoformat()}

    def parse(self, raw: RawPayload) -> list[CalendarEvent]:
        return parse_calendar(raw.body)

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[CalendarEvent]) -> None:
        self.changed += store_events(conn, records, stored.doc_id, stored.raw.fetched_at)
