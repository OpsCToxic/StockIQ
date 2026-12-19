"""The Import page's endpoints and the portfolio-first Home endpoint (ADR 0016). Needs `make up`
and `make migrate`. Everything runs in one transaction that is rolled back; the raw store is in
memory and the follow-up pipeline is not started."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text

from stockiq.api.app import app
from stockiq.api.imports import get_raw_store
from stockiq.api.portfolio import get_conn
from stockiq.api.review import get_write_conn
from stockiq.core.db import get_engine
from stockiq.core.storage import StoredRaw

pytestmark = pytest.mark.integration


class MemoryStore:
    def __init__(self) -> None:
        self.puts: list[str] = []

    def put(
        self, source: str, source_id: str, ext: str, body: bytes, fetched_at: datetime
    ) -> StoredRaw:
        self.puts.append(source_id)
        return StoredRaw(uri=f"mem://{source}/{source_id}.{ext}", hash="h" + str(len(body)))

    def get(self, uri: str) -> bytes:
        raise NotImplementedError


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, account, document, review_queue CASCADE"))
        app.dependency_overrides[get_conn] = lambda: c
        app.dependency_overrides[get_write_conn] = lambda: c
        app.dependency_overrides[get_raw_store] = MemoryStore
        yield c
        app.dependency_overrides.clear()
        trans.rollback()


def _seed(conn: Connection, tickers: dict[str, str]) -> dict[str, int]:
    ids = {}
    for t, kind in tickers.items():
        eid = conn.execute(
            text("INSERT INTO entity (name, type) VALUES (:n, :k) RETURNING id"),
            {"n": f"{t} Inc", "k": kind},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
                "VALUES (:e, :t, 'ticker', 'test', '2020-01-01')"
            ),
            {"e": eid, "t": t},
        )
        ids[t] = int(eid)
    return ids


def _bar(conn: Connection, eid: int, ticker: str, day: str, close: str) -> None:
    conn.execute(
        text(
            "INSERT INTO price_bar (security_id, ticker, ts, o, h, l, c, v, source, known_at) "
            "VALUES (:s, :t, :ts, :c, :c, :c, :c, 1, 'test', :ts)"
        ),
        {"s": eid, "t": ticker, "ts": f"{day}T21:00:00Z", "c": Decimal(close)},
    )


ROWS = "Symbol,Quantity,Value,Cost\nAAPL,10,2000,1500\nMSFT,4,,1521\nCASH,100\n"


def test_rows_import_prices_unvalued_rows_and_reports_them(conn: Connection) -> None:
    ids = _seed(conn, {"AAPL": "company", "MSFT": "company"})
    _bar(conn, ids["MSFT"], "MSFT", "2026-11-05", "400")
    _bar(conn, ids["MSFT"], "MSFT", "2026-11-06", "410")
    body = (
        TestClient(app)
        .post(
            "/import/holdings",
            json={"format": "rows", "content": ROWS, "account_name": "Test", "run_pipeline": False},
        )
        .json()
    )
    assert body["status"] == "imported", body
    assert body["positions"] == 2 and Decimal(body["cash"]) == 100
    assert set(body["priced_from_closes"]) == {"MSFT"}
    assert body["pipeline"] is None
    msft = conn.execute(text("SELECT market_value, qty FROM holding WHERE ticker = 'MSFT'")).one()
    assert (msft.market_value, msft.qty) == (Decimal("1640.00"), 4)
    assert (
        conn.execute(
            text("SELECT count(*) FROM document WHERE source = 'positions_csv'")
        ).scalar_one()
        == 1
    )


def test_rows_import_refuses_when_no_price_is_known(conn: Connection) -> None:
    _seed(conn, {"AAPL": "company", "MSFT": "company"})
    body = (
        TestClient(app)
        .post("/import/holdings", json={"format": "rows", "content": ROWS, "run_pipeline": False})
        .json()
    )
    assert body["status"] == "invalid"
    assert "MSFT" in body["message"] and "price" in body["message"]
    assert conn.execute(text("SELECT count(*) FROM holding")).scalar_one() == 0


def test_unresolved_symbol_writes_nothing_and_queues_it(conn: Connection) -> None:
    _seed(conn, {"AAPL": "company"})
    body = (
        TestClient(app)
        .post(
            "/import/holdings",
            json={"format": "rows", "content": "AAPL,1,100\nZZZQ,1,50\n", "run_pipeline": False},
        )
        .json()
    )
    assert body["status"] == "unresolved"
    (item,) = body["unresolved"]
    assert item["symbol"] == "ZZZQ" and item["review_id"] is not None
    assert conn.execute(text("SELECT count(*) FROM holding")).scalar_one() == 0
    assert conn.execute(text("SELECT count(*) FROM document")).scalar_one() == 0
    assert TestClient(app).get("/review").json()["pending_total"] == 1


def test_etrade_export_imports_through_the_api(conn: Connection) -> None:
    from pathlib import Path

    _seed(conn, {"AAPL": "company", "MSFT": "company", "VOO": "fund"})
    content = (
        Path(__file__).parents[1] / "fixtures" / "etrade_csv" / "PortfolioDownload.csv"
    ).read_text()
    body = (
        TestClient(app)
        .post(
            "/import/holdings",
            json={"format": "etrade_csv", "content": content, "run_pipeline": False},
        )
        .json()
    )
    assert body["status"] == "imported", body
    assert body["positions"] == 3 and Decimal(body["total_value"]) == 5500
    assert body["account_name"] == "All brokerage accounts"


def test_holdings_endpoint_shows_the_days_change_and_who_is_priced(conn: Connection) -> None:
    ids = _seed(conn, {"AAPL": "company", "MSFT": "company"})
    _bar(conn, ids["MSFT"], "MSFT", "2026-11-05", "400")
    _bar(conn, ids["MSFT"], "MSFT", "2026-11-06", "410")
    _bar(conn, ids["AAPL"], "AAPL", "2026-11-05", "200")  # no bar on the newest day
    client = TestClient(app)
    assert client.get("/portfolio/holdings").status_code == 404
    client.post(
        "/import/holdings",
        json={
            "format": "rows",
            "content": ROWS,
            "as_of": "2026-11-07T00:00:00Z",
            "run_pipeline": False,
        },
    )
    body = client.get("/portfolio/holdings").json()
    assert Decimal(body["total_value"]) == Decimal("2000") + Decimal("1640") + 100
    assert body["price_date"] == "2026-11-06"
    assert Decimal(body["day_change"]) == 40  # 4 x (410 - 400)
    assert body["priced"] == 1 and body["unpriced"] == ["AAPL"]
    rows = {h["ticker"]: h for h in body["holdings"]}
    assert rows["MSFT"]["kind"] == "stock" and Decimal(rows["MSFT"]["day_return"]) == Decimal(
        "0.025"
    )
    assert rows["MSFT"]["top_company"] == "MSFT Inc" and rows["MSFT"]["companies"] == 1
    assert rows["AAPL"]["day_change"] is None
    # Price paid: the broker's total cost over the quantity, and the gain against it.
    assert Decimal(rows["MSFT"]["price_paid"]) == Decimal("380.25")
    assert Decimal(rows["MSFT"]["gain"]) == Decimal("119.00")  # 1640 - 1521
    assert Decimal(rows["AAPL"]["gain_share"]).quantize(Decimal("0.0001")) == Decimal("0.3333")
    assert Decimal(body["cost_basis"]) == 3021 and Decimal(body["gain"]) == 619
    assert body["uncosted"] == []
    exposure = client.get("/portfolio/exposure").json()
    paid = {h["holding"]: h for h in exposure["holdings"]}
    assert Decimal(paid["MSFT"]["price_paid"]) == Decimal("380.25")
    assert Decimal(paid["AAPL"]["gain"]) == 500
    # Point in time: before the import was known, there is no snapshot.
    assert (
        client.get("/portfolio/holdings", params={"as_of": "2026-11-06T00:00:00Z"}).status_code
        == 404
    )
    assert datetime.now(UTC)  # imported for parity with the other tests
