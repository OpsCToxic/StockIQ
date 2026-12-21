"""Backfill: `python -m stockpad.connectors.alpaca_news START_DATE [END_DATE] [--restart]`.

Fetches every Alpaca news article from START_DATE to END_DATE (default: now, when the run starts),
a day at a time, then stops. The backfill keeps its own cursor (`alpaca_news_backfill`), apart from
the live poll's, so it can run while the news worker streams and polls; articles both of them see
are stored once. Rerunning resumes where the last backfill stopped; `--restart` starts again from
START_DATE (stored articles are not fetched twice into the database, only re-read).

Alpaca allows 200 calls a minute, separate from Massive's 5. A busy day is about 120 calls; two
years is a few hours. Safe to stop and rerun. The news worker tags what arrives; without it, run
`python -m stockpad.news` afterwards.
"""

import argparse
import asyncio
from datetime import UTC, date, datetime, time

from sqlalchemy import text

from stockpad.connectors.alpaca_news.connector import BACKFILL, SOURCE, AlpacaNewsConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore


async def main(start: date, end: datetime, restart: bool) -> None:
    settings = get_settings()
    if restart:
        with get_engine().begin() as conn:
            conn.execute(text("DELETE FROM connector_cursor WHERE source = :s"), {"s": BACKFILL})
    connector = AlpacaNewsConnector.from_settings(settings, start, until=end, cursor_name=BACKFILL)
    store = S3RawStore(settings)
    try:
        while True:
            with get_engine().begin() as conn:
                result = await connector.run(conn, store)
                total = conn.execute(
                    text("SELECT count(*) FROM document WHERE source = :s AND kind = 'news'"),
                    {"s": SOURCE},
                ).scalar_one()
            print(
                f"read up to {result.cursor.get('after')}: {connector.stored} new articles, "
                f"{connector.duplicates} already stored by another source; {total} in all",
                flush=True,
            )
            if connector.caught_up:
                break
    finally:
        await connector.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m stockpad.connectors.alpaca_news")
    parser.add_argument("start", type=date.fromisoformat, help="first day, YYYY-MM-DD")
    parser.add_argument("end", nargs="?", type=date.fromisoformat, help="last day (default: now)")
    parser.add_argument("--restart", action="store_true", help="ignore where the last one stopped")
    args = parser.parse_args()
    end = (
        datetime.combine(args.end, time(23, 59, 59), tzinfo=UTC) if args.end else datetime.now(UTC)
    )
    asyncio.run(main(args.start, end, args.restart))
