"""The filings worker: a full sweep at start and daily, the feed in between, gaps caught."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from stockiq.connectors.base import RunResult
from stockiq.connectors.sec_current.models import CurrentFiling
from stockiq.orchestration import filings_worker
from stockiq.orchestration.filings_worker import RETRY_SECONDS, FilingsWorker

FEED, FULL = 600, 86400


class FakeEngine:
    @contextmanager
    def begin(self) -> Any:
        yield None

    @contextmanager
    def connect(self) -> Any:
        yield None


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeLists:
    """Stands in for SecFilingsConnector: every CIK's list is new unless `seen` has it."""

    made: list["FakeLists"] = []
    fail_on: str | None = None

    def __init__(self, client: Any, ciks: list[str], seen: dict[str, str]) -> None:
        self.ciks = ciks
        self.digests = {c: "d" for c in ciks if c not in seen}
        self.unchanged = len(ciks) - len(self.digests)
        self.new = len(self.digests)
        self.skipped: list[str] = []
        FakeLists.made.append(self)

    async def run(self, conn: Any, store: Any) -> RunResult:
        if FakeLists.fail_on in self.ciks:
            raise RuntimeError("SEC down")
        return RunResult(fetched=len(self.digests))


class FakeFeed:
    def __init__(self) -> None:
        self.polls = 0
        self.filings: list[CurrentFiling] = []
        self.gap = False
        self.next: list[CurrentFiling] = []
        self.next_gap = False

    async def run(self, conn: Any, store: Any) -> RunResult:
        self.polls += 1
        self.filings, self.gap = self.next, self.next_gap
        self.next, self.next_gap = [], False
        return RunResult()


def _filing(cik: str, accession: str) -> CurrentFiling:
    return CurrentFiling(
        cik=cik.zfill(10), form="8-K", accession=accession, accepted_at=datetime.now(UTC)
    )


@pytest.fixture(autouse=True)
def fake_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeLists.made = []
    FakeLists.fail_on = None
    monkeypatch.setattr(filings_worker, "SecFilingsConnector", FakeLists)
    monkeypatch.setattr(filings_worker, "notify", lambda conn, n: None)


def _worker(ciks: list[str], clock: Clock, known: set[str] | None = None) -> FilingsWorker:
    feed = FakeFeed()
    return FilingsWorker(
        FakeEngine(),  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        client=None,
        feed_interval=FEED,
        full_interval=FULL,
        clock=clock,
        targets=lambda conn: ciks,
        known=lambda conn, accessions: known or set(),
        make_feed=lambda client: feed,
    )


def _turns(w: FilingsWorker, clock: Clock, times: list[float]) -> None:
    for t in times:
        clock.t = t
        asyncio.run(w.turn())


def test_a_full_sweep_first_then_the_feed_then_a_full_sweep_a_day_later() -> None:
    clock = Clock()
    w = _worker(["0000000001", "0000000002"], clock)
    _turns(w, clock, [0, 300, FEED, 2 * FEED, FULL])
    assert w.feed.polls == 4  # with the first full sweep, at FEED, at 2 * FEED, with the next
    assert [len(c.ciks) for c in FakeLists.made] == [2, 2]  # only the two full sweeps


def test_only_your_companies_new_filings_are_read_again() -> None:
    clock = Clock()
    w = _worker(["0000000001", "0000000002"], clock, known={"a-stored"})
    _turns(w, clock, [0])
    w.feed.next = [
        _filing("1", "a-new"),
        _filing("2", "a-stored"),  # already stored
        _filing("9", "b-new"),  # not a company you hold
    ]
    _turns(w, clock, [FEED])
    assert FakeLists.made[-1].ciks == ["0000000001"]


def test_a_feed_that_does_not_reach_back_starts_a_full_sweep() -> None:
    clock = Clock()
    w = _worker(["0000000001", "0000000002"], clock)
    _turns(w, clock, [0])
    w.feed.next_gap = True
    _turns(w, clock, [FEED, FEED + 15])
    assert [len(c.ciks) for c in FakeLists.made] == [2, 2]  # the start, then the catch-up


def test_an_unchanged_list_is_not_stored_again() -> None:
    clock = Clock()
    w = _worker(["1", "2"], clock)
    _turns(w, clock, [0, FULL])
    first, second = FakeLists.made
    assert first.new == 2 and second.new == 0 and second.unchanged == 2


def test_companies_are_split_into_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(filings_worker, "CHUNK", 2)
    clock = Clock()
    _turns(_worker(["1", "2", "3", "4", "5"], clock), clock, [0])
    assert [c.ciks for c in FakeLists.made] == [["1", "2"], ["3", "4"], ["5"]]


def test_a_failed_sweep_is_retried_soon_and_its_chunk_not_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(filings_worker, "CHUNK", 1)
    FakeLists.fail_on = "2"
    clock = Clock()
    w = _worker(["1", "2"], clock)
    _turns(w, clock, [0])  # must not raise
    assert w.failures == 1 and w.next_full == RETRY_SECONDS
    assert set(w.seen) == {"1"}  # the chunk before the failure was committed
    FakeLists.fail_on = None
    _turns(w, clock, [RETRY_SECONDS])
    assert w.failures == 0 and set(w.seen) == {"1", "2"}
    assert FakeLists.made[-1].new == 1  # only the failed company's list is stored now


def test_the_companies_are_looked_up_each_time() -> None:
    holdings = ["1"]
    clock = Clock()
    w = _worker([], clock)
    w.targets = lambda conn: holdings
    _turns(w, clock, [0])
    holdings.append("2")  # an import added a company
    _turns(w, clock, [FULL])
    last = FakeLists.made[-1]
    assert last.ciks == ["1", "2"] and last.new == 1
