import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from stockiq.connectors.base import StoredPayload
from stockiq.connectors.sec_current.connector import (
    FORMS,
    PAGE,
    SecCurrentConnector,
    parse_feed,
)

FIX = Path(__file__).parents[2] / "fixtures" / "sec_current"
NOW = datetime(2026, 12, 19, 20, 0, tzinfo=UTC)


def test_parse_a_real_8k_page() -> None:
    filings = parse_feed((FIX / "feed_8-K_trimmed.xml").read_bytes())
    assert len(filings) == 6
    first = filings[0]
    assert (first.cik, first.form, first.accession) == (
        "0000900075",
        "8-K",
        "0001193125-26-503454",
    )
    # The feed's time is US Eastern with its offset: 17:29:59 EST is 22:29:59 UTC.
    assert first.accepted_at == datetime(2026, 12, 18, 22, 29, 59, tzinfo=UTC)
    assert filings[-1].form == "8-K/A"  # the 8-K feed includes amendments


def test_parse_a_real_10k_page_with_an_amendment() -> None:
    forms = [f.form for f in parse_feed((FIX / "feed_10-K_trimmed.xml").read_bytes())]
    assert forms == ["10-K", "10-K", "10-K", "10-K/A"]


def _page(newest: datetime, n: int, step: timedelta = timedelta(minutes=1)) -> bytes:
    entries = "".join(
        f"""<entry><title>8-K - CO {i} ({i:010d}) (Filer)</title>
<updated>{(newest - i * step).isoformat()}</updated>
<category scheme="https://www.sec.gov/" label="form type" term="8-K"/>
<id>urn:tag:sec.gov,2008:accession-number=0000000000-26-{i:06d}</id></entry>"""
        for i in range(n)
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


class FakeFeed:
    """Serves `pages[form][start // 100]`; a form without pages has an empty feed."""

    def __init__(self, pages: dict[str, list[bytes]]) -> None:
        self.pages = pages
        self.asked: list[tuple[str, int]] = []

    async def get(self, url: str, params: dict[str, str]) -> Any:
        form, page = params["type"], int(params["start"]) // PAGE
        self.asked.append((form, page))
        pages = self.pages.get(form, [])
        body = pages[page] if page < len(pages) else _page(NOW, 0)
        return httpx.Response(200, content=body, request=httpx.Request("GET", url, params=params))


def _fetch(pages: dict[str, list[bytes]], since: dict[str, str]) -> tuple[Any, Any, Any]:
    client = FakeFeed(pages)
    connector = SecCurrentConnector(client, now=NOW, max_pages=3)
    payloads, cursor = asyncio.run(connector.fetch(since))
    return connector, client, (payloads, cursor)


def test_the_first_poll_reads_one_page_a_form_and_remembers_the_newest() -> None:
    newest = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
    c, client, (payloads, cursor) = _fetch({"8-K": [_page(newest, PAGE)]}, {})
    assert client.asked == [(form, 0) for form in FORMS]
    assert len(payloads) == 3 and not c.gap
    assert datetime.fromisoformat(cursor["8-K"]) == newest
    assert "10-K" not in cursor  # an empty feed sets nothing


def test_a_poll_stops_at_the_previous_polls_newest_entry() -> None:
    newest = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
    since = {"8-K": (newest - timedelta(minutes=10)).isoformat()}
    c, client, _ = _fetch({"8-K": [_page(newest, PAGE)]}, since)
    assert ("8-K", 1) not in client.asked and not c.gap


def test_a_busy_hour_pages_back_until_it_reaches_the_previous_poll() -> None:
    newest = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
    page1 = _page(newest, PAGE)
    page2 = _page(newest - timedelta(minutes=PAGE), PAGE)
    since = {"8-K": (newest - timedelta(minutes=150)).isoformat()}
    c, client, _ = _fetch({"8-K": [page1, page2]}, since)
    assert ("8-K", 1) in client.asked and ("8-K", 2) not in client.asked and not c.gap


def test_a_feed_that_ends_before_the_previous_poll_is_a_gap() -> None:
    newest = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
    since = {"10-K": (newest - timedelta(days=5)).isoformat()}
    c, _, (_, cursor) = _fetch({"10-K": [_page(newest, 21, timedelta(hours=1))]}, since)
    assert c.gap  # the worker off for five days; the feed holds less than one
    assert datetime.fromisoformat(cursor["10-K"]) == newest


def test_hitting_the_page_cap_is_a_gap() -> None:
    newest = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
    pages = [_page(newest - timedelta(minutes=PAGE * k), PAGE) for k in range(5)]
    since = {"8-K": (newest - timedelta(days=1)).isoformat()}
    c, client, _ = _fetch({"8-K": pages}, since)
    assert c.gap and [p for f, p in client.asked if f == "8-K"] == [0, 1, 2]


def test_entries_are_handed_on_not_written() -> None:
    c, _, (payloads, _) = _fetch({"8-K": [_page(NOW, 3)]}, {})
    for raw in payloads:
        c.upsert(None, StoredPayload(raw, "s3://x", "h", 1), c.parse(raw))  # type: ignore[arg-type]
    assert len(c.filings) == 3
