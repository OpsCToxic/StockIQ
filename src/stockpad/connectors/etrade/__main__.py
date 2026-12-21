"""Sync holdings and transactions from E*TRADE's API:
`python -m stockpad.connectors.etrade [--dry-run | --replay]`.

(no option)  sign in, fetch every open account, import
--dry-run    sign in, fetch, keep the raw responses, show what would be imported; no holdings
             are written
--replay     import the newest stored sync again without signing in (after a dry run, or after
             a failed import has been fixed)
"""

import asyncio
import sys
import webbrowser
from collections import Counter
from decimal import Decimal

import httpx
from sqlalchemy import text

from stockpad.connectors.base import record_document
from stockpad.connectors.etrade.client import EtradeAuthError, EtradeClient, error_reason
from stockpad.connectors.etrade.connector import EtradeConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import RawStore, S3RawStore
from stockpad.entities.review import enqueue

USAGE = "usage: python -m stockpad.connectors.etrade [--dry-run | --replay]"


async def _signed_in_client() -> EtradeClient:
    settings = get_settings()
    client = EtradeClient(
        settings.etrade_production_consumer_key.get_secret_value(),
        settings.etrade_production_consumer_secret.get_secret_value(),
    )
    request_token = await client.request_token()
    url = client.authorize_url(request_token)
    if webbrowser.open(url):
        print("The E*TRADE sign-in page is open in your browser.")
    else:
        print(f"Open this page to sign in (do not share the link):\n{url}")
    # The request token lasts five minutes. An empty answer (Enter pressed before pasting) is
    # asked again rather than sent, since E*TRADE answers it with a bare 401.
    verifier = ""
    while not verifier:
        try:
            verifier = input("Sign in, accept, then type the verification code here: ").strip()
        except EOFError:
            raise EtradeAuthError("no verification code was entered") from None
    await client.sign_in(request_token, verifier)
    return client


def _newest_bundle(store: RawStore) -> bytes:
    with get_engine().connect() as conn:
        uri = conn.execute(
            text("SELECT raw_uri FROM document WHERE source = 'etrade' ORDER BY id DESC LIMIT 1")
        ).scalar_one_or_none()
    if uri is None:
        raise SystemExit("No stored E*TRADE sync to replay. Run a sync or a dry run first.")
    return store.get(str(uri))


def _keep_raw(connector: EtradeConnector, store: RawStore) -> None:
    """The import's transaction was rolled back, and the raw payload's document row with it.
    Record it again on its own so the sync can be replayed (raw first, invariant 4)."""
    raw = connector.raw
    if raw is None:
        return
    stored = store.put(connector.name, raw.source_id, raw.ext, raw.body, raw.fetched_at)
    with get_engine().begin() as conn:
        record_document(conn, connector.name, raw, stored.uri, stored.hash)


def _report(connector: EtradeConnector, dry_run: bool) -> None:
    sync = connector.imported
    assert sync is not None
    print(f"{'Would import' if dry_run else 'Imported'} as of {sync.fetched_at:%Y-%m-%d %H:%M %Z}:")
    for a in sync.accounts:
        print(
            f"  {a.name}: {len(a.positions)} positions + cash {a.cash} = {a.total_value} "
            f"(E*TRADE's account value: {a.reported_total}); {len(a.lots)} lots"
        )
        print(f"    cash from {a.cash_source}")
        if a.lots_without_date:
            print(f"    {a.lots_without_date} lots had no acquisition date and were not stored")
        if a.transactions_error:
            print(f"    transactions not read: E*TRADE answered {a.transactions_error}")
        elif sync.transactions_window:
            start, end = sync.transactions_window
            types = Counter(t.type for t in a.transactions)
            print(
                f"    {len(a.transactions)} transactions {start:%Y-%m-%d} to {end:%Y-%m-%d}"
                + (f": {', '.join(f'{k} {n}' for k, n in types.most_common())}" if types else "")
            )
    if not dry_run and sync.transactions_window:
        print(f"  {connector.transactions_written} transactions new or corrected since last sync")
    for _, name in sync.closed:
        print(f"  {name}: closed at E*TRADE, not imported")
    verb = "Would stop" if dry_run else "Stopped"
    for name in connector.retired:
        print(f"  {verb} counting '{name}' (its history is kept)")
    if connector.replaced:
        new_total = sum((a.total_value for a in sync.accounts), start=Decimal(0))
        print(f"Hand-over check: the E*TRADE accounts above total {new_total}. They replace:")
        for name, snapshot_as_of, total in connector.replaced:
            print(f"  '{name}': {total} as of {snapshot_as_of:%Y-%m-%d %H:%M %Z}")
        print(
            "  If the difference is more than the market moved or you traded, an account is "
            "missing from the API and its money would no longer be counted."
        )
    for name, snapshot_as_of in connector.missing:
        print(
            f"  Warning: '{name}' was not in E*TRADE's list this time. It still counts from its "
            f"snapshot of {snapshot_as_of:%Y-%m-%d %H:%M %Z}."
        )
    if dry_run:
        print("Nothing was written. To import exactly this, run again with --replay.")


async def main(mode: str) -> None:
    store = S3RawStore(get_settings())
    client: EtradeClient | None = None
    if mode == "--replay":
        connector = EtradeConnector(_newest_bundle(store))
    else:
        try:
            client = await _signed_in_client()
        except EtradeAuthError as e:
            raise SystemExit(f"E*TRADE sign-on failed. {e}") from None
        connector = EtradeConnector(client)

    dry_run = mode == "--dry-run"
    try:
        with get_engine().connect() as conn:
            transaction = conn.begin()  # one transaction: every account or none
            try:
                await connector.run(conn, store)
            except BaseException:
                transaction.rollback()
                raise
            if dry_run:
                transaction.rollback()
            else:
                transaction.commit()
    except httpx.HTTPStatusError as e:
        raise SystemExit(
            f"Nothing imported. E*TRADE answered HTTP {e.response.status_code}. "
            f"{error_reason(e.response.text)}"
        ) from None
    except Exception as e:
        _keep_raw(connector, store)
        stored = "E*TRADE's responses are stored; once this is fixed, run again with --replay"
        if not isinstance(e, ValueError):
            print(f"Nothing imported. {stored} (no sign-in needed).", file=sys.stderr)
            raise
        if not connector.unresolved:
            raise SystemExit(f"Nothing imported. {e}\n{stored} (no sign-in needed).") from None
        # Queue the symbols we could not match, in their own transaction, so they can be reviewed.
        with get_engine().begin() as conn:
            for mention, result in connector.unresolved:
                enqueue(conn, connector.name, f"symbol:{mention.ticker}", mention, result)
        raise SystemExit(
            f"Nothing imported: could not match {[m.ticker for m, _ in connector.unresolved]}.\n"
            "They are in the review queue. Accept each with the right company or fund "
            "(Settings > Review queue, or `python -m stockpad.entities.review`), then run again "
            "with --replay (no sign-in needed)."
        ) from None
    finally:
        if client is not None:
            await client.aclose()
    if dry_run:
        _keep_raw(connector, store)
    _report(connector, dry_run)


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) > 1 or (args and args[0] not in ("--dry-run", "--replay")):
        raise SystemExit(USAGE)
    asyncio.run(main(args[0] if args else ""))
