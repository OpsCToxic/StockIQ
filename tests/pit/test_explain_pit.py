"""Explanations use only filings known in the window and by the report date, and never pay twice.

Needs `make up` and `make migrate`. Everything runs in a transaction that is rolled back.
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pandas as pd
import pytest
from sqlalchemy import Connection, text

from stockiq.core.db import get_engine
from stockiq.core.llm import LlmRefused, LlmResult
from stockiq.modules.attribution.daily import AttributionData, DayAttribution
from stockiq.modules.attribution.explain import (
    PROMPT_VERSION,
    Company,
    explain_day,
    find_evidence,
    window_for,
)

pytestmark = [pytest.mark.integration, pytest.mark.pit]

DAY = date(2026, 7, 23)
PREVIOUS = date(2026, 7, 22)
LATE = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def conn() -> Iterator[Connection]:
    with get_engine().connect() as c:
        trans = c.begin()
        c.execute(text("TRUNCATE entity, document, llm_cache CASCADE"))
        yield c
        trans.rollback()


def _company(conn: Connection, name: str, cik: str) -> int:
    return int(
        conn.execute(
            text("INSERT INTO entity (name, type, cik) VALUES (:n, 'company', :c) RETURNING id"),
            {"n": name, "c": cik},
        ).scalar_one()
    )


def _filing(
    conn: Connection, entity: int, acc: str, form: str, items: list[str], at: datetime
) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO filing (entity_id, accession, form, items, url, known_at) "
                "VALUES (:e, :a, :f, :i, 'https://sec.gov/x', :k) RETURNING id"
            ),
            {"e": entity, "a": acc, "f": form, "i": items, "k": at},
        ).scalar_one()
    )


def _data(report: datetime = LATE) -> AttributionData:
    index = pd.Index([date(2026, 7, 21), PREVIOUS, DAY])
    factors = pd.DataFrame(0.0, index=index, columns=["Mkt-RF", "SMB", "HML", "MOM", "RF"])
    return AttributionData(report, report, 0.0, factors, [])


def _day() -> DayAttribution:
    dollars = {"market": 0.0, "size": 0.0, "value": 0.0, "momentum": 0.0, "baseline": 0.0}
    dollars["specific"] = -2930.63
    return DayAttribution(DAY, 19885.0, -3430.63, dollars, [], [], True)


class FakeExplainer:
    model = "fake-model"

    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.calls = 0

    def complete(self, system: str, user: str, schema: dict[str, object]) -> LlmResult:
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return LlmResult(self.reply, self.model, 700, 90)


def _reply(ids: list[int], relevant: bool = True, text_: str | None = None) -> str:
    body = text_ or f"Tesla filed its quarterly results after the close [{ids[0]}]."
    return json.dumps({"explanation": body, "cited_ids": ids, "found_relevant": relevant})


def test_only_filings_inside_the_window_and_known_by_the_report_date_are_found(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    start, end = window_for(DAY, PREVIOUS)
    inside = _filing(conn, tsla, "a1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    _filing(
        conn, tsla, "a2", "8-K", ["2.02"], datetime(2026, 7, 22, 19, 0, tzinfo=UTC)
    )  # before the close
    _filing(
        conn, tsla, "a3", "10-Q", [], datetime(2026, 7, 23, 21, 0, tzinfo=UTC)
    )  # after this close
    companies = {tsla: Company("Tesla", 0.9, ("TSLL",))}
    found = find_evidence(conn, companies, start, end, LATE)
    assert [e.ref for e in found] == [f"filing:{inside}"]
    # A report made before the filing was accepted cannot see it, even if the window holds it.
    assert (
        find_evidence(conn, companies, start, end, datetime(2026, 7, 22, 20, 0, tzinfo=UTC)) == []
    )


def test_filings_of_companies_that_do_not_matter_and_exhibit_only_8ks_are_not_sent(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    other = _company(conn, "Small Co", "0000000001")
    at = datetime(2026, 7, 22, 20, 35, tzinfo=UTC)
    kept = _filing(conn, tsla, "b1", "8-K", ["2.02", "9.01"], at)
    _filing(conn, tsla, "b2", "8-K", ["9.01"], at)  # only attaches exhibits
    _filing(conn, other, "b3", "8-K", ["2.02"], at)  # under 1% of the portfolio
    start, end = window_for(DAY, PREVIOUS)
    found = find_evidence(conn, {tsla: Company("Tesla", 0.9, ("TSLL",))}, start, end, LATE)
    assert [e.ref for e in found] == [f"filing:{kept}"]


def test_no_filing_means_no_llm_call_and_no_invented_explanation(conn: Connection) -> None:
    explainer = FakeExplainer(_reply([1]))
    result = explain_day(conn, _data(), _day(), {}, explainer)
    assert result.status == "no_evidence" and explainer.calls == 0
    assert "typed news story" in result.text


def test_without_a_key_the_filings_are_listed_but_not_explained(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "c1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    result = explain_day(conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, None)
    assert result.status == "no_llm" and len(result.evidence) == 1


def test_a_valid_answer_is_returned_with_the_cited_filing_and_cached(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    fid = _filing(conn, tsla, "d1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    explainer = FakeExplainer(_reply([1]))
    companies = {tsla: Company("Tesla", 0.9, ("TSLL",))}
    first = explain_day(conn, _data(), _day(), companies, explainer)
    assert first.status == "ok" and [e.ref for e in first.cited] == [f"filing:{fid}"]
    assert not first.cached
    second = explain_day(conn, _data(), _day(), companies, explainer)
    assert second.status == "ok" and second.cached and explainer.calls == 1  # paid once
    key = conn.execute(text("SELECT prompt_version, model FROM llm_cache")).one()
    assert tuple(key) == (PROMPT_VERSION, "fake-model")


def test_a_new_prompt_version_or_model_is_a_new_cache_entry(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "e1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    companies = {tsla: Company("Tesla", 0.9, ("TSLL",))}
    a = FakeExplainer(_reply([1]))
    explain_day(conn, _data(), _day(), companies, a)
    other = FakeExplainer(_reply([1]))
    other.model = "another-model"
    explain_day(conn, _data(), _day(), companies, other)
    assert other.calls == 1  # the other model's answer was not served from the first


def test_citing_a_filing_that_was_not_in_the_prompt_is_rejected_and_not_repaired(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "f1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    explainer = FakeExplainer(_reply([999]))
    result = explain_day(conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, explainer)
    assert result.status == "rejected" and "not in the prompt" in result.reason
    assert result.text == "" and result.cited == []
    again = explain_day(conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, explainer)
    assert again.status == "rejected" and again.cached and explainer.calls == 1  # not paid twice


def test_saying_no_filing_explains_it_is_reported_as_such(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "g1", "8-K", ["5.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    reply = _reply([], relevant=False, text_="No listed filing explains this move.")
    result = explain_day(
        conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, FakeExplainer(reply)
    )
    assert result.status == "no_relevant" and result.cited == []


def test_a_refusal_is_reported_and_costs_nothing_to_cache(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "h1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    result = explain_day(
        conn,
        _data(),
        _day(),
        {tsla: Company("Tesla", 0.9, ("TSLL",))},
        FakeExplainer(LlmRefused("declined")),
    )
    assert result.status == "refused"
    assert conn.execute(text("SELECT count(*) FROM llm_cache")).scalar_one() == 0


def _news(
    conn: Connection,
    entity: int,
    title: str,
    at: datetime,
    event_type: str | None = "guidance",
    confidence: float = 0.97,
    relevance: float = 1.0,
    cluster_of: int | None = None,
) -> int:
    doc = int(
        conn.execute(
            text(
                "INSERT INTO document (source, source_id, kind, url, published_at, raw_uri, hash, "
                "title, summary, publisher) VALUES ('massive_news', gen_random_uuid()::text, "
                "'news', 'https://news.example/x', :at, 's3://x', 'h', :t, 'A short summary.', "
                "'Test Wire') "
                "RETURNING id"
            ),
            {"at": at, "t": title},
        ).scalar_one()
    )
    conn.execute(
        text(
            "INSERT INTO news_meta "
            "(doc_id, known_at, backfilled, cluster_id, event_type, tagged_at) "
            "VALUES (:d, :at, true, :c, :e, now())"
        ),
        {"d": doc, "at": at, "c": cluster_of or doc, "e": event_type},
    )
    conn.execute(
        text(
            "INSERT INTO document_entity "
            "(doc_id, entity_id, confidence, relevance, method, surface) "
            "VALUES (:d, :e, :c, :r, 'name:exact_name', 'x')"
        ),
        {"d": doc, "e": entity, "c": confidence, "r": relevance},
    )
    return doc


def test_news_in_the_window_that_is_accepted_typed_and_new_is_found(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    start, end = window_for(DAY, PREVIOUS)
    inside = datetime(2026, 7, 22, 20, 30, tzinfo=UTC)
    first = _news(conn, tsla, "Tesla beats on deliveries", inside)
    _news(conn, tsla, "Tesla beats again", inside, cluster_of=first)  # a repeat of the same story
    _news(conn, tsla, "Tesla opinion piece", inside, event_type=None)  # no event type: opinion
    _news(conn, tsla, "Tesla maybe", inside, confidence=0.85)  # provisional tag: not accepted
    _news(conn, tsla, "Tesla passing mention", inside, relevance=0.2)  # not a subject
    _news(
        conn, tsla, "Tesla earlier story", datetime(2026, 7, 22, 19, 0, tzinfo=UTC)
    )  # before the close
    _news(
        conn, tsla, "Tesla later story", datetime(2026, 7, 23, 21, 0, tzinfo=UTC)
    )  # after this close
    companies = {tsla: Company("Tesla", 0.9, ("TSLL",))}
    found = find_evidence(conn, companies, start, end, LATE)
    assert [e.ref for e in found] == [f"news:{first}"]
    assert found[0].publisher == "Test Wire" and found[0].event_type == "guidance"
    # A report made before the article was known cannot see it.
    early = datetime(2026, 7, 22, 20, 0, tzinfo=UTC)
    assert find_evidence(conn, companies, start, end, early) == []


def test_filings_come_first_then_news_and_the_answer_can_cite_a_news_story(
    conn: Connection,
) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _filing(conn, tsla, "n1", "8-K", ["2.02"], datetime(2026, 7, 22, 20, 35, tzinfo=UTC))
    news = _news(conn, tsla, "Tesla beats on deliveries", datetime(2026, 7, 22, 20, 30, tzinfo=UTC))
    reply = _reply([2], text_="A headline reported Tesla's results beat estimates [2].")
    explainer = FakeExplainer(reply)
    result = explain_day(conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, explainer)
    assert result.status == "ok"
    assert [e.kind for e in result.evidence] == ["filing", "news"]  # filings first
    assert [e.ref for e in result.cited] == [f"news:{news}"]  # [2] is the news story
    assert result.cited[0].url == "https://news.example/x"


def test_citing_a_number_beyond_the_documents_listed_is_rejected(conn: Connection) -> None:
    tsla = _company(conn, "Tesla", "0001318605")
    _news(conn, tsla, "Tesla beats on deliveries", datetime(2026, 7, 22, 20, 30, tzinfo=UTC))
    result = explain_day(
        conn, _data(), _day(), {tsla: Company("Tesla", 0.9, ("TSLL",))}, FakeExplainer(_reply([2]))
    )
    assert result.status == "rejected" and "not in the prompt" in result.reason  # only [1] exists
