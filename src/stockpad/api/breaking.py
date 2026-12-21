"""Explore's market-wide endpoints (ADR 0027): breaking news and looking up any company.

`GET /news/breaking?since=&limit=&cursor=&sector=` gives the newest stories about any sizeable
company, held or not, one per event, in one sector or all (`modules/news/breaking.py`), paged by
cursor like `/feed`:
the cursor pins the first page's window, so stories arriving meanwhile reach the first page on
its next fetch and never shift later pages. A story about a company you reach carries your share.

`GET /search?q=` finds companies and funds by ticker or name, for the company sheet.
Read-only, no login.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.attribution import ToneOut, get_snapshot
from stockpad.api.cursor import decode_cursor, encode_cursor
from stockpad.api.portfolio import get_conn
from stockpad.api.social import current_tickers
from stockpad.entities.names import normalize_name
from stockpad.graph.exposure import MaterialCompany, material_companies
from stockpad.modules.news.breaking import OTHER, SECTOR_KEYS, SECTORS, breaking_stories
from stockpad.modules.news.sentiment import tones

router = APIRouter()
BREAKING_DEFAULT_HOURS = 24
BREAKING_MAX_LIMIT = 100
SEARCH_MAX = 20


class BreakingItemOut(BaseModel):
    id: int
    headline: str
    summary: str | None
    publisher: str | None
    url: str
    known_at: datetime
    company_id: int
    company: str
    ticker: str | None
    sector: str  # the sector key (tech, healthcare, ...), from its SEC industry
    industry: str  # the SEC industry itself, e.g. "Semiconductors & Related Devices"
    event_type: str | None
    your_share: Decimal | None  # of your portfolio, when you reach the company at all
    your_via: list[str]  # the holdings you reach it through (VOO), empty when you do not
    tone: ToneOut | None = None


class SectorOut(BaseModel):
    key: str
    label: str


class BreakingResponse(BaseModel):
    as_of: datetime  # the window's end; every page of one listing shares it
    since: datetime
    sector: str | None  # the sector shown, or None for all
    sectors: list[SectorOut]  # every sector it can be filtered to, in display order
    total: int  # stories in the window, across all pages
    items: list[BreakingItemOut]
    next_cursor: str | None = None


class SearchHit(BaseModel):
    id: int
    name: str
    ticker: str | None
    kind: str  # "company" or "fund"
    yours: bool  # you hold it yourself (a stock or a fund), not only through a fund


def _yours() -> tuple[dict[int, MaterialCompany], set[int]]:
    """The companies you reach (however small), and what you hold yourself: your stocks and funds
    (VOO, TSLL), not the companies only inside them, as What's popping marks "Yours" (Cameron
    2026-12-20). Nothing when no holdings are imported yet."""
    try:
        x = get_snapshot().exposure
    except HTTPException:
        return {}, set()
    reached = material_companies(x, 0.0)
    return reached, {p.holding_id for p in x.paths}


@router.get("/news/breaking", response_model=BreakingResponse)
def breaking(
    conn: Annotated[Connection, Depends(get_conn)],
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=BREAKING_MAX_LIMIT)] = 50,
    cursor: str | None = None,
    sector: str | None = None,
) -> BreakingResponse:
    """The newest stories about companies trading at least $50M a day, held or not; with
    `sector`, only that sector (one of the `sectors` the response lists)."""
    if sector is not None and sector not in SECTOR_KEYS:
        raise HTTPException(422, f"unknown sector {sector}; sectors are {', '.join(SECTOR_KEYS)}")
    after = None
    if cursor is not None:
        fields = decode_cursor(cursor)
        if fields.get("kind") != "breaking" or fields.get("sector") != sector:
            raise HTTPException(400, "this cursor belongs to another listing or sector")
        try:
            start = datetime.fromisoformat(fields["since"])
            now = datetime.fromisoformat(fields["as_of"])
            after = (datetime.fromisoformat(fields["published_at"]), int(fields["id"]))
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(400, "unreadable cursor; start again without one") from e
    else:
        now = datetime.now(UTC)
        start = since or now - timedelta(hours=BREAKING_DEFAULT_HOURS)
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
    stories, total = breaking_stories(conn, start, now, after, limit + 1, sector)
    shown = stories[:limit]
    reached, _ = _yours()
    tickers = current_tickers(conn, sorted({s.entity_id for s in shown}))
    tone_of = tones(conn, [(s.article_id, s.entity_id) for s in shown])
    items = []
    for s in shown:
        tone = tone_of.get((s.article_id, s.entity_id))
        mine = reached.get(s.entity_id)
        items.append(
            BreakingItemOut(
                id=s.article_id,
                headline=s.headline,
                summary=s.summary,
                publisher=s.publisher,
                url=s.url,
                known_at=s.published_at,
                company_id=s.entity_id,
                company=s.company,
                ticker=tickers.get(s.entity_id),
                sector=s.sector,
                industry=s.industry,
                event_type=s.event_type,
                your_share=Decimal(str(round(mine.share, 6))) if mine else None,
                your_via=list(mine.via) if mine else [],
                tone=None
                if tone is None
                else ToneOut(
                    label=tone.label,
                    score=Decimal(str(round(tone.score, 6))),
                    model=tone.version,
                    vendor_label=tone.vendor_label,
                    vendor_reasoning=tone.vendor_reasoning,
                    vendor_hindsight=tone.vendor_hindsight,
                ),
            )
        )
    next_cursor = (
        encode_cursor(
            {
                "kind": "breaking",
                "sector": sector,
                "since": start.isoformat(),
                "as_of": now.isoformat(),
                "published_at": shown[-1].published_at.isoformat(),
                "id": shown[-1].article_id,
            }
        )
        if len(stories) > limit
        else None
    )
    return BreakingResponse(
        as_of=now,
        since=start,
        sector=sector,
        sectors=[SectorOut(key=k, label=label) for k, label, _ in SECTORS]
        + [SectorOut(key=OTHER[0], label=OTHER[1])],
        total=total,
        items=items,
        next_cursor=next_cursor,
    )


@router.get("/search", response_model=list[SearchHit])
def search(
    conn: Annotated[Connection, Depends(get_conn)],
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=SEARCH_MAX)] = 8,
) -> list[SearchHit]:
    """Companies and funds by ticker or name: an exact ticker first, then tickers that start
    with it, then names that contain it, then names that look like it; the most traded first
    among equals."""
    query = q.strip()
    rows = conn.execute(
        text(
            """
            WITH scored AS (
                SELECT a.entity_id, CASE WHEN a.alias = upper(:q) THEN 3.0 ELSE 2.0 END AS score
                FROM entity_alias a
                WHERE a.kind = 'ticker' AND a.valid_to IS NULL
                  AND a.alias LIKE upper(:q) || '%' AND length(:q) <= 6
                UNION ALL
                SELECT e.id, 1.0 FROM entity e
                WHERE e.name ILIKE '%' || :q || '%' AND length(:q) >= 2
                UNION ALL
                SELECT a.entity_id, similarity(a.alias, :norm) FROM entity_alias a
                WHERE a.kind = 'name' AND a.valid_to IS NULL AND a.alias % :norm
            )
            , candidates AS (
                SELECT e.id, e.name, e.type, max(s.score) AS score
                FROM scored s JOIN entity e ON e.id = s.entity_id
                WHERE e.type IN ('company', 'fund')
                GROUP BY e.id, e.name, e.type
                ORDER BY score DESC
                LIMIT 200
            )
            -- Among equal matches the most traded first: "tsl" finds Tesla before TSLG.
            SELECT c.*, (
                SELECT avg(p.c * p.v) FROM price_bar_valid p
                WHERE p.security_id = c.id AND p.ts > :recent
            ) AS traded
            FROM candidates c
            ORDER BY c.score DESC, traded DESC NULLS LAST, length(c.name), c.name
            LIMIT :k
            """
        ),
        {
            "q": query,
            "norm": normalize_name(query),
            "k": limit,
            "recent": datetime.now(UTC) - timedelta(days=30),
        },
    ).all()
    _, yours = _yours()
    tickers = current_tickers(conn, [int(r.id) for r in rows])
    return [
        SearchHit(
            id=int(r.id),
            name=r.name,
            ticker=tickers.get(int(r.id)),
            kind=r.type,
            yours=int(r.id) in yours,
        )
        for r in rows
    ]
