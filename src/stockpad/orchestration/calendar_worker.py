"""The calendar worker: what's coming, refreshed twice a day (ADR 0025).

Run: `python -m stockpad.orchestration.calendar_worker [--once]`

- The agencies' schedules (Fed, BLS this year and next, BEA, Census): `connectors/econ_calendar`.
- Expected company earnings for the next six months, one call: `connectors/alpha_vantage`. Without
  `ALPHA_VANTAGE_API_KEY` this source is skipped with one log line; the market dates still load.
- Every 12 hours, and at start. A failed source is logged and tried again in an hour; the other
  still runs. After a change it sends `NOTIFY calendar_updated` so open pages refresh.
- httpx's own request log is turned down: Alpha Vantage takes its key in the URL (invariant 7).
"""

import argparse
import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text

from stockpad.connectors.alpha_vantage.connector import (
    AlphaVantageEarningsConnector,
    alpha_vantage_client,
)
from stockpad.connectors.base import RateLimitedClient
from stockpad.connectors.econ_calendar.connector import EconCalendarConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import RawStore, S3RawStore

log = logging.getLogger("stockpad.calendar_worker")

REFRESH_SECONDS = 12 * 60 * 60
RETRY_SECONDS = 60 * 60
NOTIFY_CHANNEL = "calendar_updated"


@dataclass
class Source:
    name: str
    connector: Any
    next_due: float = 0.0


@dataclass
class CalendarWorker:
    engine: Engine
    store: RawStore
    sources: list[Source]
    clock: Callable[[], float] = time.monotonic
    changed: dict[str, int] = field(default_factory=dict)

    async def turn(self) -> int:
        """Run every source that is due. Returns how many events were new or changed."""
        total = 0
        for s in self.sources:
            if self.clock() < s.next_due:
                continue
            try:
                before = s.connector.changed
                with self.engine.begin() as conn:
                    result = await s.connector.run(conn, self.store)
                done = s.connector.changed - before
                total += done
                failed = getattr(s.connector, "failed", [])
                log.info(
                    "%s: %d pages or files, %d events new or changed", s.name, result.fetched, done
                )
                for f in failed:
                    log.warning("%s: could not fetch %s", s.name, f)
                s.next_due = self.clock() + (RETRY_SECONDS if failed else REFRESH_SECONDS)
            except Exception as exc:  # one source failing must not stop the other
                log.error("%s failed (%s); retrying in %d s", s.name, exc, RETRY_SECONDS)
                s.next_due = self.clock() + RETRY_SECONDS
        if total:
            try:
                with self.engine.begin() as conn:
                    conn.execute(
                        text("SELECT pg_notify(:c, :p)"),
                        {"c": NOTIFY_CHANNEL, "p": f'{{"events": {total}}}'},
                    )
            except Exception:
                log.exception("could not notify open pages")
        return total


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.orchestration.calendar_worker")
    parser.add_argument("--once", action="store_true", help="one round, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would show the key

    settings = get_settings()
    agencies = RateLimitedClient(1.0, headers={"User-Agent": settings.sec_user_agent}, timeout=60.0)
    sources = [Source("econ_calendar", EconCalendarConnector(agencies))]
    alpha = None
    try:
        alpha = alpha_vantage_client(settings.alpha_vantage_api_key.get_secret_value())
    except ValueError as missing:
        log.warning("earnings calendar skipped: %s", missing)
    else:
        sources.append(Source("alpha_vantage_earnings", AlphaVantageEarningsConnector(alpha)))
    worker = CalendarWorker(get_engine(), S3RawStore(settings), sources)
    try:
        while True:
            await worker.turn()
            if args.once:
                break
            await asyncio.sleep(60)
    finally:
        await agencies.aclose()
        if alpha is not None:
            await alpha.aclose()


if __name__ == "__main__":
    asyncio.run(main())
