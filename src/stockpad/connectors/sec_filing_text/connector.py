"""The text of 8-K filings, fetched when an explanation needs it (Phase 3, attribution step 5).

Only 8-Ks: their item text and EX-99 exhibits (usually the press release) say what happened. 10-Ks
and 10-Qs run to hundreds of pages and stay listed only; a quarter's numbers usually come out the
same day in an 8-K's press release.

For each filing: `<accession>-index-headers.html` lists every document with its type (8-K, EX-99.1,
GRAPHIC, EX-101...); the main document and up to MAX_EXHIBITS EX-99 exhibits are fetched. Raw
first (invariant 4): the index and each document are stored before parsing, each with a `document`
row. The plain text goes to `filing_text`, known from the filing's acceptance time. A filing whose
index is already stored is not fetched again. Requests go through the SEC client (descriptive
User-Agent, 5 a second; invariant 7).
"""

import asyncio
import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any

from sqlalchemy import Connection, text

from stockpad.connectors.base import RawPayload, record_document
from stockpad.connectors.sec_tickers.client import sec_client
from stockpad.core.config import Settings
from stockpad.core.storage import RawStore, S3RawStore

SOURCE = "sec_filing_text"
KIND_INDEX = "sec_filing_index"
KIND_DOCUMENT = "sec_filing_document"
MAX_EXHIBITS = 3
_FOLDER = re.compile(r"/Archives/edgar/data/(\d+)/(\d{18})/")
_DOCUMENT = re.compile(r"<DOCUMENT>(.*?)(?=<DOCUMENT>|\Z)", re.DOTALL)
_TYPE = re.compile(r"<TYPE>([^\n<]+)")
_FILENAME = re.compile(r"<FILENAME>([^\n<]+)")


@dataclass(frozen=True)
class FilingRef:
    filing_id: int
    accession: str
    form: str
    url: str
    known_at: datetime

    @property
    def folder(self) -> str:
        """`https://www.sec.gov/Archives/edgar/data/<cik>/<accession without dashes>/`."""
        match = _FOLDER.search(self.url)
        if match is None:
            raise ValueError(f"not an EDGAR filing URL: {self.url}")
        return f"https://www.sec.gov/Archives/edgar/data/{match.group(1)}/{match.group(2)}/"


def documents(index_html: str) -> list[tuple[str, str]]:
    """(type, filename) of every document listed in an index-headers page, in filing order."""
    plain = html.unescape(index_html)
    out = []
    for block in _DOCUMENT.findall(plain):
        kind, name = _TYPE.search(block), _FILENAME.search(block)
        if kind and name:
            out.append((kind.group(1).strip(), name.group(1).strip()))
    return out


def wanted(docs: list[tuple[str, str]], form: str) -> list[tuple[str, str]]:
    """The main document, then up to MAX_EXHIBITS EX-99 exhibits that are text, not images."""
    main = [d for d in docs if d[0] == form][:1]
    exhibits = [
        d
        for d in docs
        if d[0].startswith("EX-99") and d[1].lower().endswith((".htm", ".html", ".txt"))
    ]
    return main + exhibits[:MAX_EXHIBITS]


class _Text(HTMLParser):
    BLOCKS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "td"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def decode(content: bytes) -> str:
    """EDGAR documents are UTF-8 or Windows-1252, often without saying which."""
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def html_to_text(body: str) -> str:
    """Readable plain text: tags and scripts dropped, entities decoded, blank runs collapsed."""
    parser = _Text()
    parser.feed(body)
    parser.close()
    lines = (re.sub(r"[ \t ]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _store(
    conn: Connection, store: RawStore, source_id: str, url: str, body: bytes, kind: str,
    fetched_at: datetime,
) -> int:  # fmt: skip
    raw = RawPayload(
        source_id=source_id, ext="html", body=body, fetched_at=fetched_at, url=url,
        published_at=fetched_at, kind=kind,
    )  # fmt: skip
    put = store.put(SOURCE, raw.source_id, raw.ext, raw.body, raw.fetched_at)
    return record_document(conn, SOURCE, raw, put.uri, put.hash)


def pending(conn: Connection, filing_ids: list[int]) -> list[FilingRef]:
    """The 8-Ks among these whose text has not been fetched yet."""
    if not filing_ids:
        return []
    rows = conn.execute(
        text(
            """
            SELECT f.id, f.accession, f.form, f.url, f.known_at FROM filing f
            WHERE f.id = ANY(:ids) AND f.form LIKE '8-K%'
              AND NOT EXISTS (
                  SELECT 1 FROM document d
                  WHERE d.source = :src AND d.source_id = 'index-' || f.accession
              )
            """
        ),
        {"ids": filing_ids, "src": SOURCE},
    ).all()
    return [FilingRef(r.id, r.accession, r.form, r.url, r.known_at) for r in rows]


async def fetch_texts(
    conn: Connection, store: RawStore, client: Any, filings: list[FilingRef], now: datetime
) -> int:
    """Fetch, store raw, parse and save the text of these filings. Returns documents saved.

    A filing's documents are all fetched before anything of it is stored, so one that fails part
    way is fetched again next time rather than counted as done with a document missing.
    """
    saved = 0
    for f in filings:
        index_url = f"{f.folder}{f.accession}-index-headers.html"
        index = await client.get(index_url)
        fetched = []
        for doc_type, name in wanted(documents(decode(index.content)), f.form):
            url = f"{f.folder}{name}"
            fetched.append((doc_type, name, url, await client.get(url)))
        # Raw first: every payload is stored, then parsed.
        _store(conn, store, f"index-{f.accession}", index_url, index.content, KIND_INDEX, now)
        for doc_type, name, url, response in fetched:
            doc_id = _store(
                conn, store, f"{f.accession}/{name}", url, response.content, KIND_DOCUMENT, now
            )
            conn.execute(
                text(
                    """
                    INSERT INTO filing_text (filing_id, filename, doc_type, text, known_at, doc_id)
                    VALUES (:f, :n, :t, :x, :k, :d)
                    ON CONFLICT (filing_id, filename) DO NOTHING
                    """
                ),
                {
                    "f": f.filing_id,
                    "n": name,
                    "t": doc_type,
                    "x": html_to_text(decode(response.content)),
                    "k": f.known_at,
                    "d": doc_id,
                },
            )
            saved += 1
    return saved


def fetch_for_explanation(conn: Connection, settings: Settings, filing_ids: list[int]) -> int:
    """Fetch the text of these filings that is not stored yet, in the caller's transaction, before
    an explanation is written. Returns the documents saved (0 when everything was there)."""
    refs = pending(conn, filing_ids)
    if not refs:
        return 0
    client = sec_client(settings.sec_user_agent)

    async def run() -> int:
        try:
            return await fetch_texts(conn, S3RawStore(settings), client, refs, datetime.now(UTC))
        finally:
            await client.aclose()

    return asyncio.run(run())
