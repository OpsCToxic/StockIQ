"""EDGAR's latest-filings feed: which companies just filed a 10-K, 10-Q or 8-K (ADR 0021).

`GET https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&output=atom` lists the
newest filings of that form across EDGAR, newest first, 100 a page (`start` pages back). The type
filter includes amendments (8-K/A, 10-K/A). Verified live on 2026-12-19: one page of 8-Ks covered
about 75 minutes of a Friday afternoon; the 10-K and 10-Q feeds held 21 and 14 entries over two
days, so the feed reaches back only a day or two.

The feed is a trigger, not a source of rows: it says which companies to re-read, and the filings
themselves still come from each company's submissions list (`sec_filings`), which has the report
date and the primary document. So this connector stores the pages raw and records nothing.

Each poll reads back until it reaches the newest entry of the previous poll. If the feed ends, or
the page cap is hit, before that, filings may have dropped out of it while nothing was polling:
`gap` is set and the worker re-reads every company instead.
"""

import gzip
import hashlib
import re
from datetime import UTC, datetime
from typing import Any

from defusedxml import ElementTree
from sqlalchemy import Connection

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.sec_current.models import CurrentFiling

FEED_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
KIND = "sec_current_page"
FORMS = ("8-K", "10-K", "10-Q")
PAGE = 100
MAX_PAGES = 5
ATOM = "{http://www.w3.org/2005/Atom}"
_TITLE_CIK = re.compile(r"\((\d{10})\)")
_ACCESSION = re.compile(r"accession-number=(\d{10}-\d{2}-\d{6})")


def parse_feed(body: bytes) -> list[CurrentFiling]:
    root = ElementTree.fromstring(body)
    out: list[CurrentFiling] = []
    for entry in root.iter(f"{ATOM}entry"):
        title = entry.findtext(f"{ATOM}title") or ""
        updated = entry.findtext(f"{ATOM}updated")
        category = entry.find(f"{ATOM}category")
        cik = _TITLE_CIK.search(title)
        accession = _ACCESSION.search(entry.findtext(f"{ATOM}id") or "")
        if not (cik and accession and updated and category is not None):
            continue
        out.append(
            CurrentFiling(
                cik=cik.group(1),
                form=category.get("term", ""),
                accession=accession.group(1),
                accepted_at=datetime.fromisoformat(updated),
            )
        )
    return out


def _entries(body: bytes) -> int:
    return body.count(b"<entry>")


class SecCurrentConnector(BaseConnector[CurrentFiling]):
    name = "sec_current"
    schedule = "poller"

    def __init__(self, client: Any, now: datetime | None = None, max_pages: int = MAX_PAGES):
        self._client = client
        self._now = now
        self._max_pages = max_pages
        self.filings: list[CurrentFiling] = []  # this run's entries, for the caller
        self.gap = False

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        self.filings = []
        self.gap = False
        cursor = dict(since)
        payloads: list[RawPayload] = []
        for form in FORMS:
            last = datetime.fromisoformat(since[form]) if since.get(form) else None
            for page in range(self._max_pages):
                response = await self._client.get(
                    FEED_URL,
                    params={
                        "action": "getcurrent",
                        "type": form,
                        "owner": "include",
                        "start": str(page * PAGE),
                        "count": str(PAGE),
                        "output": "atom",
                    },
                )
                body = response.content
                digest = hashlib.sha256(body).hexdigest()[:12]
                payloads.append(
                    RawPayload(
                        source_id=f"current-{form}-{now:%Y%m%dT%H%M%S}-p{page}-{digest}",
                        ext="xml.gz",
                        body=gzip.compress(body),
                        fetched_at=now,
                        url=str(response.url),
                        published_at=now,
                        kind=KIND,
                    )
                )
                # Only to decide whether to page back; the records come from `parse`, after the
                # page is stored.
                entries = parse_feed(body)
                if page == 0 and entries:
                    cursor[form] = max(e.accepted_at for e in entries).isoformat()
                if last is None or not entries or min(e.accepted_at for e in entries) <= last:
                    break  # first poll, empty feed, or back at the previous poll's newest entry
                if _entries(body) < PAGE:
                    self.gap = True  # the feed ends before the previous poll: entries dropped out
                    break
            else:
                self.gap = True  # the page cap, with more to read
        return payloads, cursor

    def parse(self, raw: RawPayload) -> list[CurrentFiling]:
        body = gzip.decompress(raw.body) if raw.body[:2] == b"\x1f\x8b" else raw.body
        return parse_feed(body)

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[CurrentFiling]) -> None:
        """Nothing is written: the entries only say which companies to re-read."""
        self.filings.extend(records)
