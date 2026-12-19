"""Needs `make up` and `make migrate`. Both dependencies run in one transaction that is rolled back,
so no test commits a row to the real database."""

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text

from stockiq.api.app import app
from stockiq.api.portfolio import get_conn
from stockiq.api.review import get_write_conn
from stockiq.core.db import get_engine

pytestmark = pytest.mark.integration


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, entity_alias, review_queue CASCADE"))
        app.dependency_overrides[get_conn] = lambda: c
        app.dependency_overrides[get_write_conn] = lambda: c
        yield c
        app.dependency_overrides.clear()
        trans.rollback()


def _entity(conn: Connection, name: str, alias: str) -> int:
    eid = conn.execute(
        text("INSERT INTO entity (name, type) VALUES (:n, 'company') RETURNING id"), {"n": name}
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO entity_alias (entity_id, alias, kind, source, valid_from) "
            "VALUES (:e, :a, 'name', 'sec_tickers', '1970-01-01')"
        ),
        {"e": eid, "a": alias},
    )
    return int(eid)


def _queue(conn: Connection, proposed: int, name: str = "T Rowe Price Group Inc") -> int:
    return int(
        conn.execute(
            text(
                """
                INSERT INTO review_queue
                    (source, source_ref, mention, candidates, proposed_entity_id,
                     confidence, method)
                VALUES ('etf_holdings', :ref, CAST(:m AS jsonb), CAST(:c AS jsonb), :e, 0.89,
                        'fuzzy_name')
                RETURNING id
                """
            ),
            {
                "ref": f"doc:1:{name}",
                "m": json.dumps({"name": name, "cusip": "74144T108"}),
                "c": json.dumps(
                    [
                        {
                            "entity_id": proposed,
                            "name": "PRICE T ROWE GROUP INC",
                            "score": "1.0",
                            "via": "name",
                        }
                    ]
                ),
                "e": proposed,
            },
        ).scalar_one()
    )


def test_the_queue_lists_pending_items_with_the_proposal(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    qid = _queue(conn, eid)
    body = TestClient(app).get("/review").json()
    assert body["pending_total"] == 1
    (item,) = body["items"]
    assert item["id"] == qid
    assert item["mention"]["name"] == "T Rowe Price Group Inc"
    assert item["proposed_entity_id"] == eid and item["proposed"] == "PRICE T ROWE GROUP INC"
    assert item["candidates"][0]["entity_id"] == eid


def test_accepting_teaches_the_resolver_and_closes_the_item(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    qid = _queue(conn, eid)
    client = TestClient(app)
    assert client.post(f"/review/{qid}/accept", json={"entity_id": eid}).status_code == 204
    learned = (
        conn.execute(
            text("SELECT kind FROM entity_alias WHERE source = 'review' AND entity_id = :e"),
            {"e": eid},
        )
        .scalars()
        .all()
    )
    assert set(learned) == {"name", "cusip"}
    assert client.get("/review").json()["pending_total"] == 0
    again = client.post(f"/review/{qid}/accept", json={"entity_id": eid})
    assert again.status_code == 409


def test_accepting_an_unknown_entity_or_item_is_a_404(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    qid = _queue(conn, eid)
    client = TestClient(app)
    assert client.post(f"/review/{qid}/accept", json={"entity_id": eid + 999}).status_code == 404
    assert client.post("/review/999999/accept", json={"entity_id": eid}).status_code == 404


def test_rejecting_leaves_no_alias_and_cannot_be_repeated(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    qid = _queue(conn, eid)
    client = TestClient(app)
    assert client.post(f"/review/{qid}/reject").status_code == 204
    assert (
        conn.execute(text("SELECT count(*) FROM entity_alias WHERE source = 'review'")).scalar_one()
        == 0
    )
    assert client.post(f"/review/{qid}/reject").status_code == 409


def test_search_finds_an_entity_by_name(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    _entity(conn, "APPLE INC", "apple")
    hits = TestClient(app).get("/review/search", params={"q": "T Rowe Price Group"}).json()
    assert hits[0]["entity_id"] == eid
    assert TestClient(app).get("/review/search", params={"q": "x"}).status_code == 422


def test_a_body_that_is_not_json_is_refused(conn: Connection) -> None:
    eid = _entity(conn, "PRICE T ROWE GROUP INC", "price t rowe group")
    qid = _queue(conn, eid)
    response = TestClient(app).post(
        f"/review/{qid}/accept",
        content=f"entity_id={eid}",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 422
