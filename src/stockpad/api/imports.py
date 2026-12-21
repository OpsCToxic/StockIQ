"""Import holdings through the API (ADR 0016, H): the Import page's way in.

`POST /import/holdings` takes the file's text as JSON (an E*TRADE positions export, or plain
`ticker,quantity[,value]` rows), stores it raw first, and runs the same connector the CLI runs,
with the same all-or-nothing rule: a symbol the resolver cannot place means nothing is written, the
symbol is queued for review, and the response names it so the page can fix it inline and try again.
A successful import queues the follow-up runs (fund holdings, prices, filings) and
`GET /import/{id}` reports their progress. The API's third write; no login, keep it on localhost.

The same call imports an E*TRADE Gains & Losses CSV (`format: etrade_gains`, ADR 0028) into the
account named by `account_id` (from `GET /accounts`): realized gains, no holdings, no follow-up
runs.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text

from stockpad.api import attribution
from stockpad.api.pipeline import JobOut, runner
from stockpad.api.portfolio import get_conn
from stockpad.api.review import get_write_conn
from stockpad.connectors.etrade_csv.connector import EtradeCsvConnector
from stockpad.connectors.etrade_gains.connector import EtradeGainsConnector
from stockpad.connectors.positions_csv.connector import PositionsCsvConnector
from stockpad.core.config import get_settings
from stockpad.core.storage import RawStore, S3RawStore
from stockpad.entities.resolver import Mention, Resolution
from stockpad.entities.review import enqueue

router = APIRouter()

Format = Literal["etrade_csv", "rows", "etrade_gains"]


class ImportRequest(BaseModel):
    format: Format
    content: str = Field(min_length=1, max_length=2_000_000)
    account_name: str | None = Field(default=None, max_length=120)
    as_of: datetime | None = None  # rows only: when the positions were true (default: now)
    account_id: int | None = None  # etrade_gains only: the account the gains belong to
    tax_year: int | None = None  # etrade_gains only: needed when the file spans several years
    run_pipeline: bool = True


class UnresolvedOut(BaseModel):
    symbol: str
    review_id: int | None  # fix it with POST /review/{review_id}/accept
    method: str
    candidates: list[dict[str, str]]


class ImportResponse(BaseModel):
    status: Literal["imported", "unresolved", "invalid"]
    message: str
    import_id: int | None = None  # the raw document's id; also the pipeline job id
    account_name: str | None = None
    as_of: datetime | None = None
    positions: int = 0
    cash: Decimal | None = None
    total_value: Decimal | None = None
    priced_from_closes: dict[str, datetime] = {}  # rows valued at a stored close, by symbol
    unresolved: list[UnresolvedOut] = []
    pipeline: JobOut | None = None
    realized_lots: int = 0  # etrade_gains: closed lots imported
    realized_gain: Decimal | None = None  # etrade_gains: their total gain


class AccountChoiceOut(BaseModel):
    account_id: int
    broker: str
    name: str


def get_raw_store() -> RawStore:
    """Object storage for the raw file. Tests override this with an in-memory store."""
    return S3RawStore(get_settings())


def _connector(
    req: ImportRequest,
) -> EtradeCsvConnector | PositionsCsvConnector | EtradeGainsConnector:
    body = req.content.encode("utf-8")
    if req.format == "etrade_gains":
        if req.account_id is None:
            raise HTTPException(422, "choose the account these gains and losses belong to")
        return EtradeGainsConnector(body, req.account_id, req.tax_year)
    if req.format == "etrade_csv":
        return EtradeCsvConnector(body, req.account_name)
    return PositionsCsvConnector(body, req.account_name, req.as_of)


def _queue_unresolved(
    conn: Connection, source: str, unresolved: list[tuple[Mention, Resolution]]
) -> list[UnresolvedOut]:
    out = []
    for mention, result in unresolved:
        ref = f"symbol:{mention.ticker}"
        enqueue(conn, source, ref, mention, result)
        review_id = conn.execute(
            text(
                "SELECT id FROM review_queue WHERE source = :s AND source_ref = :r "
                "AND status = 'pending'"
            ),
            {"s": source, "r": ref},
        ).scalar_one_or_none()
        out.append(
            UnresolvedOut(
                symbol=mention.ticker or "?",
                review_id=review_id,
                method=result.method,
                candidates=[
                    {"entity_id": str(c.entity_id), "name": c.name, "score": str(c.score)}
                    for c in result.candidates
                ],
            )
        )
    return out


@router.post("/import/holdings", response_model=ImportResponse)
async def import_holdings(
    req: ImportRequest,
    conn: Annotated[Connection, Depends(get_write_conn)],
    store: Annotated[RawStore, Depends(get_raw_store)],
) -> ImportResponse:
    connector = _connector(req)
    savepoint = conn.begin_nested()  # the import is all or nothing inside the request
    try:
        await connector.run(conn, store)
        savepoint.commit()
    except ValueError as e:
        savepoint.rollback()
        if not isinstance(connector, EtradeGainsConnector) and connector.unresolved:
            unresolved = _queue_unresolved(conn, connector.name, connector.unresolved)
            names = ", ".join(u.symbol for u in unresolved)
            return ImportResponse(
                status="unresolved",
                message=f"Nothing imported: {names} could not be matched to a company or fund. "
                "Pick the right one below, then import again.",
                unresolved=unresolved,
            )
        return ImportResponse(status="invalid", message=str(e))

    doc_id = int(
        conn.execute(
            text("SELECT id FROM document WHERE source = :s AND source_id = :i"),
            {"s": connector.name, "i": connector.source_id},
        ).scalar_one()
    )
    if isinstance(connector, EtradeGainsConnector):
        assert connector.imported is not None
        gains = connector.imported
        realized = sum((lot.gain for lot in gains.lots), Decimal(0))
        return ImportResponse(
            status="imported",
            message=f"Imported {len(gains.lots)} sales from {connector.tax_year} into "
            f"'{connector.account_name}'.",
            import_id=doc_id,
            account_name=connector.account_name,
            realized_lots=len(gains.lots),
            realized_gain=realized,
        )
    attribution.invalidate_snapshot()

    total: Decimal | None
    priced: dict[str, datetime]
    if isinstance(connector, EtradeCsvConnector):
        assert connector.imported is not None
        export = connector.imported
        positions, total, priced = len(export.positions), export.total_value, {}
        as_of, account, cash = export.generated_at, export.account_name, export.cash
    else:
        assert connector.imported is not None
        rows = connector.imported
        positions, total, priced = len(rows.rows), None, connector.priced_at
        as_of, account, cash = rows.as_of, rows.account_name, rows.cash
    job = runner.start(doc_id).out() if req.run_pipeline else None
    return ImportResponse(
        status="imported",
        message=f"Imported {positions} positions and cash into '{account}'.",
        import_id=doc_id,
        account_name=account,
        as_of=as_of,
        positions=positions,
        cash=cash,
        total_value=total,
        priced_from_closes=priced,
        unresolved=[],
        pipeline=job,
    )


@router.get("/accounts", response_model=list[AccountChoiceOut])
def accounts(conn: Annotated[Connection, Depends(get_conn)]) -> list[AccountChoiceOut]:
    """The accounts that count now, to pick which one an import belongs to."""
    rows = conn.execute(
        text("SELECT id, broker, name FROM account WHERE retired_at IS NULL ORDER BY name")
    ).all()
    return [AccountChoiceOut(account_id=r.id, broker=r.broker, name=r.name) for r in rows]


@router.get("/import/{import_id}", response_model=JobOut)
def import_status(import_id: int) -> JobOut:
    job = runner.get(import_id)
    if job is None:
        raise HTTPException(
            404, "no pipeline run for that import (runs are not kept across restarts)"
        )
    return job.out()


@router.get("/import", response_model=JobOut | None)
def latest_import() -> JobOut | None:
    """The newest run, so the Import page can show progress after a reload."""
    job = runner.latest()
    return job.out() if job else None


@router.post("/import/{import_id}/rerun", response_model=JobOut)
def rerun_import(import_id: int) -> JobOut:
    """Start the follow-up runs again (every step is idempotent)."""
    return runner.start(import_id).out()
