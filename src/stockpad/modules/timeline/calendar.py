"""What's coming: earnings of your companies and the dates that move the whole market (ADR 0025).

Two kinds of dates:

- **Scheduled by a source** (`calendar_event`): expected earnings (Alpha Vantage), FOMC decisions,
  BLS, BEA and Census releases. Read by known time (invariant 2): an event counts once we had
  seen it by `as_of`.
- **By rule**, computed here and never stored: monthly options expiry (the third Friday; quarterly
  ones are "quad witching", also when S&P indexes rebalance), NYSE holidays and early closes,
  weekly jobless claims (Thursday 8:30 ET, Wednesday in a holiday week), and the ISM factory and
  services surveys (usually the first and third business day, 10:00 ET). Rules can miss an
  exception, so these are marked `by_rule`.
- **Yours** (Cameron 2026-12-20): declared dividends of what you hold (Massive, `corporate_action`,
  known from the declaration), and expected 10-K and 10-Q filings of your companies. SEC publishes
  no future filing dates, so a filing is projected 52 weeks after the same form a year earlier and
  marked `by_rule`; none is projected once the company has filed that form again in the 60 days
  before the projected date.

Nothing here predicts how a date will move prices.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text

THURSDAY, FRIDAY = 3, 4


@dataclass(frozen=True)
class Upcoming:
    day: date
    kind: str
    title: str
    time: str | None = None
    entity_id: int | None = None
    ticker: str | None = None
    by_rule: bool = False
    confirmed: bool = False
    url: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def easter(year: int) -> date:
    """Gregorian Easter Sunday (the anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lw = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lw) // 451
    month = (h + lw - 7 * m + 114) // 31
    day = (h + lw - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th weekday (0 Monday) of a month; n = -1 is the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: date, saturday_to_friday: bool = True) -> date | None:
    if d.weekday() == 5:
        return d - timedelta(days=1) if saturday_to_friday else None
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_holidays(year: int) -> dict[date, str]:
    """NYSE full-day closures by its usual rules (New Year's Day on a Saturday is not moved)."""
    days: dict[date, str] = {}

    def add(d: date | None, name: str) -> None:
        if d is not None:
            days[d] = name

    add(_observed(date(year, 1, 1), saturday_to_friday=False), "New Year's Day")
    add(nth_weekday(year, 1, 0, 3), "Martin Luther King Jr. Day")
    add(nth_weekday(year, 2, 0, 3), "Washington's Birthday")
    add(easter(year) - timedelta(days=2), "Good Friday")
    add(nth_weekday(year, 5, 0, -1), "Memorial Day")
    add(_observed(date(year, 6, 19)), "Juneteenth")
    add(_observed(date(year, 7, 4)), "Independence Day")
    add(nth_weekday(year, 9, 0, 1), "Labor Day")
    add(nth_weekday(year, 11, THURSDAY, 4), "Thanksgiving")
    add(_observed(date(year, 12, 25)), "Christmas")
    return days


def nyse_early_closes(year: int) -> dict[date, str]:
    """1 PM closes by NYSE's usual rules: the day after Thanksgiving, and July 3 and Christmas
    Eve when they fall Monday to Thursday and are not holidays themselves."""
    holidays = nyse_holidays(year)
    out = {nth_weekday(year, 11, THURSDAY, 4) + timedelta(days=1): "Day after Thanksgiving"}
    for d, name in (
        (date(year, 7, 3), "Day before Independence Day"),
        (date(year, 12, 24), "Christmas Eve"),
    ):
        if d.weekday() < 4 and d not in holidays:
            out[d] = name
    return out


def _business_day(d: date, holidays: set[date]) -> bool:
    return d.weekday() < 5 and d not in holidays


def by_rule(start: date, end: date) -> list[Upcoming]:
    """Every rule-based market date in [start, end]."""
    out: list[Upcoming] = []
    for year in range(start.year, end.year + 1):
        holidays = nyse_holidays(year)
        for d, name in holidays.items():
            out.append(Upcoming(d, "market_holiday", f"Market closed: {name}", by_rule=True))
        for d, name in nyse_early_closes(year).items():
            out.append(
                Upcoming(d, "early_close", f"Early close (1 PM): {name}", "13:00 ET", by_rule=True)
            )
        for month in range(1, 13):
            opex = nth_weekday(year, month, FRIDAY, 3)
            if opex in holidays:
                opex -= timedelta(days=1)  # expiry moves to Thursday when the Friday is a holiday
            quad = month in (3, 6, 9, 12)
            out.append(
                Upcoming(
                    opex,
                    "quad_witching" if quad else "opex",
                    "Quad witching: quarterly options and futures expiry, index rebalance"
                    if quad
                    else "Monthly options expiry",
                    by_rule=True,
                )
            )
            business = [
                date(year, month, day)
                for day in range(1, 29)
                if _business_day(date(year, month, day), set(holidays))
            ]
            out.append(
                Upcoming(
                    business[0],
                    "ism_manufacturing",
                    "ISM manufacturing survey (usually)",
                    "10:00 ET",
                    by_rule=True,
                )
            )
            out.append(
                Upcoming(
                    business[2],
                    "ism_services",
                    "ISM services survey (usually)",
                    "10:00 ET",
                    by_rule=True,
                )
            )
        d = date(year, 1, 1)
        d += timedelta(days=(THURSDAY - d.weekday()) % 7)
        while d.year == year:
            claims = d - timedelta(days=1) if d in holidays else d
            out.append(
                Upcoming(
                    claims, "jobless_claims", "Weekly jobless claims", "08:30 ET", by_rule=True
                )
            )
            d += timedelta(days=7)
    return sorted((u for u in out if start <= u.day <= end), key=lambda u: (u.day, u.kind))


def scheduled(
    conn: Connection, as_of: datetime, start: date, end: date, entity_ids: list[int]
) -> list[Upcoming]:
    """Events from the sources known by `as_of` in [start, end]: every market-wide release, and
    earnings only for these companies."""
    rows = conn.execute(
        text(
            """
            SELECT scheduled_date, kind, title, scheduled_time, entity_id, ticker, confirmed, url,
                   detail
            FROM calendar_event
            WHERE known_at <= :t AND scheduled_date BETWEEN :start AND :end
              AND (kind <> 'earnings' OR entity_id = ANY(:ids))
            ORDER BY scheduled_date, kind, title
            """
        ),
        {"t": as_of, "start": start, "end": end, "ids": entity_ids},
    ).all()
    return [
        Upcoming(
            r.scheduled_date,
            r.kind,
            r.title,
            r.scheduled_time,
            r.entity_id,
            r.ticker,
            False,
            r.confirmed,
            r.url,
            r.detail or {},
        )  # fmt: skip
        for r in rows
    ]


FILING_FORMS = ("10-K", "10-Q")
YEAR = timedelta(days=364)  # 52 weeks: the same weekday a year on
ALREADY_FILED = timedelta(days=60)


def dividends(
    conn: Connection, as_of: datetime, start: date, end: date, shares: dict[int, float]
) -> list[Upcoming]:
    """Declared dividends known by `as_of` with an ex-date in [start, end], for the securities you
    hold (security id -> shares). One per security and ex-date."""
    if not shares:
        return []
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ON (security_id, ex_date) security_id, ticker, ex_date, pay_date,
                   cash_amount, declared_at
            FROM corporate_action_valid
            WHERE kind = 'dividend' AND known_at <= :t AND ex_date BETWEEN :start AND :end
              AND security_id = ANY(:ids) AND cash_amount IS NOT NULL
            ORDER BY security_id, ex_date, length(ticker), ticker
            """
        ),
        {"t": as_of, "start": start, "end": end, "ids": list(shares)},
    ).all()
    out = []
    for r in rows:
        per_share = float(r.cash_amount)
        held = shares[int(r.security_id)]
        out.append(
            Upcoming(
                day=r.ex_date,
                kind="dividend",
                title=f"{r.ticker} ex-dividend",
                entity_id=int(r.security_id),
                ticker=r.ticker,
                confirmed=True,
                detail={
                    "per_share": per_share,
                    "shares": held,
                    "amount": round(per_share * held, 2),
                    "pay_date": r.pay_date.isoformat() if r.pay_date else None,
                    "declared": r.declared_at.isoformat() if r.declared_at else None,
                },
            )
        )
    return out


def expected_filings(
    conn: Connection, as_of: datetime, start: date, end: date, entity_ids: list[int]
) -> list[Upcoming]:
    """10-K and 10-Q filings these companies are expected to make in [start, end]: the same form
    filed 52 weeks earlier, unless it has been filed again since. Estimates, marked `by_rule`."""
    if not entity_ids:
        return []
    rows = conn.execute(
        text(
            """
            SELECT f.entity_id, f.form, (f.known_at AT TIME ZONE 'America/New_York')::date AS filed,
                   (SELECT a.alias FROM entity_alias a
                    WHERE a.entity_id = f.entity_id AND a.kind = 'ticker' AND a.valid_to IS NULL
                    ORDER BY length(a.alias), a.alias LIMIT 1) AS ticker,
                   e.name
            FROM filing f JOIN entity e ON e.id = f.entity_id
            WHERE f.entity_id = ANY(:ids) AND f.form = ANY(:forms) AND f.known_at <= :t
              AND (f.known_at AT TIME ZONE 'America/New_York')::date
                  BETWEEN :start - (:year)::interval AND :end - (:year)::interval
            ORDER BY f.entity_id, f.form, f.known_at
            """
        ),
        {
            "ids": entity_ids,
            "forms": list(FILING_FORMS),
            "t": as_of,
            "start": start,
            "end": end,
            "year": f"{YEAR.days} days",
        },
    ).all()
    recent = {
        (int(r.entity_id), r.form): r.filed
        for r in conn.execute(
            text(
                """
                SELECT entity_id, form,
                       max((known_at AT TIME ZONE 'America/New_York')::date) AS filed
                FROM filing WHERE entity_id = ANY(:ids) AND form = ANY(:forms) AND known_at <= :t
                GROUP BY entity_id, form
                """
            ),
            {"ids": entity_ids, "forms": list(FILING_FORMS), "t": as_of},
        )
    }
    out: list[Upcoming] = []
    seen: set[tuple[int, str]] = set()
    for r in rows:
        key = (int(r.entity_id), r.form)
        projected = r.filed + YEAR
        last = recent.get(key)
        if key in seen or (last is not None and last > projected - ALREADY_FILED):
            continue
        seen.add(key)
        out.append(
            Upcoming(
                day=projected,
                kind="filing",
                title=f"{r.form} expected",
                entity_id=key[0],
                ticker=r.ticker,
                by_rule=True,
                detail={"form": r.form, "last_year": r.filed.isoformat(), "company": r.name},
            )
        )
    return out
