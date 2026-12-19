"""Attribution reads only what was known at `report_as_of`. Needs `make up` and `make migrate`."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.modules.attribution.daily import (
    AttributionData,
    DayAttribution,
    Unattributable,
    attribute_day,
    attribute_range,
    load_attribution_data,
)

pytestmark = [pytest.mark.integration, pytest.mark.pit]

N = 320


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, account, document, factor_return CASCADE"))
        yield c
        trans.rollback()


def _weekdays(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _close(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 21, tzinfo=UTC)


def _seed(conn: Connection, snapshot_known: datetime, snapshot_day: date) -> list[date]:
    """One holding that tracks the market at beta 1.5 with a little noise, 100 shares."""
    rng = np.random.default_rng(5)
    cal = _weekdays(N)
    eid = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('Test Co', 'company') RETURNING id")
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, 'TST', 'ticker', 'test', '1970-01-01')"
        ),
        {"e": eid},
    )
    mkt = rng.normal(0, 0.01, N)
    price = 100.0
    for i, day in enumerate(cal):
        if i:
            price *= 1 + 1.5 * mkt[i] + rng.normal(0, 0.002)
        conn.execute(
            text(
                "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
                "VALUES (:s, 'TST', :ts, :p, :p, :p, :p, 1, 'test', :ts)"
            ),
            {"s": eid, "ts": _close(day), "p": price},
        )
        for factor, value in (
            ("Mkt-RF", mkt[i]),
            ("SMB", rng.normal(0, 0.004)),
            ("HML", rng.normal(0, 0.004)),
            ("MOM", rng.normal(0, 0.004)),
            ("RF", 0.0001),
        ):
            conn.execute(
                text(
                    "INSERT INTO factor_return (factor, date, ret, source, known_at) "
                    "VALUES (:f, :d, :r, 'test', :k)"
                ),
                {"f": factor, "d": day, "r": float(value), "k": _close(day)},
            )
    acct = int(
        conn.execute(
            text("INSERT INTO account (broker, name) VALUES ('t', 'a') RETURNING id")
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO holding "
            "(account_id, security_id, as_of, qty, ticker, market_value, known_at) "
            "VALUES (:a, :s, :asof, 100, 'TST', 10000, :k)"
        ),
        {"a": acct, "s": eid, "asof": _close(snapshot_day), "k": snapshot_known},
    )
    conn.execute(
        text(
            "INSERT INTO cash_balance (account_id, as_of, amount, known_at) "
            "VALUES (:a, :asof, 500, :k)"
        ),
        {"a": acct, "asof": _close(snapshot_day), "k": snapshot_known},
    )
    return cal


def _data(conn: Connection, report: datetime) -> AttributionData:
    data = load_attribution_data(conn, report)
    assert data is not None
    return data


def test_the_parts_sum_to_the_portfolio_change_and_the_market_does_the_work(
    conn: Connection,
) -> None:
    cal = _seed(conn, snapshot_known=_close(_weekdays(N)[-1]), snapshot_day=_weekdays(N)[-1])
    data = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    day = cal[-10]
    result = attribute_day(data, day)
    assert isinstance(result, DayAttribution)
    assert sum(result.dollars.values()) == pytest.approx(result.change)
    # A pure market follower: the market part is most of the move, the specific part is small.
    assert abs(result.dollars["specific"]) < abs(result.dollars["market"])
    assert result.start_value > 500  # holdings at the previous close plus the 500 of cash


def test_days_before_the_snapshot_are_flagged_pro_forma(conn: Connection) -> None:
    cal = _seed(conn, snapshot_known=_close(_weekdays(N)[-1]), snapshot_day=_weekdays(N)[-1])
    data = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    early = attribute_day(data, cal[-50])
    assert isinstance(early, DayAttribution) and early.pro_forma
    assert early.holdings[0].start_value > 0


def test_a_snapshot_published_after_the_report_date_is_not_used(conn: Connection) -> None:
    _seed(conn, snapshot_known=datetime(2031, 1, 1, tzinfo=UTC), snapshot_day=cal_last())
    assert load_attribution_data(conn, datetime(2030, 1, 1, tzinfo=UTC)) is None


def cal_last() -> date:
    return _weekdays(N)[-1]


def test_accounts_are_added_up_and_a_retired_one_stops_counting_from_then(
    conn: Connection,
) -> None:
    _seed(conn, snapshot_known=_close(cal_last()), snapshot_day=cal_last())
    conn.execute(
        text(
            """
            WITH second AS (INSERT INTO account (broker, name) VALUES ('t', 'b') RETURNING id)
            INSERT INTO holding
                (account_id, security_id, as_of, qty, ticker, market_value, known_at)
            SELECT second.id, h.security_id, h.as_of, 50, 'TST', 5000, h.known_at
            FROM holding h, second
            """
        )
    )
    both = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    assert [h.qty for h in both.holdings] == [150.0]  # one holding, not one per account

    conn.execute(text("UPDATE account SET retired_at = '2029-01-01' WHERE name = 'a'"))
    after = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    assert [h.qty for h in after.holdings] == [50.0] and after.cash == 0.0
    # A report made before the retirement was known still sees both accounts.
    before = _data(conn, datetime(2028, 6, 1, tzinfo=UTC))
    assert [h.qty for h in before.holdings] == [150.0] and before.cash == 500.0


def test_a_day_whose_factors_were_not_yet_published_cannot_be_explained(
    conn: Connection,
) -> None:
    cal = _weekdays(N)
    _seed(conn, snapshot_known=_close(cal[10]), snapshot_day=cal[10])
    report = _close(cal[-30])  # the last 29 days had not happened or been published
    data = _data(conn, report)
    result = attribute_day(data, cal[-5])
    assert isinstance(result, Unattributable)
    assert "no factor returns known" in result.reason


def test_the_betas_for_a_day_use_only_days_before_it(conn: Connection) -> None:
    cal = _seed(conn, snapshot_known=_close(cal_last()), snapshot_day=cal_last())
    data = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    day = cal[290]
    first = attribute_day(data, day)
    # Wreck the data on and after the day: an estimate that only looks back must not change.
    changed = type(data)(
        data.report_as_of,
        data.snapshot_as_of,
        data.cash,
        data.factors,
        [
            type(h)(
                h.security_id,
                h.name,
                h.ticker,
                h.qty,
                h.closes,
                h.returns,
                h.excess.where([d < day for d in h.excess.index], 9.0),
            )
            for h in data.holdings
        ],
    )
    second = attribute_day(changed, day)
    assert isinstance(first, DayAttribution) and isinstance(second, DayAttribution)
    assert first.holdings[0].r_squared == second.holdings[0].r_squared
    assert first.holdings[0].n == second.holdings[0].n == 252


def test_a_range_skips_days_it_cannot_explain(conn: Connection) -> None:
    cal = _seed(conn, snapshot_known=_close(cal_last()), snapshot_day=cal_last())
    data = _data(conn, datetime(2030, 1, 1, tzinfo=UTC))
    days = attribute_range(data, cal[0], cal[-1])
    # The first 120 days have too little earlier history to estimate betas.
    assert days and days[0].day >= cal[120]
    assert all(isinstance(d, DayAttribution) for d in days)
