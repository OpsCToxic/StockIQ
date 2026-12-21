"""Run: `python -m stockpad.connectors.sec_filings [--older YYYY-MM-DD]`. Lists 10-K, 10-Q and 8-K
filings for every company you hold or hold through a fund (one request each, at the SEC's 5
requests a second).

--older DATE  also read the extra files of filings that no longer fit in a company's recent list,
              back to DATE. Needed once for companies that file thousands of other forms (the big
              banks' recent list reaches back only about a year); the worker does not do it.

Safe to rerun: a filing is stored once. The filings worker keeps the lists current (ADR 0021).
"""

import argparse
import asyncio
from datetime import date

from sqlalchemy import text

from stockpad.connectors.sec_filings.connector import SecFilingsConnector, target_ciks
from stockpad.connectors.sec_tickers.client import sec_client
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m stockpad.connectors.sec_filings")
    parser.add_argument("--older", type=date.fromisoformat, metavar="YYYY-MM-DD")
    args = parser.parse_args(argv)
    settings = get_settings()
    with get_engine().connect() as conn:
        ciks = target_ciks(conn)
    print(f"{len(ciks)} companies", flush=True)
    client = sec_client(settings.sec_user_agent)
    connector = SecFilingsConnector(client, ciks, older_since=args.older)
    store = S3RawStore(settings)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, store)
            total = conn.execute(text("SELECT count(*) FROM filing")).scalar_one()
        print(
            f"fetched {result.fetched} lists, {result.records} filings seen, "
            f"{connector.new} new, {total} stored"
        )
        if connector.skipped:
            print(f"skipped {len(connector.skipped)}: {connector.skipped[:5]}")
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
