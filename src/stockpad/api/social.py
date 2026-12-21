"""What Reddit is talking about (ADR 0024): `GET /social/trending`, Home's "What's popping" card.

Every company the subreddits discuss, held or not, in the latest day or week of data: posts and
authors, against the company's own average over the 30 days before (in periods of the same
length), FinBERT's tone, the subreddits the posts came from, and the top posts. The companies you
reach (directly, inside a fund, or through a fund's swaps) carry your share and the holdings that
reach them; `direct` marks the ones you own as a stock yourself, which Home calls "Yours".

Nothing is listed under MIN_POSTS posts, a company under FEW_POSTS is greyed by the page, and tone
is shown only from MIN_TONE labelled posts (invariant 5). `data_through` is where the data ends:
the archive runs behind Reddit, so that is not now. Tone is a model's reading, not checked by
hand, not a forecast. Read-only.
"""

import datetime as dt
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.attribution import get_snapshot
from stockpad.api.portfolio import get_conn
from stockpad.api.quotes import Quote, recent_closes
from stockpad.graph.exposure import MaterialCompany, material_companies
from stockpad.modules.sentiment.social import (
    BASELINE_DAYS,
    FEW_POSTS,
    MIN_POSTS,
    MIN_TONE,
    WINDOW,
    Attention,
    attention,
    company_posts,
    trending_ids,
)

router = APIRouter()
WINDOWS = {"day": WINDOW, "week": timedelta(days=7)}


class SocialPostOut(BaseModel):
    title: str
    subreddit: str
    url: str
    score: int | None
    created_at: datetime
    tone: str | None  # FinBERT's label for this post and company


class PriceOut(BaseModel):
    """The newest daily close known and the change from the one before (display only)."""

    ticker: str
    date: dt.date
    close: float
    day_return: float | None
    closes: list[float]  # about 30 trading days, oldest first, split-adjusted
    closes_from: dt.date  # the date of the first of them


class TrendingOut(BaseModel):
    company_id: int
    name: str
    ticker: str | None  # the current exchange ticker, when there is one
    posts: int  # in the window
    authors: int
    usual: float  # posts per window-length period over the baseline
    ratio: float | None  # posts / usual; None when there were no posts before ("new")
    baseline_days: int
    tone: dict[str, int]  # positive, negative, neutral among labelled posts
    tone_shown: bool  # at least MIN_TONE labelled posts
    subreddits: dict[str, int]  # posts in the window, by subreddit, most first
    share: float | None  # of your portfolio, when you reach it; None when you do not
    via: list[str]  # the holdings that reach it
    direct: bool  # you own the stock itself, not only through a fund
    top: list[SocialPostOut]
    series: list[int]  # posts per day over the latest 30 days of data, oldest first
    price: PriceOut | None  # None when no close is stored for it


class TrendingResponse(BaseModel):
    data_through: datetime | None
    window: str  # "day" or "week"
    window_hours: int
    baseline_days: int
    min_posts: int
    few_posts: int  # under this, a row is shown greyed: too few posts to read much into
    min_tone: int
    items: list[TrendingOut]


def current_tickers(conn: Connection, ids: list[int]) -> dict[int, str]:
    """One current ticker per company: the shortest, so a share class suffix loses to the base."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ON (entity_id) entity_id, alias FROM entity_alias
            WHERE entity_id = ANY(:ids) AND kind = 'ticker' AND valid_to IS NULL
            ORDER BY entity_id, length(alias), alias
            """
        ),
        {"ids": ids},
    ).all()
    return {int(r.entity_id): r.alias for r in rows}


def _held() -> tuple[dict[int, MaterialCompany], set[int]]:
    """The companies you reach, however small, and the ones you own directly; nothing when no
    holdings are imported yet."""
    try:
        x = get_snapshot().exposure
    except HTTPException:
        return {}, set()
    direct = {p.company_id for p in x.paths if p.kind == "direct"}
    return material_companies(x, 0.0), direct


@router.get("/social/trending", response_model=TrendingResponse)
def social_trending(
    conn: Annotated[Connection, Depends(get_conn)],
    window: Annotated[Literal["day", "week"], Query()] = "week",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TrendingResponse:
    span = WINDOWS[window]
    now = datetime.now(UTC)
    ids = trending_ids(conn, now, span, limit)
    end, found = attention(conn, now, ids, span)
    tickers = current_tickers(conn, ids)
    held, direct = _held()
    quotes = recent_closes(conn, ids, now, prefer=tickers)
    items = [
        trending_out(found[cid], tickers.get(cid), held.get(cid), cid in direct, quotes.get(cid))
        for cid in ids  # most posts first
        if cid in found
    ]
    return TrendingResponse(
        data_through=end,
        window=window,
        window_hours=int(span.total_seconds() // 3600),
        baseline_days=BASELINE_DAYS,
        min_posts=MIN_POSTS,
        few_posts=FEW_POSTS,
        min_tone=MIN_TONE,
        items=items,
    )


def price_out(q: Quote | None) -> PriceOut | None:
    if q is None or not q.closes:
        return None
    day, close = q.last
    r = q.day_return
    return PriceOut(
        ticker=q.ticker,
        date=day,
        close=round(close, 4),
        day_return=None if r is None else round(r, 5),
        closes=[round(c, 4) for _, c in q.closes],
        closes_from=q.closes[0][0],
    )


def trending_out(
    a: Attention,
    ticker: str | None,
    mine: MaterialCompany | None,
    direct: bool,
    quote: Quote | None,
) -> TrendingOut:
    return TrendingOut(
        company_id=a.entity_id,
        name=a.name,
        ticker=ticker,
        posts=a.posts,
        authors=a.authors,
        usual=round(a.usual, 2),
        ratio=round(a.ratio, 2) if a.ratio is not None else None,
        baseline_days=a.baseline_days,
        tone=a.tone,
        tone_shown=a.labelled >= MIN_TONE,
        subreddits=a.subreddits,
        share=round(mine.share, 5) if mine else None,
        via=list(mine.via) if mine else [],
        direct=direct,
        top=[
            SocialPostOut(
                title=p.title,
                subreddit=p.subreddit,
                url=p.url,
                score=p.score,
                created_at=p.created_at,
                tone=p.tone,
            )
            for p in a.top
        ],
        series=a.series,
        price=price_out(quote),
    )


# ---- one company's posts, for the company sheet's Buzz tab ------------------------------------


class PostsResponse(BaseModel):
    data_through: datetime | None  # where the data ends; the week is the 7 days before it
    total: int  # every post about the company in that week, whatever the tone filter
    tone: dict[str, int]  # FinBERT labels among them: positive, negative, neutral
    posts: list[SocialPostOut]  # newest first
    next_cursor: str | None  # pass back as `cursor` for the next page; None on the last


def _cursor(raw: str | None) -> tuple[datetime, int] | None:
    if raw is None:
        return None
    try:
        at, doc = raw.rsplit("~", 1)
        return datetime.fromisoformat(at), int(doc)
    except ValueError as bad:
        raise HTTPException(400, "cursor is not one this endpoint gave out") from bad


@router.get("/social/posts", response_model=PostsResponse)
def social_posts(
    conn: Annotated[Connection, Depends(get_conn)],
    company: int,
    tone: Annotated[Literal["positive", "negative", "neutral"] | None, Query()] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> PostsResponse:
    """Every Reddit post about one company in the latest week of data, newest first, a page at a
    time (Cameron 2026-12-21: the sheet showed only the three top-scored). Ordered by time because
    scores are as first fetched; `tone` keeps one FinBERT label (unverified, not a forecast)."""
    page = company_posts(
        conn, datetime.now(UTC), company, WINDOWS["week"], tone, limit, _cursor(cursor)
    )
    return PostsResponse(
        data_through=page.end,
        total=page.total,
        tone=page.tone,
        posts=[
            SocialPostOut(
                title=p.title,
                subreddit=p.subreddit,
                url=p.url,
                score=p.score,
                created_at=p.created_at,
                tone=p.tone,
            )
            for p in page.posts
        ],
        next_cursor=f"{page.next_before[0].isoformat()}~{page.next_before[1]}"
        if page.next_before
        else None,
    )
