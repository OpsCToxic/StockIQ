"""The prices worker: gap fill then stream, resubscribe on new holdings, daily closes once due."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from stockiq.connectors.alpaca_news.client import StreamRefused
from stockiq.orchestration import prices_worker
from stockiq.orchestration.prices_worker import (
    HOLDINGS_REFRESH_SECONDS,
    REST_LAG,
    DailyCloses,
    PriceStream,
)

NOW = datetime(2026, 12, 18, 18, 0, tzinfo=UTC)  # a Friday, 1 PM in New York


class FakeEngine:
    @contextmanager
    def begin(self) -> Any:
        yield None

    @contextmanager
    def connect(self) -> Any:
        yield None


class FakeClient:
    def __init__(self, pages: int = 1, frames: list[list[dict[str, Any]]] | None = None) -> None:
        self.pages = pages
        self.frames = frames or []
        self.bar_calls: list[tuple[list[str], datetime, datetime, str | None]] = []
        self.subscribed: list[list[str]] = []
        self.refuse: StreamRefused | None = None

    async def get_bars(self, symbols: list[str], start: datetime, end: datetime, token: Any) -> Any:
        self.bar_calls.append((symbols, start, end, token))
        more = len(self.bar_calls) < self.pages
        return httpx.Response(200, json={"bars": {}, "next_page_token": "n" if more else None})

    async def stream(self, symbols: list[str]) -> AsyncIterator[list[dict[str, Any]]]:
        self.subscribed.append(symbols)
        if self.refuse is not None:
            raise self.refuse
        for frame in self.frames:
            yield frame


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    out: list[Any] = []

    def fake_store(conn: Any, store: Any, raw: Any, securities: Any) -> int:
        out.append(raw)
        return 1

    monkeypatch.setattr(prices_worker, "store_bars", fake_store)
    monkeypatch.setattr(prices_worker, "notify", lambda conn, bars: None)
    monkeypatch.setattr(prices_worker, "newest_bar", lambda conn, s: None)
    return out


def _stream(client: FakeClient, holdings: list[dict[str, int]], clock: list[float]) -> PriceStream:
    async def no_sleep(seconds: float) -> None:
        return None

    return PriceStream(
        FakeEngine(),  # type: ignore[arg-type]
        store=None,  # type: ignore[arg-type]
        client=client,
        now=lambda: NOW,
        clock=lambda: clock[0],
        sleep=no_sleep,
        holdings=lambda conn, now: holdings[0] if len(holdings) == 1 else holdings.pop(0),
    )


def test_a_connection_fills_the_gap_over_rest_then_streams(written: list[Any]) -> None:
    client = FakeClient(pages=2, frames=[[{"T": "b"}], [{"T": "b"}]])
    s = _stream(client, [{"VOO": 1, "TSLL": 2}], [0.0])
    asyncio.run(s.run(max_connections=1))
    first = client.bar_calls[0]
    assert first[0] == ["TSLL", "VOO"] and first[2] == NOW - REST_LAG
    assert first[1] == NOW - REST_LAG - timedelta(days=1)  # nothing stored: a day back at most
    assert len(client.bar_calls) == 2 and client.bar_calls[1][3] == "n"  # followed the page
    assert [r.kind for r in written] == ["alpaca_bars_rest"] * 2 + ["alpaca_bars_stream"] * 2
    assert client.subscribed == [["TSLL", "VOO"]]


def test_the_gap_fill_starts_after_the_newest_stored_bar(
    written: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = NOW - timedelta(hours=1)
    monkeypatch.setattr(prices_worker, "newest_bar", lambda conn, s: newest)
    client = FakeClient()
    asyncio.run(_stream(client, [{"VOO": 1}], [0.0]).run(max_connections=1))
    assert client.bar_calls[0][1] == newest + timedelta(minutes=1)


def test_new_holdings_resubscribe(written: list[Any]) -> None:
    clock = [0.0]
    frames = [[{"T": "b"}], [{"T": "b"}]]

    class Advancing(FakeClient):
        async def stream(self, symbols: list[str]) -> AsyncIterator[list[dict[str, Any]]]:
            self.subscribed.append(symbols)
            for frame in frames:
                clock[0] += HOLDINGS_REFRESH_SECONDS
                yield frame

    client = Advancing()
    holdings = [{"VOO": 1}, {"VOO": 1, "UUUU": 3}, {"VOO": 1, "UUUU": 3}]
    asyncio.run(_stream(client, holdings, clock).run(max_connections=2))
    assert client.subscribed == [["VOO"], ["UUUU", "VOO"]]


def test_a_feed_not_on_the_plan_stops_the_stream_for_good(written: list[Any]) -> None:
    client = FakeClient()
    client.refuse = StreamRefused(409, "insufficient subscription")
    s = _stream(client, [{"VOO": 1}], [0.0])
    asyncio.run(s.run(max_connections=5))
    assert s.stopped and s.connections == 1


def test_a_dropped_connection_reconnects(written: list[Any]) -> None:
    client = FakeClient()
    client.refuse = StreamRefused(500, "server error")
    s = _stream(client, [{"VOO": 1}], [0.0])
    asyncio.run(s.run(max_connections=3))
    assert s.stopped is None and len(client.subscribed) == 3


def test_nothing_held_waits_without_connecting(written: list[Any]) -> None:
    client = FakeClient()
    asyncio.run(_stream(client, [{}], [0.0]).run(max_connections=2))
    assert client.subscribed == [] and client.bar_calls == []


@pytest.mark.parametrize(
    ("now", "prices", "actions", "due"),
    [
        # Saturday: Friday's session is stored, nothing to do until Tuesday morning brings Monday.
        (datetime(2026, 12, 19, 20, 0, tzinfo=UTC), "2026-12-18", "2026-12-18", (False, False)),
        (datetime(2026, 12, 22, 6, 0, tzinfo=UTC), "2026-12-18", "2026-12-18", (True, True)),
        # Monday 11 PM in New York: Monday is not complete yet on the free plan.
        (datetime(2026, 12, 22, 4, 0, tzinfo=UTC), "2026-12-18", "2026-12-20", (False, False)),
        (datetime(2026, 12, 19, 20, 0, tzinfo=UTC), None, None, (True, True)),
    ],
)
def test_daily_closes_run_once_a_session_is_complete(
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    prices: str | None,
    actions: str | None,
    due: tuple[bool, bool],
) -> None:
    cursors = {
        "massive_prices": {"last_date": prices} if prices else {},
        "massive_actions": {"from": actions} if actions else {},
    }
    monkeypatch.setattr(prices_worker, "load_cursor", lambda conn, name: cursors[name])
    daily = DailyCloses(FakeEngine(), None, None, now=lambda: now)  # type: ignore[arg-type]
    assert daily.due(None) == due  # type: ignore[arg-type]
