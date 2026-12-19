# 0019 — Material 8-Ks in the news feed; wire RSS held back

- **Status:** Proposed
- **Date:** 2026-11-11

## Context
The news feed comes from Massive (ADR 0015) and Alpaca (ADR 0018). The parking lot records the
gap: 78% of material 8-Ks for companies in your exposure graph (2024-11 to 2026-06) had no news
story within a day. 8-Ks are already listed in `filing` by `connectors/sec_filings/` and cited in
attribution explanations, but only when that connector is rerun by hand, and they never appear in
the feed. Cameron asked to add 8-Ks and wire RSS (GlobeNewswire, Business Wire, PR Newswire) to
news ingestion; the parking lot says each wire's terms must be read first (invariant 7).

Findings (2026-11-11):

**SEC EDGAR "Latest Filings" Atom feed** (read: sec.gov/about/rss-feeds, sec.gov/os/accessing-edgar-data,
the EDGAR APIs page, and one live feed response)
- `https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&owner=include&start=0&count=40&output=atom`
  returned 40 entries. Paged with `start`; the maximum `count` and the update frequency are not
  documented.
- Each entry, as observed (the schema is not documented): title with form, company name and
  10-digit CIK; link to the filing index; `<id>` with the accession number; `<category term>` with
  the form (`8-K`, `8-K/A`); `<updated>` with a time of day; and a summary holding the filed date,
  accession number and the **8-K item lines** (`Item 2.02: Results of Operations and Financial Condition`).
  Whether `<updated>` equals SEC's acceptance time is not stated.
- Fair access: "Current max request rate: 10 requests/second"; declare a User-Agent with a contact;
  "Download only what you need". EDGAR accepts filings 6:00 to 22:00 ET on business days; some late
  filings are disseminated the next business day.
- The submissions JSON (already used by `sec_filings`) is "updated throughout the day, in real
  time, as submissions are disseminated", and carries `acceptanceDateTime`.

**Wire RSS**
| Wire | What we could read | Terms status |
|---|---|---|
| GlobeNewswire | Nothing: the RSS list, terms and robots.txt all answered 403 to an automated fetch | Unread |
| Business Wire | Nothing: newsroom, RSS page, terms and robots.txt all answered 403 | Unread |
| PR Newswire | RSS page, the all-releases feed, robots.txt (verbatim); terms of use only through a summary of the page, not verbatim | Appear to forbid this use (below) |

- PR Newswire's feed: 17 category feeds plus `/rss/news-releases-list.rss`; items carry title,
  link, publication time, an excerpt of about 300 characters, industry and subject tags, several
  languages. **No ticker field**; tickers appear only in some excerpts ("(NASDAQ: MDGL)").
  robots.txt does not block `/rss/`.
- PR Newswire's terms, as summarised (wording to check against the live page): content is "solely
  for your personal, noncommercial use"; users may not "use any robot, spider, site
  search/retrieval application, or other manual or automatic device or process to access" the
  site, nor reproduce or republish its content, "including any electronic redistribution or
  database storage and retrieval", "without the express prior written consent of PR Newswire".
  Nothing addresses RSS readers specifically. The RSS page points publishers to a licensing option.
- Two wires blocking automated fetches of their terms and robots.txt is not proof that polling
  their feeds is forbidden, but it is a reason not to assume it is allowed.
- Much of what the wires carry for companies you hold already reaches us another way: earnings
  and other material releases are usually furnished as exhibit 99.1 to an 8-K (items 2.02, 7.01,
  8.01), Alpaca's fiscal.ai summarises Newsfile releases, and Massive carried GlobeNewswire until
  recently.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Material 8-Ks from the Latest Filings feed into the news feed | The companies' own disclosures, minutes after acceptance; matched by CIK (exact, 1.0); public data, terms clear; items give the event type without keyword rules; covers the 78% gap | Only SEC registrants; terse headlines (company + item names); feed schema and `<updated>` undocumented | Free; a few calls every few minutes |
| A2. Material 8-Ks by polling submissions JSON per company | Documented acceptance time; already built | About 500 calls a round for your companies; minutes per round at our 5 req/s; only companies already in the graph | Free |
| B. Wire RSS now, all three | Primary releases, including private and foreign companies | Terms unread for two wires; PR Newswire's appear to forbid automated access and storage; no tickers, so every match is fuzzy name matching | Free |
| C. Wire RSS later, per wire, after Cameron reads each terms page in a browser | Respects invariant 7; adds only wires that allow it | Delay; may end with none | Free |
| D. A licensed wire feed (PR Newswire's publisher licence, or a vendor that resells wires) | Contractual terms | Price unknown; probably built for businesses, not personal use | Paid |

## Decision
Proposed (Cameron decides). Recommendation: **A, and C for the wires.** Build the 8-K feed now.
Do not poll any wire until its terms have been read in full and allow automated access and
storing headlines and excerpts. On the summary available today, PR Newswire's do not; GlobeNewswire
and Business Wire are unknown until someone opens their terms in a browser.

## Consequences
- **Poller in `connectors/sec_filings/`** (alongside the existing list connector, same User-Agent
  and 5 req/s limit): the Latest Filings Atom feed for `8-K` (includes `8-K/A`), every 5 minutes in
  the news worker from 06:00 to 22:30 ET on business days, hourly otherwise. Page with `start` until
  the newest accession number already stored is reached. Each page is one raw object before
  parsing (invariant 4).
- **One row per filing, not two:** upsert into `filing`, unique on entity and accession, so the
  feed, the Filings page and the explanations all use the same row. The existing per-company run
  stays the gap filler and the backfill (it reads `filings.recent` and fills anything the poller
  missed while down).
- **Known time:** `filing.known_at` stays SEC's acceptance time. Before accepting this ADR, compare
  `<updated>` against `acceptanceDateTime` on a sample. If they match, use `<updated>`; if not,
  store the time the poller first saw the entry (never earlier than acceptance, so no look-ahead),
  and let the per-company run correct it to the acceptance time.
- **Matching:** by CIK only (exact identifier, 1.0) to `document_entity`; a CIK with no `entity`
  row is stored in `filing` and not shown. Most of the feed is filers you have no exposure to:
  stored as filing metadata (small), shown only when the exposure join finds them.
- **Into the feed:** a material 8-K gets a `document` row (kind `8-K`, source `sec_edgar`; title
  "Company: item names", summary the item lines, link to the filing index; no filing text) and a
  `news_meta` row, linked from `filing.doc_id`. It is then ranked, clustered and scored like any
  other story.
- **Material items** (default, Cameron can change): 1.01 agreement, 1.02 termination, 1.03
  bankruptcy, 2.01 acquisition or sale, 2.02 results, 2.05 restructuring costs, 2.06 impairment,
  3.01 delisting, 4.01 auditor change, 4.02 non-reliance on past statements, 5.01 change of
  control, 5.02 officers and directors, 7.01 Regulation FD, 8.01 other events. Exhibit-only (9.01)
  and shareholder-vote (5.07) filings stay in `filing` but not in the feed, matching
  `passes_filter` in the explanations.
- **Event type from items, not keywords:** 2.02 results, 1.01/2.01/5.01 M&A, 5.02 management,
  1.03/3.01/4.02 distress, 2.05/2.06 restructuring, 7.01/8.01 keep the keyword rules on the
  headline. Severity for 1.03, 3.01 and 4.02 starts high (an assumption, like the other weights).
- **Clustering:** 8-Ks join story clusters like other sources. Anchoring clusters on the 8-K stays
  in the parking lot (event-level grouping).
- **Tests:** a parse test against a saved Atom page in `tests/fixtures/sec_filings/`; a PIT test
  that a filing is not visible before its `known_at`; item-to-event-type mapping.
- **Wires:** nothing built. The parking-lot entry stays, pointing here. To reopen one, record its
  terms (verbatim, with date) in this ADR or a new one.
- **Cost and load:** free; on the order of a few hundred calls a business day.

**Revisit if:** SEC changes or retires the getcurrent feed (then use A2); `<updated>` turns out
not to be the acceptance time and first-seen time lags by more than a few minutes; Cameron reads a
wire's terms and they allow automated access and storing excerpts; or 8-K headlines prove too
terse to be useful in the feed (then read the 99.1 exhibit's title on demand).
