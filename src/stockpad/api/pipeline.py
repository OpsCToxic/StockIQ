"""The runs that follow an import, so a new portfolio fills in without the command line
(ADR 0016, H): fund holdings for funds with no filing yet, daily prices and corporate actions,
industry codes and filing lists for the companies now in the exposure.

Proof-of-concept runner: one worker thread inside the API process, jobs queued in order, progress
kept in memory (lost on restart; every step is idempotent, so a job can simply be started again).
Dagster is the long-term home for this (docs/architecture.md, "Scheduling"); see the roadmap.
A step whose source needs a key that is not set is marked skipped with the reason, never faked.
"""

import asyncio
import queue
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text

from stockpad.core.config import Settings, get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore

Status = Literal["pending", "running", "done", "skipped", "failed"]
PRICE_HISTORY_DAYS = 730  # the free plan's two years; loadings need 252 trading days


class StepOut(BaseModel):
    key: str
    label: str
    status: Status
    detail: str = ""


class JobOut(BaseModel):
    id: int
    status: Literal["queued", "running", "done"]
    started_at: datetime | None
    finished_at: datetime | None
    steps: list[StepOut]


@dataclass
class Step:
    key: str
    label: str
    run: Callable[["Job", "Step"], Coroutine[Any, Any, str]]
    status: Status = "pending"
    detail: str = ""


@dataclass
class Job:
    id: int
    steps: list[Step]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def out(self) -> JobOut:
        with self.lock:
            if self.finished_at:
                status: Literal["queued", "running", "done"] = "done"
            elif self.started_at:
                status = "running"
            else:
                status = "queued"
            return JobOut(
                id=self.id,
                status=status,
                started_at=self.started_at,
                finished_at=self.finished_at,
                steps=[
                    StepOut(key=s.key, label=s.label, status=s.status, detail=s.detail)
                    for s in self.steps
                ],
            )


# ---- the steps ---------------------------------------------------------------------------------


async def _fund_holdings(job: Job, step: Step) -> str:
    from stockpad.connectors.nport.connector import NportConnector

    settings = get_settings()
    with get_engine().connect() as conn:
        series = [
            str(r[0])
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT e.series_id FROM holding h
                    JOIN entity e ON e.id = h.security_id
                    WHERE e.type = 'fund' AND e.series_id IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM fund_report r WHERE r.fund_id = e.id)
                    """
                )
            )
        ]
    if not series:
        return "every fund you hold already has a filing"
    connector = NportConnector.from_settings(settings, series)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, S3RawStore(settings))
    finally:
        await connector._client.aclose()
    return f"{len(series)} funds: {result.records} filings parsed"


async def _prices(job: Job, step: Step) -> str:
    from stockpad.connectors.massive.connector import MassivePricesConnector

    settings = get_settings()
    start = date.today() - timedelta(days=PRICE_HISTORY_DAYS)  # noqa: DTZ011
    connector = MassivePricesConnector.from_settings(settings, start)
    store = S3RawStore(settings)
    days = 0
    try:
        while True:
            with get_engine().begin() as conn:
                result = await connector.run(conn, store)
            days += result.fetched
            with job.lock:
                step.detail = f"{days} trading days loaded so far (5 calls a minute)"
            if connector.caught_up:
                break
    finally:
        await connector._client.aclose()
    return f"{days} trading days loaded" if days else "already up to date"


async def _actions(job: Job, step: Step) -> str:
    from stockpad.connectors.massive.connector import MassiveActionsConnector

    settings = get_settings()
    start = date.today() - timedelta(days=PRICE_HISTORY_DAYS)  # noqa: DTZ011
    connector = MassiveActionsConnector.from_settings(settings, start)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, S3RawStore(settings))
    finally:
        await connector._client.aclose()
    return f"{result.records} splits and dividends seen"


async def _sectors(job: Job, step: Step) -> str:
    from stockpad.connectors.sec_sic.connector import SecSicConnector

    settings = get_settings()
    with get_engine().connect() as conn:
        ciks = [
            str(r[0])
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT e.cik FROM entity e
                    WHERE e.type = 'company' AND e.cik IS NOT NULL AND (
                        e.id IN (SELECT dst_id FROM edge WHERE type IN ('CONTAINS', 'SYNTHETIC'))
                        OR e.id IN (SELECT security_id FROM holding))
                      AND NOT EXISTS (SELECT 1 FROM edge s
                                      WHERE s.type = 'IN_SECTOR' AND s.src_id = e.id)
                    """
                )
            )
        ]
    if not ciks:
        return "every company already has an industry"
    connector = SecSicConnector.from_settings(settings, ciks)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, S3RawStore(settings))
    finally:
        await connector._client.aclose()
    return f"{result.records} of {len(ciks)} companies classified"


async def _filings(job: Job, step: Step) -> str:
    from stockpad.connectors.sec_filings.connector import SecFilingsConnector

    settings = get_settings()
    with get_engine().connect() as conn:
        ciks = [
            str(r[0])
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT e.cik FROM entity e
                    WHERE e.type = 'company' AND e.cik IS NOT NULL
                      AND (e.id IN (SELECT constituent_id FROM fund_holding
                                    WHERE constituent_id IS NOT NULL)
                           OR e.id IN (SELECT security_id FROM holding))
                      AND NOT EXISTS (SELECT 1 FROM filing f WHERE f.entity_id = e.id)
                    """
                )
            )
        ]
    if not ciks:
        return "every company already has its filing list"
    connector = SecFilingsConnector.from_settings(settings, ciks)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, S3RawStore(settings))
    finally:
        await connector._client.aclose()
    return f"{result.records} filings listed for {len(ciks)} companies"


def plan() -> list[Step]:
    return [
        Step("fund_holdings", "Open up the funds you hold (SEC N-PORT)", _fund_holdings),
        Step("prices", "Daily prices (Massive)", _prices),
        Step("actions", "Splits and dividends (Massive)", _actions),
        Step("sectors", "Industry codes (SEC)", _sectors),
        Step("filings", "Filing lists for your companies (SEC)", _filings),
    ]


# ---- the runner --------------------------------------------------------------------------------


class Runner:
    def __init__(self, settings_factory: Callable[[], Settings] = get_settings) -> None:
        self._jobs: dict[int, Job] = {}
        self._queue: queue.Queue[Job] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._settings = settings_factory

    def start(self, job_id: int) -> Job:
        """Queue the runs for one import. The same id twice restarts it from the beginning."""
        job = Job(job_id, plan())
        with self._lock:
            self._jobs[job_id] = job
            self._queue.put(job)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="pipeline", daemon=True)
                self._thread.start()
        return job

    def get(self, job_id: int) -> Job | None:
        return self._jobs.get(job_id)

    def latest(self) -> Job | None:
        return max(self._jobs.values(), key=lambda j: j.id, default=None)

    def _work(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=60)
            except queue.Empty:
                return  # idle: the next start() makes a new thread
            self._run(job)

    def _run(self, job: Job) -> None:
        with job.lock:
            job.started_at = datetime.now(UTC)
        for step in job.steps:
            with job.lock:
                step.status = "running"
            began = time.monotonic()
            try:
                detail = asyncio.run(step.run(job, step))
                status: Status = "done"
            except ValueError as e:
                # A missing key or user agent: the connector refused to start.
                detail, status = str(e), "skipped"
            except Exception as e:  # noqa: BLE001  the job must report, not die
                detail, status = f"{type(e).__name__}: {e}", "failed"
            with job.lock:
                step.status = status
                step.detail = f"{detail} ({time.monotonic() - began:.0f}s)"
        with job.lock:
            job.finished_at = datetime.now(UTC)


runner = Runner()
