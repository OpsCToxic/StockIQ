"""The news worker: each source on its own interval, failures isolated, missing keys skipped."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from stockiq.connectors.base import RunResult
from stockiq.orchestration.news_worker import MAX_RUNS_PER_TURN, Source, Worker


class FakeEngine:
    @contextmanager
    def begin(self) -> Any:
        yield None

    @contextmanager
    def connect(self) -> Any:
        yield None


@dataclass
class FakeConnector:
    name: str
    fail: bool = False
    behind: int = 0  # runs left before it is caught up
    runs: int = 0
    caught_up: bool = False

    async def run(self, conn: Any, store: Any) -> RunResult:
        self.runs += 1
        if self.fail:
            raise RuntimeError("source down")
        self.caught_up = self.runs > self.behind
        return RunResult(fetched=1, cursor={"after": "x"})


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _worker(sources: list[Source], clock: Clock) -> Worker:
    return Worker(FakeEngine(), store=None, sources=sources, tag=False, clock=clock)  # type: ignore[arg-type]


def test_each_source_runs_on_its_own_interval() -> None:
    fast, slow = FakeConnector("fast"), FakeConnector("slow")
    clock = Clock()
    w = _worker([Source("fast", 60, lambda: fast), Source("slow", 300, lambda: slow)], clock)
    for t in (0, 30, 61, 122, 183, 244, 305):
        clock.t = t
        asyncio.run(w.turn())
    assert fast.runs == 6  # due at 0, 61, 122, 183, 244 and 305; not at 30
    assert slow.runs == 2  # due at 0 and 305


def test_a_failing_source_does_not_stop_the_others() -> None:
    bad, good = FakeConnector("bad", fail=True), FakeConnector("good")
    clock = Clock()
    sources = [Source("bad", 60, lambda: bad), Source("good", 60, lambda: good)]
    w = _worker(sources, clock)
    asyncio.run(w.turn())
    assert good.runs == 1 and sources[0].failures == 1
    clock.t = 61
    asyncio.run(w.turn())
    assert bad.runs == 2 and sources[0].failures == 2  # tried again at its next turn


def test_a_source_without_its_key_is_skipped_for_good() -> None:
    made = 0

    def make() -> FakeConnector:
        nonlocal made
        made += 1
        raise ValueError("Set ALPACA_API_KEY and ALPACA_API_SECRET in .env")

    clock = Clock()
    source = Source("alpaca_news", 60, make)
    w = _worker([source], clock)
    asyncio.run(w.turn())
    clock.t = 120
    asyncio.run(w.turn())
    assert made == 1 and source.disabled and "ALPACA_API_KEY" in source.disabled


def test_a_source_that_is_behind_catches_up_over_several_turns() -> None:
    late = FakeConnector("late", behind=MAX_RUNS_PER_TURN + 2)
    clock = Clock()
    w = _worker([Source("late", 60, lambda: late)], clock)
    asyncio.run(w.turn())
    assert late.runs == MAX_RUNS_PER_TURN and not late.caught_up
    clock.t = 61
    asyncio.run(w.turn())
    assert late.caught_up and late.runs == MAX_RUNS_PER_TURN + 3


def test_a_big_backlog_is_tagged_in_capped_sweeps_so_the_polls_keep_running(
    monkeypatch: Any,
) -> None:
    from stockiq.modules.news.cluster import Processed
    from stockiq.orchestration import news_worker

    left = [news_worker.MAX_CHUNKS_PER_SWEEP + 2]  # chunks of untagged articles waiting

    def fake_process_new(conn: Any, ids: set[int], limit: int | None = None) -> Processed:
        if left[0] == 0:
            return Processed()
        left[0] -= 1
        return Processed(articles=limit or 1)

    monkeypatch.setattr(news_worker, "process_new", fake_process_new)
    poller = FakeConnector("poller")
    clock = Clock()
    w = _worker([Source("poller", 0, lambda: poller)], clock)
    w.tag, w.exposure_at = True, 0.0  # skip loading the exposure graph
    asyncio.run(w.turn())
    assert left[0] == 2 and w.backlog and w.next_sweep == 0  # capped; next turn sweeps again
    asyncio.run(w.turn())
    assert left[0] == 0 and not w.backlog and w.next_sweep == news_worker.SWEEP_SECONDS
    assert poller.runs == 2  # the poll ran between the two sweeps
