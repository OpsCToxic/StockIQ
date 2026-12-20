# Portfolio Intelligence Platform — Architecture

This file is the source of truth for the architecture. It started as the Claude Doc "Portfolio
Intelligence Platform — Architecture" (https://claude.ai/artifact/MDKfJRebgEAqxDo1ad8T9i, 2026-11-01).
That doc is now an out-of-date snapshot: do not edit it, and if it disagrees with this file, this
file wins. An accepted ADR that changes the design updates this file in the same change.

## Overview

The platform shows what actually affects your money, including exposure you can't see from a
ticker list. It links your holdings, and everything inside your ETFs, to companies, sectors, and
countries. Every feature reads from that graph.

**Modules**
- **Exposure X-ray** — hidden concentration across holdings ("31% of your portfolio is one company once you look through your ETFs").
- **Second-order news feed** — news ranked by dollar impact on your portfolio, including companies you hold through ETFs.
- **Why did my portfolio move** — daily change split into market, sector, factor, and company-specific parts, with the news behind each.
- **Event timeline + typical trends** — upcoming earnings and macro releases, with historical behavior around similar events.
- **Social sentiment** — Reddit, StockTwits, Hacker News. Attention and tone tracked separately.
- **Smart-money signals** — insider trades (Form 4), institutional holdings (13F), short interest, congressional disclosures.
- **Alerts** — materiality-scored, tiered, deduplicated notifications with the exposure path explained.

**Non-goals for v1:** trade execution, scenario/what-if engine, reallocation suggestions,
contribution sizing, multi-user SaaS. The design leaves room for all of them.

**Operating constraint:** personal, non-commercial use. Reddit data comes from the free Arctic Shift
community archive (ADR 0004), not Reddit's own API, and market data avoids redistribution licensing.

## System architecture

```
Sources ──raw──▶ Object storage ──▶ Parse ──▶ Entity resolution ──▶ Graph + Store (Postgres)
                                                                        │
                                       Analytics modules ◀──────────────┤
                                              │ write                   │
                                              ▼                         │
                                         signal table                   │
                                              │                         │
                                       Alerts service ──▶ delivery      │
                                                                        ▼
                                                      API ──▶ dashboard + workflow-builder nodes
```

Modules never notify you themselves; that keeps alert logic in one place.

## Data sources and ingestion

Every source gets its own connector worker that writes raw payloads to object storage first, then
emits a normalized event. Raw-first means history can be re-parsed when a parser improves.

| Source | Feeds | Cadence | Cost / limits | Notes |
|---|---|---|---|---|
| Brokerage aggregator (SnapTrade or Plaid Investments) | Holdings, lots, transactions | Daily + on demand | Paid per connection | CSV import as fallback |
| E*TRADE API (ADR 0017) | Holdings, lots, cash, one account per E*TRADE account | On demand by CLI; a browser sign-on every time (tokens end at midnight US Eastern) | Free; 2 req/s | The key cannot be made read-only: the client only calls the accounts list, portfolio and balance. Not yet verified against a live response |
| E*TRADE positions CSV export | Holdings, cash | On demand (you download and import, by CLI or the Import page) | Free | Refused once the E*TRADE API has synced, so nothing is counted twice (ADR 0017). No lots in the export |
| Plain positions list (`positions_csv`, ADR 0016) | Holdings, cash | On demand (pasted or uploaded in the Import page) | Free | `ticker,quantity[,value]` rows from any broker; rows without a value are priced at the newest stored close, never invented |
| SEC EDGAR N-PORT | ETF / fund holdings for look-through | Quarterly, ~60-day lag | Free; descriptive User-Agent, ~10 req/s | Issuer daily files fresher where available |
| SEC EDGAR 10-K / 10-Q / 8-K | Filing text attached to attribution explanations | About 10 minutes after acceptance: the filings worker polls the latest-filings feed (ADR 0021) | Free | Listed in `filing` (acceptance time, form, 8-K items, EDGAR link); text fetched on demand; no relationships extracted |
| SEC EDGAR Form 4 | Insider trades | ~2 business days after trade | Free | Use daily index files, not crawling |
| SEC EDGAR 13F | Institutional long positions | Quarterly, ≤45 days after quarter end | Free | Long US equity only, managers > $100M |
| FINRA | Short interest | Twice monthly | Free | Pair with daily short-volume data |
| House Clerk / Senate eFD | Congressional trades | Up to ~45 days | Free | Some PDFs scanned; amounts are ranges |
| Massive (formerly Polygon; ADR 0005) | Daily prices, corporate actions | EOD; one grouped-daily call per date covers all tickers | Free: 5 calls/min, 2 years of history; paid tiers for 5–10+ years | Store unadjusted prices + splits/dividends and adjust ourselves (point-in-time); upgrade when history is the limit |
| Alpaca minute bars (ADR 0022) | Intraday prices for your holdings | WebSocket stream all day (`delayed_sip`), REST to fill gaps | Free with the paper-trading account; consolidated data 15 minutes delayed; one stream connection, 30 symbols | Display only; Massive's daily closes stay the record |
| Kenneth French data library | Factor returns | Monthly / daily | Free | Used by attribution |
| Calendars | Earnings, ex-div, FOMC, CPI, jobs, OPEX, index rebalances | Daily refresh | Mostly free + market-data API | Earnings dates shift; re-check daily |
| Massive news (ADR 0015) | Headlines, short summaries, publisher, link, vendor ticker tags | Poll the unfiltered feed every 5 minutes | Free plan includes it, history to at least 2024; 5 calls/min shared with prices. Publishers drop out without notice: no Benzinga after 2026-06-18; recently Zacks, The Motley Fool and GlobeNewswire | Store URL + summary, not full articles; our resolver matches companies, the vendor's tags are a hint |
| Alpaca news (ADR 0018) | Benzinga newsroom and fiscal.ai summaries: headline, summary, link, vendor symbols | WebSocket stream, plus a REST poll every 5 minutes for gaps | Free with a paper-trading account; 200 calls/min of its own; history to 2015; up to about 6,000 articles a day | Same storage rules as Massive; the body is never requested; an article whose link another source stored is skipped |
| Arctic Shift API (community Reddit archive; ADR 0004) | Investing subreddit posts/comments | Poll ~15 min, page by `after` | Free, no key; dynamic rate limit, no uptime guarantee; terms unstated | New items lag minutes; `score` / `num_comments` final after ~36h, so re-fetch; keep raw for history; honour removals |
| StockTwits API | Cashtag streams, bull/bear tags | Poll | Rate-limited | Bull/bear tags = free sentiment labels |
| Hacker News (Firebase API) | Tech discussion | Poll | Free | Tech names |
| Earnings call transcripts | Management language | Quarterly | Usually paid | Optional, later phase |

**Connector contract:** `fetch(since) -> raw[]`, `parse(raw) -> records[]`, publish
`source.<name>.ingested` events. Shared library: token-bucket rate limiting per source, retries
with backoff, cursor/checkpoint storage, idempotent upserts keyed on the source's own ID.

**Scheduling:** batch jobs (filings, 13F, short interest, calendars) in the workflow scheduler;
pollers (news, Reddit, StockTwits, intraday prices) as long-lived workers. Built so far: the news
worker (`python -m stockiq.orchestration.news_worker`, ADR 0018; Compose service `news-worker`
under the `workers` profile) holds Alpaca's stream, polls each news source on its own interval and
tags whatever arrived. The tagging queue is the database (articles not yet tagged), not Redis.
Until Dagster is wired, the filings worker (`python -m stockiq.orchestration.filings_worker`,
ADR 0021; Compose service `filings-worker`, same profile) stands in for the filings schedule: it
polls EDGAR's latest-filings feed every 10 minutes and re-reads the filing list of each held
company that filed, with a full sweep of every company daily, at start and whenever the feed no
longer reaches back to the previous poll. The prices worker
(`python -m stockiq.orchestration.prices_worker`, ADR 0022; Compose service `prices-worker`, same
profile) streams 15-minute-delayed minute bars for your holdings from Alpaca and runs Massive's
daily closes and corporate actions each night once the session is complete.

## Entity resolution and the exposure graph

The graph is the core asset; entity resolution is its hardest part.

### Entity resolution
- **Canonical ID:** one `entity_id` per company, mapped to CIK, CUSIP, FIGI, LEI, current and historical tickers, name variants.
- **Seed:** SEC company tickers file + OpenFIGI. Private companies get entities too (`public = false`).
- **Resolver:** exact identifier match (1.0; 0.95 if the identifier was learned from a name match) → ticker alias valid at the document's date (0.95) → unique exact normalised name (0.95) → trigram fuzzy match (needs a distinctive word in common and a margin over the runner-up; capped at 0.89) → LLM disambiguation with context (**not built yet**; it must run only on pre-filtered items and be cached). Output carries a confidence score. At 0.9 or above a match is accepted; 0.6 to 0.9 is linked provisionally and queued (ADR 0007); below 0.6 nothing is linked and it is queued.
- **Social text:** cashtags first; bare-word tickers (AI, ALL, NOW, IT) only with a cashtag, company name, or finance context nearby. Keep a stop-list.
- **Review queue:** low-confidence matches (and unmatched equity lines) go to `review_queue`; today a CLI (`python -m stockiq.entities.review`), a UI page later. A decision becomes `entity_alias` rows with `source = 'review'`, which the resolver treats as curated.
- **Ticker history:** SEC's files carry none. Aliases from the first seed start at "unknown" (epoch); later seeds record real changes. A ticker that changed hands before the first seed can attach the wrong company's older prices (ADR 0006).

### Graph schema
Nodes: Company, Fund, Portfolio, Account, Sector, Country/Region, Person, Institution.
Edges are time-stamped (`valid_from` / `valid_to`) and versioned by `known_at`, so an amended filing is a new version, not an overwrite. `valid_to` is set when a later report begins and embeds future knowledge; point-in-time reads use `valid_from` and `known_at`, never `valid_to`:

| Edge | Example | Weight | Source |
|---|---|---|---|
| HOLDS (portfolio → security) | You → VOO | Market value | Brokerage |
| CONTAINS (fund → company) | VOO → AAPL | Fund weight (fraction of net assets) | N-PORT / issuer file |
| SYNTHETIC (fund → company) | TSLL → TSLA | Signed swap notional / net assets; not funded value | N-PORT swap lines (ADR 0007) |
| IN_SECTOR | AAPL → SIC 3571 Electronic Computers | 1 | SEC submissions (SIC); `valid_from` equals `known_at`, the fetch time, because SEC serves only the current code |
| INSIDER_OF / TRADED | Exec → company | Trade size | Form 4 |
| POSITION_IN (institution → company) | Manager → MSFT | Shares, value | 13F |

**Provenance rule:** no edge without a citation to its source.

### Exposure propagation
Exposure to a company = Σ over paths of holding value × fund weight, so a direct holding counts at
full value and an ETF position at its look-through share. Sector and country exposure roll up from
those company totals, using each company's own sector and country.

## Storage and data model

Postgres as system of record, with extensions instead of a zoo of databases.

| Store | Holds | Why |
|---|---|---|
| Postgres | Entities, holdings, edges, events, alerts, config | One source of truth; plain joins handle look-through at personal scale |
| TimescaleDB | Prices, factor returns, sentiment/attention series | Time-bucketed queries |
| pgvector | Embeddings of filing chunks, news, posts | Semantic search, dedupe, clustering |
| S3 / MinIO | Raw payloads | Reprocessing without re-fetching |
| Redis | Cache, rate-limit buckets, Redis Streams | Cheap event bus |

Graduation path: Kafka/Redpanda if event volume outgrows Redis Streams. Event schema doesn't change.

### Core tables
- `entity(id, name, type, cik, figi, lei, public, sector_id, country)`
- `entity_alias(entity_id, alias, kind, source, valid_from, valid_to, known_at)` (kinds: ticker, name, cusip, isin, figi, review)
- `account(id, broker, name, external_id, retired_at, retired_reason)` — `external_id` links an account to the broker's own (API syncs only); from `retired_at`, a known time, the account stops counting because another source reports the same money or the broker closed it (ADR 0017). The portfolio at a time is the newest snapshot of every account live then (`graph/snapshots.py`); the same security in two accounts is one holding
- `holding(account_id, security_id, as_of, qty, cost_basis, ticker, market_value, known_at, doc_id)` · `cash_balance(account_id, as_of, amount, known_at)` · `lot(account_id, security_id, source_id, acquired_at, qty, cost_basis, as_of, known_at, doc_id)` (filled by the E*TRADE API sync; nothing reads it yet)
- `fund_report(doc_id, fund_id, as_of, known_at, net_assets, total_assets)` · `fund_holding(fund_id, as_of, known_at, doc_id, seq, name, cusip, isin, lei, asset_cat, payoff_profile, country, pct_val, swap_ref, notional, swap_direction, constituent_id, match_method, match_confidence)` — every reported N-PORT line, resolved or not
- `review_queue(source, source_ref, mention, candidates, proposed_entity_id, confidence, method, status, decided_entity_id)`
- `connector_cursor(source, cursor)` · `corporate_action(security_id, ticker, kind, ex_date, split_from, split_to, cash_amount, known_at)`
- `edge(id, src_id, dst_id, type, weight, valid_from, valid_to, confidence, known_at)` — unique on (src, dst, type, valid_from, known_at)
- `edge_evidence(edge_id, doc_id, section, span_text, url)`
- `document(id, source, kind, url, published_at, raw_uri, hash, title, summary, publisher)` — title, summary and publisher are filled for news only; never the article body
- `llm_cache(cache_key, prompt_version, model, response, input_tokens, output_tokens, cache_read_tokens)` — one row per paid LLM answer, keyed on the exact prompt text, the prompt version and the model (invariant 8)
- `document_entity(doc_id, entity_id, confidence, relevance, method, surface, vendor_agrees)` — the companies a document is about, found by our resolver; consumers use confidence ≥ 0.9
- `document_sentiment(doc_id, entity_id, labeller, version, label, score, probability, scored_text, reasoning, hindsight, computed_at)` — tone of a news article toward one tagged company, per labeller (`finbert` for every tag, `massive` where Massive sent one); deleted with its tag; point-in-time reads exclude `hindsight` rows (ADR 0020)
- `news_meta(doc_id, known_at, backfilled, vendor_tickers, keywords, vendor_sentiment, tagged_at, cluster_id, event_type, event_rule)` — what is specific to news (ADR 0015); `vendor_sentiment` is Massive's `insights` as sent
- `filing(entity_id, accession, form, items, report_date, primary_document, url, known_at, doc_id)` — 10-K, 10-Q and 8-K lists from SEC submissions; `known_at` is the acceptance time
- `filing_text(filing_id, filename, doc_type, text, known_at, doc_id)` — an 8-K's main document and EX-99 exhibits as plain text, fetched only for days being explained; `known_at` is the filing's acceptance
- `price_bar(security_id, ticker, ts, o, h, l, c, v, vwap, source, known_at)` (hypertable; unadjusted; keyed with the ticker so share classes do not collide, ADR 0006)
- `intraday_bar(security_id, ticker, ts, o, h, l, c, v, vwap, trades, source, known_at, doc_id)` (hypertable; one-minute bars for your holdings, 15 minutes delayed, ADR 0022; `known_at` is arrival, a correction moves it; display only, not read point-in-time yet)
- `factor_return(factor, date, ret, source, known_at, doc_id)` (ret is a decimal fraction) · `factor_loading(security_id, ticker, factor, beta, stderr, n, r_squared, window_start, window_end, as_of)` (`const` is the intercept; `as_of` is when it was estimated)
- `calendar_event(id, entity_id?, type, scheduled_at, confirmed, source)`
- `event_study(entity_id, event_type, window, n, mean_ret, median_ret, p25, p75, computed_at)`
- `social_metric(entity_id, source, bucket_ts, mentions, mention_z, bull_ratio, unique_authors)` (hypertable)
- `social_post(doc_id, source, subreddit, author, created_at, known_at, backfilled, score, num_comments, upvote_ratio, flair, tagged_at)` — one row per kept Reddit post (ADR 0024); the post itself is a `document` (title, first 500 characters, link); tags in `document_entity`, tone in `document_sentiment`
- `insider_trade(...)` · `inst_position(...)` · `short_interest(...)` · `congress_trade(...)`
- `signal(id, module, kind, entity_id, ts, strength, payload_json)` — every module's output, one shape
- `alert(id, signal_ids[], tier, materiality, exposure_path_json, status, delivered_at, feedback)`

**Point-in-time rule:** every fact stores when it became known separately from when it happened.
Backtests and event studies query by known-time only.

## Analytics modules

Each module reads graph + time series and writes rows to `signal`. Modules never call each other
or send notifications.

### Exposure X-ray
Dollar and % exposure to every company, sector, and country. Flags any node
above a threshold (e.g. 10%) and computes Herfindahl across top-level companies. Runs nightly and on
holdings/edge changes. Output: exposure table + stacked bars.

### Attribution ("why did my portfolio move")
1. Rolling 252-day regression of each holding on market, sector, size, value, momentum.
2. Daily decomposition into factor contributions + residual.
3. Roll up to the portfolio with look-through ETF weights.
4. For the largest residuals, attach news/filings from the window (high-relevance `document_entity`), ranked by an LLM relevance check.
5. LLM writes a 3-sentence explanation only from retrieved items, citing them.

Factor lag (ADR 0023): days after the French library's newest one are split with ETF stand-in factors (VTI, IWM - SPY, VTV - VUG, MTUM - VTI), each calibrated on the published factor; betas are fitted on published days only, and a stand-in day is flagged with a dollar uncertainty. Filing text: for up to four 8-Ks on a day being explained, the item text and EX-99 press release are fetched from EDGAR when the explanation is written (`connectors/sec_filing_text`, `filing_text`) and given to the LLM as excerpts; 10-K and 10-Q text is not read. Explanations are paused by Cameron (2026-12-19, no summaries yet).

### Event timeline + typical trends
- Timeline: `calendar_event` rows for holdings and fund constituents above a weight cutoff; macro applies to all.
- Event studies: abnormal returns (minus market-model expected) from day −10 to +10 over past occurrences; store n, mean, median, IQR.
- Conditioning (v2): split by context (pre-event IV, sentiment spike, insider buying).
- Portfolio event risk: % of exposure with an event in the next 5/10/30 days.
- Guardrails: show n and spread; grey out n < 8; never phrase averages as predictions.

### Social sentiment
Dedupe (embedding similarity + author/time) → resolve entities → attention (mentions and unique
authors per hour as a z-score vs. the entity's own 30-day baseline) → tone (FinBERT-style
classifier trained partly on StockTwits tags; LLM only for spot checks) → quality weighting (new
accounts, low karma, near-duplicate bursts) → per-entity lead/lag test, reporting "no measurable
edge" where true.


**Built so far (ADR 0024):** Reddit posts only (comments time out on the archive), six investing subreddits, polled by the `social-worker`; matching by the shared matcher (`entities/mentions.py`, `entities/tagging.py`) plus bare tickers with finance context and an ambiguous-ticker list; FinBERT tone; attention as posts in the latest 24 hours of data against the company's own 30-day daily average (daily, not hourly, at about 290 posts a day). Shown on Home as an "On Reddit" card and holding chips via `GET /portfolio/social`. Not built: StockTwits, Hacker News, quality weighting, lead/lag, divergence.
### Smart-money signals
- Form 4: separate open-market buys (code P) from sells, exercises, 10b5-1 trades; cluster buys = 3+ insiders within 30 days.
- 13F: QoQ holder-count and share changes; new positions from a chosen manager watchlist.
- Short interest: level, days-to-cover, change vs. prior; flag large jumps.
- Congress: parse, resolve, evaluate returns from the **disclosure date**.
- Divergence detector for social tone vs. insider/institutional direction.

## News pipeline and second-order feed
Ingest (URL, headline, source, timestamp, short summary) → dedupe/cluster (48h embedding window) →
entity tagging above a relevance score → event typing (guidance, M&A, litigation, product, supply
disruption, labor, regulatory, macro) → exposure join (direct + ETF look-through) → score
`impact = exposure_dollars × severity × novelty × source_credibility` → explain with exposure path
and a one-line "why this matters to you". High-impact items emit signals.

**Built so far (ADR 0015, ADR 0018):** the unfiltered Massive feed and Alpaca's news (streamed) are
ingested as documents and matched by our own resolver (the vendor's ticker tags only raise or lower
confidence); clustering is trigram headline similarity within 48 hours plus a shared company,
across sources, not embeddings; event types are keyword
rules; impact is scored with fixed severity and credibility tables (assumptions, not measurements);
`python -m stockiq.news` prints the ranked feed. Sentiment (ADR 0020): FinBERT labels every company
tag positive, negative or neutral from the headline and the summary sentences naming the company;
Massive's own labels are kept beside it and marked `hindsight` on backfilled articles; the news
worker labels new articles after tagging (its image carries the `nlp` extra and uses the GPU through Docker Desktop);
`python -m stockiq.news_sentiment` labels backlogs from a local run. The feed shows FinBERT's label per story, marked unverified; impact scoring does not use it yet.
New stories reach open pages live: the worker sends `NOTIFY news_updated` after a sweep and
`GET /feed/stream` (Server-Sent Events) passes it on. Not built: embeddings, LLM
disambiguation, the "why this matters to you" line, and signal rows (they wait for the Phase 4 table).

## Alerts service
Consume signals → enrich with exposure path → score → dedupe/merge → tier → schedule → deliver →
record feedback.
- Materiality = exposure_weight × signal_strength × novelty × category_weight (weights tuned by feedback).
- Tiers: **Urgent** push in real time · **Notable** daily pre-market digest · **FYI** in-app only.
- Dedupe by entity + story cluster window; per-entity/category cooldowns; quiet hours + market awareness.
- Every alert carries exposure path, triggering signals, source links.
- Custom rules from the workflow builder (e.g. `insider_cluster_buy AND attention_z < 0 → urgent`).
- Delivery adapters implement `send(alert, tier)`: email, Discord/Telegram, ntfy/web push.

## API, frontend, workflow builder
FastAPI REST + WebSocket:
- `GET /portfolio/exposure` · `GET /portfolio/attribution?date=` · `GET /feed?since=`
- **Built so far (Phase 2):** `GET /portfolio/exposure?as_of=&top=` (look-through, per-holding composition, exposure bars, flags, caveats), `GET /edges/{id}/evidence`, `GET /health`, the review queue (`GET /review`, `GET /review/search`, `POST /review/{id}/accept`, `POST /review/{id}/reject`), and the Home page (ADR 0009): `GET /portfolio/attribution?date=`, `GET /portfolio/attribution/days`, `POST /portfolio/attribution/explain?date=` (the only endpoint that can call the LLM; it writes to the answer cache) and `GET /feed?since=&holding=&sort=&limit=` (companies count from 0.1% of the portfolio with or without a filter, so one holding's stories are always among all of them; `holding` filters to the companies one holding reaches, ranked by the exposure through it; `sort` is `impact` or `newest`, applied before `limit`; an article about several of your companies is listed once, under the one where it matters most), and `GET /filings?holding=&company=&form=&since=&limit=` (the 10-K, 10-Q and 8-K list of the companies at least 1% of the portfolio, or every company one holding reaches at 0.1% or more; newest first by acceptance time, with EDGAR links). ADR 0016 added `GET /portfolio/holdings?as_of=` (the portfolio as a list: value, the latest day's change from the two newest closes, one row per holding with the price paid per share, the gain since, and what it reaches once a fund is opened up; `/portfolio/exposure` holdings carry the same cost fields), `POST /import/holdings` (the Import page: an E*TRADE export or plain rows as JSON text, stored raw first, run through the same connector as the CLI; unresolved symbols are queued for review and named in the response), `GET /import/{id}`, `GET /import` and `POST /import/{id}/rerun` (progress of the follow-up runs: fund holdings, prices, splits and dividends, industry codes, filing lists). The follow-up runs are one worker thread inside the API process with in-memory progress, a stand-in for Dagster. The review, explain and import POSTs are the API's only writes. No login, bind to 127.0.0.1; expose only over Tailscale or an auth proxy. The rest below are not built.
- Also built (ADR 0022): `/portfolio/holdings` gives each holding a latest price (the newer of its newest daily close and newest 15-minute-delayed minute bar, both known by `as_of`), its change since the last close before it (a weekday evening uses that session's last minute until the official close arrives), and a value at that price; the totals and the gain since buying use those values. `GET /feed/stream` also sends `prices` when the prices worker stores bars.
- Also built (ADR 0020): each `/feed` item carries `tone` (FinBERT's label and score, Massive's beside it), and `GET /feed/stream` is a Server-Sent Events stream that says `news` when the worker has stored or labelled articles, so pages refetch the feed at once (one-way, so SSE instead of the WebSocket below; one database LISTEN connection per open page).
- `GET /timeline?from=&to=` · `GET /entities/{id}` · `GET /signals?module=&entity=`
- `GET/POST /alerts` · `POST /alerts/{id}/feedback` · CRUD `/rules` · `WS /stream`

Pages (ADR 0016): Home (three cards, Cameron 2026-12-19: the portfolio at the latest prices with its change since last close, the total gain and the holdings with their look-through note; today's 10-K, 10-Q and 8-K filings from the companies at least 1% of the portfolio; all of today's news newest first. All three update live over `GET /feed/stream`. On wide screens Home is a grid dashboard: from 1000px the portfolio spans the top with filings and news side by side; from 1400px the portfolio and filings share the left column and the news fills the right), Holdings (a drill-down: portfolio → holding → filed evidence, with a by-company lens), News, Filings (filtered by holding, company, kind and window; linked from each holding), Settings (Import, Review queue, about). The Why it moved page, Home's line about it and Home's "What stands out" card were removed at Cameron's request on 2026-12-19 (the flags stay on Holdings); the attribution endpoints stay, with no page reading them. Later: Timeline, Entity, Alerts inbox. Default wording is plain language, mapped in one frontend file; technical terms stay in the notes and drawers. Each person runs their own copy; one shared instance would need its own ADR.

Workflow-builder nodes (trading platform): Sources (Holdings, Entity Signals, News Feed, Calendar),
Transforms (Exposure Filter, Event Study, Sentiment Z-Score, Insider Cluster), Logic (Threshold,
AND/OR, Cooldown), Sinks (Alert, Digest, Webhook). Nodes call the same API.

## Tech stack
| Layer | Choice | Alternatives |
|---|---|---|
| Language | Python 3.12 | — |
| API | FastAPI + Pydantic | Litestar |
| Batch orchestration | Dagster | Prefect, Airflow |
| Workers | async workers on Redis Streams | Celery, Arq |
| Database | Postgres 16 + TimescaleDB + pgvector | — |
| Bus | Redis Streams | Redpanda/Kafka |
| Object storage | MinIO / S3 | R2 |
| Analytics | pandas/Polars, statsmodels, NumPy | DuckDB |
| NLP | FinBERT-style classifier, sentence-transformers | — |
| LLM | Claude API with prompt caching | smaller model for volume |
| Frontend | React + TypeScript, plain SVG (ADR 0003; ECharts/D3 if needed) | Plotly |
| Notifications | Discord/Telegram, SMTP, ntfy | web push |
| Infra | Docker Compose on home server / small VM | k8s only if multi-user |
| Observability | structured logs, Prometheus + Grafana | Sentry |

## Security, compliance, cost
- Secrets in a secrets manager or SOPS-encrypted env; never plaintext in DB or logs. Read-only brokerage scopes. One exception (ADR 0017): E*TRADE has no read-only key, so its client is limited in code to three read endpoints and its tokens stay in memory.
- Expose over Tailscale or behind an auth proxy. Encrypt DB backups.
- Respect API terms (Reddit content personal and non-commercial; Arctic Shift states no terms, see ADR 0004; market-data no redistribution, SEC User-Agent + rate limits). No prohibited scraping. Store summaries + links, not articles.
- LLM only on pre-filtered items, cached by document hash + prompt version. Monthly budget caps per paid API.

## Risks
| Risk | Mitigation |
|---|---|
| Wrong entity matches | Confidence scores, review queue, gold-set precision gates |
| Stale fund holdings | Prefer issuer daily files; show as-of dates |
| Look-ahead bias | Known-time queries only; automated PIT tests |
| Small-sample patterns | Show n and spread; grey out n < 8 |
| Alert fatigue | Materiality, tiers, cooldowns, feedback |
| API terms/pricing changes | Connector isolation; raw-first; alternates listed |
| LLM cost creep | Hash-keyed caching, pre-filtering, budget alerts |

## Open questions (Cameron decides)
- ~~Market-data provider~~ Decided: Massive free for the PoC (ADR 0005).
- Brokerage aggregator, and broker support.
- ~~E*TRADE read-only access~~ Decided 2026-11-08: no read-only key exists; Cameron approved an exception with a read-only client (ADR 0017).
- ~~Dashboard as a separate app or pages inside the trading platform.~~ Decided 2026-11-08: a separate app in `frontend/` (ADR 0003).
- 13F manager watchlist.
