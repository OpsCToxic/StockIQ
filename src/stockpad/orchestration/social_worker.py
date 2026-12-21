"""The social worker: Reddit posts from the Arctic Shift archive, tagged and labelled (ADR 0024).

Run: `python -m stockpad.orchestration.social_worker [--once] [--no-sentiment]`

- Every 15 minutes it reads new posts from the investing subreddits (`connectors/arctic_shift`),
  each subreddit from its own cursor. With no cursor yet it starts 35 days back, so every company
  has a 30-day baseline from the first day. A subreddit that is behind catches up over several
  runs.
- Then it tags the untagged posts (`modules/sentiment/social.py`), labels the accepted tags with
  FinBERT on the GPU when the container has one, and sends `NOTIFY social_updated` so open pages
  refresh. Without the `nlp` extra the labels are skipped with one log line.
- The archive ran about 2.5 days behind Reddit on 2026-12-19; the pages say how old the data is.
- A failed poll (the archive answers 422 "slow down" to heavy queries) is logged and resumed from
  its cursor next time. Do not run the database tests while this runs: they truncate tables.
"""

import argparse
import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, text

from stockpad.connectors.arctic_shift.connector import ArcticShiftPostsConnector, arctic_client
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import RawStore, S3RawStore
from stockpad.entities.mentions import NameIndex
from stockpad.entities.tagging import Resolver
from stockpad.graph.exposure import exposure_entity_ids, look_through
from stockpad.modules.sentiment.social import label_pending, tag_pending

log = logging.getLogger("stockpad.social_worker")

POLL_SECONDS = 15 * 60
FIRST_START = timedelta(days=35)  # a 30-day baseline from the first day
MAX_RUNS_PER_TURN = 20
TAG_CHUNK = 2000
EXPOSURE_REFRESH_SECONDS = 30 * 60
NOTIFY_CHANNEL = "social_updated"  # the API's /feed/stream passes it on as `event: social`


@dataclass
class SocialWorker:
    engine: Engine
    store: RawStore
    connector: Any
    make_classifier: Any = None  # () -> FinBERT, made on first use
    classifier: Any = None
    sentiment_off: str | None = None
    exposure_ids: set[int] = field(default_factory=set)
    exposure_at: float | None = None
    next_poll: float = 0.0

    def refresh_exposure(self) -> None:
        now = time.monotonic()
        if self.exposure_at is not None and now - self.exposure_at < EXPOSURE_REFRESH_SECONDS:
            return
        try:
            with self.engine.connect() as conn:
                self.exposure_ids = exposure_entity_ids(look_through(conn, datetime.now(UTC)))
        except Exception:
            log.exception("could not load the exposure graph; review routing is off this round")
            self.exposure_ids = set()
        self.exposure_at = now

    async def poll(self) -> int:
        stored = 0
        for _ in range(MAX_RUNS_PER_TURN):
            before = self.connector.stored
            with self.engine.begin() as conn:
                result = await self.connector.run(conn, self.store)
            stored += self.connector.stored - before
            log.info(
                "reddit: %d pages, %d new posts", result.fetched, self.connector.stored - before
            )
            if self.connector.caught_up:
                break
        return stored

    def sweep(self) -> tuple[int, int]:
        """Tag every untagged post, then label the new tags. Returns (tags, labels)."""
        self.refresh_exposure()
        tags = labels = 0
        while True:
            with self.engine.begin() as conn:
                read, stored, queued = tag_pending(
                    conn, Resolver(conn), NameIndex.load(conn), self.exposure_ids, TAG_CHUNK
                )
            tags += stored
            if read:
                log.info(
                    "reddit: tagged %d posts, %d tags, %d sent to review", read, stored, queued
                )
            if read < TAG_CHUNK:
                break
        if self.make_classifier is not None and self.sentiment_off is None:
            if self.classifier is None:
                try:
                    self.classifier = self.make_classifier()
                except ImportError as missing:
                    self.sentiment_off = f"the nlp extra is not installed ({missing.name})"
                    log.warning("reddit tone skipped: %s", self.sentiment_off)
            if self.classifier is not None:
                while True:
                    with self.engine.begin() as conn:
                        done = label_pending(conn, self.classifier, TAG_CHUNK)
                    labels += done
                    if done < TAG_CHUNK:
                        break
                if labels:
                    log.info("reddit: %d tags labelled", labels)
        return tags, labels

    def notify(self, posts: int) -> None:
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("SELECT pg_notify(:c, :p)"),
                    {"c": NOTIFY_CHANNEL, "p": f'{{"posts": {posts}}}'},
                )
        except Exception:
            log.exception("could not notify open pages")

    async def turn(self) -> None:
        if time.monotonic() < self.next_poll:
            return
        self.next_poll = time.monotonic() + POLL_SECONDS
        try:
            stored = await self.poll()
        except Exception:
            log.exception("reddit poll failed; resuming from the cursor next time")
            stored = 0
        try:
            tags, labels = await asyncio.to_thread(self.sweep)
        except Exception:
            log.exception("reddit tagging failed; retrying next turn")
            return
        if stored or tags or labels:
            self.notify(stored)


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.orchestration.social_worker")
    parser.add_argument("--once", action="store_true", help="one round, then exit")
    parser.add_argument("--no-sentiment", action="store_true", help="tag but do not label tone")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = get_settings()
    client = arctic_client()
    start = (datetime.now(UTC) - FIRST_START).date()  # used only by a subreddit with no cursor
    worker = SocialWorker(
        get_engine(), S3RawStore(settings), ArcticShiftPostsConnector(client, start)
    )
    if not args.no_sentiment:

        def make_classifier() -> Any:
            from stockpad.modules.news.finbert import FinBert

            return FinBert(settings.finbert_model)

        worker.make_classifier = make_classifier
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
