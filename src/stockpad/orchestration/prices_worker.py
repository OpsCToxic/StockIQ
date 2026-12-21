"""The prices worker: minute bars for your holdings by day, daily closes at night (ADR 0022).

Run: `python -m stockpad.orchestration.prices_worker [--no-stream] [--no-daily]`

- **During the day:** Alpaca's consolidated feed, 15 minutes delayed (free plan), streamed over
  its WebSocket for the tickers you hold now and the general-market watchlist the ticker tape
  shows (`core/market.py`), one bar a minute each, at most 30 symbols with your holdings first.
  On every connection the gap since the newest stored bar (up to a day back) is filled over REST
  first. The list is looked up again every 30 minutes while bars arrive; a change reconnects with
  the new list. Dropped
  connections reconnect with backoff; a refusal that retrying cannot fix (bad keys, no access to
  the feed) stops the stream and leaves the daily job running.
- **Each night:** Massive's daily closes for the last completed session, then splits and
  dividends, checked every 30 minutes and run once the session is complete (after midnight New
  York time on the free plan). These stay the record for history and attribution.
- After storing bars it sends `NOTIFY prices_updated`.
- Do not run the database tests while this runs: they truncate tables and deadlock with it.
"""

import argparse
import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, text

from stockpad.connectors.alpaca_news.client import StreamRefused
from stockpad.connectors.alpaca_prices.client import alpaca_prices_client
from stockpad.connectors.alpaca_prices.connector import (
    rest_payload,
    store_bars,
    stream_payload,
)
from stockpad.connectors.base import load_cursor
from stockpad.connectors.massive.connector import (
    MassiveActionsConnector,
    MassivePricesConnector,
    last_completed_session_date,
    weekdays_between,
)
from stockpad.core.config import Settings, get_settings
from stockpad.core.db import get_engine
from stockpad.core.market import market_securities
from stockpad.core.storage import RawStore, S3RawStore
from stockpad.graph.snapshots import LIVE_SNAPSHOTS

log = logging.getLogger("stockpad.prices_worker")

HOLDINGS_REFRESH_SECONDS = 30 * 60
DAILY_CHECK_SECONDS = 30 * 60
NO_HOLDINGS_WAIT_SECONDS = 5 * 60
MAX_BACKOFF_SECONDS = 300.0
MAX_SYMBOLS = 30  # Alpaca's free stream
GAP_FILL_LIMIT = timedelta(days=1)
# The free plan refuses REST bars from the latest 15 minutes, strictly: a range ending exactly
# 15 minutes ago got a 403 on 2026-12-19, 16 minutes worked. Two minutes of margin for clocks.
REST_LAG = timedelta(minutes=17)
NOTIFY_CHANNEL = "prices_updated"
START = date(2024, 11, 1)  # used by the Massive connectors only when they have no cursor yet


def held_tickers(conn: Connection, now: datetime) -> dict[str, int]:
    """Ticker -> security for what you hold now, from every live account's newest snapshot."""
    rows = conn.execute(
        text(
            f"""
            WITH snaps AS ({LIVE_SNAPSHOTS})
            SELECT DISTINCT h.ticker, h.security_id
            FROM holding h JOIN snaps s ON s.account_id = h.account_id AND h.as_of = s.snap
            WHERE h.ticker IS NOT NULL
            """  # noqa: S608  (a constant query fragment, no user input)
        ),
        {"t": now},
    )
    return {str(r.ticker).upper(): int(r.security_id) for r in rows}


def streamed_tickers(conn: Connection, now: datetime) -> dict[str, int]:
    """What the stream subscribes to: your holdings, then the market watchlist, up to
    MAX_SYMBOLS. A watchlist ticker you hold is counted once."""
    out = dict(sorted(held_tickers(conn, now).items())[:MAX_SYMBOLS])
    for ticker, security in market_securities(conn).items():
        if len(out) >= MAX_SYMBOLS:
            break
        out.setdefault(ticker, security)
    return out


def newest_bar(conn: Connection, securities: dict[str, int]) -> datetime | None:
    return conn.execute(
        text("SELECT max(ts) FROM intraday_bar WHERE ticker = ANY(:t)"),
        {"t": list(securities)},
    ).scalar_one_or_none()


def notify(conn: Connection, bars: int) -> None:
    conn.execute(
        text("SELECT pg_notify(:c, :p)"), {"c": NOTIFY_CHANNEL, "p": f'{{"bars": {bars}}}'}
    )


@dataclass
class PriceStream:
    engine: Engine
    store: RawStore
    client: Any
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Any] = asyncio.sleep
    holdings: Callable[[Connection, datetime], dict[str, int]] = streamed_tickers
    securities: dict[str, int] = field(default_factory=dict)
    connections: int = 0
    stored: int = 0
    stopped: str | None = None  # why the stream gave up for good

    def write(self, raw: Any) -> int:
        with self.engine.begin() as conn:
            changed = store_bars(conn, self.store, raw, self.securities)
            if changed:
                notify(conn, changed)
        self.stored += changed
        return changed

    async def fill_gap(self) -> int:
        """REST bars from the newest stored one (at most a day back) to 17 minutes ago; the
        stream covers the rest."""
        end = self.now() - REST_LAG
        with self.engine.connect() as conn:
            newest = newest_bar(conn, self.securities)
        floor = end - GAP_FILL_LIMIT
        start = max(newest + timedelta(minutes=1), floor) if newest else floor
        if start >= end:
            return 0
        changed, token, page = 0, None, 0
        while True:
            response = await self.client.get_bars(sorted(self.securities), start, end, token)
            changed += self.write(rest_payload(response.content, self.now(), page))
            token = response.json().get("next_page_token")
            page += 1
            if not token:
                return changed

    async def connect_once(self) -> None:
        """Fill the gap, then read the stream until it drops or the holdings change."""
        self.connections += 1
        filled = await self.fill_gap()
        if filled:
            log.info("prices: %d bars filled in over REST", filled)
        checked = self.clock()
        async for messages in self.client.stream(sorted(self.securities)):
            self.write(stream_payload(messages, self.now()))
            if self.clock() - checked >= HOLDINGS_REFRESH_SECONDS:
                checked = self.clock()
                with self.engine.connect() as conn:
                    current = self.holdings(conn, self.now())
                if current != self.securities:
                    log.info("prices: holdings changed; resubscribing")
                    return
        log.warning("price stream closed by Alpaca; reconnecting")

    async def run(self, max_connections: int | None = None) -> None:
        backoff = 1.0
        while max_connections is None or self.connections < max_connections:
            with self.engine.connect() as conn:
                self.securities = self.holdings(conn, self.now())
            if not self.securities:
                log.info("prices: nothing held; checking again in %d s", NO_HOLDINGS_WAIT_SECONDS)
                self.connections += 1
                await self.sleep(NO_HOLDINGS_WAIT_SECONDS)
                continue
            try:
                await self.connect_once()
                backoff = 1.0
                continue
            except StreamRefused as refused:
                if refused.permanent or refused.code == 409:  # 409: not on the plan
                    self.stopped = str(refused)
                    log.error("price stream refused for good (%s); daily closes go on", refused)
                    return
                log.warning("price stream refused (%s); retrying in %.0f s", refused, backoff)
            except Exception:
                log.exception("price stream dropped; retrying in %.0f s", backoff)
            await self.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)


@dataclass
class DailyCloses:
    """Massive's daily closes and corporate actions, once a session is complete."""

    engine: Engine
    store: RawStore
    settings: Settings
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    def due(self, conn: Connection) -> tuple[bool, bool]:
        """(prices behind, actions behind) against the last completed session."""
        session = last_completed_session_date(self.now())
        prices = load_cursor(conn, MassivePricesConnector.name).get("last_date")
        actions = load_cursor(conn, MassiveActionsConnector.name).get("from")
        prices_due = bool(weekdays_between(date.fromisoformat(prices), session)) if prices else True
        actions_due = actions is None or date.fromisoformat(actions) < session
        return prices_due, actions_due

    async def run_once(self) -> None:
        with self.engine.connect() as conn:
            prices_due, actions_due = self.due(conn)
        if prices_due:
            connector = MassivePricesConnector.from_settings(self.settings, START)
            try:
                while True:
                    with self.engine.begin() as conn:
                        result = await connector.run(conn, self.store)
                    log.info("daily closes: %d sessions, cursor %s", result.fetched, result.cursor)
                    if connector.caught_up:
                        break
            finally:
                await connector._client.aclose()
        if actions_due:
            actions = MassiveActionsConnector.from_settings(self.settings, START)
            try:
                with self.engine.begin() as conn:
                    result = await actions.run(conn, self.store)
                log.info("splits and dividends: %d records", result.records)
            finally:
                await actions._client.aclose()

    async def run(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("daily closes failed; retrying in %d s", DAILY_CHECK_SECONDS)
            await asyncio.sleep(DAILY_CHECK_SECONDS)


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.orchestration.prices_worker")
    parser.add_argument("--no-stream", action="store_true", help="daily closes only")
    parser.add_argument("--no-daily", action="store_true", help="the stream only")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = get_settings()
    engine, store = get_engine(), S3RawStore(settings)
    tasks = []
    client = None
    if not args.no_daily:
        tasks.append(asyncio.create_task(DailyCloses(engine, store, settings).run()))
    if not args.no_stream:
        try:
            client = alpaca_prices_client(
                settings.alpaca_api_key.get_secret_value(),
                settings.alpaca_api_secret.get_secret_value(),
            )
        except ValueError as missing:
            log.warning("price stream skipped: %s", missing)
        else:
            tasks.append(asyncio.create_task(PriceStream(engine, store, client).run()))
    if not tasks:
        raise SystemExit("nothing to run")
    try:
        await asyncio.gather(*tasks)
    finally:
        if client is not None:
            await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
