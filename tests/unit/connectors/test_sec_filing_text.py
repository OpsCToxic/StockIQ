"""8-K text for explanations: which documents, the plain text, and all-or-nothing per filing."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from stockiq.connectors.sec_filing_text import connector as filing_text
from stockiq.connectors.sec_filing_text.connector import (
    FilingRef,
    decode,
    documents,
    fetch_texts,
    html_to_text,
    wanted,
)
from stockiq.modules.attribution.explain import item_text

FIX = Path(__file__).parents[2] / "fixtures" / "sec_filing_text"
INDEX = (FIX / "tsla_8k_index_headers.html").read_bytes()
MAIN = (FIX / "tsla_8k_main.htm").read_bytes()
NOW = datetime(2026, 12, 19, 20, 0, tzinfo=UTC)
REF = FilingRef(
    1,
    "0001628280-26-066738",
    "8-K",
    "https://www.sec.gov/Archives/edgar/data/1318605/000162828026066738/tsla-20261021.htm",
    datetime(2026, 10, 21, 20, 41, 42, tzinfo=UTC),
)


def test_the_index_lists_each_document_with_its_type() -> None:
    docs = documents(decode(INDEX))
    assert docs[:2] == [("8-K", "tsla-20261021.htm"), ("EX-99.1", "exhibit9914.htm")]
    assert ("GRAPHIC", "exhibit9914001.jpg") in docs


def test_only_the_main_document_and_text_exhibits_99_are_fetched() -> None:
    chosen = wanted(documents(decode(INDEX)), "8-K")
    assert chosen == [("8-K", "tsla-20261021.htm"), ("EX-99.1", "exhibit9914.htm")]


def test_the_folder_comes_from_the_filing_url() -> None:
    assert REF.folder == "https://www.sec.gov/Archives/edgar/data/1318605/000162828026066738/"


def test_a_real_8k_becomes_readable_text_with_its_item() -> None:
    text = html_to_text(decode(MAIN))
    assert "Registrant’s Telephone Number" in text  # Windows-1252 decoded, not mangled
    assert "<" not in text and "\n\n" not in text
    item = item_text(text)
    assert item.startswith("Item 2.02") and "SIGNATURE" not in item


def test_scripts_and_styles_are_dropped() -> None:
    assert html_to_text(
        "<style>p{}</style><p>Hello&nbsp; <b>world</b></p><script>x()</script>"
    ) == ("Hello world")


class FakeStore:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def put(self, source: str, source_id: str, ext: str, body: bytes, fetched_at: Any) -> Any:
        self.keys.append(source_id)
        return type("Put", (), {"uri": f"s3://x/{source_id}", "hash": "h"})()


class FakeClient:
    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.urls: list[str] = []

    async def get(self, url: str) -> httpx.Response:
        self.urls.append(url)
        request = httpx.Request("GET", url)
        if self.fail_on and url.endswith(self.fail_on):
            raise httpx.ConnectError("down", request=request)
        body = INDEX if url.endswith("index-headers.html") else MAIN
        return httpx.Response(200, content=body, request=request)


class FakeConn:
    def __init__(self) -> None:
        self.inserts: list[dict[str, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> None:
        self.inserts.append(params)


def test_a_filing_is_stored_raw_first_then_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(filing_text, "record_document", lambda *a: 7)
    store, conn, client = FakeStore(), FakeConn(), FakeClient()
    saved = asyncio.run(fetch_texts(conn, store, client, [REF], NOW))  # type: ignore[arg-type]
    assert saved == 2
    assert store.keys == [
        "index-0001628280-26-066738",
        "0001628280-26-066738/tsla-20261021.htm",
        "0001628280-26-066738/exhibit9914.htm",
    ]
    assert [row["n"] for row in conn.inserts] == ["tsla-20261021.htm", "exhibit9914.htm"]
    assert conn.inserts[0]["k"] == REF.known_at  # the text is known from the filing's acceptance


def test_a_filing_that_fails_part_way_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(filing_text, "record_document", lambda *a: 7)
    store, conn = FakeStore(), FakeConn()
    with pytest.raises(httpx.ConnectError):
        asyncio.run(fetch_texts(conn, store, FakeClient("exhibit9914.htm"), [REF], NOW))  # type: ignore[arg-type]
    assert store.keys == [] and conn.inserts == []  # so it is fetched again next time
