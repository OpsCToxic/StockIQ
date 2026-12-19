import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from stockiq.connectors.base import RawPayload
from stockiq.connectors.massive.ticker_events import KIND, MassiveTickerEventsConnector

FIX = Path(__file__).parents[2] / "fixtures" / "massive"
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)


def _raw(answer: dict[str, Any] | None, status: int = 200) -> RawPayload:
    envelope = {"entity_id": 7, "ticker": "META", "http_status": status, "response": answer}
    return RawPayload("x", "json", json.dumps(envelope).encode(), NOW, kind=KIND)


def _connector() -> MassiveTickerEventsConnector:
    return MassiveTickerEventsConnector(None, [])


def test_parse_orders_changes_newest_first() -> None:
    answer = json.loads((FIX / "ticker_events_META.json").read_text())
    (history,) = _connector().parse(_raw(answer))
    assert [(c.ticker, c.effective) for c in history.changes] == [
        ("META", date(2022, 6, 9)),
        ("FB", date(2012, 5, 18)),
    ]
    assert history.status == "ok"
    assert history.entity_id == 7


def test_events_that_are_not_ticker_changes_are_ignored() -> None:
    answer = {"results": {"events": [{"type": "delisting", "date": "2020-01-02"}]}}
    (history,) = _connector().parse(_raw(answer))
    assert history.changes == []
    assert history.status == "no_events"


def test_a_ticker_massive_does_not_know_is_recorded_as_not_found() -> None:
    (history,) = _connector().parse(_raw(None, status=404))
    assert history.status == "not_found"


class FakeClient:
    def __init__(self, missing: set[str]) -> None:
        self.calls: list[str] = []
        self._missing = missing

    async def get(self, url: str) -> httpx.Response:
        self.calls.append(url)
        request = httpx.Request("GET", url)
        if any(url.endswith(f"/{t}/events") for t in self._missing):
            response = httpx.Response(404, json={"status": "NOT_FOUND"}, request=request)
            raise httpx.HTTPStatusError("not found", request=request, response=response)
        return httpx.Response(200, json={"results": {"events": []}}, request=request)


def test_fetch_works_in_batches_and_keeps_a_404_as_a_payload() -> None:
    client = FakeClient(missing={"GONE"})
    targets = [(1, "AAA"), (2, "GONE"), (3, "CCC")]
    connector = MassiveTickerEventsConnector(client, targets, batch_size=2, now=NOW)
    payloads, cursor = asyncio.run(connector.fetch({}))
    assert len(payloads) == 2 and cursor == {"remaining": 1}
    assert connector.remaining == 1
    (gone,) = connector.parse(payloads[1])
    assert gone.status == "not_found" and gone.entity_id == 2
    payloads, _ = asyncio.run(connector.fetch({}))
    assert len(payloads) == 1 and connector.remaining == 0
    assert len(client.calls) == 3


class DotOnlyClient:
    """Massive's form: it knows "BRK.B" and "BAC.PB" is unknown either way."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get(self, url: str) -> httpx.Response:
        self.calls.append(url)
        request = httpx.Request("GET", url)
        if "/BRK.B/" in url:
            events = [
                {
                    "type": "ticker_change",
                    "date": "1996-05-09",
                    "ticker_change": {"ticker": "BRK.B"},
                }
            ]
            return httpx.Response(200, json={"results": {"events": events}}, request=request)
        response = httpx.Response(404, json={"status": "NOT_FOUND"}, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)


def test_a_share_class_not_found_in_the_sec_form_is_retried_in_massives_form() -> None:
    client = DotOnlyClient()
    connector = MassiveTickerEventsConnector(client, [(1, "BRK-B")], now=NOW)
    (payload,), _ = asyncio.run(connector.fetch({}))
    assert [u.rsplit("/", 2)[-2] for u in client.calls] == ["BRK-B", "BRK.B"]
    (history,) = connector.parse(payload)
    assert history.status == "ok"
    # The change is stored in the SEC form, so it lines up with our own "BRK-B" alias.
    assert [c.ticker for c in history.changes] == ["BRK-B"]


def test_a_preferred_share_is_not_retried() -> None:
    client = DotOnlyClient()
    connector = MassiveTickerEventsConnector(client, [(1, "BAC-PB")], now=NOW)
    (payload,), _ = asyncio.run(connector.fetch({}))
    assert len(client.calls) == 1 and connector.parse(payload)[0].status == "not_found"
