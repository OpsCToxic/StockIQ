"""The portfolio as a reader sees it first (ADR 0016): value, the latest day's change, one row
per holding with its move and what it really is once a fund is opened up, and what stands out.

`GET /portfolio/holdings?as_of=` reads the newest holdings snapshot known by `as_of`, the two
newest closes known by then for each holding, and the look-through. The day's change is
qty x (newest close - the close before), summed over the holdings priced on that newest date;
holdings without a price on that date are counted and named, not guessed. Read-only, no login.

The latest price (ADR 0022) is the newer of a holding's newest daily close and its newest minute
bar (Alpaca, 15 minutes delayed), both as known by `as_of`. Its change is since the last close
before it, and the latest value is shares x latest price.

`accounts` splits the same holdings by live account (each account's own shares, cash, cost and
gain at the same latest prices), for Home's table grouped by account; the accounts add up to the
portfolio. Everything else on the response stays whole-portfolio.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, NamedTuple
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.portfolio import FlagOut, HerfindahlOut, get_conn
from stockpad.api.positions import Account, account_positions, snapshot_positions
from stockpad.graph.exposure import Exposure, look_through
from stockpad.modules.exposure.concentration import concentration

router = APIRouter()
ZERO = Decimal(0)
NY = ZoneInfo("America/New_York")
DELAYED_MINUTES = 15  # the free plan's consolidated minute bars (ADR 0022)


class HoldingRowOut(BaseModel):
    holding_id: int
    ticker: str
    name: str
    kind: str  # "stock" | "fund"
    qty: Decimal
    value: Decimal  # the broker's market value in the snapshot
    share: Decimal  # of the portfolio's value, both at the latest prices
    cost_basis: Decimal | None  # total paid, as the broker reported; None if the import had none
    price_paid: Decimal | None  # per share
    gain: Decimal | None  # latest value minus what was paid
    gain_share: Decimal | None  # gain over what was paid
    price_date: date | None  # the newest close known; None if no prices yet
    last_close: Decimal | None
    prev_close: Decimal | None
    day_return: Decimal | None  # last / prev - 1
    day_change: Decimal | None  # qty x (last - prev)
    companies: int  # companies this holding reaches (1 for a stock)
    top_company: str | None  # the company it reaches most, counting swaps
    top_company_share: Decimal | None  # of this holding's value; above 1 means leverage
    has_swaps: bool
    report_as_of: date | None  # the fund filing the look-through comes from
    latest_price: Decimal | None  # the newer of the newest close and the newest minute bar
    latest_at: datetime | None  # when that price was current (a minute bar's end, or 4 PM ET)
    latest_delayed: bool  # from the 15-minute-delayed minute bars, not a daily close
    latest_value: Decimal  # shares x latest price; the snapshot value if there is no price
    latest_change: Decimal | None  # shares x (latest price - the last close before it)
    latest_return: Decimal | None
    latest_since: date | None  # the New York date of the close the change is measured from
    latest_since_provisional: bool  # that close is the session's last minute; official overnight


class AccountHoldingOut(BaseModel):
    holding_id: int  # the security; its price, name and look-through are on its `holdings` row
    qty: Decimal
    latest_value: Decimal  # this account's shares x latest price
    share: Decimal  # of the whole portfolio's value at the latest prices
    cost_basis: Decimal | None
    price_paid: Decimal | None
    gain: Decimal | None
    gain_share: Decimal | None
    latest_change: Decimal | None


class AccountOut(BaseModel):
    account_id: int
    broker: str
    name: str  # as the broker names it, e.g. "Roth IRA ...0002"
    cash: Decimal
    latest_value: Decimal  # cash + this account's holdings at their latest prices
    latest_change: Decimal | None  # over its holdings with a close before their latest price
    latest_change_share: Decimal | None  # of the account's value before the change
    cost_basis: Decimal | None  # over its holdings that have a cost
    gain: Decimal | None
    gain_share: Decimal | None
    holdings: list[AccountHoldingOut]  # largest first


class HoldingsResponse(BaseModel):
    as_of: datetime
    snapshot_as_of: dict[str, datetime]
    total_value: Decimal
    cash: Decimal
    price_date: date | None  # the newest close across holdings
    day_change: Decimal | None  # over holdings priced on price_date
    day_change_share: Decimal | None  # of total_value
    priced: int  # holdings with a close on price_date
    unpriced: list[str]  # tickers without one
    cost_basis: Decimal | None  # total paid over the holdings that have a cost
    gain: Decimal | None  # their latest value minus what was paid
    gain_share: Decimal | None
    uncosted: list[str]  # tickers whose import had no price paid
    holdings: list[HoldingRowOut]
    flags: list[FlagOut]
    herfindahl: list[HerfindahlOut]
    covered_fraction: Decimal
    fund_report_dates: dict[str, date]
    latest_value: Decimal  # cash + every holding at its latest price
    latest_at: datetime | None  # the newest latest price among the holdings
    latest_change: Decimal | None  # over holdings with a close before their latest price
    latest_change_share: Decimal | None  # of the value before the change
    latest_since: date | None  # the close the newest latest price's change is measured from
    latest_delayed_minutes: int  # how far behind a minute-bar price can be
    accounts: list[AccountOut]  # the same holdings split by account, largest account first


@dataclass(frozen=True)
class Latest:
    price: Decimal
    at: datetime
    prev_close: Decimal | None  # the last close before this price
    delayed: bool
    since: date | None = None  # that close's New York date
    provisional: bool = False  # that close is the session's last minute, not the official close


class MinuteBar(NamedTuple):
    end: datetime  # the minute bar's end: when its close was the price
    close: Decimal


def _close_time(day: date) -> datetime:
    return datetime.combine(day, time(16), NY)


def pick_latest(
    last: tuple[date, Decimal] | None,
    prev: tuple[date, Decimal] | None,
    bar: MinuteBar | None,
    session_last: tuple[date, Decimal] | None = None,
) -> Latest | None:
    """The newer of the newest daily close (`last`, with `prev` before it) and the newest minute
    bar, with the last close before it to measure the change from.

    For a minute bar that is `last`, unless a regular session has ended since: the free plan serves
    a day's official close only after midnight New York time, so on a weekday evening the change
    runs from that day's last regular-session minute (`session_last`), marked provisional.
    """
    close = (
        Latest(
            last[1],
            _close_time(last[0]),
            prev[1] if prev else None,
            False,
            prev[0] if prev else None,
        )
        if last
        else None
    )
    minute = None
    if bar:
        base, provisional = last, False
        if (
            session_last
            and (last is None or session_last[0] > last[0])
            and _close_time(session_last[0]) <= bar.end
        ):
            base, provisional = session_last, True
        minute = Latest(
            bar.close,
            bar.end,
            base[1] if base else None,
            True,
            base[0] if base else None,
            provisional,
        )
    if close and minute:
        return minute if minute.at > close.at else close
    return minute or close


def _newest_bars(
    conn: Connection, ids: list[int], as_of: datetime
) -> tuple[dict[int, MinuteBar], dict[int, tuple[date, Decimal]]]:
    """Per security, known by `as_of` and within a week: the newest minute bar, and the newest
    regular-session minute (9:30 to 4 PM New York) as (its date, close)."""
    params = {"ids": ids, "t": as_of, "since": as_of - timedelta(days=7)}
    newest = conn.execute(
        text(
            """
            SELECT DISTINCT ON (security_id) security_id, ts, c
            FROM intraday_bar
            WHERE security_id = ANY(:ids) AND known_at <= :t AND ts > :since
            ORDER BY security_id, ts DESC
            """
        ),
        params,
    ).all()
    regular = conn.execute(
        text(
            """
            SELECT DISTINCT ON (security_id) security_id,
                   (ts AT TIME ZONE 'America/New_York')::date AS d, c
            FROM intraday_bar
            WHERE security_id = ANY(:ids) AND known_at <= :t AND ts > :since
              AND (ts AT TIME ZONE 'America/New_York')::time >= '09:30'
              AND (ts AT TIME ZONE 'America/New_York')::time < '16:00'
            ORDER BY security_id, ts DESC
            """
        ),
        params,
    ).all()
    return (
        {int(r.security_id): MinuteBar(r.ts + timedelta(minutes=1), Decimal(r.c)) for r in newest},
        {int(r.security_id): (r.d, Decimal(r.c)) for r in regular},
    )


def _two_closes(
    conn: Connection, ids: list[int], as_of: datetime
) -> dict[int, list[tuple[date, Decimal]]]:
    """Newest two closes per security known by `as_of`, newest first, over its valid tickers."""
    rows = conn.execute(
        text(
            """
            SELECT security_id, d, c FROM (
                SELECT security_id, (ts AT TIME ZONE 'America/New_York')::date AS d, c,
                       row_number() OVER (PARTITION BY security_id ORDER BY ts DESC) AS rn
                FROM price_bar_valid
                WHERE security_id = ANY(:ids) AND known_at <= :t
            ) x WHERE rn <= 2 ORDER BY security_id, d DESC
            """
        ),
        {"ids": ids, "t": as_of},
    ).all()
    out: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
    for r in rows:
        out[int(r.security_id)].append((r.d, Decimal(r.c)))
    return out


def latest_values(conn: Connection, as_of: datetime) -> dict[int, Decimal]:
    """Each held security at shares x its latest price known by `as_of`, the value Home shows; a
    security with no price keeps its snapshot value."""
    rows = snapshot_positions(conn, as_of)
    ids = [r.security_id for r in rows]
    closes = _two_closes(conn, ids, as_of)
    minute_bars, session_last = _newest_bars(conn, ids, as_of)
    out: dict[int, Decimal] = {}
    for r in rows:
        bars = closes.get(r.security_id, [])
        latest = pick_latest(
            bars[0] if bars else None,
            bars[1] if len(bars) > 1 else None,
            minute_bars.get(r.security_id),
            session_last.get(r.security_id),
        )
        out[r.security_id] = (
            (r.qty * latest.price).quantize(Decimal("0.01")) if latest else r.market_value
        )
    return out


def _reach(x: Exposure) -> dict[int, tuple[int, str | None, Decimal, bool, Decimal]]:
    """Per holding: companies reached, the top company by funded plus swap value, its value,
    whether swaps are involved, and the holding's funded company total."""
    by_holding: dict[int, dict[int, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    swaps: set[int] = set()
    for p in x.paths:
        by_holding[p.holding_id][p.company_id] += p.value
        if p.kind == "swap":
            swaps.add(p.holding_id)
    out = {}
    for holding_id, companies in by_holding.items():
        top_id, top_value = max(companies.items(), key=lambda kv: kv[1])
        out[holding_id] = (
            len(companies),
            x.names.get(top_id),
            top_value,
            holding_id in swaps,
            sum(companies.values(), ZERO),
        )
    return out


def build_holdings(conn: Connection, x: Exposure, as_of: datetime) -> HoldingsResponse:
    rows = snapshot_positions(conn, as_of)
    total = x.total_value
    closes = _two_closes(conn, [r.security_id for r in rows], as_of)
    minute_bars, session_last = _newest_bars(conn, [r.security_id for r in rows], as_of)
    reach = _reach(x)
    latest_total = x.cash
    latest_change_total = ZERO
    latest_changed = 0
    latest_at: datetime | None = None
    latest_since: date | None = None
    report_dates = {fund: d for fund, d in x.fund_report_dates.items()}

    out: list[HoldingRowOut] = []
    latest_by_security: dict[int, Latest | None] = {}
    newest = max((c[0][0] for c in closes.values() if c), default=None)
    day_total = ZERO
    priced = 0
    unpriced: list[str] = []
    cost_total = ZERO
    costed_value = ZERO
    uncosted: list[str] = []
    for r in rows:
        sid = r.security_id
        qty = r.qty
        value = r.market_value
        ticker = r.ticker
        bars = closes.get(sid, [])
        last = bars[0] if bars else None
        prev = bars[1] if len(bars) > 1 else None
        day_return = day_change = None
        if last and prev and prev[1]:
            day_return = (last[1] / prev[1] - 1).quantize(Decimal("0.000001"))
            day_change = (qty * (last[1] - prev[1])).quantize(Decimal("0.01"))
        if last and newest and last[0] == newest and day_change is not None:
            day_total += day_change
            priced += 1
        else:
            unpriced.append(ticker)
        latest = pick_latest(last, prev, minute_bars.get(sid), session_last.get(sid))
        latest_by_security[sid] = latest
        latest_value = (qty * latest.price).quantize(Decimal("0.01")) if latest else value
        latest_change = latest_return = None
        if latest and latest.prev_close:
            latest_change = (qty * (latest.price - latest.prev_close)).quantize(Decimal("0.01"))
            latest_return = (latest.price / latest.prev_close - 1).quantize(Decimal("0.000001"))
            latest_change_total += latest_change
            latest_changed += 1
        latest_total += latest_value
        if latest and (latest_at is None or latest.at > latest_at):
            latest_at = latest.at
            latest_since = latest.since
        # The gain since buying is at the latest price, so it agrees with the value shown.
        gain = gain_share = None
        if r.cost_basis is None:
            uncosted.append(ticker)
        else:
            cost_total += r.cost_basis
            costed_value += latest_value
            gain = latest_value - r.cost_basis
            gain_share = (
                (gain / r.cost_basis).quantize(Decimal("0.000001")) if r.cost_basis else None
            )
        companies, top_name, top_value, has_swaps, _ = reach.get(sid, (0, None, ZERO, False, ZERO))
        is_fund = r.kind == "fund"
        out.append(
            HoldingRowOut(
                holding_id=sid,
                ticker=ticker,
                name=r.name,
                kind="fund" if is_fund else "stock",
                qty=qty,
                value=value,
                share=ZERO,  # set below, once the portfolio's latest value is known
                cost_basis=r.cost_basis,
                price_paid=r.price_paid,
                gain=gain,
                gain_share=gain_share,
                price_date=last[0] if last else None,
                last_close=last[1] if last else None,
                prev_close=prev[1] if prev else None,
                day_return=day_return,
                day_change=day_change,
                companies=companies,
                top_company=top_name if is_fund else r.name,
                top_company_share=(top_value / value if value else None) if is_fund else Decimal(1),
                has_swaps=has_swaps,
                report_as_of=report_dates.get(r.name) if is_fund else None,
                latest_price=latest.price if latest else None,
                latest_at=latest.at if latest else None,
                latest_delayed=latest.delayed if latest else False,
                latest_value=latest_value,
                latest_change=latest_change,
                latest_return=latest_return,
                latest_since=latest.since if latest else None,
                latest_since_provisional=latest.provisional if latest else False,
            )
        )
    # Each holding's share at the latest prices, so it agrees with the Value column beside it.
    for row in out:
        row.share = row.latest_value / latest_total if latest_total else ZERO
    c = concentration(x)
    return HoldingsResponse(
        as_of=as_of,
        snapshot_as_of={str(k): v for k, v in x.snapshot_as_of.items()},
        total_value=total,
        cash=x.cash,
        price_date=newest,
        day_change=day_total if priced else None,
        day_change_share=(day_total / total if total else None) if priced else None,
        priced=priced,
        unpriced=unpriced,
        cost_basis=cost_total if len(uncosted) < len(rows) else None,
        gain=costed_value - cost_total if len(uncosted) < len(rows) else None,
        gain_share=(
            ((costed_value - cost_total) / cost_total).quantize(Decimal("0.000001"))
            if cost_total and len(uncosted) < len(rows)
            else None
        ),
        uncosted=uncosted,
        holdings=out,
        flags=[
            FlagOut(
                kind=f.kind,
                basis=f.basis,
                name=f.name,
                value=f.value,
                share=f.share,
                threshold=f.threshold,
            )
            for f in c.flags
        ],
        herfindahl=[
            HerfindahlOut(
                basis=h.basis,
                hhi=h.hhi,
                effective_n=h.effective_n,
                companies=h.companies,
                covered_fraction=h.covered_fraction,
            )
            for h in c.herfindahl
        ],
        covered_fraction=x.covered_fraction,
        fund_report_dates=x.fund_report_dates,
        latest_value=latest_total,
        latest_at=latest_at,
        latest_change=latest_change_total if latest_changed else None,
        latest_change_share=(
            (latest_change_total / (latest_total - latest_change_total)).quantize(
                Decimal("0.000001")
            )
            if latest_changed and latest_total != latest_change_total
            else None
        ),
        latest_since=latest_since,
        latest_delayed_minutes=DELAYED_MINUTES,
        accounts=_by_account(account_positions(conn, as_of), latest_by_security, latest_total),
    )


def _by_account(
    accounts: list[Account], latest: dict[int, Latest | None], portfolio_value: Decimal
) -> list[AccountOut]:
    """Each live account's holdings at the same latest prices as the combined rows, so the
    accounts add up to the portfolio."""
    out = []
    for a in accounts:
        rows = []
        value = a.cash
        change = cost = costed = ZERO
        changed = costed_n = 0
        for p in a.positions:
            price = latest.get(p.security_id)
            row_value = (p.qty * price.price).quantize(Decimal("0.01")) if price else p.market_value
            row_change = None
            if price and price.prev_close:
                row_change = (p.qty * (price.price - price.prev_close)).quantize(Decimal("0.01"))
                change += row_change
                changed += 1
            gain = gain_share = None
            if p.cost_basis is not None:
                cost += p.cost_basis
                costed += row_value
                costed_n += 1
                gain = row_value - p.cost_basis
                gain_share = (
                    (gain / p.cost_basis).quantize(Decimal("0.000001")) if p.cost_basis else None
                )
            value += row_value
            rows.append(
                AccountHoldingOut(
                    holding_id=p.security_id,
                    qty=p.qty,
                    latest_value=row_value,
                    share=row_value / portfolio_value if portfolio_value else ZERO,
                    cost_basis=p.cost_basis,
                    price_paid=(p.cost_basis / p.qty).quantize(Decimal("0.0001"))
                    if p.cost_basis is not None and p.qty
                    else None,
                    gain=gain,
                    gain_share=gain_share,
                    latest_change=row_change,
                )
            )
        rows.sort(key=lambda r: r.latest_value, reverse=True)
        out.append(
            AccountOut(
                account_id=a.account_id,
                broker=a.broker,
                name=a.name,
                cash=a.cash,
                latest_value=value,
                latest_change=change if changed else None,
                latest_change_share=(change / (value - change)).quantize(Decimal("0.000001"))
                if changed and value != change
                else None,
                cost_basis=cost if costed_n else None,
                gain=costed - cost if costed_n else None,
                gain_share=((costed - cost) / cost).quantize(Decimal("0.000001"))
                if costed_n and cost
                else None,
                holdings=rows,
            )
        )
    out.sort(key=lambda a: a.latest_value, reverse=True)
    return out


@router.get("/portfolio/holdings", response_model=HoldingsResponse)
def portfolio_holdings(
    conn: Annotated[Connection, Depends(get_conn)],
    as_of: datetime | None = None,
) -> HoldingsResponse:
    when = as_of or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    x = look_through(conn, when)
    if not x.snapshot_as_of:
        raise HTTPException(404, "no holdings yet: import your positions to start")
    return build_holdings(conn, x, when)
