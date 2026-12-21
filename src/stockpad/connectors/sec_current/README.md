# SEC latest-filings feed

Which companies just filed an 8-K, 10-K or 10-Q, so the filings worker re-reads only those
companies' lists instead of all of them (ADR 0021). Stores no rows of its own: the filings come
from `sec_filings`.

- **Source:** EDGAR's "Latest Filings" Atom feed,
  `https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&owner=include&start=0&count=100&output=atom`,
  one request per form type (8-K, 10-K, 10-Q). The type filter includes amendments.
- **Auth:** none; the SEC client's descriptive User-Agent (`SEC_USER_AGENT`). **Rate:** 5 requests a
  second, under the SEC's 10. Three requests a poll, more only when a page does not reach back.
- **Cadence:** every 10 minutes, from the filings worker.
- **Depth:** newest first, 100 entries a page, paged with `start`. Measured 2026-12-19: a page of
  8-Ks covered about 75 minutes of a Friday afternoon; the 10-K and 10-Q feeds held only 21 and 14
  entries over two days. The feed reaches back a day or two at most.
- **Each entry:** title `FORM - COMPANY (CIK) (Filer)`, `updated` (acceptance time, US Eastern with
  its offset), the form in `category/@term`, the accession number in `id`. An 8-K entry's summary
  also lists its items; we take them from the submissions list instead, with the document.
- **Cursor:** per form, the newest `updated` seen. A poll pages back until it reaches it. If the
  feed ends first, or after 5 pages, `gap` is set: entries may have dropped out, and the worker
  re-reads every company.
- **Raw first:** every page read is stored gzipped (`sec_current_page`), about 5 KB each.
- **Terms:** public SEC data, an official feed; no scraping of HTML pages.
- **Fixtures:** `tests/fixtures/sec_current/`, trimmed real pages from 2026-12-19.
