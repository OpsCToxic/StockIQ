"""A year of money per account (ADR 0028): what you put in, what the money earned, and gains made
and still open.

`GET /portfolio/year?year=&as_of=` gives, for each account live at `as_of` (and any closed during
the year: its money and gains are events of the year) and for all of them:

- **Money in and out:** deposits and contributions, withdrawals, from the broker's transactions
  dated in the year. A transfer between two of your accounts is money out of one and into the
  other, so net money in counts only new money. Moves inside one account (E*TRADE's cash <->
  margin sweeps) are not money in or out. Each transaction is read as its newest version known by
  `as_of`.
- **IRA contributions by tax year:** E*TRADE lists each IRA contribution twice: the cash, and a
  $0 note such as "TY 2026 $ 500 INDIVID CONTRIB" naming the tax year and amount. The notes give
  the contributions for the year, including any made in early next year for it.
- **Income and costs:** dividends, interest and fees in the year; what was bought and sold.
- **Realized gain:** from the broker's Gains & Losses export, per account and tax year the newest
  import of that year known by `as_of` (E*TRADE's own figures, as on its tax forms).
- **Unrealized gain:** what the holdings are worth now at the latest prices less what was paid,
  from the same figures as `/portfolio/holdings`. It is since buying, not since the year began.

What kind of movement a transaction is comes from its type and description (`classify`). E*TRADE
does not publish its list of types, so anything not recognised is listed under `other` by type with
its total rather than guessed. Every read is by known time: a transaction, a sync or an import
counts only once StockPad had it by `as_of` (invariant 2). Read-only, display only.
"""

import re
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal, NamedTuple
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.holdings import build_holdings
from stockpad.api.portfolio import get_conn
from stockpad.graph.exposure import look_through

router = APIRouter()
ZERO = Decimal(0)
NY = ZoneInfo("America/New_York")

Kind = Literal[
    "deposit", "withdrawal", "buy", "sell", "dividend", "interest", "fee", "internal", "other"
]
History = Literal["none", "error", "partial", "full"]

_BUY = ("bought", "buy", "reinvest")
_SELL = ("sold", "sell")
_MONEY_MOVES = ("transfer", "deposit", "withdraw", "ach", "wire", "check", "journal", "direct dep")
# Cash moving between an account's cash and margin sides (E*TRADE, seen 2026-12-21), in pairs.
_INSIDE_ACCOUNT = ("cash to margin", "margin to cash")
# E*TRADE's $0 note beside an IRA contribution: "TY 2026 $ 3000 INDIVID CONTRIB - CURR YR; ..."
_TAX_YEAR_NOTE = re.compile(r"\bTY\s*(\d{4})\s*\$\s*([\d,]+(?:\.\d+)?)", re.IGNORECASE)


def contribution_note(type_: str, description: str | None) -> tuple[int, Decimal] | None:
    """(tax year, amount) from an IRA contribution's note, or None if this is not one."""
    if "contribution" not in type_.lower():
        return None
    found = _TAX_YEAR_NOTE.search(description or "")
    if found is None:
        return None
    return int(found.group(1)), Decimal(found.group(2).replace(",", ""))


def classify(type_: str, description: str | None, amount: Decimal) -> Kind:
    """What kind of money movement a broker transaction is. Conservative: a type that is not
    clearly one of these is `other`, shown by its own name."""
    t = type_.strip().lower()
    d = (description or "").lower()
    if any(move in d for move in _INSIDE_ACCOUNT):
        return "internal"
    if amount == 0 and contribution_note(type_, description) is not None:
        return "internal"  # the note; the cash is its own transaction
    if t.startswith(_BUY):
        return "buy"
    if t.startswith(_SELL):
        return "sell"
    if "reinvest" in t and amount < 0:  # "Dividend Reinvestment": the dividend buying shares
        return "buy"
    if "dividend" in t:
        return "dividend"
    if "interest" in t:
        return "fee" if amount < 0 else "interest"  # margin interest is charged, not earned
    if "fee" in t or "commission" in t or "service charge" in t:
        return "fee"
    if "contribution" in t or "contribution" in d:
        return "deposit" if amount > 0 else "withdrawal" if amount < 0 else "other"
    if "distribution" in t:
        return "withdrawal" if amount < 0 else "other"
    if any(word in t for word in _MONEY_MOVES):
        # Cash moving in or out. A zero amount is shares moving (an account transfer in kind).
        return "deposit" if amount > 0 else "withdrawal" if amount < 0 else "other"
    return "other"


class OtherTypeOut(BaseModel):
    type: str  # the broker's own name for it
    count: int
    amount: Decimal


class RealizedOut(BaseModel):
    gain: Decimal
    short_term: Decimal
    long_term: Decimal
    unknown_term: Decimal  # rows the export gave no term for
    proceeds: Decimal
    cost_basis: Decimal
    lots: int
    imported_at: datetime  # when the newest export used was imported


class MoneyOut(BaseModel):
    money_in: Decimal  # deposits and contributions
    money_out: Decimal  # withdrawals, as a positive number
    net_money_in: Decimal
    dividends: Decimal
    interest: Decimal
    fees: Decimal  # as a positive number
    bought: Decimal  # as a positive number
    sold: Decimal
    transactions: int
    other: list[OtherTypeOut]


class YearAccountOut(MoneyOut):
    account_id: int
    broker: str
    name: str
    retirement: bool  # an IRA: its money in is contributions
    # From E*TRADE's tax-year notes: contributions for this tax year, wherever dated. None when the
    # account has no such notes.
    contributions_for_year: Decimal | None
    closed: bool  # no longer counts towards the portfolio; its year's money and gains still do
    # none: never synced; error: the broker refused every time; partial: the synced dates miss part
    # of the year (a start after 1 January, or nothing synced for the last few days)
    history: History
    history_note: str | None
    synced_at: datetime | None  # the newest sync that read transactions
    realized: RealizedOut | None  # None: no Gains & Losses export imported for this year
    value: Decimal | None  # holdings and cash at the latest prices; None once closed
    cost_basis: Decimal | None  # what the holdings that have a cost were bought for
    costed_value: Decimal | None  # what those same holdings are worth now
    unrealized: Decimal | None


class YearTotalsOut(MoneyOut):
    contributions_for_year: Decimal | None  # over the IRAs with tax-year notes
    realized: RealizedOut | None  # over the accounts that have an import
    realized_missing: list[str]  # accounts with no import for the year
    history_missing: list[str]  # accounts whose transactions for the year are missing or partial
    value: Decimal | None
    cost_basis: Decimal | None
    costed_value: Decimal | None
    unrealized: Decimal | None


class YearResponse(BaseModel):
    year: int
    as_of: datetime
    years: list[int]  # years that have transactions or realized gains known by as_of
    accounts: list[YearAccountOut]
    totals: YearTotalsOut
    notes: list[str]


def _accounts(conn: Connection, year: int, as_of: datetime) -> list[tuple[int, str, str, bool]]:
    """(id, broker, name, closed). The accounts that count at `as_of` and that StockPad knew
    something about by then, and any account since retired that had transactions or realized
    gains in the year: those are events, so they stay in the year after the account closes. (The
    file-import account an API sync replaced has neither, so nothing is counted twice.)"""
    rows = conn.execute(
        text(
            """
            SELECT a.id, a.broker, a.name,
                   (a.retired_at IS NOT NULL AND a.retired_at <= :t) AS closed
            FROM account a
            WHERE ((a.retired_at IS NULL OR a.retired_at > :t)
                   AND (EXISTS (SELECT 1 FROM holding h
                                WHERE h.account_id = a.id AND h.known_at <= :t)
                        OR EXISTS (SELECT 1 FROM cash_balance c
                                   WHERE c.account_id = a.id AND c.known_at <= :t)
                        OR EXISTS (SELECT 1 FROM transaction_sync s
                                   WHERE s.account_id = a.id AND s.known_at <= :t)))
               OR EXISTS (SELECT 1 FROM account_transaction x
                          WHERE x.account_id = a.id AND x.known_at <= :t
                            AND x.transaction_date BETWEEN :start AND :end)
               OR EXISTS (SELECT 1 FROM realized_gain g
                          WHERE g.account_id = a.id AND g.known_at <= :t AND g.tax_year = :y)
            ORDER BY a.name
            """
        ),
        {"t": as_of, "y": year, "start": date(year, 1, 1), "end": date(year, 12, 31)},
    ).all()
    return [(int(r.id), str(r.broker), str(r.name), bool(r.closed)) for r in rows]


def _money(rows: list[tuple[str, str | None, Decimal]]) -> MoneyOut:
    sums: dict[Kind, Decimal] = defaultdict(lambda: ZERO)
    other: dict[str, list[Decimal]] = defaultdict(list)
    for type_, description, amount in rows:
        kind = classify(type_, description, amount)
        sums[kind] += amount
        if kind == "other":
            other[type_].append(amount)
    return MoneyOut(
        money_in=sums["deposit"],
        money_out=-sums["withdrawal"],
        net_money_in=sums["deposit"] + sums["withdrawal"],
        dividends=sums["dividend"],
        interest=sums["interest"],
        fees=-sums["fee"],
        bought=-sums["buy"],
        sold=sums["sell"],
        transactions=len(rows),
        other=sorted(
            (OtherTypeOut(type=k, count=len(v), amount=sum(v, ZERO)) for k, v in other.items()),
            key=lambda o: -abs(o.amount),
        ),
    )


def _realized(conn: Connection, year: int, as_of: datetime) -> dict[int, RealizedOut]:
    """Per account, the newest Gains & Losses import of the tax year known by `as_of` (one import
    is one account's whole year)."""
    rows = conn.execute(
        text(
            """
            WITH newest AS (
                SELECT DISTINCT ON (account_id) account_id, doc_id, known_at
                FROM realized_gain
                WHERE known_at <= :t AND tax_year = :y
                ORDER BY account_id, known_at DESC, doc_id DESC
            )
            SELECT r.account_id, n.known_at AS imported_at, count(*) AS lots,
                   sum(r.gain) AS gain, sum(r.proceeds) AS proceeds, sum(r.cost_basis) AS cost,
                   coalesce(sum(r.gain) FILTER (WHERE r.term = 'short'), 0) AS short_term,
                   coalesce(sum(r.gain) FILTER (WHERE r.term = 'long'), 0) AS long_term,
                   coalesce(sum(r.gain) FILTER (WHERE r.term IS NULL), 0) AS unknown_term
            FROM realized_gain r JOIN newest n USING (account_id, doc_id)
            GROUP BY r.account_id, n.known_at
            """
        ),
        {"t": as_of, "y": year},
    ).all()
    return {
        int(r.account_id): RealizedOut(
            gain=r.gain,
            short_term=r.short_term,
            long_term=r.long_term,
            unknown_term=r.unknown_term,
            proceeds=r.proceeds,
            cost_basis=r.cost,
            lots=r.lots,
            imported_at=r.imported_at,
        )
        for r in rows
    }


def _contributions_for_year(conn: Connection, year: int, as_of: datetime) -> dict[int, Decimal]:
    """Per account with tax-year notes dated from 1 January of the year to the end of the next
    (a contribution for a year can be made until the April deadline after it), the year's total."""
    out: dict[int, Decimal] = {}
    for r in conn.execute(
        text(
            """
            SELECT account_id, type, description FROM (
                SELECT DISTINCT ON (account_id, source_id)
                       account_id, type, description, transaction_date
                FROM account_transaction WHERE known_at <= :t
                ORDER BY account_id, source_id, known_at DESC
            ) v
            WHERE transaction_date BETWEEN :start AND :end AND type ILIKE '%contribution%'
            """
        ),
        {"t": as_of, "start": date(year, 1, 1), "end": date(year + 1, 12, 31)},
    ):
        note = contribution_note(str(r.type), r.description)
        if note is None:
            continue
        account_id = int(r.account_id)
        out.setdefault(account_id, ZERO)
        if note[0] == year:
            out[account_id] += note[1]
    return out


class _Coverage(NamedTuple):
    start: date | None  # the earliest date a successful sync asked from
    end: date | None  # the latest date a successful sync reached
    synced_at: datetime | None  # the newest successful sync
    last_error: str | None  # the newest sync's refusal, if it was refused


STALE_DAYS = 3  # a sync this many days behind the year's end (or today) misses part of it


def _coverage(conn: Connection, as_of: datetime) -> dict[int, _Coverage]:
    """What every sync known by `as_of` read, per account, put together."""
    return {
        int(r.account_id): _Coverage(r.start, r.end, r.synced_at, r.last_error)
        for r in conn.execute(
            text(
                """
                SELECT account_id,
                       min(window_start) FILTER (WHERE error IS NULL) AS start,
                       max(window_end) FILTER (WHERE error IS NULL) AS end,
                       max(known_at) FILTER (WHERE error IS NULL) AS synced_at,
                       (array_agg(error ORDER BY known_at DESC))[1] AS last_error
                FROM transaction_sync WHERE known_at <= :t
                GROUP BY account_id
                """
            ),
            {"t": as_of},
        )
    }


def _history(cover: _Coverage | None, year: int, today: date) -> tuple[History, str | None]:
    if cover is None:
        return "none", "Transactions have not been synced for this account yet."
    if cover.start is None or cover.end is None:
        return "error", f"The broker did not return this account's transactions: {cover.last_error}"
    late_start = cover.start > date(year, 1, 1)
    stale = (min(date(year, 12, 31), today) - cover.end).days > STALE_DAYS
    if not late_start and not stale:
        return "full", None
    gaps = []
    if late_start:
        gaps.append(f"they start {_day(cover.start)}")
    if stale:
        gaps.append(f"last synced up to {_day(cover.end)}")
    if cover.last_error:
        gaps.append(f"the newest sync was refused ({cover.last_error})")
    return "partial", f"Transactions incomplete: {'; '.join(gaps)}."


def _day(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def build_year(conn: Connection, year: int, as_of: datetime) -> YearResponse:
    today = as_of.astimezone(NY).date()
    first, last = date(year, 1, 1), min(date(year, 12, 31), today)
    accounts = _accounts(conn, year, as_of)
    if not accounts:
        raise HTTPException(404, "no accounts yet: import your positions to start")

    # The newest version of each transaction known by as_of; its date decides the year, so a
    # correction that moves a date moves it between years too.
    txns: dict[int, list[tuple[str, str | None, Decimal]]] = defaultdict(list)
    for r in conn.execute(
        text(
            """
            SELECT account_id, type, description, amount FROM (
                SELECT DISTINCT ON (account_id, source_id)
                       account_id, type, description, amount, transaction_date
                FROM account_transaction WHERE known_at <= :t
                ORDER BY account_id, source_id, known_at DESC
            ) v
            WHERE transaction_date BETWEEN :start AND :end
            """
        ),
        {"t": as_of, "start": first, "end": last},
    ):
        txns[int(r.account_id)].append((str(r.type), r.description, Decimal(r.amount)))

    coverage = _coverage(conn, as_of)
    realized = _realized(conn, year, as_of)
    for_year = _contributions_for_year(conn, year, as_of)

    open_by_account: dict[int, tuple[Decimal, Decimal | None, Decimal | None]] = {}
    x = look_through(conn, as_of)
    if x.snapshot_as_of:
        for a in build_holdings(conn, x, as_of).accounts:
            open_by_account[a.account_id] = (a.latest_value, a.cost_basis, a.gain)

    out: list[YearAccountOut] = []
    for account_id, broker, name, closed in accounts:
        cover = coverage.get(account_id)
        history, note = _history(cover, year, today)
        none: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
        value, cost, gain = none if closed else open_by_account.get(account_id, none)
        out.append(
            YearAccountOut(
                **_money(txns.get(account_id, [])).model_dump(),
                account_id=account_id,
                broker=broker,
                name=name,
                retirement="ira" in name.lower(),
                contributions_for_year=for_year.get(account_id),
                closed=closed,
                history=history,
                history_note=note,
                synced_at=cover.synced_at if cover else None,
                realized=realized.get(account_id),
                value=value,
                cost_basis=cost,
                costed_value=cost + gain if cost is not None and gain is not None else None,
                unrealized=gain,
            )
        )
    out.sort(key=lambda a: (a.closed, -(a.value or ZERO)))

    totals = _money([t for a in out for t in txns.get(a.account_id, [])])
    with_realized = [a.realized for a in out if a.realized is not None]
    realized_total = (
        RealizedOut(
            gain=sum((r.gain for r in with_realized), ZERO),
            short_term=sum((r.short_term for r in with_realized), ZERO),
            long_term=sum((r.long_term for r in with_realized), ZERO),
            unknown_term=sum((r.unknown_term for r in with_realized), ZERO),
            proceeds=sum((r.proceeds for r in with_realized), ZERO),
            cost_basis=sum((r.cost_basis for r in with_realized), ZERO),
            lots=sum(r.lots for r in with_realized),
            imported_at=max(r.imported_at for r in with_realized),
        )
        if with_realized
        else None
    )
    valued = [a.value for a in out if a.value is not None]
    noted = [a.contributions_for_year for a in out if a.contributions_for_year is not None]
    costed = [a for a in out if a.cost_basis is not None and a.unrealized is not None]

    years = sorted(
        {
            int(r.y)
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT extract(year FROM transaction_date) AS y
                    FROM account_transaction WHERE known_at <= :t
                    UNION
                    SELECT DISTINCT tax_year FROM realized_gain WHERE known_at <= :t
                    """
                ),
                {"t": as_of},
            )
        }
        | {today.year},
        reverse=True,
    )
    notes = [
        "Money in counts deposits and IRA contributions by the date the cash arrived. "
        "Contributions for the tax year come from E*TRADE's notes on each contribution (\"TY "
        f'{year}"), so one made early next year for {year} counts here.',
        "Moves between an account's cash and margin sides are not money in or out.",
        "A transfer between two of your accounts is money out of one and into the other: it adds "
        "to both, so the headline is net money in, which counts only new money.",
        "An account closed during the year still counts for that year's money and gains.",
        "Realized gains are E*TRADE's own figures from its Gains & Losses download. They are "
        "estimates until your 1099-B.",
        "Unrealized gain is what your holdings are worth now less what you paid, since you bought "
        "them, not since the year began.",
    ]
    return YearResponse(
        year=year,
        as_of=as_of,
        years=years,
        accounts=out,
        totals=YearTotalsOut(
            **totals.model_dump(),
            contributions_for_year=sum(noted, ZERO) if noted else None,
            realized=realized_total,
            realized_missing=[a.name for a in out if a.realized is None],
            history_missing=[a.name for a in out if a.history != "full"],
            value=sum(valued, ZERO) if valued else None,
            cost_basis=sum((a.cost_basis or ZERO for a in costed), ZERO) if costed else None,
            costed_value=sum((a.costed_value or ZERO for a in costed), ZERO) if costed else None,
            unrealized=sum((a.unrealized or ZERO for a in costed), ZERO) if costed else None,
        ),
        notes=notes,
    )


@router.get("/portfolio/year", response_model=YearResponse)
def portfolio_year(
    conn: Annotated[Connection, Depends(get_conn)],
    year: int | None = None,
    as_of: datetime | None = None,
) -> YearResponse:
    when = as_of or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    which = year or when.astimezone(NY).year
    if which > when.astimezone(NY).year:
        raise HTTPException(422, f"{which} has not started yet")
    return build_year(conn, which, when)
