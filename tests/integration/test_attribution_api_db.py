"""The Home page endpoints. Needs `make up` and `make migrate`.

A synthetic snapshot stands in for the real one (a 2x fund over one company), the database runs in
a transaction that is rolled back, and the LLM is a fake: no test can reach the real Claude API,
even with ANTHROPIC_API_KEY set in `.env`.
"""

import dataclasses
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Connection, text

import stockiq.api.attribution as api
from stockiq.api.app import app
from stockiq.api.portfolio import get_conn
from stockiq.api.review import get_write_conn
from stockiq.core.db import get_engine
from stockiq.core.llm import LlmResult
from stockiq.graph.exposure import Exposure, ExposurePath, MaterialCompany
from stockiq.modules.attribution.daily import AttributionData, HoldingData, attribute_range
from stockiq.modules.attribution.lookthrough import CompanyData, LookThroughData

pytestmark = pytest.mark.integration

NY = ZoneInfo("America/New_York")
REPORT = datetime(2030, 1, 1, tzinfo=UTC)
N = 300
MODEL = "test-model"


def weekdays(n: int) -> list[date]:
    out, d = [], date(2025, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


CAL = weekdays(N)
LAST = CAL[-1]


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document, llm_cache CASCADE"))
        app.dependency_overrides[get_conn] = lambda: c
        app.dependency_overrides[get_write_conn] = lambda: c
        yield c
        app.dependency_overrides.clear()
        trans.rollback()


def _company(conn: Connection) -> int:
    return int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('Test Co', 'company') RETURNING id")
        ).scalar_one()
    )


def snapshot(company_id: int) -> api.Snapshot:
    """A 2x fund over one company whose last day falls 15%, which the factors do not explain."""
    rng = np.random.default_rng(1)
    factors = pd.DataFrame(
        rng.normal(0, 0.01, (N, 4)), index=CAL, columns=["Mkt-RF", "SMB", "HML", "MOM"]
    )
    factors["RF"] = 0.0001
    company_r = pd.Series(
        1.1 * factors["Mkt-RF"].to_numpy() + rng.normal(0, 0.003, N), index=CAL, dtype=float
    )
    company_r.iloc[-1] = -0.15
    fund_r = 2.0 * company_r
    closes = pd.Series(50.0 * (1 + fund_r).cumprod().to_numpy(), index=CAL)
    r = fund_r.iloc[1:]
    holding = HoldingData(10, "Test 2x Fund", "TWOX", 100.0, closes, r, r - factors["RF"].iloc[1:])
    base = AttributionData(REPORT, REPORT, 0.0, factors, [holding])
    c_r = company_r.iloc[1:]
    company = CompanyData(company_id, "Test Co", "TST", c_r, c_r - factors["RF"].iloc[1:])
    lt = LookThroughData(base, {company_id: company}, {10: [(company_id, 2.0, "swap")]})
    x = Exposure(as_of=REPORT, total_value=Decimal("10000"), names={company_id: "Test Co"})
    x.paths = [ExposurePath(10, "TWOX", company_id, Decimal("9000"), "swap")]
    return api.Snapshot(
        built_at=0.0,
        report_as_of=REPORT,
        base=base,
        exposure=x,
        companies={company_id: MaterialCompany("Test Co", 0.9, ("TWOX",))},
        lookthrough=lt,
        days=attribute_range(base, CAL[0], LAST),
    )


@pytest.fixture
def client(conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, int]]:
    company_id = _company(conn)
    snap = snapshot(company_id)
    app.dependency_overrides[api.get_snapshot] = lambda: snap
    # The model whose cache is read, and no real key: any real call would fail loudly.
    monkeypatch.setattr(
        api,
        "get_settings",
        lambda: SimpleNamespace(anthropic_api_key=SecretStr(""), explanation_model_id=MODEL),
    )
    yield TestClient(app), company_id


def _filing_in_window(conn: Connection, company_id: int) -> None:
    accepted = datetime.combine(CAL[-2], time(16, 35), tzinfo=NY)  # after the previous close
    conn.execute(
        text(
            "INSERT INTO filing (entity_id, accession, form, items, url, known_at) "
            "VALUES (:e, 'acc-1', '8-K', ARRAY['2.02'], 'https://sec.gov/x', :k)"
        ),
        {"e": company_id, "k": accepted},
    )


def test_the_newest_explainable_day_is_split_into_parts_that_add_up(
    client: tuple[TestClient, int],
) -> None:
    c, _ = client
    body = c.get("/portfolio/attribution").json()
    assert body["day"] == LAST.isoformat() and body["newest_explainable_day"] == LAST.isoformat()
    parts = {p["key"]: Decimal(p["dollars"]) for p in body["parts"]}
    assert set(parts) == {"market", "size", "value", "momentum", "baseline", "specific"}
    assert sum(parts.values()) == pytest.approx(Decimal(body["change"]), abs=Decimal("0.01"))
    assert parts["specific"] < 0  # the 15% drop the factors did not see
    assert body["window_days"] == 252
    assert body["pro_forma"] is True  # the holdings snapshot (2030) is later than the day
    (company,) = body["companies"]
    assert company["name"] == "Test Co" and Decimal(company["exposure"]) > 0
    assert abs(Decimal(body["fund_difference"])) < Decimal("0.01")  # the fund is exactly 2x


def test_a_day_with_no_documents_says_so_and_calls_nothing(client: tuple[TestClient, int]) -> None:
    c, _ = client
    explanation = c.get("/portfolio/attribution").json()["explanation"]
    assert explanation["status"] == "no_evidence" and explanation["sentences"] == []
    assert "became public in this window" in explanation["message"]


def test_a_day_with_documents_but_no_written_explanation_is_not_generated(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    _filing_in_window(conn, company_id)
    explanation = c.get("/portfolio/attribution").json()["explanation"]
    assert explanation["status"] == "not_generated"
    (doc,) = explanation["documents"]
    assert (
        doc["n"] == 1
        and doc["kind"] == "filing"
        and doc["item_labels"] == ["2.02 Results of operations"]
    )
    assert explanation["cache_key"] and explanation["model"] == MODEL


class FakeExplainer:
    model = MODEL
    calls = 0

    def __init__(self, *_: Any) -> None:
        pass

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> LlmResult:
        FakeExplainer.calls += 1
        reply = {
            "explanation": "Test Co filed results after the close [1]. The timing fits [1].",
            "cited_ids": [1],
            "found_relevant": True,
        }
        return LlmResult(json.dumps(reply), MODEL, 500, 80)


def test_writing_an_explanation_needs_a_key(client: tuple[TestClient, int]) -> None:
    c, _ = client
    response = c.post("/portfolio/attribution/explain", params={"date": LAST.isoformat()})
    assert response.status_code == 503 and "ANTHROPIC_API_KEY" in response.json()["detail"]


def test_a_written_explanation_comes_back_as_cited_sentences_and_is_then_read_from_cache(
    client: tuple[TestClient, int], conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, company_id = client
    _filing_in_window(conn, company_id)
    monkeypatch.setattr(
        api,
        "get_settings",
        lambda: SimpleNamespace(anthropic_api_key=SecretStr("k"), explanation_model_id=MODEL),
    )
    monkeypatch.setattr(api, "AnthropicExplainer", FakeExplainer)
    fetched: list[list[int]] = []  # the 8-Ks whose text would be fetched; no network in tests
    monkeypatch.setattr(api, "fetch_for_explanation", lambda conn, s, ids: fetched.append(ids) or 0)
    FakeExplainer.calls = 0
    written = c.post("/portfolio/attribution/explain", params={"date": LAST.isoformat()}).json()
    assert len(fetched) == 1  # asked once, for the day being explained
    assert written["status"] == "ok" and FakeExplainer.calls == 1
    assert written["sentences"] == [
        {"text": "Test Co filed results after the close.", "citations": [1]},
        {"text": "The timing fits.", "citations": [1]},
    ]
    # The page reads the same answer from the cache, without calling the model again.
    read = c.get("/portfolio/attribution", params={"date": LAST.isoformat()}).json()["explanation"]
    assert read["status"] == "ok" and read["cached"] is True and FakeExplainer.calls == 1
    assert read["sentences"] == written["sentences"]


def test_a_day_the_factors_have_not_reached_is_a_404_that_names_the_newest_day(
    client: tuple[TestClient, int],
) -> None:
    c, _ = client
    response = c.get("/portfolio/attribution", params={"date": "2031-01-02"})
    assert response.status_code == 404
    assert f"Newest explainable day: {LAST}" in response.json()["detail"]


def test_the_days_list_puts_the_least_explained_first(client: tuple[TestClient, int]) -> None:
    c, _ = client
    body = c.get("/portfolio/attribution/days", params={"limit": 5}).json()
    assert len(body["days"]) == 5 and body["days"][0]["day"] == LAST.isoformat()
    sizes = [abs(Decimal(d["specific"])) for d in body["days"]]
    assert sizes == sorted(sizes, reverse=True)


def _news(conn: Connection, company_id: int, title: str, at: datetime, event: str) -> None:
    doc = conn.execute(
        text(
            "INSERT INTO document (source, source_id, kind, url, published_at, raw_uri, hash, "
            "title, summary, publisher) VALUES ('massive_news', gen_random_uuid()::text, 'news', "
            "'https://news.example/1', :at, 's3://x', 'h', :t, 'Summary.', 'Wire') RETURNING id"
        ),
        {"at": at, "t": title},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO news_meta (doc_id, known_at, backfilled, cluster_id, event_type) "
            "VALUES (:d, :at, false, :d, :e)"
        ),
        {"d": doc, "at": at, "e": event},
    )
    conn.execute(
        text(
            "INSERT INTO document_entity (doc_id, entity_id, confidence, relevance, method, "
            "surface) VALUES (:d, :e, 0.97, 1.0, 'name:exact_name', 'Test Co')"
        ),
        {"d": doc, "e": company_id},
    )


def test_the_feed_ranks_stories_and_says_why_each_matters(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _news(conn, company_id, "Test Co beats on earnings", now - timedelta(hours=2), "guidance")
    _news(conn, company_id, "Test Co launches a product", now - timedelta(hours=1), "product")
    _news(conn, company_id, "Law firm reminds investors", now - timedelta(hours=3), "solicitation")
    items = c.get("/feed").json()["items"]
    assert [i["headline"] for i in items] == [
        "Test Co beats on earnings",  # guidance outranks a product story
        "Test Co launches a product",
        "Law firm reminds investors",  # a solicitation barely counts
    ]
    first = items[0]
    assert first["why"] == "Test Co is 90.0% of your portfolio, through TWOX."
    assert first["via"] == ["TWOX"] and first["summary"] == "Summary."
    later = (now + timedelta(days=1)).isoformat()
    assert c.get("/feed", params={"since": later}).json()["items"] == []
    assert first["tone"] is None  # not labelled yet


def test_feed_items_carry_their_tone_with_massives_opinion_beside_it(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    _news(conn, company_id, "Test Co beats on earnings", datetime.now(UTC), "guidance")
    doc = conn.execute(text("SELECT max(doc_id) FROM document_entity")).scalar_one()
    for labeller, label, score, reasoning, hindsight in (
        ("finbert", "positive", 0.91, None, False),
        ("massive", "negative", -1, "Shares fell after.", True),
    ):
        conn.execute(
            text(
                "INSERT INTO document_sentiment (doc_id, entity_id, labeller, version, label, "
                "score, reasoning, hindsight) VALUES (:d, :e, :l, 'v1', :lab, :s, :r, :h)"
            ),
            {"d": doc, "e": company_id, "l": labeller, "lab": label, "s": score, "r": reasoning,
             "h": hindsight},
        )  # fmt: skip
    (item,) = c.get("/feed").json()["items"]
    assert item["tone"] == {
        "label": "positive",
        "score": "0.91",
        "model": "v1",
        "vendor_label": "negative",
        "vendor_reasoning": "Shares fell after.",
        "vendor_hindsight": True,
    }


def test_the_feed_can_be_filtered_to_one_holding(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _news(conn, company_id, "Test Co beats on earnings", now - timedelta(hours=2), "guidance")
    body = c.get("/feed", params={"holding": "TWOX"}).json()
    assert body["holding"] == "TWOX" and body["holdings"] == ["TWOX"]
    (item,) = body["items"]
    assert item["via"] == ["TWOX"]
    assert item["why"] == "Test Co is 90.0% of your portfolio, through TWOX."  # 9,000 of 10,000


def test_an_unknown_holding_is_a_404_that_lists_the_real_ones(
    client: tuple[TestClient, int],
) -> None:
    c, _ = client
    response = c.get("/feed", params={"holding": "NOPE"})
    assert response.status_code == 404 and "TWOX" in response.json()["detail"]


def test_the_unfiltered_feed_says_which_holdings_it_can_be_filtered_to(
    client: tuple[TestClient, int],
) -> None:
    c, _ = client
    body = c.get("/feed").json()
    assert body["holding"] is None and body["holdings"] == ["TWOX"]


def test_the_feed_can_be_sorted_newest_first_and_limited_after_sorting(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _news(conn, company_id, "Old but important earnings", now - timedelta(hours=5), "guidance")
    _news(conn, company_id, "Newer product story", now - timedelta(hours=1), "product")
    by_impact = c.get("/feed").json()
    assert by_impact["sort"] == "impact"
    assert [i["headline"] for i in by_impact["items"]] == [
        "Old but important earnings",
        "Newer product story",
    ]
    newest = c.get("/feed", params={"sort": "newest", "limit": 1}).json()
    assert newest["sort"] == "newest"
    assert [i["headline"] for i in newest["items"]] == ["Newer product story"]  # the newest kept


def test_an_unknown_sort_is_refused(client: tuple[TestClient, int]) -> None:
    c, _ = client
    assert c.get("/feed", params={"sort": "loudest"}).status_code == 422


def test_a_time_window_keeps_only_stories_known_since_then(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _news(conn, company_id, "Last week's story", now - timedelta(days=6), "guidance")
    _news(conn, company_id, "Today's story", now - timedelta(hours=1), "guidance")
    week = c.get("/feed", params={"since": (now - timedelta(days=7)).isoformat()}).json()
    today = c.get("/feed", params={"since": (now - timedelta(hours=12)).isoformat()}).json()
    assert len(week["items"]) == 2
    assert [i["headline"] for i in today["items"]] == ["Today's story"]


def test_an_article_about_two_of_your_companies_is_listed_once_under_the_bigger(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    c, company_id = client
    other = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('Small Co', 'company') RETURNING id")
        ).scalar_one()
    )
    snap = app.dependency_overrides[api.get_snapshot]()  # extend the fixture's snapshot
    snap.companies[other] = MaterialCompany("Small Co", 0.05, ("TWOX",))
    now = datetime.now(UTC)
    _news(conn, company_id, "Test Co and Small Co sign a deal", now - timedelta(hours=1), "m_and_a")
    doc = conn.execute(text("SELECT max(id) FROM document")).scalar_one()
    conn.execute(
        text(
            "INSERT INTO document_entity "
            "(doc_id, entity_id, confidence, relevance, method, surface) "
            "VALUES (:d, :e, 0.97, 1.0, 'name:exact_name', 'Small Co')"
        ),
        {"d": doc, "e": other},
    )
    for sort in ("impact", "newest"):
        items = c.get("/feed", params={"sort": sort}).json()["items"]
        assert [i["company"] for i in items] == ["Test Co"]  # once, under the 90% company


# ---- GET /filings ------------------------------------------------------------------------------


def _filing(conn: Connection, company_id: int, accession: str, form: str, at: datetime) -> None:
    conn.execute(
        text(
            "INSERT INTO filing (entity_id, accession, form, items, url, known_at) "
            "VALUES (:e, :a, :f, :i, 'https://sec.gov/x', :k)"
        ),
        {
            "e": company_id,
            "a": accession,
            "f": form,
            "i": ["2.02"] if form == "8-K" else [],
            "k": at,
        },
    )


def test_filings_are_listed_newest_first_with_plain_labels(
    conn: Connection, client: tuple[TestClient, int]
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _filing(conn, company_id, "old", "10-Q", now - timedelta(days=20))
    _filing(conn, company_id, "new", "8-K", now - timedelta(days=2))
    body = c.get("/filings").json()
    assert [f["form"] for f in body["items"]] == ["8-K", "10-Q"] and body["total"] == 2
    assert body["items"][0]["form_label"] == "Current report"
    assert body["items"][0]["item_labels"] == ["2.02 Results of operations"]
    assert [co["name"] for co in body["companies"]] == ["Test Co"]
    assert body["holdings"] == ["TWOX"]


def test_filings_can_be_narrowed_by_form_window_holding_and_company(
    conn: Connection, client: tuple[TestClient, int]
) -> None:
    c, company_id = client
    now = datetime.now(UTC)
    _filing(conn, company_id, "q", "10-Q", now - timedelta(days=20))
    _filing(conn, company_id, "k", "8-K", now - timedelta(days=2))
    _filing(conn, company_id, "ancient", "10-K", now - timedelta(days=400))
    assert [f["form"] for f in c.get("/filings", params={"form": "quarterly"}).json()["items"]] == [
        "10-Q"
    ]
    week = c.get("/filings", params={"since": (now - timedelta(days=7)).isoformat()}).json()
    assert [f["form"] for f in week["items"]] == ["8-K"]
    assert c.get("/filings").json()["total"] == 2  # the 10-K is older than the 90-day default
    assert c.get("/filings", params={"holding": "TWOX", "company": company_id}).json()["total"] == 2
    assert c.get("/filings", params={"limit": 1}).json()["total"] == 2  # total ignores the limit


def test_a_filing_not_yet_public_is_not_listed(
    conn: Connection, client: tuple[TestClient, int]
) -> None:
    c, company_id = client
    _filing(conn, company_id, "future", "8-K", datetime.now(UTC) + timedelta(days=1))
    assert c.get("/filings").json()["items"] == []


def test_filings_for_an_unknown_holding_or_company_are_a_404(
    client: tuple[TestClient, int],
) -> None:
    c, company_id = client
    assert c.get("/filings", params={"holding": "NOPE"}).status_code == 404
    assert c.get("/filings", params={"company": company_id + 999}).status_code == 404
    assert c.get("/filings", params={"form": "proxy"}).status_code == 422


def test_a_small_company_inside_a_fund_shows_in_the_unfiltered_feed_too(
    client: tuple[TestClient, int], conn: Connection
) -> None:
    """A holding's stories are always among all stories: both use the same 0.1% bar."""
    c, company_id = client
    small = int(
        conn.execute(
            text("INSERT INTO entity (name, type) VALUES ('Small Co', 'company') RETURNING id")
        ).scalar_one()
    )
    snap = snapshot(company_id)
    snap.exposure.names[small] = "Small Co"
    # 50 of 10,000: 0.5% of the portfolio, under the 1% used for explanations, over 0.1%.
    snap.exposure.paths.append(ExposurePath(11, "FUND", small, Decimal("50"), "contains"))
    snap.base.holdings.append(
        dataclasses.replace(snap.base.holdings[0], security_id=11, name="Test Fund", ticker="FUND")
    )
    app.dependency_overrides[api.get_snapshot] = lambda: snap
    now = datetime.now(UTC)
    _news(conn, small, "Small Co wins a contract", now - timedelta(hours=1), "product")
    everything = [i["headline"] for i in c.get("/feed").json()["items"]]
    through_fund = [
        i["headline"] for i in c.get("/feed", params={"holding": "FUND"}).json()["items"]
    ]
    assert through_fund == ["Small Co wins a contract"]
    assert set(through_fund) <= set(everything)
