"""The latest price on Home is a known-time read (ADR 0022): a minute bar counts only once it
reached us, and its change is since the last close known by then. Needs `make up` and
`make migrate`."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text

from stockiq.api.holdings import Latest, _newest_bars, _two_closes, pick_latest
from stockiq.core.db import get_engine

pytestmark = [pytest.mark.integration, pytest.mark.pit]

THU_CLOSE = datetime(2026, 12, 17, 21, 0, tzinfo=UTC)  # 4 PM New York
FRI_CLOSE = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
THU_DATE = date(2026, 12, 17)
FRI_DATE = date(2026, 12, 18)
FRI_1030 = datetime(2026, 12, 18, 15, 30, tzinfo=UTC)  # 10:30 AM New York


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, document CASCADE"))
        yield c
        trans.rollback()


def _voo(conn: Connection) -> int:
    voo = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('VOO', 'fund') RETURNING id")
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, 'VOO', 'ticker', 't', '1970-01-01')"
        ),
        {"e": voo},
    )
    for ts, close, known in (
        (THU_CLOSE, 660, THU_CLOSE),
        # Friday's close is only served after midnight New York time on the free plan.
        (FRI_CLOSE, 670, FRI_CLOSE + timedelta(hours=8)),
    ):
        conn.execute(
            text(
                "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
                "VALUES (:s, 'VOO', :ts, :c, :c, :c, :c, 1, 't', :k)"
            ),
            {"s": voo, "ts": ts, "c": close, "k": known},
        )
    return voo


def _bar(conn: Connection, voo: int, ts: datetime, close: int) -> None:
    conn.execute(
        text(
            "INSERT INTO intraday_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
            "VALUES (:s, 'VOO', :ts, :c, :c, :c, :c, 1, 't', :k)"
        ),
        {"s": voo, "ts": ts, "c": close, "k": ts + timedelta(minutes=16)},  # 15 min delayed
    )


def _latest(conn: Connection, voo: int, as_of: datetime) -> Latest | None:
    bars, session_last = _newest_bars(conn, [voo], as_of)
    closes = _two_closes(conn, [voo], as_of)[voo]
    prev = closes[1] if len(closes) > 1 else None
    return pick_latest(closes[0], prev, bars.get(voo), session_last.get(voo))


def test_a_minute_bar_is_not_used_before_it_reached_us(conn: Connection) -> None:
    voo = _voo(conn)
    _bar(conn, voo, FRI_1030, 665)
    bars, _ = _newest_bars(conn, [voo], FRI_1030 + timedelta(minutes=5))
    assert bars == {}  # still inside the 15-minute delay
    latest = _latest(conn, voo, FRI_1030 + timedelta(minutes=20))
    assert latest is not None and latest.price == 665
    assert (latest.prev_close, latest.since) == (Decimal(660), THU_DATE)


def test_before_the_official_close_is_known_the_last_minute_stands_in(conn: Connection) -> None:
    voo = _voo(conn)
    _bar(conn, voo, FRI_CLOSE - timedelta(minutes=1), 669)  # 3:59 PM, the session's last minute
    _bar(conn, voo, FRI_CLOSE + timedelta(hours=3, minutes=30), 672)  # 7:30 PM, after hours
    # Friday 8 PM New York: Massive's Friday close is not served until after midnight.
    latest = _latest(conn, voo, FRI_CLOSE + timedelta(hours=4))
    assert latest is not None and latest.provisional
    assert (latest.price, latest.prev_close, latest.since) == (Decimal(672), 669, FRI_DATE)


def test_once_the_official_close_is_known_the_change_is_since_it(conn: Connection) -> None:
    voo = _voo(conn)
    _bar(conn, voo, FRI_CLOSE - timedelta(minutes=1), 669)
    _bar(conn, voo, FRI_CLOSE + timedelta(hours=3, minutes=30), 672)
    latest = _latest(conn, voo, datetime(2026, 12, 19, 18, 0, tzinfo=UTC))  # Saturday
    assert latest is not None and not latest.provisional
    assert (latest.price, latest.prev_close, latest.since) == (Decimal(672), 670, FRI_DATE)
