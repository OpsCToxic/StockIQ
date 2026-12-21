"""The market's biggest moves, for Explore: `GET /market/movers?window=&as_of=&limit=`.

Top winners and losers across every US company with a daily close (Cameron 2026-12-21): the
newest session known by `as_of` against the session before it, both read by known time, so a
close counts only once it reached us. These are daily closes (Massive serves a day's closes after
midnight New York time), not live prices; the response says which session it is.

`window` is `day` (the default), `week` or `month`: the newest session against the one 1, 5 or 21
sessions before it (Cameron 2026-12-21), counted in sessions actually stored, so holidays do not
shorten a week. A company needs a close on both sessions under the same ticker, so one listed
inside the window is not ranked.

What is left out, so the list is not noise:
- funds and exchange-traded products (leveraged and inverse funds move by design), and commodity
  and volatility pools, which file as companies under SIC 6221;
- stocks whose earlier close was under MIN_PRICE, and those that traded under MIN_DOLLAR_VOLUME
  on the newest session (a thin stock's 80% jump says little);
- a company's other tickers: one row per company, the ticker that traded most (ADR 0006), and each
  move is one ticker's two closes, never two tickers mixed.

The earlier close is put in the new shares for every split known by `as_of` that falls between
the two sessions, so a split is not shown as a crash. A split we have not been told about would be.

Each mover carries the newest news story about it since the earlier session, when there is one.
Read-only, display only: a list of what moved, not a forecast.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.portfolio import get_conn

router = APIRouter()
NY = ZoneInfo("America/New_York")
MIN_PRICE = Decimal(5)
MIN_DOLLAR_VOLUME = Decimal(50_000_000)  # the same bar as breaking news
SESSIONS_BACK = {"day": 1, "week": 5, "month": 21}  # trading sessions, not calendar days
LOOKBACK = timedelta(days=50)  # far enough back to hold 22 sessions across holidays
LEFT_OUT_NEWS = ("opinion", "solicitation")
POOL_SIC = "SIC 6221 %"  # commodity and volatility pools (UVXY, BOIL) file as companies


class MoverOut(BaseModel):
    company_id: int
    ticker: str
    name: str
    close: Decimal
    prev_close: Decimal  # in the new shares if a split fell between the two sessions
    change_return: Decimal
    dollar_volume: Decimal  # close x shares traded that session
    headline: str | None = None  # the newest story about it since the previous session
    headline_url: str | None = None


class MoversResponse(BaseModel):
    window: str  # "day", "week" or "month"
    session: date | None  # the New York date of the newest closes known; None with no prices
    prev_session: date | None  # the session the change is measured from; None if too few stored
    min_price: Decimal
    min_dollar_volume: Decimal
    considered: int  # companies that passed the filters
    winners: list[MoverOut]  # biggest gain first
    losers: list[MoverOut]  # biggest loss first


@dataclass(frozen=True)
class Move:
    company_id: int
    ticker: str
    name: str
    close: Decimal
    prev_close: Decimal
    change: Decimal
    dollar_volume: Decimal


def sessions(conn: Connection, as_of: datetime, back: int = 1) -> list[datetime]:
    """The newest session with closes known by `as_of`, then the one `back` sessions before it
    (left out when that many are not stored)."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ts FROM price_bar
            WHERE known_at <= :t AND ts <= :t AND ts > :since
            ORDER BY ts DESC LIMIT :n
            """
        ),
        {"t": as_of, "since": as_of - LOOKBACK, "n": back + 1},
    ).all()
    days = [r.ts for r in rows]
    return [days[0], days[back]] if len(days) > back else days[:1]


def moves(conn: Connection, as_of: datetime, back: int = 1) -> tuple[list[datetime], list[Move]]:
    """Every company's move from `back` sessions ago to the newest session known by `as_of`, after
    the filters in the module docstring, unsorted."""
    days = sessions(conn, as_of, back)
    if len(days) < 2:
        return days, []
    last, prev = days
    rows = conn.execute(
        text(
            """
            WITH moved AS (
                SELECT a.security_id, a.ticker, e.name, a.c AS close, a.c * a.v AS dollar_volume,
                       b.c * COALESCE((
                           -- the product of every split between the two sessions
                           SELECT exp(sum(ln(s.split_from / s.split_to)))
                           FROM corporate_action_valid s
                           WHERE s.security_id = a.security_id AND s.kind = 'split'
                             AND s.known_at <= :t AND (s.ticker IS NULL OR s.ticker = a.ticker)
                             AND s.split_from > 0 AND s.split_to > 0
                             AND s.ex_date > :prev_date AND s.ex_date <= :last_date
                       ), 1) AS prev_close
                FROM price_bar_valid a
                JOIN price_bar_valid b
                  ON b.security_id = a.security_id AND b.ticker = a.ticker
                 AND b.ts = :prev AND b.known_at <= :t
                JOIN entity e ON e.id = a.security_id AND e.type = 'company'
                WHERE a.ts = :last AND a.known_at <= :t AND b.c > 0 AND a.c > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM edge g JOIN entity sec ON sec.id = g.dst_id
                      WHERE g.src_id = a.security_id AND g.type = 'IN_SECTOR'
                        AND g.known_at <= :t AND sec.name LIKE :pool
                  )
            )
            SELECT DISTINCT ON (security_id) security_id, ticker, name, close, prev_close,
                   dollar_volume
            FROM moved
            WHERE prev_close >= :min_price AND dollar_volume >= :min_volume
            ORDER BY security_id, dollar_volume DESC, ticker
            """
        ),
        {
            "t": as_of,
            "last": last,
            "prev": prev,
            "prev_date": prev.astimezone(NY).date(),
            "last_date": last.astimezone(NY).date(),
            "pool": POOL_SIC,
            "min_price": MIN_PRICE,
            "min_volume": MIN_DOLLAR_VOLUME,
        },
    ).all()
    return days, [
        Move(
            company_id=int(r.security_id),
            ticker=str(r.ticker),
            name=str(r.name),
            close=Decimal(r.close),
            prev_close=Decimal(r.prev_close),
            change=Decimal(r.close) / Decimal(r.prev_close) - 1,
            dollar_volume=Decimal(r.dollar_volume),
        )
        for r in rows
    ]


def _headlines(
    conn: Connection, ids: list[int], since: datetime, as_of: datetime
) -> dict[int, tuple[str, str]]:
    """The newest story about each company known in (since, as_of]: (headline, link)."""
    if not ids:
        return {}
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ON (de.entity_id) de.entity_id, d.title, d.url
            FROM document_entity de
            JOIN news_meta m ON m.doc_id = de.doc_id
            JOIN document d ON d.id = de.doc_id
            WHERE de.entity_id = ANY(:ids) AND de.confidence >= 0.9 AND de.relevance >= 0.5
              AND m.known_at > :since AND m.known_at <= :t
              AND (m.event_type IS NULL OR m.event_type <> ALL(:left_out))
              AND d.title IS NOT NULL AND d.url IS NOT NULL
            ORDER BY de.entity_id, m.known_at DESC, d.id DESC
            """
        ),
        {"ids": ids, "since": since, "t": as_of, "left_out": list(LEFT_OUT_NEWS)},
    ).all()
    return {int(r.entity_id): (str(r.title), str(r.url)) for r in rows}


def _ny_date(ts: datetime) -> date:
    return ts.astimezone(NY).date()


def build_movers(
    conn: Connection, as_of: datetime, limit: int, window: str = "day"
) -> MoversResponse:
    days, all_moves = moves(conn, as_of, SESSIONS_BACK[window])
    ranked = sorted(all_moves, key=lambda m: (m.change, m.ticker))
    losers = [m for m in ranked[:limit] if m.change < 0]
    winners = [m for m in reversed(ranked[-limit:]) if m.change > 0]
    news = (
        _headlines(conn, [m.company_id for m in winners + losers], days[1], as_of)
        if len(days) == 2
        else {}
    )

    def out(m: Move) -> MoverOut:
        story = news.get(m.company_id)
        return MoverOut(
            company_id=m.company_id,
            ticker=m.ticker,
            name=m.name,
            close=m.close,
            prev_close=m.prev_close.quantize(Decimal("0.0001")),
            change_return=m.change.quantize(Decimal("0.000001")),
            dollar_volume=m.dollar_volume.quantize(Decimal(1)),
            headline=story[0] if story else None,
            headline_url=story[1] if story else None,
        )

    return MoversResponse(
        window=window,
        session=_ny_date(days[0]) if days else None,
        prev_session=_ny_date(days[1]) if len(days) == 2 else None,
        min_price=MIN_PRICE,
        min_dollar_volume=MIN_DOLLAR_VOLUME,
        considered=len(all_moves),
        winners=[out(m) for m in winners],
        losers=[out(m) for m in losers],
    )


@router.get("/market/movers", response_model=MoversResponse)
def market_movers(
    conn: Annotated[Connection, Depends(get_conn)],
    as_of: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=25)] = 10,
    window: Annotated[Literal["day", "week", "month"], Query()] = "day",
) -> MoversResponse:
    when = as_of or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return build_movers(conn, when, limit, window)
