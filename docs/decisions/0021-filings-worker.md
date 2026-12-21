# 0021 — A filings worker driven by EDGAR's latest-filings feed

- **Status:** Accepted (Cameron, 2026-12-19). He asked for a filings worker like the news worker
  (built first as option B), then chose option C the same day once the cost of B was clear.
- **Date:** 2026-12-19

## Context
The 10-K, 10-Q and 8-K lists (`filing`, from SEC submissions) feed the Filings page and the
attribution explanations. They were fetched only when `python -m stockpad.connectors.sec_filings`
was run by hand. The import page's follow-up run lists filings only for companies that have none
yet, so it never refreshes the rest. On 2026-12-19 the newest stored filing was from 2026-11-06:
six weeks were missing.

`docs/architecture.md` ("Scheduling") puts batch jobs such as filings in the workflow scheduler
(Dagster) and pollers in long-lived workers. Dagster is not wired yet. The news worker (ADR 0018)
runs constantly in Compose.

Measured 2026-12-19: a company's submissions list is about 30 KB compressed (Tesla 27 KB, 160 KB
unpacked) because it holds its last ~1,000 filings of every form. The endpoint sends no `ETag` or
`Last-Modified`, and a conditional request returns the full list, so there is no cheap "has it
changed" check. EDGAR's latest-filings Atom feed lists the newest filings of a form across all
companies, 100 a page, with CIK, form, accession and acceptance time.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Wire Dagster now, filings as its first schedule | Matches the design; prices, industry codes and the import's follow-up runs can move there next | Most work; a new service and UI to run | Free |
| B. An hourly sweep of every company's list | Small; reuses the connector | ~12,000 SEC requests and ~350 MB a day to find a handful of filings; up to an hour late | Free |
| C. B's worker, driven by the latest-filings feed: re-read only companies that just filed, plus a full sweep daily, at start and on a gap | ~1,000 requests and ~30 MB a day; about 10 minutes late | A new feed connector; the feed reaches back only a day or two, so the full sweep must cover downtime | Free |

## Decision
C. A separate `filings-worker` (`python -m stockpad.orchestration.filings_worker`, Compose service
under the `workers` profile):

- Every 10 minutes it reads the feed for 8-K, 10-K and 10-Q (`connectors/sec_current`, three
  requests). A company you hold directly or through a fund with a filing not yet stored has its
  list read again (`connectors/sec_filings`), which stores the filing with its report date, items
  and document. The feed itself writes no rows; its pages are kept raw.
- A full sweep of every company's list runs when the worker starts, once a day, and when a poll
  cannot reach back to the previous one (the feed ended or 5 pages were not enough). A worker that
  was off for days catches up when it starts.
- A list whose content has not changed since the worker last stored it is skipped; the digests
  live in memory, so the first sweep after a restart stores every list once more.
- One transaction per 100 companies; a failed full sweep is retried after 5 minutes.
- The SEC client stays at 5 requests a second with the descriptive User-Agent (invariant 7).

Separately, `python -m stockpad.connectors.sec_filings --older DATE` reads the extra files of
filings that no longer fit in a company's recent list. Run once on 2026-12-19 back to 2024-11-01
for the big banks, whose prospectus supplements push `recent` back only about a year.

## Consequences
- Filings arrive about 10 minutes after the SEC accepts them, which also makes 8-Ks in the news
  feed (ADR 0019) practical.
- A filing seen in the feed whose company re-read fails is retried only while it is still on the
  feed's first page; otherwise the next daily sweep stores it.
- Two long-lived workers now stand in for scheduled jobs. When Dagster is wired, the daily sweep
  becomes a schedule there; the feed poll can stay a worker (it is a poller).
- Like the news worker, it must be stopped before the database tests, which truncate tables.
- Revisit if the SEC changes or retires the getcurrent feed: the worker then falls back to
  sweeping on each gap, which is option B at a lower frequency.
