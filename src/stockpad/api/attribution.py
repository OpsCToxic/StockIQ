"""Home page endpoints: why the portfolio moved, and the second-order news feed (ADR 0009).

`GET /portfolio/attribution` splits one day into market, size, value, momentum, baseline and the
part the factors do not explain, with the companies the unexplained part came through. It returns
an explanation only if one was already written (cached); it never calls the LLM. `POST
/portfolio/attribution/explain` is the one call that can: it writes the explanation, needs
`ANTHROPIC_API_KEY`, and caches the answer so it is never paid for twice.

Loading everything takes several seconds (prices for every company inside your funds), so one
snapshot is built and reused for ten minutes. Read-only apart from the cache write, no login: keep
the API on localhost or behind Tailscale or an auth proxy.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Connection

from stockpad.api.cursor import decode_cursor, encode_cursor
from stockpad.api.portfolio import get_conn
from stockpad.api.review import get_write_conn
from stockpad.connectors.sec_filing_text.connector import fetch_for_explanation
from stockpad.connectors.sec_filings.connector import ITEM_LABELS
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.llm import AnthropicExplainer
from stockpad.graph.exposure import Exposure, MaterialCompany, look_through, material_companies
from stockpad.modules.attribution.daily import (
    PARTS,
    AttributionData,
    DayAttribution,
    Unattributable,
    attribute_day,
    attribute_range,
    load_attribution_data,
)
from stockpad.modules.attribution.explain import (
    MIN_EXPOSURE,
    Evidence,
    Explanation,
    day_window,
    explain_day,
    filing_ids,
    split_sentences,
)
from stockpad.modules.attribution.loadings import WINDOW
from stockpad.modules.attribution.lookthrough import (
    LookThroughData,
    LookThroughDay,
    attribute_day_lookthrough,
    load_lookthrough_data,
)
from stockpad.modules.news.scoring import Story, score_stories
from stockpad.modules.news.sentiment import tones

router = APIRouter()
log = logging.getLogger("stockpad.api.attribution")

PART_LABELS = {
    "market": "Market",
    "size": "Size",
    "value": "Value",
    "momentum": "Momentum",
    "baseline": "Baseline",
    "specific": "Unexplained by the factors",
}
SNAPSHOT_TTL = 600.0  # seconds
LOOKBACK_DAYS = 365
FEED_DEFAULT_DAYS = 3
# In the feed, a company counts if it is at least this share of the portfolio (Cameron 2026-12-21).
# Unfiltered, 1%: a 10% move in a 0.2% company is about $5 on a $25,000 portfolio, and those long
# tails were 60% of the stories. Filtered to one holding, 0.1%, so a fund can still be looked into
# (VOO shows its larger companies, each well under 1%). So a filtered view can hold stories the
# unfiltered one leaves out. The Filings tab uses the same 1% without a holding.
FEED_MIN_SHARE = 0.01
HOLDING_MIN_SHARE = 0.001
# One page of the feed at most; the rest follows with `next_cursor`. 500 stories were 650 KB.
FEED_MAX_LIMIT = 100


# ---- the snapshot: everything attribution needs, built once and reused -------------------------


@dataclass
class Snapshot:
    built_at: float
    report_as_of: datetime
    base: AttributionData
    exposure: Exposure
    companies: dict[int, MaterialCompany]
    lookthrough: LookThroughData
    days: list[DayAttribution]
    _rolled: dict[date, LookThroughDay | None] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def rolled(self, day: date) -> LookThroughDay | None:
        with self._lock:
            if day not in self._rolled:
                result = attribute_day_lookthrough(self.lookthrough, day)
                self._rolled[day] = result if isinstance(result, LookThroughDay) else None
            return self._rolled[day]


def build_snapshot(conn: Connection, now: datetime) -> Snapshot | None:
    base = load_attribution_data(conn, now)
    if base is None:
        return None
    x = look_through(conn, now)
    newest = base.factors.index[-1]
    days = attribute_range(base, newest - timedelta(days=LOOKBACK_DAYS), newest)
    return Snapshot(
        built_at=time.monotonic(),
        report_as_of=now,
        base=base,
        exposure=x,
        companies=material_companies(x, MIN_EXPOSURE),
        lookthrough=load_lookthrough_data(conn, base, x),
        days=days,
    )


_cache: Snapshot | None = None
_cache_lock = threading.Lock()


def invalidate_snapshot() -> None:
    """Drop the cached snapshot (after an import changes the holdings)."""
    global _cache
    with _cache_lock:
        _cache = None


def get_snapshot() -> Snapshot:
    """The shared snapshot, rebuilt when it is older than ten minutes. Tests replace this."""
    global _cache
    with _cache_lock:
        if _cache is None or time.monotonic() - _cache.built_at > SNAPSHOT_TTL:
            with get_engine().connect() as conn:
                snapshot = build_snapshot(conn, datetime.now(UTC))
            if snapshot is None:
                raise HTTPException(404, "no holdings snapshot or factor returns yet")
            _cache = snapshot
        return _cache


# ---- response models ---------------------------------------------------------------------------


class PartOut(BaseModel):
    key: str
    label: str
    dollars: Decimal
    share_of_portfolio: Decimal  # dollars over the start value


class HoldingPartOut(BaseModel):
    name: str
    ticker: str
    start_value: Decimal
    day_return: Decimal
    specific_dollars: Decimal
    betas_from_days: int
    r_squared: Decimal


class CompanyPartOut(BaseModel):
    name: str
    ticker: str
    exposure: Decimal
    day_return: Decimal
    total_dollars: Decimal
    specific_dollars: Decimal
    has_loadings: bool


class DocumentOut(BaseModel):
    n: int  # the number the explanation cites
    kind: str  # "filing" | "news"
    company: str
    known_at: datetime
    url: str
    form: str = ""
    items: list[str] = []
    item_labels: list[str] = []
    headline: str = ""
    summary: str = ""
    publisher: str = ""
    event_type: str = ""


class SentenceOut(BaseModel):
    text: str
    citations: list[int]


class ExplanationOut(BaseModel):
    status: (
        str  # ok | no_relevant | no_evidence | not_generated | no_llm | rejected | refused | ...
    )
    message: str  # what to tell the reader when there are no sentences
    sentences: list[SentenceOut] = []
    documents: list[DocumentOut] = []
    model: str = ""
    prompt_version: str = ""
    cache_key: str = ""
    cached: bool = False


class StandInOut(BaseModel):
    """How one factor is estimated on days the library has not published (ADR 0023)."""

    factor: str
    spread: str  # e.g. "IWM - SPY"
    r_squared: Decimal  # in sample: how closely it tracked the published factor over n days
    residual_sd: Decimal  # its typical daily error, as a decimal fraction
    n: int  # days of that calibration


class AttributionResponse(BaseModel):
    day: date
    report_as_of: datetime
    newest_explainable_day: date
    pro_forma: bool
    estimated_factors: bool  # the factor returns that day are ETF stand-ins (ADR 0023)
    factors_published_to: date | None  # the newest day the factor library covers
    stand_ins: list[StandInOut]  # filled when estimated_factors
    # On a stand-in day: one standard deviation, in dollars, of how much of the change may sit in
    # the factor parts instead of the unexplained part, or the other way round.
    factor_sd: Decimal | None
    holdings_snapshot_as_of: datetime
    window_days: int
    start_value: Decimal
    change: Decimal
    change_share: Decimal
    parts: list[PartOut]
    holdings: list[HoldingPartOut]
    companies: list[CompanyPartOut]
    fund_difference: Decimal | None
    skipped: list[str]
    explanation: ExplanationOut


class DayOut(BaseModel):
    day: date
    change: Decimal
    specific: Decimal
    estimated_factors: bool


class DaysResponse(BaseModel):
    newest_explainable_day: date
    days: list[DayOut]


class ToneOut(BaseModel):
    """The tone of an article toward one company (ADR 0020): a model's reading of the wording, not
    checked by hand and not a forecast."""

    label: str  # positive | negative | neutral
    score: Decimal  # -1 to +1: P(positive) - P(negative)
    model: str  # the labeller and its version
    vendor_label: str | None  # Massive's own label, when it sent one
    vendor_reasoning: str | None
    vendor_hindsight: bool | None  # Massive's label may have been written after the price moved


class FeedItemOut(BaseModel):
    id: int
    headline: str
    summary: str | None
    publisher: str | None
    url: str
    known_at: datetime
    company_id: int
    company: str
    company_share: Decimal
    via: list[str]
    event_type: str | None
    why: str
    impact: float
    exposure_dollars: float
    severity: float
    novelty: float
    credibility: float
    tone: ToneOut | None = None  # None until the article is labelled


class FeedResponse(BaseModel):
    as_of: datetime  # the window's end; every page of one listing shares it
    since: datetime
    holding: str | None  # the holding the feed is filtered to, if any
    holdings: list[str]  # the holdings it can be filtered to
    sort: str  # "impact" or "newest"
    total: int  # stories in the window, across all pages
    items: list[FeedItemOut]
    next_cursor: str | None = None  # pass back as `cursor` for the next page; None on the last


def _d(x: float) -> Decimal:
    return Decimal(str(round(x, 6)))


def _document(n: int, e: Evidence) -> DocumentOut:
    return DocumentOut(
        n=n,
        kind=e.kind,
        company=e.company,
        known_at=e.known_at,
        url=e.url,
        form=e.form,
        items=e.items,
        item_labels=[f"{i} {ITEM_LABELS.get(i, 'other')}" for i in e.items],
        headline=e.headline,
        summary=e.summary,
        publisher=e.publisher,
        event_type=e.event_type,
    )


def explanation_out(result: Explanation) -> ExplanationOut:
    sentences = (
        [SentenceOut(text=s.text, citations=s.citations) for s in split_sentences(result.text)]
        if result.status in ("ok", "no_relevant")
        else []
    )
    messages = {
        "no_evidence": result.text,
        "not_generated": "No explanation has been written for this day yet.",
        "no_llm": "No explanation: ANTHROPIC_API_KEY is not set. The documents below were found.",
        "rejected": "The model's answer failed the checks, so it is not shown: " + result.reason,
        "refused": "The model declined to answer.",
        "truncated": "The model's answer was cut off, so it is not shown.",
    }
    return ExplanationOut(
        status=result.status,
        message=messages.get(result.status, ""),
        sentences=sentences,
        documents=[_document(n, e) for n, e in enumerate(result.evidence, start=1)],
        model=result.model,
        prompt_version=result.prompt_version,
        cache_key=result.cache_key,
        cached=result.cached,
    )


def _find_day(snapshot: Snapshot, day: date | None) -> DayAttribution:
    newest = snapshot.base.factors.index[-1]
    if day is None:
        if not snapshot.days:
            raise HTTPException(404, "no day can be explained yet")
        return snapshot.days[-1]
    for d in snapshot.days:
        if d.day == day:
            return d
    result = attribute_day(snapshot.base, day)
    if isinstance(result, Unattributable):
        raise HTTPException(
            404, f"{day} cannot be explained: {result.reason}. Newest explainable day: {newest}."
        )
    return result


def companies_through(
    snapshot: Snapshot, holding: str | None, min_share: float = HOLDING_MIN_SHARE
) -> dict[int, MaterialCompany]:
    """The companies the portfolio reaches, or one holding reaches, at `min_share` or more.

    With a holding, each company is sized by the exposure through that holding only: filtered to
    VOO, Tesla ranks by the Tesla inside VOO, not by the TSLL swaps as well. Without one, every
    path counts, so a company reached through two holdings adds both up.
    """
    total = float(snapshot.exposure.total_value) or 1.0
    values: dict[int, float] = {}
    via: dict[int, set[str]] = {}
    for p in snapshot.exposure.paths:
        if holding is None or p.holding == holding:
            values[p.company_id] = values.get(p.company_id, 0.0) + float(p.value)
            via.setdefault(p.company_id, set()).add(p.holding)
    names = snapshot.exposure.names
    return {
        cid: MaterialCompany(names.get(cid, str(cid)), value / total, tuple(sorted(via[cid])))
        for cid, value in values.items()
        if value / total >= min_share
    }


def _model() -> str:
    return get_settings().explanation_model_id


# ---- endpoints ---------------------------------------------------------------------------------


@router.get("/portfolio/attribution/days", response_model=DaysResponse)
def attribution_days(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    limit: Annotated[int, Query(ge=1, le=60)] = 10,
) -> DaysResponse:
    """The days the factors explain least: where an explanation is worth reading."""
    ranked = sorted(snapshot.days, key=lambda d: abs(d.dollars["specific"]), reverse=True)[:limit]
    return DaysResponse(
        newest_explainable_day=snapshot.days[-1].day if snapshot.days else date.min,
        days=[
            DayOut(
                day=d.day,
                change=_d(d.change),
                specific=_d(d.dollars["specific"]),
                estimated_factors=d.estimated,
            )
            for d in ranked
        ],
    )


@router.get("/portfolio/attribution", response_model=AttributionResponse)
def portfolio_attribution(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_conn)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> AttributionResponse:
    chosen = _find_day(snapshot, day)
    rolled = snapshot.rolled(chosen.day)
    result = explain_day(
        conn,
        snapshot.base,
        chosen,
        snapshot.companies,
        None,
        rolled,
        model=_model(),
        generate=False,
    )
    start = chosen.start_value or 1.0
    return AttributionResponse(
        day=chosen.day,
        report_as_of=snapshot.report_as_of,
        newest_explainable_day=snapshot.days[-1].day,
        pro_forma=chosen.pro_forma,
        estimated_factors=chosen.estimated,
        factors_published_to=(
            snapshot.base.stand_ins.published_to
            if snapshot.base.stand_ins
            else snapshot.base.factors.index[-1]
        ),
        stand_ins=[
            StandInOut(
                factor=c.factor,
                spread=c.spread,
                r_squared=_d(c.r_squared),
                residual_sd=_d(c.residual_sd),
                n=c.n,
            )
            for c in snapshot.base.stand_ins.calibrations.values()
        ]
        if chosen.estimated and snapshot.base.stand_ins
        else [],
        factor_sd=_d(chosen.factor_sd) if chosen.factor_sd is not None else None,
        holdings_snapshot_as_of=snapshot.base.snapshot_as_of,
        window_days=WINDOW,
        start_value=_d(chosen.start_value),
        change=_d(chosen.change),
        change_share=_d(chosen.change / start),
        parts=[
            PartOut(
                key=k,
                label=PART_LABELS[k],
                dollars=_d(chosen.dollars[k]),
                share_of_portfolio=_d(chosen.dollars[k] / start),
            )
            for k in PARTS
        ],
        holdings=[
            HoldingPartOut(
                name=h.name,
                ticker=h.ticker,
                start_value=_d(h.start_value),
                day_return=_d(h.day_return),
                specific_dollars=_d(h.dollars["specific"]),
                betas_from_days=h.n,
                r_squared=_d(h.r_squared),
            )
            for h in chosen.holdings
        ],
        companies=[
            CompanyPartOut(
                name=c.name,
                ticker=c.ticker,
                exposure=_d(c.exposure),
                day_return=_d(c.day_return),
                total_dollars=_d(sum(c.dollars.values())),
                specific_dollars=_d(c.dollars["specific"]),
                has_loadings=c.has_loadings,
            )
            for c in (rolled.top_by_specific(8) if rolled else [])
        ],
        fund_difference=_d(rolled.fund_difference) if rolled else None,
        skipped=[f"{name}: {why}" for name, why in chosen.skipped],
        explanation=explanation_out(result),
    )


@router.post("/portfolio/attribution/explain", response_model=ExplanationOut)
def write_explanation(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_write_conn)],
    day: Annotated[date, Query(alias="date")],
) -> ExplanationOut:
    """Write (or return the cached) explanation for one day.

    The only endpoint that can call the LLM.
    """
    settings = get_settings()
    key = settings.anthropic_api_key.get_secret_value()
    if not key.strip():
        raise HTTPException(503, "ANTHROPIC_API_KEY is not set, so no explanation can be written")
    chosen = _find_day(snapshot, day)
    # The 8-Ks' text, fetched only now, for the day being explained. SEC being unreachable is not
    # a reason to refuse: the explanation is written from the filing list alone.
    ids = filing_ids(
        conn, snapshot.companies, *day_window(snapshot.base, chosen.day), snapshot.report_as_of
    )
    try:
        fetch_for_explanation(conn, settings, ids)
    except httpx.HTTPError:
        log.exception("could not fetch filing text for %s; explaining without it", chosen.day)
    result = explain_day(
        conn,
        snapshot.base,
        chosen,
        snapshot.companies,
        AnthropicExplainer(key, settings.explanation_model_id),
        snapshot.rolled(chosen.day),
    )
    return explanation_out(result)


@router.get("/feed", response_model=FeedResponse)
def feed(
    snapshot: Annotated[Snapshot, Depends(get_snapshot)],
    conn: Annotated[Connection, Depends(get_conn)],
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=FEED_MAX_LIMIT)] = 20,
    holding: str | None = None,
    sort: Literal["impact", "newest"] = "impact",
    cursor: str | None = None,
    per_company: Annotated[int | None, Query(ge=1, le=FEED_MAX_LIMIT)] = None,
) -> FeedResponse:
    """News ranked by how much it could matter to your money, including what you hold through
    funds and swaps. The score is a relative ranking, not dollars at risk.

    Companies count from 1% of the portfolio. With `holding` (a ticker such as VOO), only the
    companies that holding reaches, from 0.1%, ranked by the exposure through it. `sort=newest`
    orders by publication time instead of impact; the `limit` applies after sorting, so it keeps
    the newest stories, not the top-ranked ones. `per_company` keeps at most that many stories per
    company (the first in the order), so one big holding cannot fill a "top stories" list.

    Paged by cursor: pass `next_cursor` back as `cursor` (with the same `sort` and `holding`) for
    the next page. The cursor keeps the first page's window, `since` to `as_of`, so stories that
    arrive meanwhile do not shift the pages; they appear on the first page when it is fetched
    again. With a cursor, `since` is ignored. Under `sort=impact` a page fetched after the
    portfolio's prices refresh (every ten minutes) can repeat or skip a story whose score moved;
    `sort=newest` pages never do.
    """
    if cursor is not None:
        after = _feed_cursor(cursor, sort, holding, per_company)
        start, now = after.since, after.as_of
    else:
        after = None
        now = datetime.now(UTC)
        start = since or now - timedelta(days=FEED_DEFAULT_DAYS)
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
    holdings = sorted({h.ticker for h in snapshot.base.holdings})
    if holding is not None and holding not in holdings:
        raise HTTPException(404, f"no holding {holding}; holdings are {', '.join(holdings)}")
    min_share = FEED_MIN_SHARE if holding is None else HOLDING_MIN_SHARE
    companies = companies_through(snapshot, holding, min_share)
    stories = score_stories(conn, companies, float(snapshot.exposure.total_value), start, now, now)
    # An article about two of your companies is shown once, under the one where it matters most
    # (the scores come sorted by impact, so the first one seen is that one).
    seen: set[int] = set()
    once = []
    for s in stories:
        if s.article_id not in seen:
            seen.add(s.article_id)
            once.append(s)
    # A total order (ties broken by time, then id), so a cursor's position is never ambiguous.
    stories = sorted(once, key=lambda s: _feed_key(s, sort), reverse=True)
    if per_company is not None:
        kept: dict[int, int] = {}
        capped = []
        for s in stories:
            kept[s.entity_id] = kept.get(s.entity_id, 0) + 1
            if kept[s.entity_id] <= per_company:
                capped.append(s)
        stories = capped
    total = len(stories)
    if after is not None:
        stories = [s for s in stories if _feed_key(s, sort) < after.key]
    shown = stories[:limit]
    next_cursor = (
        encode_cursor(
            {
                "sort": sort,
                "holding": holding,
                "per_company": per_company,
                "since": start.isoformat(),
                "as_of": now.isoformat(),
                "impact": shown[-1].impact,
                "published_at": shown[-1].published_at.isoformat(),
                "id": shown[-1].article_id,
            }
        )
        if len(stories) > limit
        else None
    )
    tone_of = tones(conn, [(s.article_id, s.entity_id) for s in shown])
    items = []
    for s in shown:
        share = companies[s.entity_id].share
        tone = tone_of.get((s.article_id, s.entity_id))
        items.append(
            FeedItemOut(
                id=s.article_id,
                headline=s.headline,
                summary=s.summary,
                publisher=s.publisher,
                url=s.url,
                known_at=s.published_at,
                company_id=s.entity_id,
                company=s.company,
                company_share=_d(share),
                via=list(s.via),
                event_type=s.event_type,
                why=f"{s.company} is {share:.1%} of your portfolio, through {', '.join(s.via)}.",
                impact=s.impact,
                exposure_dollars=s.exposure_dollars,
                severity=s.severity,
                novelty=s.novelty,
                credibility=s.credibility,
                tone=None
                if tone is None
                else ToneOut(
                    label=tone.label,
                    score=_d(tone.score),
                    model=tone.version,
                    vendor_label=tone.vendor_label,
                    vendor_reasoning=tone.vendor_reasoning,
                    vendor_hindsight=tone.vendor_hindsight,
                ),
            )
        )
    return FeedResponse(
        as_of=now,
        since=start,
        holding=holding,
        holdings=holdings,
        sort=sort,
        total=total,
        items=items,
        next_cursor=next_cursor,
    )


FeedKey = tuple[float, datetime, int] | tuple[datetime, int]


def _feed_key(s: Story, sort: str) -> FeedKey:
    """The feed's order, largest first: impact, then time, then id; or time, then id."""
    if sort == "newest":
        return (s.published_at, s.article_id)
    return (s.impact, s.published_at, s.article_id)


@dataclass(frozen=True)
class _FeedCursor:
    since: datetime
    as_of: datetime
    key: FeedKey


def _feed_cursor(
    cursor: str, sort: str, holding: str | None, per_company: int | None
) -> _FeedCursor:
    fields = decode_cursor(cursor)
    if (
        fields.get("sort") != sort
        or fields.get("holding") != holding
        or fields.get("per_company") != per_company
    ):
        raise HTTPException(400, "this cursor belongs to another sort, holding or per-company cap")
    try:
        since = datetime.fromisoformat(fields["since"])
        as_of = datetime.fromisoformat(fields["as_of"])
        published = datetime.fromisoformat(fields["published_at"])
        article = int(fields["id"])
        key: FeedKey = (
            (published, article)
            if sort == "newest"
            else (float(fields["impact"]), published, article)
        )
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(400, "unreadable cursor; start again without one") from e
    return _FeedCursor(since, as_of, key)
