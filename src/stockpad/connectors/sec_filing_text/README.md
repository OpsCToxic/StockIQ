# SEC 8-K text

The text of 8-K filings for attribution explanations: the main document's item text and its EX-99
exhibits (usually the press release). Fetched only when an explanation for that day is written,
for at most the four 8-Ks it would excerpt (`explain.filing_ids`), not for every filing.

- **Source:** `https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<accession>-index-headers.html`
  lists every document with its type; the main document and up to 3 EX-99 text exhibits are fetched.
- **Auth and rate:** the SEC client (`SEC_USER_AGENT`, 5 requests a second, under the SEC's 10).
- **Raw first:** the index and each document are stored (`sec_filing_index`, `sec_filing_document`)
  before parsing. A filing's documents are all fetched before any is stored, so one that fails part
  way is fetched again next time. A filing whose index is stored is not fetched again.
- **Text:** HTML to plain text with the standard library; EDGAR files are UTF-8 or Windows-1252.
  Stored in `filing_text`, known from the filing's acceptance time.
- **Not read:** 10-K and 10-Q text (hundreds of pages; the same day's 8-K press release carries the
  quarter's numbers), graphics, XBRL.
- **Fixtures:** `tests/fixtures/sec_filing_text/`, Tesla's 8-K of 2026-10-21 (index and main document).
