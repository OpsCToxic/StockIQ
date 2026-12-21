"""Review queue over HTTP: the same decisions as `python -m stockpad.entities.review`.

These are the API's only writes. A decision becomes curated aliases (`source = 'review'`), so it
changes how the next parse of a fund filing links companies; it does not rewrite edges already in
the graph. There is no login, so keep the API on localhost (or behind Tailscale or an auth proxy).
Bodies are JSON, which a web page on another site cannot send without a CORS preflight that this
app does not grant.
"""

from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.portfolio import get_conn
from stockpad.core.db import get_engine
from stockpad.entities import review

router = APIRouter()


class CandidateOut(BaseModel):
    entity_id: int
    name: str
    score: str
    via: str


class ReviewItemOut(BaseModel):
    id: int
    source_ref: str
    mention: dict[str, Any]
    method: str
    confidence: str
    proposed_entity_id: int | None
    proposed: str | None
    candidates: list[CandidateOut]


class ReviewQueueResponse(BaseModel):
    pending_total: int
    items: list[ReviewItemOut]


class EntityHit(BaseModel):
    entity_id: int
    name: str
    cik: str | None
    similarity: float


class Decision(BaseModel):
    entity_id: int


def get_write_conn() -> Iterator[Connection]:
    """One transaction per request, committed when the handler returns. Tests override this."""
    with get_engine().begin() as conn:
        yield conn


@router.get("/review", response_model=ReviewQueueResponse)
def list_review(
    conn: Annotated[Connection, Depends(get_conn)],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> ReviewQueueResponse:
    total = conn.execute(
        text("SELECT count(*) FROM review_queue WHERE status = 'pending'")
    ).scalar_one()
    items = [
        ReviewItemOut(
            id=r["id"],
            source_ref=r["source_ref"],
            mention=r["mention"],
            method=r["method"],
            confidence=str(r["confidence"]),
            proposed_entity_id=r["proposed_entity_id"],
            proposed=r["proposed"],
            candidates=[CandidateOut(**c) for c in r["candidates"]],
        )
        for r in review.pending(conn, limit)
    ]
    return ReviewQueueResponse(pending_total=total, items=items)


@router.get("/review/search", response_model=list[EntityHit])
def search_entities(
    conn: Annotated[Connection, Depends(get_conn)],
    q: Annotated[str, Query(min_length=2, max_length=100)],
) -> list[EntityHit]:
    return [
        EntityHit(entity_id=i, name=name, cik=cik, similarity=sim)
        for i, name, cik, sim in review.search(conn, q)
    ]


@router.post("/review/{queue_id}/accept", status_code=204)
def accept_item(
    queue_id: int, body: Decision, conn: Annotated[Connection, Depends(get_write_conn)]
) -> None:
    try:
        review.accept(conn, queue_id, body.entity_id)
    except ValueError as exc:
        raise HTTPException(409 if "already" in str(exc) else 404, str(exc)) from exc


@router.post("/review/{queue_id}/reject", status_code=204)
def reject_item(queue_id: int, conn: Annotated[Connection, Depends(get_write_conn)]) -> None:
    try:
        review.reject(conn, queue_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
