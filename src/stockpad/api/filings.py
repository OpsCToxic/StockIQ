"""The SEC filings of the companies you hold, directly or through a fund: `GET /filings`.

Only the list is stored (form, 8-K items, acceptance time and an EDGAR link); the text stays on
EDGAR. Without a holding, the companies that are at least 1% of your portfolio are covered, the same
set the explanations use. With `holding` (a ticker such as VOO), the companies that holding reaches
at 0.1% of the portfolio or more. Newest first, by acceptance time (when the filing became public).
Read-only, no login.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.attribution import Snapshot, companies_through, get_snapshot
from stockpad.api.portfolio import get_conn
from stockpad.connectors.sec_filings.connector import ITEM_LABELS

router = APIRouter()

DEFAULT_DAYS = 90
FORMS: dict[str, tuple[str, ...]] = {
    "annual": ("10-K", "10-K/A"),
    "quarterly": ("10-Q", "10-Q/A"),
    "current": ("8-K", "8-K/A"),
}
FORM_LABELS = {
    "10-K": "Annual report",
    "10-K/A": "Annual report, amended",
    "10-Q": "Quarterly report",
    "10-Q/A": "Quarterly report, amended",
    "8-K": "Current report",
    "8-K/A": "Current report, amended",
}


class FilingCompanyOut(BaseModel):
    id: int
    name: str
    share: Decimal  # of the whole portfolio, through the chosen holding (or all of them)
    via: list[str]


class FilingOut(BaseModel):
    id: int
    company_id: int
    company: str
    form: str
    form_label: str
    items: list[str]
    item_labels: list[str]
    report_date: date | None
    known_at: datetime
    url: str


class FilingsResponse(BaseModel):
    as_of: datetime
    since: datetime
    holding: str | None
    holdings: list[str]
    form: str
    companies: list[FilingCompanyOut]  # the companies covered, largest first
    total: int  # filings matching, before `limit`
    items: list[FilingOut]


LIST = text(
    """
    SELECT f.id, f.entity_id, e.name, f.form, f.items, f.report_date, f.known_at, f.url,
           count(*) OVER () AS total
    FROM filing f JOIN entity e ON e.id = f.entity_id
    WHERE f.entity_id = ANY(:ids) AND f.form = ANY(:forms)
      AND f.known_at >= :since AND f.known_at <= :now
    ORDER BY f.known_at DESC, f.id DESC
    LIMIT :limit
    """
)


@router.get("/filings", response_model=FilingsResponse)
def filings(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_conn)],
    holding: str | None = None,
    company: int | None = None,
    form: Literal["all", "annual", "quarterly", "current"] = "all",
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> FilingsResponse:
    """10-K, 10-Q and 8-K filings of the companies behind your holdings, newest first.

    `company` narrows to one of the covered companies (an entity id from `companies`).
    """
    now = datetime.now(UTC)
    start = since or now - timedelta(days=DEFAULT_DAYS)
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    holdings = sorted({h.ticker for h in snapshot.base.holdings})
    if holding is not None and holding not in holdings:
        raise HTTPException(404, f"no holding {holding}; holdings are {', '.join(holdings)}")
    covered = companies_through(snapshot, holding) if holding else snapshot.companies
    if company is not None and company not in covered:
        raise HTTPException(404, f"company {company} is not among the companies covered")
    ids = [company] if company is not None else list(covered)
    forms = [f for group in FORMS.values() for f in group] if form == "all" else list(FORMS[form])
    rows = conn.execute(
        LIST, {"ids": ids, "forms": forms, "since": start, "now": now, "limit": limit}
    ).all()
    ranked = sorted(covered.items(), key=lambda kv: kv[1].share, reverse=True)
    return FilingsResponse(
        as_of=now,
        since=start,
        holding=holding,
        holdings=holdings,
        form=form,
        companies=[
            FilingCompanyOut(
                id=cid, name=c.name, share=Decimal(str(round(c.share, 6))), via=list(c.via)
            )
            for cid, c in ranked
        ],
        total=rows[0].total if rows else 0,
        items=[
            FilingOut(
                id=r.id,
                company_id=r.entity_id,
                company=r.name,
                form=r.form,
                form_label=FORM_LABELS.get(r.form, r.form),
                items=list(r.items),
                item_labels=[f"{i} {ITEM_LABELS.get(i, 'other')}" for i in r.items],
                report_date=r.report_date,
                known_at=r.known_at,
                url=r.url,
            )
            for r in rows
        ],
    )
