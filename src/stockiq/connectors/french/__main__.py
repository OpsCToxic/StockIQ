"""Run: `python -m stockiq.connectors.french`. Fetches both factor files and loads new days.

Safe to rerun: the load is idempotent. The library updates monthly, so daily or weekly is plenty.
"""

import asyncio

from sqlalchemy import text

from stockiq.connectors.french.connector import FrenchFactorsConnector
from stockiq.core.config import get_settings
from stockiq.core.db import get_engine
from stockiq.core.storage import S3RawStore


async def main() -> None:
    settings = get_settings()
    connector = FrenchFactorsConnector.from_settings(settings)
    store = S3RawStore(settings)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, store)
            rows = conn.execute(
                text("SELECT factor, count(*), min(date), max(date) FROM factor_return GROUP BY 1")
            ).all()
        print(f"fetched {result.fetched} files, {result.records} values")
        for factor, n, first, last in rows:
            print(f"  {factor}: {n} days, {first} to {last}")
        if connector.revised:
            print(f"WARNING: {connector.revised} stored values differ from the library now")
    finally:
        await connector._client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
