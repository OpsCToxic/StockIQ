"""Run: `python -m stockpad.connectors.massive prices START_DATE`, `... actions START_DATE` or
`... ticker-events` (ticker history for the companies in your holdings and funds).

`prices` loops in chunks of 20 trading days (one transaction each) until caught up with the last
completed session. The free plan allows 5 calls a minute, so a 2-year backfill takes about 100 min.
Safe to stop and rerun: the cursor and the upserts are idempotent. `actions` normally resumes from
its cursor (30 days back); `--backfill` starts at START_DATE instead, to load older splits and
dividends. `ticker-events` makes one call
per ticker (about 12 s each on the free plan) and skips tickers already looked up.
"""

import asyncio
import sys
from datetime import date

from sqlalchemy import text

from stockpad.connectors.massive.connector import MassiveActionsConnector, MassivePricesConnector
from stockpad.connectors.massive.ticker_events import MassiveTickerEventsConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore


async def prices(start: date) -> None:
    settings = get_settings()
    connector = MassivePricesConnector.from_settings(settings, start)
    store = S3RawStore(settings)
    try:
        while True:
            with get_engine().begin() as conn:
                result = await connector.run(conn, store)
            print(f"chunk: {result.fetched} trading days, cursor {result.cursor}", flush=True)
            if connector.caught_up:
                break
    finally:
        await connector._client.aclose()


async def actions(start: date, backfill: bool = False) -> None:
    settings = get_settings()
    connector = MassiveActionsConnector.from_settings(settings, start, backfill)
    store = S3RawStore(settings)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, store)
        print(f"fetched {result.fetched} pages, {result.records} records; cursor {result.cursor}")
    finally:
        await connector._client.aclose()


def reparse() -> None:
    """Re-run the price and corporate-action upserts over every stored payload, from raw storage.

    Needed after ticker history changes the windows: a bar for "SQ" before 2025-01-21 was
    skipped when it was first loaded (SQ was not yet an alias of Block) and attaches now. Makes no
    API calls; the upserts are idempotent, so rows already stored are left as they are.
    """
    from stockpad.connectors.base import RawPayload, StoredPayload
    from stockpad.connectors.massive.connector import KIND_DIVIDENDS, KIND_GROUPED, KIND_SPLITS

    store = S3RawStore(get_settings())
    prices_c = MassivePricesConnector(None, date(2000, 1, 1))
    actions_c = MassiveActionsConnector(None, date(2000, 1, 1))
    with get_engine().connect() as conn:
        before = conn.execute(text("SELECT count(*) FROM price_bar")).scalar_one()
        actions_before = conn.execute(text("SELECT count(*) FROM corporate_action")).scalar_one()
        docs = conn.execute(
            text(
                "SELECT id, source_id, kind, raw_uri, hash, url, published_at, ingested_at "
                "FROM document WHERE source IN ('massive_prices', 'massive_actions') "
                "AND kind = ANY(:k) ORDER BY source, published_at, id"
            ),
            {"k": [KIND_GROUPED, KIND_DIVIDENDS, KIND_SPLITS]},
        ).all()
    for start in range(0, len(docs), 25):  # one transaction per 25 payloads
        with get_engine().begin() as conn:
            for d in docs[start : start + 25]:
                ext = "json.gz" if d.kind == KIND_GROUPED else "json"
                raw = RawPayload(
                    d.source_id, ext, store.get(d.raw_uri), d.ingested_at,
                    url=d.url, published_at=d.published_at, kind=d.kind,
                )  # fmt: skip
                connector = prices_c if d.kind == KIND_GROUPED else actions_c
                stored = StoredPayload(raw, d.raw_uri, d.hash, d.id)
                connector.upsert(conn, stored, connector.parse(raw))
        print(f"  ... {min(start + 25, len(docs))} of {len(docs)} payloads", flush=True)
    with get_engine().connect() as conn:
        after = conn.execute(text("SELECT count(*) FROM price_bar")).scalar_one()
        actions_after = conn.execute(text("SELECT count(*) FROM corporate_action")).scalar_one()
    print(
        f"re-processed {len(docs)} payloads: {after - before} price bars and "
        f"{actions_after - actions_before} corporate actions added"
    )


# Companies that appear in the exposure: held directly, or inside a fund we hold.
PENDING_TARGETS = """
    SELECT DISTINCT a.entity_id, a.alias
    FROM entity_alias a
    WHERE a.kind = 'ticker' AND a.valid_to IS NULL
      AND (a.entity_id IN (SELECT constituent_id FROM fund_holding WHERE constituent_id IS NOT NULL)
           OR a.entity_id IN (SELECT security_id FROM holding))
      AND NOT EXISTS (SELECT 1 FROM ticker_lookup l
                      WHERE l.entity_id = a.entity_id AND l.ticker = a.alias)
    ORDER BY a.entity_id, a.alias
"""


# Share classes Massive did not find in the SEC form ("BRK-B"); retried in its form ("BRK.B").
RETRY_SHARE_CLASSES = """
    SELECT entity_id, ticker FROM ticker_lookup
    WHERE status = 'not_found' AND ticker ~ '^[A-Z]+-[A-Z]$'
    ORDER BY entity_id, ticker
"""


async def ticker_events(retry: bool = False) -> None:
    settings = get_settings()
    query = RETRY_SHARE_CLASSES if retry else PENDING_TARGETS
    with get_engine().connect() as conn:
        targets = [(int(r[0]), str(r[1])) for r in conn.execute(text(query))]
    print(f"{len(targets)} tickers to look up", flush=True)
    if not targets:
        return
    connector = MassiveTickerEventsConnector.from_settings(settings, targets)
    store = S3RawStore(settings)
    try:
        while True:
            with get_engine().begin() as conn:
                result = await connector.run(conn, store)
            print(f"looked up {result.fetched}, {connector.remaining} left", flush=True)
            if not connector.remaining:
                break
    finally:
        await connector._client.aclose()


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "ticker-events" and len(sys.argv) in (2, 3):
        flag = sys.argv[2] if len(sys.argv) == 3 else ""
        if flag not in ("", "--retry-share-classes"):
            raise SystemExit("unknown option " + flag)
        asyncio.run(ticker_events(retry=bool(flag)))
    elif command == "reparse" and len(sys.argv) == 2:
        reparse()
    elif command == "prices" and len(sys.argv) == 3:
        asyncio.run(prices(date.fromisoformat(sys.argv[2])))
    elif command == "actions" and len(sys.argv) in (3, 4):
        # --backfill goes back to START_DATE even when an earlier run already moved the cursor.
        flag = sys.argv[3] if len(sys.argv) == 4 else ""
        if flag not in ("", "--backfill"):
            raise SystemExit("unknown option " + flag)
        asyncio.run(actions(date.fromisoformat(sys.argv[2]), backfill=flag == "--backfill"))
    else:
        raise SystemExit(
            "usage: python -m stockpad.connectors.massive "
            "(prices START_DATE | actions START_DATE [--backfill] | reparse"
            " | ticker-events [--retry-share-classes])"
        )
