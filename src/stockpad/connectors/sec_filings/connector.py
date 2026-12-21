"""SEC 10-K, 10-Q and 8-K filings as dated documents (Phase 3, for attribution explanations).

The list comes from each company's `https://data.sec.gov/submissions/CIK##########.json`, the same
free endpoint the SIC connector reads: parallel arrays under `filings.recent` (about the last 1,000
filings; older ones sit in extra files this connector does not read). Each filing's acceptance time
is when it became public, so that is `known_at`. 8-K `items` say what happened (2.02 is results,
5.02 is an officer or director change, 1.01 is a material agreement).

Only the list is stored, plus a link to the filing on EDGAR. The text is fetched later, for the days
that need explaining, not for all of them. Verified live on 2026-11-08 against Tesla.
"""

import gzip
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import httpx
from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.sec_filings.models import Filing
from stockpad.connectors.sec_tickers.client import sec_client
from stockpad.core.config import Settings

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
OLDER_URL = "https://data.sec.gov/submissions/{name}"  # e.g. CIK0000019617-submissions-001.json
_OLDER_CIK = re.compile(r"CIK(\d{10})-submissions-\d+\.json")
KIND = "sec_filings"
FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A"}

# What an 8-K item number means, for the items that tend to move a stock. Anything else is shown
# as its number.
ITEM_LABELS = {
    "1.01": "Material agreement",
    "1.02": "Agreement ended",
    "1.03": "Bankruptcy",
    "2.01": "Acquisition or disposal completed",
    "2.02": "Results of operations",
    "2.03": "New financial obligation",
    "2.05": "Exit or restructuring costs",
    "2.06": "Material impairment",
    "3.01": "Delisting notice",
    "4.02": "Financials should no longer be relied on",
    "5.01": "Change in control",
    "5.02": "Officer or director change",
    "7.01": "Regulation FD disclosure",
    "8.01": "Other events",
    "9.01": "Financial statements and exhibits",
}


def target_ciks(conn: Connection) -> list[str]:
    """Every company you hold directly or through a fund, by CIK."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT e.cik FROM entity e
            WHERE e.type = 'company' AND e.cik IS NOT NULL
              AND (e.id IN (SELECT constituent_id FROM fund_holding
                            WHERE constituent_id IS NOT NULL)
                   OR e.id IN (SELECT security_id FROM holding))
            ORDER BY e.cik
            """
        )
    )
    return [str(r[0]) for r in rows]


def _body(raw: RawPayload) -> bytes:
    return gzip.decompress(raw.body) if raw.body[:2] == b"\x1f\x8b" else raw.body


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


class SecFilingsConnector(BaseConnector[Filing]):
    name = "sec_filings"
    schedule = "batch"

    def __init__(
        self,
        client: Any,
        ciks: list[str],
        now: datetime | None = None,
        seen: Mapping[str, str] | None = None,
        older_since: date | None = None,
    ) -> None:
        self._client = client
        self._ciks = sorted({c.zfill(10) for c in ciks})
        self._now = now
        # Also read the extra files of filings that no longer fit in `recent` (about the last
        # 1,000 of every form), back to this date. Banks file thousands of prospectus supplements,
        # so their `recent` reaches back only about a year.
        self._older_since = older_since
        # CIK -> digest of the list last stored. A list that has not changed is not stored again,
        # so a frequent sweep adds raw objects only when a company files something.
        self._seen = seen or {}
        self.digests: dict[str, str] = {}  # this run's lists, for the caller to remember
        self.unchanged = 0
        self.new = 0  # filings not stored before this run
        self.skipped: list[str] = []

    @classmethod
    def from_settings(cls, settings: Settings, ciks: list[str]) -> "SecFilingsConnector":
        return cls(sec_client(settings.sec_user_agent), ciks)

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        payloads = []
        for cik in self._ciks:
            url = SUBMISSIONS_URL.format(cik=cik)
            try:
                response = await self._client.get(url)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    self.skipped.append(f"{cik} (404)")
                    continue
                raise
            digest = hashlib.sha256(response.content).hexdigest()
            if self._seen.get(cik) == digest:
                self.unchanged += 1
                continue
            self.digests[cik] = digest
            payloads.append(
                RawPayload(
                    source_id=f"filings-{cik}-{now:%Y-%m-%d}-{digest[:12]}",
                    ext="json.gz",
                    body=gzip.compress(response.content),
                    fetched_at=now,
                    url=url,
                    published_at=now,
                    kind=KIND,
                )
            )
            if self._older_since is not None:
                payloads += await self._older(cik, response.json(), self._older_since, now)
        return payloads, {"last_run": now.isoformat()}

    async def _older(
        self, cik: str, data: dict[str, Any], since: date, now: datetime
    ) -> list[RawPayload]:
        out = []
        for f in data.get("filings", {}).get("files", []):
            if date.fromisoformat(f["filingTo"]) < since:
                continue
            url = OLDER_URL.format(name=f["name"])
            response = await self._client.get(url)
            digest = hashlib.sha256(response.content).hexdigest()[:12]
            out.append(
                RawPayload(
                    source_id=f"filings-{cik}-older-{f['filingFrom']}-{f['filingTo']}-{digest}",
                    ext="json.gz",
                    body=gzip.compress(response.content),
                    fetched_at=now,
                    url=url,
                    published_at=now,
                    kind=KIND,
                )
            )
        return out

    def parse(self, raw: RawPayload) -> list[Filing]:
        data = json.loads(_body(raw))
        if "filings" in data:
            recent = data["filings"].get("recent", {})
            cik = str(data["cik"]).zfill(10)
        else:  # an older-filings file: the same arrays at the top level, the CIK only in its name
            recent = data
            match = _OLDER_CIK.search(raw.url or "")
            if match is None:
                self.skipped.append(f"{raw.source_id} (no CIK in {raw.url})")
                return []
            cik = match.group(1)
        out: list[Filing] = []
        for i, form in enumerate(recent.get("form", [])):
            if form not in FORMS:
                continue
            accepted = recent["acceptanceDateTime"][i]
            if not accepted:
                self.skipped.append(f"{recent['accessionNumber'][i]} (no acceptance time)")
                continue  # without it we cannot say when it became public
            out.append(
                Filing(
                    cik=cik,
                    accession=recent["accessionNumber"][i],
                    form=form,
                    filed_at=_at(accepted),
                    report_date=(
                        date.fromisoformat(recent["reportDate"][i])
                        if recent["reportDate"][i]
                        else None
                    ),
                    items=[x for x in recent["items"][i].split(",") if x],
                    primary_document=recent["primaryDocument"][i] or None,
                    description=recent["primaryDocDescription"][i] or None,
                )
            )
        return out

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[Filing]) -> None:
        if not records:
            return
        entity = conn.execute(
            text("SELECT id FROM entity WHERE cik = :c AND type = 'company'"),
            {"c": records[0].cik},
        ).scalar_one_or_none()
        if entity is None:
            self.skipped.append(f"{records[0].cik} (no entity)")
            return
        known = set(
            conn.execute(
                text("SELECT accession FROM filing WHERE entity_id = :e"), {"e": entity}
            ).scalars()
        )
        self.new += len({f.accession for f in records} - known)
        conn.execute(
            text(
                """
                INSERT INTO filing (entity_id, accession, form, items, report_date,
                                    primary_document, description, url, known_at, doc_id)
                VALUES (:e, :acc, :form, :items, :rep, :doc, :desc, :url, :known, :d)
                ON CONFLICT (entity_id, accession) DO NOTHING
                """
            ),
            [
                {
                    "e": entity,
                    "acc": f.accession,
                    "form": f.form,
                    "items": f.items,
                    "rep": f.report_date,
                    "doc": f.primary_document,
                    "desc": f.description,
                    "url": f.url,
                    "known": f.filed_at,
                    "d": stored.doc_id,
                }
                for f in records
            ],
        )
