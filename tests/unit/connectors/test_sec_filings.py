import asyncio
import gzip
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from stockiq.connectors.base import RawPayload
from stockiq.connectors.sec_filings.connector import ITEM_LABELS, KIND, SecFilingsConnector

FIX = Path(__file__).parents[2] / "fixtures" / "sec_filings"
BODY = (FIX / "submissions_TSLA_trimmed.json").read_bytes()
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


def _raw(body: bytes = BODY) -> RawPayload:
    return RawPayload("x", "json.gz", gzip.compress(body), NOW, kind=KIND)


def _connector() -> SecFilingsConnector:
    return SecFilingsConnector(None, [])


def test_only_annual_quarterly_and_current_reports_are_kept() -> None:
    filings = _connector().parse(_raw())
    assert {f.form for f in filings} <= {"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A"}
    assert {f.form for f in filings} >= {"10-Q", "8-K"}  # the fixture also holds Forms 4 and 144
    assert len(filings) < 40


def test_a_filing_is_known_when_the_sec_accepted_it_not_on_its_filing_date() -> None:
    q = next(f for f in _connector().parse(_raw()) if f.accession == "0001628280-26-066775")
    assert q.form == "10-Q"
    assert q.filed_at == datetime(2026, 10, 22, 0, 12, 41, tzinfo=UTC)  # evening of the 21st in NY
    assert q.report_date == date(2026, 9, 30)


def test_8k_items_are_split_into_item_numbers() -> None:
    results = next(f for f in _connector().parse(_raw()) if f.accession == "0001628280-26-066738")
    assert results.form == "8-K" and results.items == ["2.02", "9.01"]
    assert "2.02" in ITEM_LABELS


def test_the_link_points_at_the_filing_on_edgar() -> None:
    f = next(f for f in _connector().parse(_raw()) if f.accession == "0001628280-26-066775")
    assert f.url == (
        "https://www.sec.gov/Archives/edgar/data/1318605/000162828026066775/tsla-20260930.htm"
    )
    assert f.cik == "0001318605"


def test_a_filing_without_an_acceptance_time_is_skipped_and_reported() -> None:
    data = json.loads(BODY)
    data["filings"]["recent"]["acceptanceDateTime"][0] = ""
    first_form = data["filings"]["recent"]["form"][0]
    connector = _connector()
    filings = connector.parse(_raw(json.dumps(data).encode()))
    accession = data["filings"]["recent"]["accessionNumber"][0]
    assert accession not in {f.accession for f in filings}
    if first_form in {"10-K", "10-Q", "8-K", "10-K/A", "10-Q/A", "8-K/A"}:
        assert any(accession in s for s in connector.skipped)


class FakeClient:
    def __init__(self, missing: set[str]) -> None:
        self.urls: list[str] = []
        self._missing = missing

    async def get(self, url: str) -> Any:
        self.urls.append(url)
        request = httpx.Request("GET", url)
        if any(m in url for m in self._missing):
            response = httpx.Response(404, request=request)
            raise httpx.HTTPStatusError("nf", request=request, response=response)
        return httpx.Response(200, content=BODY, request=request)


def test_fetch_asks_once_per_company_and_reports_a_404() -> None:
    client = FakeClient(missing={"0000000002"})
    connector = SecFilingsConnector(client, ["1318605", "2", "1318605"], now=NOW)
    payloads, _ = asyncio.run(connector.fetch({}))
    assert len(client.urls) == 2  # duplicates collapse
    assert len(payloads) == 1 and connector.skipped == ["0000000002 (404)"]
    assert payloads[0].source_id.startswith("filings-0001318605-2026-11-09-")


def test_an_older_filings_file_is_parsed_with_the_cik_from_its_name() -> None:
    body = (FIX / "submissions_JPM_older_trimmed.json").read_bytes()
    url = "https://data.sec.gov/submissions/CIK0000019617-submissions-001.json"
    raw = RawPayload("x", "json.gz", gzip.compress(body), NOW, url=url, kind=KIND)
    filings = _connector().parse(raw)
    assert [f.form for f in filings] == ["8-K"]  # the 424B2 prospectus supplements are dropped
    assert filings[0].cik == "0000019617" and filings[0].items == ["5.02"]
    assert filings[0].filed_at == datetime(2025, 12, 8, 11, 30, 37, tzinfo=UTC)


class OlderClient:
    def __init__(self) -> None:
        self.urls: list[str] = []

    async def get(self, url: str) -> Any:
        self.urls.append(url)
        request = httpx.Request("GET", url)
        if url.endswith("CIK0000019617.json"):
            files = [
                {"name": "CIK0000019617-submissions-001.json", "filingTo": "2025-12-18"},
                {"name": "CIK0000019617-submissions-002.json", "filingTo": "2024-10-31"},
            ]
            data = {"cik": "19617", "filings": {"recent": {}, "files": files}}
            for f in files:
                f["filingFrom"] = "2024-01-01"
            return httpx.Response(200, json=data, request=request)
        return httpx.Response(200, content=b"{}", request=request)


def test_older_files_are_read_back_to_the_date_asked_for() -> None:
    client = OlderClient()
    connector = SecFilingsConnector(client, ["19617"], now=NOW, older_since=date(2024, 11, 1))
    payloads, _ = asyncio.run(connector.fetch({}))
    assert client.urls[-1].endswith("CIK0000019617-submissions-001.json")
    assert len(client.urls) == 2  # file 002 ends before 2024-11-01
    assert payloads[1].url == client.urls[-1]


def test_a_list_unchanged_since_it_was_last_stored_is_not_stored_again() -> None:
    first = SecFilingsConnector(FakeClient(missing=set()), ["1318605"], now=NOW)
    payloads, _ = asyncio.run(first.fetch({}))
    assert len(payloads) == 1 and set(first.digests) == {"0001318605"}
    again = SecFilingsConnector(FakeClient(missing=set()), ["1318605"], now=NOW, seen=first.digests)
    payloads, _ = asyncio.run(again.fetch({}))
    assert payloads == [] and again.unchanged == 1 and again.digests == {}
