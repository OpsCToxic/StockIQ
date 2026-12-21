"""Run: `python -m stockpad.connectors.massive_news START_DATE` (or `--reparse-insights`).

Fetches the unfiltered news feed from START_DATE (or from where the last run stopped) until it has
caught up. The free plan allows 5 calls a minute, shared with the prices connector: do not run both
at once. About 170 articles arrive a day, so a two-year backfill is roughly 125 calls. Safe to stop
and rerun. Then run `python -m stockpad.news` to match the new articles to companies.

`--reparse-insights` reads Massive's sentiment labels (`insights`) out of the raw pages already
stored, for articles ingested before they were kept (ADR 0020). It calls nothing at Massive.
"""

import asyncio
import sys
from datetime import date

from sqlalchemy import text

from stockpad.connectors.massive_news.connector import MassiveNewsConnector, reparse_insights
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore


async def main(start: date) -> None:
    settings = get_settings()
    connector = MassiveNewsConnector.from_settings(settings, start)
    store = S3RawStore(settings)
    try:
        while True:
            with get_engine().begin() as conn:
                result = await connector.run(conn, store)
                total = conn.execute(
                    text(
                        "SELECT count(*) FROM document WHERE source = 'massive_news' "
                        "AND kind = 'news'"
                    )
                ).scalar_one()
            print(f"fetched {result.fetched} pages; {total} articles stored", flush=True)
            if connector.caught_up:
                break
    finally:
        await connector._client.aclose()


def reparse() -> None:
    store = S3RawStore(get_settings())
    pages = articles = 0
    while True:
        with get_engine().begin() as conn:
            read, filled = reparse_insights(conn, store)
        if not read:
            break
        pages, articles = pages + read, articles + filled
        print(f"read {pages} raw pages; {articles} articles filled", flush=True)
    print(f"done: {articles} articles now carry Massive's labels (or none, as sent)")


if __name__ == "__main__":
    if sys.argv[1:] == ["--reparse-insights"]:
        reparse()
        raise SystemExit(0)
    if len(sys.argv) != 2:
        raise SystemExit(
            "usage: python -m stockpad.connectors.massive_news START_DATE | --reparse-insights"
        )
    asyncio.run(main(date.fromisoformat(sys.argv[1])))
