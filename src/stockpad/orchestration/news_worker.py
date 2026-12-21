"""The news worker: poll each news source on its own interval, then tag what arrived (ADR 0018).

Run: `python -m stockpad.orchestration.news_worker [--once] [--no-tag] [--no-stream] [--only ...]`

- Alpaca streams: its news WebSocket pushes each article as Alpaca has it, and a pushed batch
  wakes the tagging sweep within seconds. The stream does not replay what it missed while
  disconnected, so Alpaca's REST endpoint is still polled every 5 minutes as the gap filler (every
  minute with `--no-stream`).
- Massive is polled every 5 minutes (it shares 5 calls a minute with prices). A source that fails
  is logged and tried again at its next turn; it never stops the others. A source without its key
  is skipped with a message.
- The tagging queue is the database: every article whose `tagged_at` is empty, from any source, is
  tagged, grouped into stories and typed, oldest known first (`modules/news/cluster.py`). A sweep
  runs every minute, or seconds after the stream stores something, in chunks, one transaction
  each, in a thread so the stream's connection keeps answering pings during a long sweep.
- After each sweep, company tags without a sentiment label are labelled by FinBERT (ADR 0020), in
  the same chunks, on the GPU when the container has one, else the CPU. Without the `nlp` extra
  this is skipped with one log line; `--no-sentiment` turns it off.
- A sweep that tagged or labelled anything sends `NOTIFY news_updated`, so open pages refresh
  their feed at once (`GET /feed/stream`).
- With no cursor yet, a source starts one day back. History is a separate, explicit backfill:
  `python -m stockpad.connectors.massive_news START_DATE` or `...alpaca_news START_DATE`.

`--once` polls every source and runs one sweep, without the stream, then exits (for a scheduler
or a quick check). Do not run the database tests while this runs: they truncate tables and
deadlock with it.
"""

import argparse
import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import Engine, text

from stockpad.connectors.alpaca_news.connector import AlpacaNewsConnector
from stockpad.connectors.alpaca_news.stream import AlpacaNewsStream
from stockpad.connectors.massive_news.connector import MassiveNewsConnector
from stockpad.core.config import Settings, get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import RawStore, S3RawStore
from stockpad.graph.exposure import exposure_entity_ids, look_through
from stockpad.modules.news.cluster import Processed, process_new
from stockpad.modules.news.sentiment import Classifier, Labelled, label_pending

log = logging.getLogger("stockpad.news_worker")

SWEEP_SECONDS = 60
STREAM_SWEEP_DELAY = 5  # seconds after a pushed batch, so a burst is tagged together
ALPACA_POLL_STREAMING = 5 * 60  # the gap filler beside the stream
ALPACA_POLL_ALONE = 60
EXPOSURE_REFRESH_SECONDS = 30 * 60
TAG_CHUNK = 2000
# Chunks per sweep: a backfill can queue a million articles, and one endless sweep would hold up
# the polls for hours. When a sweep stops with work left, the next one starts on the next turn.
MAX_CHUNKS_PER_SWEEP = 5
MAX_RUNS_PER_TURN = 5  # a source that is behind catches up over several turns, not in one burst
FIRST_START = timedelta(days=1)
NOTIFY_CHANNEL = "news_updated"  # the API's /feed/stream listens on it


class PollingConnector(Protocol):
    name: str
    caught_up: bool

    async def run(self, conn: Any, store: RawStore) -> Any: ...


@dataclass
class Source:
    name: str
    interval: float  # seconds between turns
    make: Callable[[], PollingConnector]
    close: Callable[[PollingConnector], Any] | None = None
    connector: PollingConnector | None = None
    next_due: float = 0.0
    disabled: str | None = None  # why it is skipped, once known
    failures: int = 0


@dataclass
class Worker:
    engine: Engine
    store: RawStore
    sources: list[Source]
    tag: bool = True
    clock: Callable[[], float] = time.monotonic
    exposure_ids: set[int] = field(default_factory=set)
    exposure_at: float | None = None
    next_sweep: float = 0.0
    backlog: bool = False
    # Sentiment labels after tagging (ADR 0020). Made on first use: None until then, and stays
    # None with `sentiment_off` set when the `nlp` extra is not installed.
    make_classifier: Callable[[], Classifier] | None = None
    classifier: Classifier | None = None
    sentiment_off: str | None = None

    def label(self) -> Labelled:
        """Label the company tags that have no sentiment yet; skipped without the `nlp` extra."""
        if self.make_classifier is None or self.sentiment_off:
            return Labelled()
        if self.classifier is None:
            try:
                self.classifier = self.make_classifier()
            except ImportError as missing:
                self.sentiment_off = f"the nlp extra is not installed ({missing.name})"
                log.warning("sentiment labels skipped: %s", self.sentiment_off)
                return Labelled()
        total = Labelled()
        for _ in range(MAX_CHUNKS_PER_SWEEP):
            with self.engine.begin() as conn:
                done = label_pending(conn, self.classifier, limit=TAG_CHUNK)
            if not done.finbert:
                break
            total += done
        else:
            self.backlog = True
        if total.finbert:
            log.info("sentiment: %d tags labelled, %d Massive labels", total.finbert, total.massive)
        return total

    async def poll(self, source: Source) -> None:
        if source.disabled:
            return
        if source.connector is None:
            try:
                source.connector = source.make()
            except ValueError as missing:  # a key that is not set: skip, say so once
                source.disabled = str(missing)
                log.warning("%s skipped: %s", source.name, missing)
                return
        connector = source.connector
        try:
            for _ in range(MAX_RUNS_PER_TURN):
                with self.engine.begin() as conn:
                    result = await connector.run(conn, self.store)
                log.info("%s: %s pages, cursor %s", source.name, result.fetched, result.cursor)
                if connector.caught_up:
                    break
            source.failures = 0
        except Exception:  # one source failing must not stop the others
            source.failures += 1
            log.exception(
                "%s failed (%d in a row); retrying next turn", source.name, source.failures
            )

    def refresh_exposure(self) -> None:
        now = self.clock()
        if self.exposure_at is not None and now - self.exposure_at < EXPOSURE_REFRESH_SECONDS:
            return
        try:
            with self.engine.connect() as conn:
                self.exposure_ids = exposure_entity_ids(look_through(conn, datetime.now(UTC)))
        except Exception:  # no holdings yet, or a bad snapshot: tag anyway, route nothing to review
            log.exception("could not load the exposure graph; review routing is off this round")
            self.exposure_ids = set()
        self.exposure_at = now

    def sweep(self) -> Processed:
        self.refresh_exposure()
        total = Processed()
        self.backlog = False
        for _ in range(MAX_CHUNKS_PER_SWEEP):  # one transaction per chunk, so a failure keeps
            with self.engine.begin() as conn:  # everything before it
                done = process_new(conn, self.exposure_ids, limit=TAG_CHUNK)
            if not done.articles:
                break
            total += done
        else:
            self.backlog = True  # more to tag: sweep again next turn, not in a minute
        if total.articles:
            log.info(
                "tagged %d articles: %d matched a company, %d joined a story, %d sent to review",
                total.articles,
                total.tagged,
                total.joined_a_story,
                total.queued,
            )
        labelled = Labelled()
        try:
            labelled = self.label()
        except Exception:  # labels are an extra: a failure must not stop tagging
            log.exception("sentiment labelling failed; retrying next sweep")
        if total.articles or labelled.finbert:
            self.notify(total.articles)
        return total

    def notify(self, articles: int) -> None:
        """Tell open pages the feed changed (`GET /feed/stream` listens); never fails the sweep."""
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("SELECT pg_notify(:channel, :payload)"),
                    {"channel": NOTIFY_CHANNEL, "payload": f'{{"articles": {articles}}}'},
                )
        except Exception:
            log.exception("could not notify open pages; they will catch up on their next poll")

    def wake_sweep(self, new_articles: int) -> None:
        """New articles arrived from the stream: tag them in a few seconds, not next minute."""
        self.next_sweep = min(self.next_sweep, self.clock() + STREAM_SWEEP_DELAY)

    async def turn(self) -> None:
        """Poll every source that is due, then sweep the tagging queue if it is due."""
        for source in self.sources:
            if self.clock() >= source.next_due:
                await self.poll(source)
                source.next_due = self.clock() + source.interval
        if self.tag and self.clock() >= self.next_sweep:
            try:
                await asyncio.to_thread(self.sweep)
            except Exception:
                log.exception("tagging sweep failed; retrying next turn")
            self.next_sweep = self.clock() + (0 if self.backlog else SWEEP_SECONDS)

    async def close(self) -> None:
        for source in self.sources:
            if source.connector is not None and source.close is not None:
                await source.close(source.connector)


def default_sources(settings: Settings, start: date, streaming: bool = True) -> list[Source]:
    async def close_massive(c: Any) -> None:
        await c._client.aclose()

    async def close_alpaca(c: Any) -> None:
        await c.aclose()

    return [
        Source(
            "massive_news",
            5 * 60,
            lambda: MassiveNewsConnector.from_settings(settings, start),
            close_massive,
        ),
        Source(
            "alpaca_news",
            ALPACA_POLL_STREAMING if streaming else ALPACA_POLL_ALONE,
            lambda: AlpacaNewsConnector.from_settings(settings, start),
            close_alpaca,
        ),
    ]


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.orchestration.news_worker")
    parser.add_argument("--once", action="store_true", help="one round, then exit")
    parser.add_argument("--no-tag", action="store_true", help="fetch only; do not tag")
    parser.add_argument("--no-stream", action="store_true", help="poll Alpaca instead of streaming")
    parser.add_argument("--only", help="comma-separated sources, e.g. alpaca_news")
    parser.add_argument("--no-sentiment", action="store_true", help="tag but do not label tone")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per poll is noise

    settings = get_settings()
    start = (datetime.now(UTC) - FIRST_START).date()  # used only by a source with no cursor yet
    streaming = not (args.no_stream or args.once)
    sources = default_sources(settings, start, streaming)
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        unknown = wanted - {s.name for s in sources}
        if unknown:
            raise SystemExit(f"unknown source(s): {', '.join(sorted(unknown))}")
        sources = [s for s in sources if s.name in wanted]
    store = S3RawStore(settings)
    worker = Worker(get_engine(), store, sources, tag=not args.no_tag)
    if not args.no_sentiment:

        def make_classifier() -> Classifier:
            from stockpad.modules.news.finbert import FinBert

            return FinBert(settings.finbert_model)

        worker.make_classifier = make_classifier
    stream_task: asyncio.Task[None] | None = None
    stream_connector: AlpacaNewsConnector | None = None
    if streaming and any(s.name == "alpaca_news" for s in sources):
        try:
            stream_connector = AlpacaNewsConnector.from_settings(settings, start)
        except ValueError as missing:
            log.warning("alpaca_news stream skipped: %s", missing)
        else:
            stream = AlpacaNewsStream(stream_connector, worker.engine, store, worker.wake_sweep)
            stream_task = asyncio.create_task(stream.run())
            log.info("alpaca_news: streaming, with a REST poll every %d s", ALPACA_POLL_STREAMING)
    try:
        while True:
            await worker.turn()
            if args.once:
                break
            if stream_task is not None and stream_task.done():
                if stream_task.exception() is not None:
                    log.error("alpaca_news stream stopped: %r", stream_task.exception())
                stream_task = None  # the REST poll carries on alone
                for s in worker.sources:
                    if s.name == "alpaca_news":
                        s.interval = ALPACA_POLL_ALONE
            await asyncio.sleep(1)
    finally:
        if stream_task is not None:
            stream_task.cancel()
        if stream_connector is not None:
            await stream_connector.aclose()
        await worker.close()


if __name__ == "__main__":
    asyncio.run(main())
