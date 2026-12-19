"""The look-through loader reads prices and holdings by known time.

Needs `make up` and `make migrate`.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.graph.exposure import Exposure, ExposurePath
from stockiq.modules.attribution.daily import AttributionData
from stockiq.modules.attribution.lookthrough import load_lookthrough_data

pytestmark = [pytest.mark.integration, pytest.mark.pit]

SNAP = datetime(2026, 6, 20, 21, tzinfo=UTC)  # the holdings snapshot, before the bars


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, account, document CASCADE"))
        yield c
        trans.rollback()


def _entity(conn: Connection, name: str, kind: str, ticker: str) -> int:
    eid = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, :k) RETURNING id"),
            {"n": name, "k": kind},
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, :t, 'ticker', 'test', '1970-01-01')"
        ),
        {"e": eid, "t": ticker},
    )
    return eid


def _bars(conn: Connection, security: int, ticker: str, days: list[date], first: float) -> None:
    for i, d in enumerate(days):
        ts = datetime(d.year, d.month, d.day, 21, tzinfo=UTC)
        price = first * (1 + 0.01 * i)
        conn.execute(
            text(
                "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
                "VALUES (:s, :t, :ts, :p, :p, :p, :p, 1, 'test', :ts)"
            ),
            {"s": security, "t": ticker, "ts": ts, "p": price},
        )


def _setup(conn: Connection) -> tuple[int, int, int, Exposure]:
    fund = _entity(conn, "Fund", "fund", "FND")
    priced = _entity(conn, "Priced Co", "company", "PRC")
    unpriced = _entity(conn, "Unpriced Co", "company", "UNP")
    acct = int(
        conn.execute(
            text("INSERT INTO account (broker, name) VALUES ('t', 'a') RETURNING id")
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO holding (account_id, security_id, as_of, qty, ticker, market_value, "
            "known_at) VALUES (:a, :s, :t, 100, 'FND', 10000, :t)"
        ),
        {"a": acct, "s": fund, "t": SNAP},
    )
    days = [date(2026, 6, 25) + timedelta(days=i) for i in range(5)]
    _bars(conn, priced, "PRC", days, 100.0)
    x = Exposure(as_of=SNAP, names={priced: "Priced Co", unpriced: "Unpriced Co"})
    x.paths = [
        ExposurePath(fund, "FND", priced, Decimal("15000"), "swap"),
        ExposurePath(fund, "FND", priced, Decimal("1000"), "fund"),
        ExposurePath(fund, "FND", unpriced, Decimal("500"), "fund"),
    ]
    x.holding_value = {fund: Decimal("10000")}
    return fund, priced, unpriced, x


def _base(report: datetime) -> AttributionData:
    index = pd.Index([date(2026, 6, 25) + timedelta(days=i) for i in range(5)])
    factors = pd.DataFrame(0.0, index=index, columns=["Mkt-RF", "SMB", "HML", "MOM", "RF"])
    return AttributionData(report, SNAP, 0.0, factors, [])


def test_weights_are_exposure_over_the_holdings_value_split_by_kind(conn: Connection) -> None:
    fund, priced, unpriced, x = _setup(conn)
    data = load_lookthrough_data(conn, _base(datetime(2030, 1, 1, tzinfo=UTC)), x)
    weights = {(c, k): w for c, w, k in data.weights[fund]}
    assert weights[(priced, "swap")] == pytest.approx(1.5)  # 15,000 on a 10,000 holding
    assert weights[(priced, "fund")] == pytest.approx(0.1)
    assert weights[(unpriced, "fund")] == pytest.approx(0.05)


def test_a_company_with_no_prices_is_reported_not_silently_dropped(conn: Connection) -> None:
    _, priced, unpriced, x = _setup(conn)
    data = load_lookthrough_data(conn, _base(datetime(2030, 1, 1, tzinfo=UTC)), x)
    assert priced in data.companies and unpriced not in data.companies
    assert data.no_prices == {unpriced: "Unpriced Co"}


def test_bars_known_after_the_report_date_are_not_used(conn: Connection) -> None:
    _, priced, _, x = _setup(conn)
    report = datetime(2026, 6, 27, 22, tzinfo=UTC)  # bars for the 28th and 29th are not yet known
    data = load_lookthrough_data(conn, _base(report), x)
    assert max(data.companies[priced].returns.index) <= date(2026, 6, 27)


def test_weights_use_the_exposures_own_holding_value_not_a_second_read(conn: Connection) -> None:
    """The paths and the value they are shares of come from one read. A holding row that the
    exposure did not count (another account, known by the report date) must not rescale them."""
    fund, priced, _, x = _setup(conn)
    conn.execute(
        text(
            """
            WITH second AS (INSERT INTO account (broker, name) VALUES ('t', 'b') RETURNING id)
            INSERT INTO holding
                (account_id, security_id, as_of, qty, ticker, market_value, known_at)
            SELECT second.id, :s, '2026-06-22', 100, 'FND', 10000, '2026-06-22' FROM second
            """
        ),
        {"s": fund},
    )
    data = load_lookthrough_data(conn, _base(datetime(2030, 1, 1, tzinfo=UTC)), x)
    weights = {(c, k): w for c, w, k in data.weights[fund]}
    assert weights[(priced, "swap")] == pytest.approx(1.5)
