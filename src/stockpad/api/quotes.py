"""Recent daily closes for display: the company sheet and What's popping.

Closes known by `as_of`, from `price_bar_valid` (a ticker counts only while it belongs to the
company), adjusted for splits inside the window so a split does not show as a crash. One ticker per
company, so two share classes are not mixed: the caller's choice (the ticker shown beside the
price) when it has bars, otherwise the one with the newest bar, ties broken by name. Display only;
analytics read prices through their own point-in-time paths.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

CALENDAR_DAYS = 45  # about 30 trading days


@dataclass(frozen=True)
class Quote:
    ticker: str
    closes: list[tuple[date, float]]  # oldest first, in today's shares

    @property
    def last(self) -> tuple[date, float]:
        return self.closes[-1]

    @property
    def day_return(self) -> float | None:
        """The newest close over the one before it, minus one."""
        if len(self.closes) < 2 or self.closes[-2][1] == 0:
            return None
        return self.closes[-1][1] / self.closes[-2][1] - 1


def recent_closes(
    conn: Connection,
    ids: list[int],
    as_of: datetime,
    days: int = CALENDAR_DAYS,
    prefer: dict[int, str] | None = None,
) -> dict[int, Quote]:
    if not ids:
        return {}
    since = as_of - timedelta(days=days)
    rows = conn.execute(
        text(
            """
            SELECT security_id, ticker, (ts AT TIME ZONE 'America/New_York')::date AS d, c
            FROM price_bar_valid
            WHERE security_id = ANY(:ids) AND known_at <= :t AND ts > :since
            ORDER BY security_id, ts, ticker
            """
        ),
        {"ids": ids, "t": as_of, "since": since},
    ).all()
    splits: dict[int, dict[date, Decimal]] = defaultdict(dict)
    for r in conn.execute(
        text(
            """
            SELECT security_id, ex_date, split_from, split_to FROM corporate_action_valid
            WHERE security_id = ANY(:ids) AND kind = 'split' AND known_at <= :t
              AND ex_date > :since AND split_from > 0 AND split_to > 0
            """
        ),
        {"ids": ids, "t": as_of, "since": since.date()},
    ):
        splits[int(r.security_id)][r.ex_date] = Decimal(r.split_to) / Decimal(r.split_from)
    by_security: dict[int, list[tuple[str, date, Decimal]]] = defaultdict(list)
    for r in rows:
        by_security[int(r.security_id)].append((r.ticker, r.d, Decimal(r.c)))
    out: dict[int, Quote] = {}
    for security_id, bars in by_security.items():
        wanted = (prefer or {}).get(security_id)
        ticker = bars[-1][0]
        if wanted is not None and any(t == wanted for t, _, _ in bars):
            ticker = wanted
        closes = [(d, c) for t, d, c in bars if t == ticker]
        adjusted = []
        for d, c in closes:
            factor = Decimal(1)
            for ex, f in splits.get(security_id, {}).items():
                if d < ex:  # a close before the split, in the shares of the time
                    factor *= f
            adjusted.append((d, float(c / factor)))
        out[security_id] = Quote(ticker, adjusted)
    return out
