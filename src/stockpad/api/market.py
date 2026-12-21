"""The general market for the ticker tape: `GET /market/tape?as_of=`.

The watchlist in `core/market.py` (the broad index funds and the largest US companies), each with
its latest price and change since the last close, worked out exactly as for your holdings (ADR
0022): the newer of its newest daily close and its newest 15-minute-delayed minute bar, both known
by `as_of`. A ticker without any price known by then is left out, not guessed. Read-only, display
only, no login.

Prices are read by ticker, not by company: a company can carry several tickers at once (GOOGL,
GOOG and the GOOGM/GOOGN notes; JPM and its preferreds; META and METAM), and reading by company
would take the two newest closes from two different tickers on the same day. The company sheet
reads its latest price the same way (`latest_prices`), so it agrees with the tape.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import Connection, text

from stockpad.api.holdings import Latest, MinuteBar, pick_latest
from stockpad.api.portfolio import get_conn
from stockpad.core.market import INDEXES, market_securities

router = APIRouter()


class TapeItemOut(BaseModel):
    company_id: int
    ticker: str
    name: str
    index: bool  # a broad index fund rather than one company
    price: Decimal
    at: datetime  # when that price was current (a minute bar's end, or 4 PM New York)
    delayed: bool  # from the 15-minute-delayed minute bars, not a daily close
    change_return: Decimal | None  # since the last close before that price


class TapeResponse(BaseModel):
    items: list[TapeItemOut]


def _two_closes(
    conn: Connection, securities: dict[str, int], as_of: datetime
) -> dict[str, list[tuple[date, Decimal]]]:
    """The newest two closes per ticker known by `as_of`, newest first."""
    rows = conn.execute(
        text(
            """
            SELECT ticker, d, c FROM (
                SELECT ticker, (ts AT TIME ZONE 'America/New_York')::date AS d, c,
                       row_number() OVER (PARTITION BY ticker ORDER BY ts DESC) AS rn
                FROM price_bar_valid
                WHERE ticker = ANY(:t) AND security_id = ANY(:ids) AND known_at <= :as_of
            ) x WHERE rn <= 2 ORDER BY ticker, d DESC
            """
        ),
        {"t": list(securities), "ids": list(securities.values()), "as_of": as_of},
    ).all()
    out: dict[str, list[tuple[date, Decimal]]] = {}
    for r in rows:
        out.setdefault(str(r.ticker), []).append((r.d, Decimal(r.c)))
    return out


def _newest_bars(
    conn: Connection, securities: dict[str, int], as_of: datetime
) -> tuple[dict[str, MinuteBar], dict[str, tuple[date, Decimal]]]:
    """Per ticker, known by `as_of` and within a week: the newest minute bar, and the newest
    regular-session minute (9:30 to 4 PM New York) as (its date, close)."""
    params = {
        "t": list(securities),
        "ids": list(securities.values()),
        "as_of": as_of,
        "since": as_of - timedelta(days=7),
    }
    newest = conn.execute(
        text(
            """
            SELECT DISTINCT ON (ticker) ticker, ts, c FROM intraday_bar
            WHERE ticker = ANY(:t) AND security_id = ANY(:ids)
              AND known_at <= :as_of AND ts > :since
            ORDER BY ticker, ts DESC
            """
        ),
        params,
    ).all()
    regular = conn.execute(
        text(
            """
            SELECT DISTINCT ON (ticker) ticker, (ts AT TIME ZONE 'America/New_York')::date AS d, c
            FROM intraday_bar
            WHERE ticker = ANY(:t) AND security_id = ANY(:ids)
              AND known_at <= :as_of AND ts > :since
              AND (ts AT TIME ZONE 'America/New_York')::time >= '09:30'
              AND (ts AT TIME ZONE 'America/New_York')::time < '16:00'
            ORDER BY ticker, ts DESC
            """
        ),
        params,
    ).all()
    return (
        {str(r.ticker): MinuteBar(r.ts + timedelta(minutes=1), Decimal(r.c)) for r in newest},
        {str(r.ticker): (r.d, Decimal(r.c)) for r in regular},
    )


def latest_prices(
    conn: Connection, securities: dict[str, int], as_of: datetime
) -> dict[str, Latest]:
    """Each ticker's latest price known by `as_of`: the newer of its newest daily close and its
    newest minute bar, with the close its change is measured from. `securities` maps a ticker to
    its company, so bars another company stored under the same ticker do not mix in. A ticker with
    no price known by then is left out."""
    if not securities:
        return {}
    closes = _two_closes(conn, securities, as_of)
    minute_bars, session_last = _newest_bars(conn, securities, as_of)
    out: dict[str, Latest] = {}
    for ticker in securities:
        bars = closes.get(ticker, [])
        latest = pick_latest(
            bars[0] if bars else None,
            bars[1] if len(bars) > 1 else None,
            minute_bars.get(ticker),
            session_last.get(ticker),
        )
        if latest is not None:
            out[ticker] = latest
    return out


def build_tape(conn: Connection, as_of: datetime) -> TapeResponse:
    securities = market_securities(conn)
    ids = list(securities.values())
    if not ids:
        return TapeResponse(items=[])
    prices = latest_prices(conn, securities, as_of)
    names = {
        int(r.id): str(r.name)
        for r in conn.execute(
            text("SELECT id, name FROM entity WHERE id = ANY(:ids)"), {"ids": ids}
        ).all()
    }
    items = []
    for ticker, sid in securities.items():
        latest = prices.get(ticker)
        if latest is None:
            continue
        change = (
            (latest.price / latest.prev_close - 1).quantize(Decimal("0.000001"))
            if latest.prev_close
            else None
        )
        items.append(
            TapeItemOut(
                company_id=sid,
                ticker=ticker,
                name=names.get(sid, ticker),
                index=ticker in INDEXES,
                price=latest.price,
                at=latest.at,
                delayed=latest.delayed,
                change_return=change,
            )
        )
    return TapeResponse(items=items)


@router.get("/market/tape", response_model=TapeResponse)
def market_tape(
    conn: Annotated[Connection, Depends(get_conn)], as_of: datetime | None = None
) -> TapeResponse:
    return build_tape(conn, as_of or datetime.now(UTC))
