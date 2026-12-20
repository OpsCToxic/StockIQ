"""Reddit attention and tone for what you own (ADR 0024): `GET /portfolio/social`.

For the companies at least 0.1% of the portfolio (funded or through swaps): posts about each in the
latest 24 hours of data against its own 30-day average, FinBERT's tone, and the top posts. Two
views of it on Home:

- `companies`: the most-discussed of your companies, for the social card;
- `chips`: per holding, the company it reaches that has the most posts, for a chip on its row.

Nothing is listed under MIN_POSTS posts, and tone is shown only from MIN_TONE labelled posts
(invariant 5). `data_through` is where the data ends: the archive runs behind Reddit, so that is
not now. Tone is a model's reading, not checked by hand, not a forecast. Read-only.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import Connection

from stockiq.api.attribution import Snapshot, get_snapshot
from stockiq.api.portfolio import get_conn
from stockiq.graph.exposure import material_companies
from stockiq.modules.sentiment.social import (
    BASELINE_DAYS,
    MIN_POSTS,
    MIN_TONE,
    WINDOW,
    Attention,
    attention,
)

router = APIRouter()
MIN_SHARE = 0.001  # companies from 0.1% of the portfolio, as for the news feed
CARD_LIMIT = 6


class SocialPostOut(BaseModel):
    title: str
    subreddit: str
    url: str
    score: int | None
    created_at: datetime
    tone: str | None  # FinBERT's label for this post and company


class SocialCompanyOut(BaseModel):
    company_id: int
    name: str
    share: float  # of the portfolio
    via: list[str]  # the holdings that reach it
    posts: int  # in the latest 24 hours of data
    authors: int
    usual: float  # posts per 24 hours over the baseline
    ratio: float | None  # posts / usual
    z: float | None
    baseline_days: int
    tone: dict[str, int]  # positive, negative, neutral among labelled posts
    tone_shown: bool  # at least MIN_TONE labelled posts
    top: list[SocialPostOut]


class SocialChipOut(BaseModel):
    holding_id: int
    company_id: int
    company: str
    posts: int
    ratio: float | None
    tone: str | None  # the most common label, when tone_shown
    tone_shown: bool


class SocialResponse(BaseModel):
    data_through: datetime | None
    window_hours: int
    baseline_days: int
    min_posts: int
    min_tone: int
    companies: list[SocialCompanyOut]
    chips: list[SocialChipOut]


def _company(cid: int, a: Attention, share: float, via: tuple[str, ...]) -> SocialCompanyOut:
    return SocialCompanyOut(
        company_id=cid,
        name=a.name,
        share=share,
        via=list(via),
        posts=a.posts,
        authors=a.authors,
        usual=round(a.usual, 2),
        ratio=round(a.ratio, 2) if a.ratio is not None else None,
        z=round(a.z, 2) if a.z is not None else None,
        baseline_days=a.baseline_days,
        tone=a.tone,
        tone_shown=a.labelled >= MIN_TONE,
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
    )


def _leaning(a: Attention) -> str | None:
    if a.labelled < MIN_TONE:
        return None
    return max(a.tone, key=lambda k: a.tone[k])


@router.get("/portfolio/social", response_model=SocialResponse)
def portfolio_social(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_conn)],
) -> SocialResponse:
    x = snapshot.exposure
    companies = material_companies(x, MIN_SHARE)
    end, found = attention(conn, datetime.now(UTC), list(companies))
    discussed = {cid: a for cid, a in found.items() if a.posts >= MIN_POSTS}
    ranked = sorted(discussed.items(), key=lambda kv: (kv[1].posts, kv[1].ratio or 0), reverse=True)
    reached: dict[int, set[int]] = {}
    for path in x.paths:
        reached.setdefault(path.holding_id, set()).add(path.company_id)
    chips = []
    for holding_id, ids in reached.items():
        candidates = [(cid, discussed[cid]) for cid in ids if cid in discussed]
        if not candidates:
            continue
        cid, a = max(candidates, key=lambda kv: kv[1].posts)
        chips.append(
            SocialChipOut(
                holding_id=holding_id,
                company_id=cid,
                company=a.name,
                posts=a.posts,
                ratio=round(a.ratio, 2) if a.ratio is not None else None,
                tone=_leaning(a),
                tone_shown=a.labelled >= MIN_TONE,
            )
        )
    return SocialResponse(
        data_through=end,
        window_hours=int(WINDOW.total_seconds() // 3600),
        baseline_days=BASELINE_DAYS,
        min_posts=MIN_POSTS,
        min_tone=MIN_TONE,
        companies=[
            _company(cid, a, companies[cid].share, companies[cid].via)
            for cid, a in ranked[:CARD_LIMIT]
        ],
        chips=chips,
    )
