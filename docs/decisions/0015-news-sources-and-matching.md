# 0015 — News sources and entity matching

- **Status:** Accepted (Cameron, 2026-11-08): Option C, and the review-queue scope below
- **Date:** 2026-11-08

## Context
Phase 3 needs a news feed for two things: attaching news to the largest attribution residuals, and
the second-order feed ranked by dollar impact (docs/architecture.md, "News pipeline and
second-order feed" and "Attribution"). The architecture lists Benzinga, Polygon news and RSS as
candidates but picks none.

Exposure runs through ETF look-through, so the companies that matter are every constituent of
every fund held (all of VOO), not just direct holdings. A per-ticker query cannot cover that on a
free plan.

Findings (2026-11-08, from Massive's published docs; the items marked *tested* were confirmed
with Cameron's key the same day):
- Massive `GET /v2/reference/news` takes one `ticker` (plus `ticker.gt/gte/lt/lte` range filters);
  there is no `ticker.any_of`. `ticker` is optional: without it the endpoint returns all articles.
  `limit` max 1000, paged by `next_url`, filterable by `published_utc.gt/gte/lt/lte`. Each article
  carries headline, URL, publisher, published time, a short description and tagged tickers.
- Free plan is 5 calls per minute, shared with the prices connector (ADR 0005). *Tested:* the free
  plan includes news; history goes back to at least 2024-01-01. The full backfill (2024-11-11 to
  2026-11-08) is 134,386 articles, about 185 a day, from seven publishers: GlobeNewswire 54,646,
  The Motley Fool 40,921, Benzinga 18,415, Zacks 15,233, Investing.com 5,106, MarketWatch 64,
  Invezz 1. (A first sample day, 2026-07-22, showed only GlobeNewswire and The Motley Fool, which
  understated the mix.) Coverage is still narrower than a newswire: measure it (see Revisit).
- SEC EDGAR serves 8-K filings free (descriptive User-Agent, ≤ 10 req/s), each keyed by the
  filer's CIK.
- Finnhub, Alpha Vantage, GDELT and newswire RSS feeds were considered from general knowledge;
  their current limits and terms were not checked.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Massive news, per-ticker queries | Simple; vendor tags do the matching | Hundreds of calls per poll for look-through coverage; impossible at 5 calls/min | Free |
| B. Massive news, unfiltered feed + our resolver | ~1 call per 5-min poll covers every company; same vendor and key; matching is ours and auditable | Our own mention extraction and resolution to build; high volume of mentions for unheld companies | Free |
| C. B + SEC 8-K feed | Adds primary material-event source; CIK gives exact matches (confidence 1.0); reuses SEC plumbing | 8-K text is long; store as documents with summary, not full body in the feed | Free |
| D. Newswire RSS (GlobeNewswire, PR Newswire, Business Wire) | Primary press releases, one poll per feed | No ticker tags; each feed's terms to check | Free |
| E. Finnhub / Alpha Vantage free | Second opinion on coverage | Per-ticker or tiny daily quotas; can't cover look-through | Free |
| F. Paid: Massive higher tier or Benzinga direct | No per-minute cap; deeper history (Massive); best coverage and speed (Benzinga) | Monthly fee | Paid |
| — Scraping Google News, Yahoo, publisher sites | — | Forbidden by invariant 7 | — |

## Decision
**C** — Massive's unfiltered news feed as the primary
source plus the SEC 8-K feed, with every article matched by StockPad's own resolver. Add D only if
real coverage gaps show up. Revisit F if the free plan lacks news or history.

**Decided (Cameron, 2026-11-08) — review-queue scope: only mentions with a candidate in the exposure graph.** The unfiltered feed will produce thousands of
low-confidence mentions a day, most for companies with no exposure. Invariant 6 says low
confidence goes to the review queue. A low-confidence mention is queued only when a candidate entity is in Cameron's exposure graph;
the rest is stored unlinked so it can be re-resolved from raw later. Queueing everything follows
invariant 6 literally but would bury the queue. Either way, nothing below the accept threshold
enters the graph unreviewed.

## Consequences
- **Connector `connectors/massive_news/`** (standard contract): poll every 5 minutes with
  `published_utc.gt=<cursor>`, no `ticker`, `sort=published_utc`, ascending, `limit=1000`; follow
  `next_url` only when a page is full. Raw JSON to MinIO first, then idempotent upsert keyed on
  Massive's article `id`. Share the Massive token bucket with the prices connector.
- **Connector for 8-Ks** under the existing SEC connectors: daily index plus current-filings
  feed, raw first, keyed on accession number. Feeds the Phase 3 filing-ingestion item too.
- **Storage:** `document` rows with URL, headline, short summary, publisher, `published_at`,
  `ingested_at`, raw URI and hash. No full article text (invariant 7). 8-K bodies stay in raw
  storage; the feed shows the item headline and link.
- **Point-in-time:** live-polled articles use `ingested_at` as known time. Backfilled history
  has no true availability time; use `published_utc` as a stand-in and flag it, like the French
  factor lag in its README. 8-Ks use SEC's acceptance timestamp.
- **Matching (resolver decides, not the vendor):**
  1. Mention extraction: dictionary scan of headline + summary against `entity_alias` names and
     tickers, plus cashtags. No general NER model for now.
  2. Each mention goes through the existing resolver cascade with the article's `published_at`
     as the document date, so ticker aliases are checked as of publication.
  3. Bare-word tickers (AI, ALL, NOW, IT…) count only with a cashtag, company name or finance
     context nearby; keep a stop-list (invariant 6).
  4. Massive's ticker tags are a feature, not the answer: agreement raises confidence,
     disagreement sends the mention to review.
  5. 8-Ks resolve by CIK (exact identifier, 1.0).
  6. LLM disambiguation only for ambiguous mentions whose candidates are in the exposure graph,
     cached by document hash + prompt version (invariant 8).
  7. Output to `document_entity` with confidence; review-queue routing per the open question.
- **Gate addition:** a labelled news sample in `tests/gold/news/` and a precision check like the
  ETF one. N-PORT precision does not carry over to headlines.
- **Before accepting:** one test call with the key to confirm the free plan returns news, check
  history depth, and read the news terms (redistribution of summaries, retention on cancel).
- **Cost:** free on this plan. Risk: Massive's coverage is narrower than Benzinga's; measure gaps
  against 8-Ks for held companies before paying for anything.

**Revisit if:** the free plan excludes news or its history blocks attribution backtests, coverage
misses material stories for held companies, mention volume overwhelms the review queue even with
the exposure filter, or Massive's news terms forbid storing summaries.

## Implementation notes (2026-11-08)
What was built, and where it departs from the text above.

- **Connector** `connectors/massive_news/`: unfiltered feed, ascending, `limit=1000`, `next_url`
  followed only when a page is full, raw page to MinIO first, then one `document` row per article
  (`title`, `summary`, `publisher`, link; migration 0019), idempotent on Massive's article id.
  **`gte` instead of `gt`** for the cursor: a page boundary can fall between articles that share a
  timestamp and `gt` would skip the rest; the upsert absorbs the repeat. The token bucket cannot be
  shared across processes, so do not run it alongside the prices connector.
- **Known time:** an article first seen within two hours of its publication is live and known when
  fetched; an older one is a backfill with `published_at` as the stand-in, flagged
  `news_meta.backfilled`.
- **Matching** (`modules/news/mentions.py`, `tagging.py`): dictionary scan of headline and summary
  against company names, plus cashtags and exchange-tagged tickers (`NASDAQ: TSLA`). Bare-word
  tickers are never extracted, so no stop-list is needed. Each mention goes through the resolver at
  the article's publication time. Massive's tags: agreement raises confidence to 0.97; tags for
  other companies but not this one cap it at 0.85 (provisional, queued if in the exposure graph); a
  tag with no mention in the text is not stored. A one-word company name is capped at 0.85 unless
  a ticker or the vendor confirms it, and dropped with no finance words and no vendor agreement.
  Relevance is 1.0 for a headline mention and 0.5 for a summary-only one; consumers use confidence
  of 0.9 or more and relevance of 0.5 or more.
- **Output** is `document_entity` (confidence, relevance, method, the matched text, whether the
  vendor agreed) and `news_meta` (known time, vendor tags, story cluster, event type).
- **Departures:** (1) clustering uses trigram headline similarity within 48 hours and a shared
  tagged company, not embeddings (the architecture says embeddings); it catches reposts, not
  paraphrases, and embeddings can replace the test later. (2) Event types come from keyword rules,
  not the LLM (invariant 8); their accuracy is unmeasured. (3) The SEC 8-K feed is the existing
  `sec_filings` connector (a filing list with acceptance times and links, resolved by CIK), not a
  second connector.
- **Not built yet:** LLM disambiguation of ambiguous mentions, and the gold sample in
  `tests/gold/news/` with its precision gate. Until that exists, the tagging precision is
  unmeasured: N-PORT precision does not carry over to headlines.
