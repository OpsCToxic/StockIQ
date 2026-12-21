"""What's coming (ADR 0025): `GET /portfolio/upcoming?days=`.

The next `days` days (default 30): expected earnings of the companies at least 1% of the
portfolio (funded or through swaps), and the market-wide dates: FOMC decisions, CPI, the jobs
report, PPI, GDP, PCE, retail sales and the rest, plus dates that follow rules (options expiry,
market holidays, jobless claims, ISM surveys). Also yours (Cameron 2026-12-20): declared dividends
of what you hold, with your amount, and the 10-K and 10-Q filings your companies are expected to
make (estimated from last year's). Each event carries a category (earnings, filing, dividend,
economy, market), whether it is about your holdings, and an importance: how widely the release
is watched, not a forecast of a move. Read-only.
"""

from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.attribution import Snapshot, get_snapshot
from stockpad.api.portfolio import get_conn
from stockpad.api.positions import snapshot_positions
from stockpad.graph.exposure import material_companies
from stockpad.modules.timeline.calendar import (
    Upcoming,
    by_rule,
    dividends,
    expected_filings,
    scheduled,
)

router = APIRouter()
MIN_SHARE = 0.01  # earnings of companies at least 1% of the portfolio
BIG_SHARE = 0.05  # and the ones at 5% or more count as high importance
HIGH = {"fomc", "cpi", "jobs"}
MEDIUM = {
    "ppi",
    "gdp",
    "pce",
    "retail_sales",
    "quad_witching",
    "market_holiday",
    "early_close",
    "dividend",
    "filing",
}
MARKET = {"opex", "quad_witching", "market_holiday", "early_close"}
YOURS = {"earnings", "filing", "dividend"}
SNAP_DAYS = 14  # an estimated filing this close to the company's earnings date moves onto it


def category(kind: str) -> str:
    """earnings | filing | dividend | market (closures, expiries) | economy (releases, the Fed)."""
    if kind in YOURS:
        return kind
    return "market" if kind in MARKET else "economy"


class UpcomingOut(BaseModel):
    date: str  # YYYY-MM-DD, New York
    time: str | None  # "08:30 ET", "pre-market", "post-market"
    kind: str
    title: str
    importance: str  # high | medium | low
    company_id: int | None = None  # for earnings: opens the company sheet
    company: str | None = None
    company_share: float | None = None  # of the portfolio, for earnings
    via: list[str] = []
    ticker: str | None = None
    by_rule: bool  # computed from a rule, not read from a published schedule
    confirmed: bool  # on the agency's published schedule; earnings dates are expectations
    eps_estimate: float | None = None
    url: str | None = None
    category: str  # earnings | filing | dividend | economy | market
    mine: bool  # about your holdings (earnings, filings, dividends)
    per_share: float | None = None  # dividends: cash per share
    your_amount: float | None = None  # dividends: per share x your shares
    pay_date: str | None = None  # dividends
    form: str | None = None  # filings: 10-K or 10-Q
    last_year: str | None = None  # filings: the same form's date a year earlier (the estimate)
    with_earnings: bool = False  # filings: moved onto the company's expected earnings date


class UpcomingResponse(BaseModel):
    as_of: datetime
    days: int
    events: list[UpcomingOut]
    earnings_source: bool  # an earnings calendar has been loaded at least once


def importance(u: Upcoming, share: float | None) -> str:
    if u.kind == "earnings":
        return "high" if (share or 0) >= BIG_SHARE else "medium"
    if u.kind in HIGH:
        return "high"
    return "medium" if u.kind in MEDIUM else "low"


def near_earnings(filings: list[Upcoming], found: list[Upcoming]) -> list[Upcoming]:
    """A company files its 10-Q or 10-K around its earnings: an estimated filing within
    SNAP_DAYS of that company's expected earnings date moves to that date."""
    reports: dict[int, list[date]] = {}
    for u in found:
        if u.kind == "earnings" and u.entity_id is not None:
            reports.setdefault(u.entity_id, []).append(u.day)
    out = []
    for f in filings:
        days = reports.get(f.entity_id or -1, [])
        near = min(days, key=lambda d: abs((d - f.day).days), default=None)
        if near is not None and abs((near - f.day).days) <= SNAP_DAYS:
            f = replace(f, day=near, detail={**f.detail, "with_earnings": True})
        out.append(f)
    return out


@router.get("/portfolio/upcoming", response_model=UpcomingResponse)
def portfolio_upcoming(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_conn)],
    days: Annotated[int, Query(ge=1, le=120)] = 30,
) -> UpcomingResponse:
    now = datetime.now(UTC)
    start = now.date()
    end = start + timedelta(days=days)
    companies = material_companies(snapshot.exposure, MIN_SHARE)
    positions = {p.security_id: p for p in snapshot_positions(conn, now)}
    shares = {sid: float(p.qty) for sid, p in positions.items()}
    # Earnings a little past the window too, so a filing estimate can move onto one there.
    wide = scheduled(conn, now, start, end + timedelta(days=SNAP_DAYS), list(companies))
    found = [u for u in wide if u.day <= end]
    filings = near_earnings(expected_filings(conn, now, start, end, list(companies)), wide)
    events = (
        found
        + by_rule(start, end)
        + dividends(conn, now, start, end, shares)
        + [f for f in filings if f.day <= end]
    )
    loaded = conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM calendar_event WHERE kind = 'earnings')")
    ).scalar_one()
    out = []
    seen: set[tuple[int, date]] = set()
    for u in sorted(events, key=lambda e: (e.day, e.time or "", e.kind, len(e.ticker or ""))):
        # One report per company and day: Alpha Vantage lists each share class (GOOG, GOOGL).
        if u.kind == "earnings" and u.entity_id is not None:
            if (u.entity_id, u.day) in seen:
                continue
            seen.add((u.entity_id, u.day))
        company = companies.get(u.entity_id) if u.entity_id is not None else None
        held = positions.get(u.entity_id) if u.entity_id is not None else None
        share = company.share if company else None
        detail = asdict(u)["detail"]
        name = company.name if company else held.name if held else None
        out.append(
            UpcomingOut(
                date=u.day.isoformat(),
                time=u.time,
                kind=u.kind,
                title=u.title,
                importance=importance(u, share),
                company_id=u.entity_id if company or held else None,
                company=name,
                company_share=share,
                via=list(company.via) if company else [],
                ticker=u.ticker,
                by_rule=u.by_rule,
                confirmed=u.confirmed,
                eps_estimate=detail.get("eps_estimate"),
                url=u.url,
                category=category(u.kind),
                mine=u.kind in YOURS,
                per_share=detail.get("per_share"),
                your_amount=detail.get("amount"),
                pay_date=detail.get("pay_date"),
                form=detail.get("form"),
                last_year=detail.get("last_year"),
                with_earnings=bool(detail.get("with_earnings")),
            )
        )
    return UpcomingResponse(as_of=now, days=days, events=out, earnings_source=bool(loaded))
