# SEC filings connector

10-K, 10-Q and 8-K filings (and their amendments) as dated rows, for attribution explanations
(Phase 3). Only the list is stored, with a link to the filing; the text is not copied.

- **Source:** `https://data.sec.gov/submissions/CIK##########.json`, `filings.recent`.
- **Auth:** none, but a descriptive User-Agent with a contact email is required (`SEC_USER_AGENT`).
  **Rate limit:** the client sends 5 requests a second, under the SEC's 10.
- **Cadence:** by the filings worker (`python -m stockpad.orchestration.filings_worker`, ADR 0021):
  a company's list is read again when the latest-filings feed (`sec_current`) shows it filed, and
  every company's once a day and at start. Lists unchanged since the worker last stored them are
  skipped. One request per company, about 500 for your holdings and the companies inside your
  funds. `python -m stockpad.connectors.sec_filings` is the full sweep by hand.
- **Raw first:** each list is stored as gzipped JSON before parsing; a filing is stored once
  (`filing` is unique on entity and accession).
- **Terms:** SEC data is public. We keep metadata and URLs, no relationship extraction (invariant 7).

## Point in time

`known_at` is the SEC acceptance time (`acceptanceDateTime`, UTC), never the filing date: a filing
accepted at 20:41 UTC on the 21st was not public at noon. A filing with no acceptance time is
skipped and reported, because we could not say when it became known.

## 8-K items

`filing.items` holds the 8-K item numbers. `ITEM_LABELS` in `connector.py` names the common ones:
2.02 results, 5.02 officer or director change, 1.01 material agreement, 8.01 other events.

## Known quirks

- `recent` holds about the last 1,000 filings of any form. A very active filer's older filings sit
  in extra files (`filings.files`, about a month each for a big bank). The big banks' prospectus
  supplements push their `recent` back only about a year, so `--older YYYY-MM-DD` also reads the
  extra files back to that date. Run 2026-12-19 with `--older 2024-11-01` (the start of the price
  history): 44 files, 341 older filings for State Street, Citigroup, Bank of America, JPMorgan,
  Wells Fargo, Goldman Sachs and Morgan Stanley. An older file has no `cik` field; it comes from
  the file name. The worker never reads them: only a new company with this problem needs a rerun.
- Forms 3, 4, 144, 13G and proxy statements are in the same list and are ignored here.
- A company without an `entity` row (no CIK match) is skipped and reported.
