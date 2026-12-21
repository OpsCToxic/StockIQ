"""The filings worker: keep the 10-K, 10-Q and 8-K lists current (ADR 0021).

Run: `python -m stockpad.orchestration.filings_worker [--once] [--feed-minutes N] [--full-hours N]`

- Every 10 minutes it reads EDGAR's latest-filings feed for 8-Ks, 10-Ks and 10-Qs (three requests,
  `connectors/sec_current`). When a company you hold directly or through a fund filed something
  not yet stored, that company's submissions list is read again (`connectors/sec_filings`), which
  stores the filing with its report date, items and document.
- A full sweep re-reads every company's list: when the worker starts, once a day, and whenever the
  feed no longer reaches back to the previous poll (the worker was off longer than the feed's
  day or two). So a stopped worker catches up when it starts again, however long it was off.
- The companies are looked up again each time, so an import's new companies join the next poll.
- A list that has not changed since the worker last stored it is not stored again (its digest is
  kept in memory); after a restart the first sweep stores every list once more.
- One transaction per chunk of companies, so a failure keeps the chunks before it. A failed full
  sweep is tried again in 5 minutes, a failed poll at the next one.
- A chunk that stored new filings sends `NOTIFY filings_updated`, so open pages refresh.
- A stand-in for a Dagster schedule (the architecture puts batch jobs there), like the import's
  follow-up runs. Do not run the database tests while this runs: they truncate tables and deadlock
  with it.
"""

import argparse
import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, Engine, text

from stockpad.connectors.sec_current.connector import SecCurrentConnector
from stockpad.connectors.sec_filings.connector import SecFilingsConnector, target_ciks
from stockpad.connectors.sec_tickers.client import sec_client
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import RawStore, S3RawStore

log = logging.getLogger("stockpad.filings_worker")

FEED_SECONDS = 10 * 60
FULL_SWEEP_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 5 * 60
CHUNK = 100  # companies per transaction
NOTIFY_CHANNEL = "filings_updated"  # the API's /feed/stream passes it on to open pages


def notify(conn: Connection, filings: int) -> None:
    conn.execute(
        text("SELECT pg_notify(:c, :p)"), {"c": NOTIFY_CHANNEL, "p": f'{{"filings": {filings}}}'}
    )


def known_accessions(conn: Connection, accessions: list[str]) -> set[str]:
    rows = conn.execute(
        text("SELECT accession FROM filing WHERE accession = ANY(:a)"), {"a": accessions}
    )
    return set(rows.scalars())


@dataclass
class Sweep:
    companies: int = 0
    changed: int = 0
    unchanged: int = 0
    new: int = 0
    skipped: list[str] = field(default_factory=list)


@dataclass
class FilingsWorker:
    engine: Engine
    store: RawStore
    client: Any
    feed_interval: float = FEED_SECONDS
    full_interval: float = FULL_SWEEP_SECONDS
    clock: Callable[[], float] = time.monotonic
    targets: Callable[[Connection], list[str]] = target_ciks
    known: Callable[[Connection, list[str]], set[str]] = known_accessions
    make_feed: Callable[[Any], Any] = SecCurrentConnector
    feed: Any = None
    seen: dict[str, str] = field(default_factory=dict)  # CIK -> digest of the list last stored
    next_full: float = 0.0  # a full sweep first, to catch up on whatever happened while stopped
    next_feed: float = 0.0
    failures: int = 0

    async def sweep(self, ciks: list[str] | None = None) -> Sweep:
        """Re-read these companies' lists, or every company's."""
        if ciks is None:
            with self.engine.connect() as conn:
                ciks = self.targets(conn)
        done = Sweep(companies=len(ciks))
        for i in range(0, len(ciks), CHUNK):
            connector = SecFilingsConnector(self.client, ciks[i : i + CHUNK], seen=self.seen)
            with self.engine.begin() as conn:
                result = await connector.run(conn, self.store)
                if connector.new:
                    notify(conn, connector.new)  # sent when the chunk commits
            # Remembered only once committed: a chunk that failed is stored again next time.
            self.seen.update(connector.digests)
            done.changed += result.fetched
            done.unchanged += connector.unchanged
            done.new += connector.new
            done.skipped += connector.skipped
        return done

    async def poll_feed(self) -> tuple[list[str], bool]:
        """Your companies with a filing in the feed that is not stored yet, and whether the feed
        failed to reach back to the previous poll."""
        if self.feed is None:
            self.feed = self.make_feed(self.client)
        with self.engine.begin() as conn:
            await self.feed.run(conn, self.store)
            mine = {c.zfill(10) for c in self.targets(conn)}
            hits = [f for f in self.feed.filings if f.cik in mine]
            known = self.known(conn, [f.accession for f in hits]) if hits else set()
        return sorted({f.cik for f in hits if f.accession not in known}), self.feed.gap

    async def turn(self) -> None:
        if self.clock() >= self.next_full:
            await self._full()
        elif self.clock() >= self.next_feed:
            await self._poll()

    async def _full(self) -> None:
        try:
            await self.poll_feed()  # moves the feed's position up; this sweep covers what it saw
        except Exception:
            log.exception("filings feed poll failed; sweeping every company anyway")
        try:
            done = await self.sweep()
        except Exception:
            self.failures += 1
            log.exception(
                "full filings sweep failed (%d in a row); retrying in %d s",
                self.failures,
                RETRY_SECONDS,
            )
            self.next_full = self.clock() + RETRY_SECONDS
            return
        self.failures = 0
        log.info(
            "full sweep: %d companies, %d lists changed, %d unchanged, %d new filings",
            done.companies,
            done.changed,
            done.unchanged,
            done.new,
        )
        if done.skipped:
            log.warning("skipped %d: %s", len(done.skipped), done.skipped[:5])
        self.next_full = self.clock() + self.full_interval
        self.next_feed = self.clock() + self.feed_interval

    async def _poll(self) -> None:
        self.next_feed = self.clock() + self.feed_interval
        try:
            ciks, gap = await self.poll_feed()
            if gap:
                log.warning("the feed does not reach back to the last poll; sweeping every company")
                self.next_full = self.clock()
                return
            if not ciks:
                return
            done = await self.sweep(ciks)
        except Exception:
            self.failures += 1
            log.exception("filings poll failed (%d in a row); retrying next poll", self.failures)
            return
        self.failures = 0
        log.info("feed: %d of your companies filed; %d new filings", len(ciks), done.new)


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.orchestration.filings_worker")
    parser.add_argument("--once", action="store_true", help="one full sweep, then exit")
    parser.add_argument("--feed-minutes", type=float, default=FEED_SECONDS / 60)
    parser.add_argument("--full-hours", type=float, default=FULL_SWEEP_SECONDS / 3600)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise

    settings = get_settings()
    try:
        client = sec_client(settings.sec_user_agent)
    except ValueError as missing:
        raise SystemExit(str(missing)) from None
    worker = FilingsWorker(
        get_engine(),
        S3RawStore(settings),
        client,
        feed_interval=args.feed_minutes * 60,
        full_interval=args.full_hours * 3600,
    )
    log.info(
        "filings: the feed every %g minutes, every company every %g hours",
        args.feed_minutes,
        args.full_hours,
    )
    try:
        while True:
            await worker.turn()
            if args.once:
                break
            await asyncio.sleep(15)
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
