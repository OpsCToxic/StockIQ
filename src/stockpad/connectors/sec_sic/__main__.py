"""Run once: `python -m stockpad.connectors.sec_sic [--all | CIK ...]`.

With no CIKs it classifies every company that appears in your look-through: direct holdings and
anything a fund contains or references through swaps. With `--all` it classifies every company
with a CIK that has no industry yet (about 8,000 at first; Explore's breaking tech news needs them,
ADR 0027), in batches that each commit, so a stopped run resumes where it left off. About 5
requests a second.
"""

import asyncio
import sys

from sqlalchemy import text

from stockpad.connectors.sec_sic.connector import SecSicConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore

BATCH = 250  # payloads are held in memory until a batch is stored


def _ciks() -> list[str]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT e.cik FROM entity e
                WHERE e.type = 'company' AND e.cik IS NOT NULL AND (
                    e.id IN (SELECT dst_id FROM edge WHERE type IN ('CONTAINS', 'SYNTHETIC'))
                    OR e.id IN (SELECT security_id FROM holding))
                """
            )
        )
        return [r[0] for r in rows]


def _unclassified() -> list[str]:
    """Every company with a CIK and no industry edge yet."""
    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT e.cik FROM entity e
                WHERE e.type = 'company' AND e.cik IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM edge g WHERE g.src_id = e.id AND g.type = 'IN_SECTOR')
                ORDER BY e.cik
                """
            )
        )
        return [r[0] for r in rows]


async def run(ciks: list[str]) -> None:
    settings = get_settings()
    connector = SecSicConnector.from_settings(settings, ciks)
    store = S3RawStore(settings)
    try:
        with get_engine().begin() as conn:
            result = await connector.run(conn, store)
    finally:
        await connector._client.aclose()
    print(
        f"fetched {result.fetched} companies, classified {result.records}; "
        f"skipped: {connector.skipped[:10] or 'none'}",
        flush=True,
    )


async def main(args: list[str]) -> None:
    if args == ["--all"]:
        ciks = _unclassified()
        print(f"{len(ciks)} companies without an industry", flush=True)
        for start in range(0, len(ciks), BATCH):
            print(f"batch {start // BATCH + 1}: companies {start + 1}-{start + BATCH}", flush=True)
            await run(ciks[start : start + BATCH])
        return
    ciks = args or _ciks()
    if not ciks:
        raise SystemExit("no companies to classify; run the N-PORT connector first")
    await run(ciks)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
