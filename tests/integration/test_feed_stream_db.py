"""Live news: a NOTIFY from the worker reaches an open `/feed/stream` as an event.

Needs `make up`. Uses the real database's LISTEN/NOTIFY; nothing is written to tables.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import stockiq.api.stream as stream
from stockiq.api.app import app
from stockiq.core.db import get_engine
from stockiq.orchestration.filings_worker import NOTIFY_CHANNEL as FILINGS_CHANNEL
from stockiq.orchestration.news_worker import NOTIFY_CHANNEL
from stockiq.orchestration.prices_worker import NOTIFY_CHANNEL as PRICES_CHANNEL

pytestmark = pytest.mark.integration


def test_a_notify_reaches_an_open_stream_as_a_news_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 1)  # so the stream notices the close quickly
    assert stream.CHANNEL == NOTIFY_CHANNEL  # the worker and the API agree on the channel
    with TestClient(app) as c, c.stream("GET", "/feed/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        assert "event: ready" in [next(lines) for _ in range(2)]  # retry line, then ready
        with get_engine().begin() as conn:
            conn.execute(text("SELECT pg_notify(:c, :p)"), {"c": NOTIFY_CHANNEL, "p": '{"n": 3}'})
        seen: list[str] = []
        for line in lines:
            seen.append(line)
            if line.startswith('data: {"n"'):
                break
        assert "event: news" in seen and seen[-1] == 'data: {"n": 3}'


def test_a_prices_notify_reaches_the_same_stream_as_a_prices_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 1)
    assert stream.PRICES_CHANNEL == PRICES_CHANNEL  # the prices worker and the API agree
    with TestClient(app) as c, c.stream("GET", "/feed/stream") as response:
        lines = response.iter_lines()
        assert "event: ready" in [next(lines) for _ in range(2)]
        with get_engine().begin() as conn:
            conn.execute(
                text("SELECT pg_notify(:c, :p)"), {"c": PRICES_CHANNEL, "p": '{"bars": 4}'}
            )
        seen: list[str] = []
        for line in lines:
            seen.append(line)
            if line.startswith('data: {"bars"'):
                break
        assert seen[-2:] == ["event: prices", 'data: {"bars": 4}']


def test_a_filings_notify_reaches_the_same_stream_as_a_filings_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 1)
    assert stream.FILINGS_CHANNEL == FILINGS_CHANNEL  # the filings worker and the API agree
    with TestClient(app) as c, c.stream("GET", "/feed/stream") as response:
        lines = response.iter_lines()
        assert "event: ready" in [next(lines) for _ in range(2)]
        with get_engine().begin() as conn:
            conn.execute(
                text("SELECT pg_notify(:c, :p)"), {"c": FILINGS_CHANNEL, "p": '{"filings": 2}'}
            )
        seen: list[str] = []
        for line in lines:
            seen.append(line)
            if line.startswith('data: {"filings"'):
                break
        assert seen[-2:] == ["event: filings", 'data: {"filings": 2}']
