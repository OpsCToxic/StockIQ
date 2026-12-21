"""Alpaca minute bars for the holdings, 15 minutes delayed (ADR 0022).

Two ways in, one table (`intraday_bar`):

- the `delayed_sip` WebSocket pushes a bar (`T: b`) per symbol after each minute, and a corrected
  bar (`T: u`) when a late trade changes one; each pushed frame is stored raw, then upserted;
- REST minute bars (`feed=sip`, older than 15 minutes) fill the gap after a start or a dropped
  connection; each page is stored raw, then upserted.

Only symbols you hold are asked for, so the security is known from the holding itself; no ticker
resolution happens here. Raw first (invariant 4); idempotent on (security, ticker, minute). A bar
that arrives again unchanged keeps its first `known_at`; a changed one (a correction) replaces the
values and takes the new `known_at`.
"""

import gzip
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from stockpad.connectors.alpaca_prices.client import BARS_URL, STREAM_URL
from stockpad.connectors.alpaca_prices.models import MinuteBar
from stockpad.connectors.base import RawPayload, record_document
from stockpad.core.storage import RawStore

SOURCE = "alpaca_prices"
KIND_STREAM = "alpaca_bars_stream"
KIND_REST = "alpaca_bars_rest"


def _bar(ticker: str, r: Mapping[str, Any]) -> MinuteBar | None:
    if not all(k in r for k in ("o", "h", "l", "c", "v", "t")):
        return None
    return MinuteBar(
        ticker=ticker.upper(),
        ts=datetime.fromisoformat(str(r["t"]).replace("Z", "+00:00")).astimezone(UTC),
        open=Decimal(str(r["o"])),
        high=Decimal(str(r["h"])),
        low=Decimal(str(r["l"])),
        close=Decimal(str(r["c"])),
        volume=Decimal(str(r["v"])),
        vwap=Decimal(str(r["vw"])) if r.get("vw") is not None else None,
        trades=int(r["n"]) if r.get("n") is not None else None,
    )


def parse_stream(messages: list[dict[str, Any]]) -> list[MinuteBar]:
    bars = [_bar(str(m.get("S", "")), m) for m in messages if m.get("T") in ("b", "u")]
    return [b for b in bars if b is not None and b.ticker]


def parse_rest(data: Mapping[str, Any]) -> list[MinuteBar]:
    out = []
    for ticker, rows in (data.get("bars") or {}).items():
        for r in rows:
            bar = _bar(ticker, r)
            if bar is not None:
                out.append(bar)
    return out


def stream_payload(messages: list[dict[str, Any]], received_at: datetime) -> RawPayload:
    body = json.dumps({"received_at": received_at.isoformat(), "messages": messages}).encode()
    digest = hashlib.sha256(body).hexdigest()[:12]
    return RawPayload(
        source_id=f"stream-{received_at.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}-{digest}",
        ext="json.gz",
        body=gzip.compress(body),
        fetched_at=received_at,
        url=STREAM_URL,
        published_at=received_at,
        kind=KIND_STREAM,
    )


def rest_payload(body: bytes, fetched_at: datetime, page: int) -> RawPayload:
    digest = hashlib.sha256(body).hexdigest()[:12]
    return RawPayload(
        source_id=f"rest-{fetched_at.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}-p{page}-{digest}",
        ext="json.gz",
        body=gzip.compress(body),
        fetched_at=fetched_at,
        url=BARS_URL,
        published_at=fetched_at,
        kind=KIND_REST,
    )


def parse(raw: RawPayload) -> list[MinuteBar]:
    """Bars from a stored payload of either kind, so history can be re-parsed from raw."""
    body = gzip.decompress(raw.body) if raw.body[:2] == b"\x1f\x8b" else raw.body
    data = json.loads(body)
    return parse_stream(data["messages"]) if raw.kind == KIND_STREAM else parse_rest(data)


def upsert_bars(
    conn: Connection,
    bars: list[MinuteBar],
    securities: Mapping[str, int],
    source: str,
    known_at: datetime,
    doc_id: int,
) -> int:
    """Store the bars of held tickers. Returns how many rows were new or changed."""
    rows = [
        {
            "s": securities[b.ticker],
            "t": b.ticker,
            "ts": b.ts,
            "o": b.open,
            "h": b.high,
            "l": b.low,
            "c": b.close,
            "v": b.volume,
            "vw": b.vwap,
            "n": b.trades,
            "src": source,
            "k": known_at,
            "d": doc_id,
        }
        for b in bars
        if b.ticker in securities
    ]
    if not rows:
        return 0
    changed = 0
    for row in rows:
        result = conn.execute(
            text(
                """
                INSERT INTO intraday_bar
                    (security_id, ticker, ts, o, h, l, c, v, vwap, trades, source, known_at, doc_id)
                VALUES (:s, :t, :ts, :o, :h, :l, :c, :v, :vw, :n, :src, :k, :d)
                ON CONFLICT (security_id, ticker, ts) DO UPDATE SET
                    o = EXCLUDED.o, h = EXCLUDED.h, l = EXCLUDED.l, c = EXCLUDED.c,
                    v = EXCLUDED.v, vwap = EXCLUDED.vwap, trades = EXCLUDED.trades,
                    source = EXCLUDED.source, known_at = EXCLUDED.known_at, doc_id = EXCLUDED.doc_id
                WHERE (intraday_bar.o, intraday_bar.h, intraday_bar.l, intraday_bar.c,
                       intraday_bar.v)
                      IS DISTINCT FROM (EXCLUDED.o, EXCLUDED.h, EXCLUDED.l, EXCLUDED.c, EXCLUDED.v)
                """
            ),
            row,
        )
        changed += result.rowcount
    return changed


def store_bars(
    conn: Connection,
    store: RawStore,
    raw: RawPayload,
    securities: Mapping[str, int],
) -> int:
    """Raw first, then the bars. Returns how many rows were new or changed."""
    put = store.put(SOURCE, raw.source_id, raw.ext, raw.body, raw.fetched_at)
    doc_id = record_document(conn, SOURCE, raw, put.uri, put.hash)
    source = "alpaca_delayed_sip" if raw.kind == KIND_STREAM else "alpaca_sip_rest"
    return upsert_bars(conn, parse(raw), securities, source, raw.fetched_at, doc_id)
