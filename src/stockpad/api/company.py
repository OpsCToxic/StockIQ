"""One company at a glance: `GET /companies/{id}`, the company sheet that opens from any ticker.

A light version of ADR 0012's Entity page (Phase 6), built early at Cameron's request (2026-12-20):
the latest close and about 30 trading days of closes, how your portfolio reaches it (each holding's
share, including swaps), its Reddit buzz over the latest week of data, its news of the last 14
days, its latest filings and its expected earnings. Everything is read from what is already
stored; nothing is fetched. Read-only, display only.

Where a 15-minute-delayed minute bar is newer than the newest close (your holdings and the ticker
tape's watchlist, ADR 0022), `latest` carries it, so the sheet shows the price Home and the tape do.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.attribution import get_snapshot
from stockpad.api.filings import FORM_LABELS
from stockpad.api.holdings import DELAYED_MINUTES, Latest
from stockpad.api.market import latest_prices
from stockpad.api.portfolio import get_conn
from stockpad.api.quotes import recent_closes
from stockpad.api.social import PriceOut, TrendingOut, current_tickers, price_out, trending_out
from stockpad.connectors.sec_filings.connector import ITEM_LABELS
from stockpad.entities.resolver import ACCEPT
from stockpad.graph.exposure import material_companies
from stockpad.modules.news.sentiment import tones
from stockpad.modules.sentiment.social import MIN_POSTS, attention

router = APIRouter()
NY = ZoneInfo("America/New_York")
NEWS_DAYS = 14
NEWS_LIMIT = 15
FILINGS_LIMIT = 8
EARNINGS_DAYS = 120
BUZZ_WINDOW = timedelta(days=7)


class PathOut(BaseModel):
    holding: str  # the holding's ticker
    share: float  # of the portfolio, through this holding
    kind: str  # "direct" | "fund" | "swap"


class ExposureOut(BaseModel):
    share: float  # of the portfolio, funded value plus swaps
    direct: bool  # you own the stock itself
    paths: list[PathOut]  # largest first


class NewsOut(BaseModel):
    id: int
    headline: str
    url: str
    publisher: str | None
    known_at: datetime
    event_type: str | None
    tone: str | None  # FinBERT's label toward this company


class CompanyFilingOut(BaseModel):
    form: str
    form_label: str
    item_labels: list[str]
    known_at: datetime
    url: str


class EarningsOut(BaseModel):
    date: date
    time: str | None  # "pre-market" | "post-market" | None
    eps_estimate: float | None


class LatestOut(BaseModel):
    """A minute bar newer than the newest daily close: the price Home and the tape show."""

    price: float
    at: datetime  # the minute bar's end: when that price was current
    change_return: float | None  # since the last close before it
    since: date | None  # that close's New York date
    provisional: bool  # that close is the session's last minute; the official one comes overnight
    delayed_minutes: int  # how far behind a minute-bar price can be


class CompanyResponse(BaseModel):
    company_id: int
    name: str
    ticker: str | None
    kind: str  # the entity type: company or fund
    price: PriceOut | None
    latest: LatestOut | None  # None when the newest price known is the close in `price`
    exposure: ExposureOut | None  # None when your portfolio does not reach it
    buzz: TrendingOut | None  # None under MIN_POSTS posts in the latest week of Reddit data
    buzz_through: datetime | None  # where the Reddit data ends
    news: list[NewsOut]
    filings: list[CompanyFilingOut]
    earnings: list[EarningsOut]  # expected by Alpha Vantage, not announced by the company


def _exposure(company_id: int, ticker: str | None) -> ExposureOut | None:
    try:
        x = get_snapshot().exposure
    except HTTPException:
        return None
    total = float(x.total_value) or 1.0
    reached = material_companies(x, 0.0).get(company_id)
    by_path: dict[tuple[str, str], float] = defaultdict(float)
    for p in x.paths:
        if p.company_id == company_id:
            by_path[(p.holding, p.kind)] += float(p.value) / total
    held = x.holding_value.get(company_id)
    if held is not None and not any(kind == "direct" for _, kind in by_path):
        # A fund you hold (some are not looked through at all): what the holding is worth.
        by_path[(ticker or str(company_id), "direct")] = float(held) / total
    if reached is None and not by_path:
        return None
    return ExposureOut(
        share=round(reached.share if reached else sum(by_path.values()), 5),
        direct=any(kind == "direct" for _, kind in by_path),
        paths=[
            PathOut(holding=h, share=round(v, 5), kind=k)
            for (h, k), v in sorted(by_path.items(), key=lambda kv: -kv[1])
        ],
    )


def _news(conn: Connection, company_id: int, now: datetime) -> list[NewsOut]:
    rows = conn.execute(
        text(
            """
            SELECT d.id, d.title, d.url, d.publisher, m.known_at, m.event_type
            FROM document_entity de
            JOIN document d ON d.id = de.doc_id
            JOIN news_meta m ON m.doc_id = de.doc_id
            WHERE de.entity_id = :e AND de.confidence >= :accept
              AND m.known_at <= :t AND m.known_at > :since
            ORDER BY m.known_at DESC, d.id DESC
            LIMIT :n
            """
        ),
        {
            "e": company_id,
            "accept": ACCEPT,
            "t": now,
            "since": now - timedelta(days=NEWS_DAYS),
            "n": NEWS_LIMIT,
        },
    ).all()
    tone_of = tones(conn, [(int(r.id), company_id) for r in rows])
    out = []
    for r in rows:
        tone = tone_of.get((int(r.id), company_id))
        out.append(
            NewsOut(
                id=r.id,
                headline=r.title or "",
                url=r.url or "",
                publisher=r.publisher,
                known_at=r.known_at,
                event_type=r.event_type,
                tone=tone.label if tone else None,
            )
        )
    return out


def _filings(conn: Connection, company_id: int, now: datetime) -> list[CompanyFilingOut]:
    rows = conn.execute(
        text(
            """
            SELECT form, items, known_at, url FROM filing
            WHERE entity_id = :e AND known_at <= :t
            ORDER BY known_at DESC, id DESC LIMIT :n
            """
        ),
        {"e": company_id, "t": now, "n": FILINGS_LIMIT},
    ).all()
    return [
        CompanyFilingOut(
            form=r.form,
            form_label=FORM_LABELS.get(r.form, r.form),
            item_labels=[f"{i} {ITEM_LABELS.get(i, 'other')}" for i in (r.items or [])],
            known_at=r.known_at,
            url=r.url,
        )
        for r in rows
    ]


def _earnings(conn: Connection, company_id: int, now: datetime) -> list[EarningsOut]:
    today = now.astimezone(NY).date()
    rows = conn.execute(
        text(
            """
            SELECT scheduled_date, scheduled_time, detail FROM calendar_event
            WHERE entity_id = :e AND kind = 'earnings' AND known_at <= :t
              AND scheduled_date >= :d AND scheduled_date <= :until
            ORDER BY scheduled_date
            """
        ),
        {"e": company_id, "t": now, "d": today, "until": today + timedelta(days=EARNINGS_DAYS)},
    ).all()
    out = []
    for r in rows:
        eps = (r.detail or {}).get("eps_estimate")
        out.append(
            EarningsOut(
                date=r.scheduled_date,
                time=r.scheduled_time,
                eps_estimate=float(eps) if eps is not None else None,
            )
        )
    return out


def _latest_out(latest: Latest | None) -> LatestOut | None:
    if latest is None or not latest.delayed:
        return None  # the newest price is a daily close, already in `price`
    change = float(latest.price / latest.prev_close - 1) if latest.prev_close else None
    return LatestOut(
        price=float(latest.price),
        at=latest.at,
        change_return=None if change is None else round(change, 5),
        since=latest.since,
        provisional=latest.provisional,
        delayed_minutes=DELAYED_MINUTES,
    )


@router.get("/companies/{company_id}", response_model=CompanyResponse)
def company(company_id: int, conn: Annotated[Connection, Depends(get_conn)]) -> CompanyResponse:
    row = conn.execute(
        text("SELECT id, name, type FROM entity WHERE id = :e"), {"e": company_id}
    ).one_or_none()
    if row is None:
        raise HTTPException(404, f"no company {company_id}")
    now = datetime.now(UTC)
    ticker = current_tickers(conn, [company_id]).get(company_id)
    prefer = {company_id: ticker} if ticker else None
    quote = recent_closes(conn, [company_id], now, prefer=prefer).get(company_id)
    # The same ticker as the closes, so the latest price continues that series.
    priced = quote.ticker if quote else ticker
    latest = latest_prices(conn, {priced: company_id}, now).get(priced) if priced else None
    exposure = _exposure(company_id, ticker)
    through, found = attention(conn, now, [company_id], BUZZ_WINDOW)
    a = found.get(company_id)
    buzz = None
    if a is not None and a.posts >= MIN_POSTS:  # under that, nothing is shown (invariant 5)
        buzz = trending_out(a, ticker, None, bool(exposure and exposure.direct), quote)
        if exposure is not None:
            buzz.share = exposure.share
            buzz.via = sorted({p.holding for p in exposure.paths})
    return CompanyResponse(
        company_id=company_id,
        name=row.name,
        ticker=ticker,
        kind=row.type,
        price=price_out(quote),
        latest=_latest_out(latest),
        exposure=exposure,
        buzz=buzz,
        buzz_through=through,
        news=_news(conn, company_id, now),
        filings=_filings(conn, company_id, now),
        earnings=_earnings(conn, company_id, now),
    )
