"""Kenneth French data library: daily factor returns for attribution (Phase 3).

Two zip files, replaced in full each month: the five Fama-French factors with the risk-free rate,
and momentum. Each has a few lines of text, a header row (`,Mkt-RF,SMB,...`) and one line per
trading day (`19630701,   -0.67, ...`) in percent, then a copyright line. Verified live on
2026-11-08: the files ran to 2026-09-30, and no missing-value markers were present.

Point in time: the library publishes a month in the following month and does not say when. A return
is treated as known 45 days after the end of its month, and never later than the time we fetched
it. Revisions are not versioned: a value that differs from the stored one is counted and left
alone, so a surprise shows up in the run output instead of silently moving history.
"""

import hashlib
import io
import re
import zipfile
from calendar import monthrange
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.french.client import BASE_URL, french_client
from stockpad.connectors.french.models import FactorReturn
from stockpad.core.config import Settings

SOURCE = "french"
KIND = "french_factors_daily"
DATASETS = {
    "ff5": "F-F_Research_Data_5_Factors_2x3_daily_CSV",
    "momentum": "F-F_Momentum_Factor_daily_CSV",
}
PUBLISH_LAG = timedelta(days=45)
ROW = re.compile(r"^\d{8},")
HEADER_NAMES = {"Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF", "Mom"}


def known_at_for(day: date, fetched_at: datetime) -> datetime:
    """Month end of `day` plus the publication lag, but never after the fetch."""
    month_end = date(day.year, day.month, monthrange(day.year, day.month)[1])
    rule = datetime.combine(month_end + PUBLISH_LAG, time(0, 0), tzinfo=UTC)
    return min(rule, fetched_at)


def parse_zip(body: bytes) -> list[FactorReturn]:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = z.namelist()
        if len(names) != 1:
            raise ValueError(f"expected one file in the zip, found {names}")
        lines = z.read(names[0]).decode("latin-1").splitlines()
    header: list[str] = []
    out: list[FactorReturn] = []
    for line in lines:
        if not header and line.startswith(",") and set(_cells(line)[1:]) & HEADER_NAMES:
            # The library calls momentum "Mom"; the rest of the platform says MOM.
            header = [c.upper() if c == "Mom" else c for c in _cells(line)[1:]]
            continue
        if not ROW.match(line):
            continue
        if not header:
            raise ValueError("data row before the header row")
        cells = _cells(line)
        day = date(int(cells[0][:4]), int(cells[0][4:6]), int(cells[0][6:8]))
        if len(cells) - 1 != len(header):
            raise ValueError(f"{cells[0]}: {len(cells) - 1} values for {len(header)} columns")
        for name, value in zip(header, cells[1:], strict=True):
            out.append(FactorReturn(factor=name, date=day, ret=Decimal(value) / 100))
    if not out:
        raise ValueError("no factor rows found")
    return out


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.split(",")]


class FrenchFactorsConnector(BaseConnector[FactorReturn]):
    name = "french_factors"
    schedule = "batch"

    def __init__(self, client: Any, now: datetime | None = None) -> None:
        self._client = client
        self._now = now
        self.revised = 0  # stored values that differ from what the library now says

    @classmethod
    def from_settings(cls, settings: Settings) -> "FrenchFactorsConnector":
        return cls(french_client(settings.sec_user_agent))

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        payloads = []
        for key, stem in DATASETS.items():
            url = f"{BASE_URL}/{stem}.zip"
            response = await self._client.get(url)
            digest = hashlib.sha256(response.content).hexdigest()[:12]
            payloads.append(
                RawPayload(
                    # Same content, same id: an unchanged file is not stored twice.
                    source_id=f"{key}-{digest}",
                    ext="zip",
                    body=response.content,
                    fetched_at=now,
                    url=url,
                    published_at=now,
                    kind=KIND,
                )
            )
        return payloads, {"fetched": now.isoformat()}

    def parse(self, raw: RawPayload) -> list[FactorReturn]:
        return parse_zip(raw.body)

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[FactorReturn]) -> None:
        fetched = stored.raw.fetched_at
        rows = [
            {
                "f": r.factor,
                "d": r.date,
                "r": r.ret,
                "known": known_at_for(r.date, fetched),
                "doc": stored.doc_id,
            }
            for r in records
        ]
        for start in range(0, len(rows), 5000):
            chunk = rows[start : start + 5000]
            conn.execute(
                text(
                    """
                    INSERT INTO factor_return (factor, date, ret, source, known_at, doc_id)
                    SELECT f, d, r, 'french', k, :doc
                    FROM unnest(CAST(:fs AS text[]), CAST(:ds AS date[]),
                                CAST(:rs AS numeric[]), CAST(:ks AS timestamptz[]))
                         AS t(f, d, r, k)
                    ON CONFLICT (factor, date) DO NOTHING
                    """
                ),
                {
                    "fs": [c["f"] for c in chunk],
                    "ds": [c["d"] for c in chunk],
                    "rs": [c["r"] for c in chunk],
                    "ks": [c["known"] for c in chunk],
                    "doc": stored.doc_id,
                },
            )
            self.revised += int(
                conn.execute(
                    text(
                        """
                        SELECT count(*) FROM factor_return fr
                        JOIN unnest(CAST(:fs AS text[]), CAST(:ds AS date[]),
                                    CAST(:rs AS numeric[])) AS t(f, d, r)
                          ON fr.factor = t.f AND fr.date = t.d
                        WHERE fr.ret <> t.r
                        """
                    ),
                    {
                        "fs": [c["f"] for c in chunk],
                        "ds": [c["d"] for c in chunk],
                        "rs": [c["r"] for c in chunk],
                    },
                ).scalar_one()
            )
