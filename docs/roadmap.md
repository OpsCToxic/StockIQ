# Roadmap

Build the graph first; every module depends on it. Each phase ends with something usable daily and a
**gate** that must pass before the next phase starts. `make gate PHASE=N` runs the automated part.

**Current phase: 2 (Exposure X-ray)**. Phase 1's manual gate (look-through total vs the broker
statement) is waiting for Cameron to confirm. Phase 0's CI check has not been run.

Status keys: `[ ]` todo · `[~]` in progress · `[x]` done · `[-]` dropped

---

## Phase 0 — Harness + skeleton
- [x] Claude Code harness (CLAUDE.md, agents, skills, commands, hooks)
- [x] Docker Compose (Postgres+Timescale+pgvector, Redis, MinIO), Makefile, CI
- [x] Alembic initialised, first empty migration (applied locally, revision 0001)
- [x] Reddit source → [ADR 0004](decisions/0004-arctic-shift-reddit-source.md): Arctic Shift API (accepted); not applying for the official Reddit Data API
- [x] Market-data provider → [ADR 0005](decisions/0005-massive-market-data.md): Massive free for the PoC; upgrade when history is the limit
- [x] Create a Massive account and API key (put it in `.env`); confirm the free plan's license and whether dividends are included. Done 2026-11-07: dividends included; personal-use license reviewed, see ADR 0005
- [~] Brokerage aggregator → ADR: **on hold** (Cameron, 2026-11-02). Proof of concept uses E*TRADE direct + CSV. Candidates if resumed: SnapTrade (lean), Plaid Investments
- [-] Request E*TRADE sandbox key; resolve open questions in [ADR 0002](decisions/0002-etrade-sign-on.md). Dropped by Cameron 2026-11-08: no E*TRADE API connector; holdings come from the CSV export
**Gate:** `make up && make lint test` green in CI.

## Phase 1 — Foundation: holdings + look-through
- [x] Core tables: entity, entity_alias, account, holding, lot, document, price_bar
- [x] Entity master seed: SEC company tickers + OpenFIGI. SEC ticker connector ran 2026-11-08 (8,009 companies, 12,303 funds, idempotent); OpenFIGI connector looks up FIGIs for given tickers on demand (migrations 0003, 0004)
- [x] Brokerage import: CSV first (aggregator on hold, see Phase 0). E*TRADE positions CSV import with reconciliation checks; parsed your real export successfully (migration 0005). Not loaded into the DB yet
- [~] E*TRADE sign-on connector with daily login (read endpoints only). Dropped by Cameron 2026-11-08, then reopened the same day with a production key: [ADR 0017](decisions/0017-etrade-api-connector.md) (accepted; out of phase at Cameron's request). Built: `connectors/etrade/` (`python -m stockpad.connectors.etrade [--dry-run | --replay]`): browser sign-on, every open account's positions, lots and cash as one raw bundle, one account row per E*TRADE account, all-or-nothing checks; migration 0020 (applied) lets an account be retired so the CSV account stops counting from the first sync, point-in-time tested; exposure, the holdings list and attribution share one "live accounts" query and add up a security held in two accounts. The production key returned a request token on 2026-11-08. Open: no live portfolio response has been seen, so the parser and fixtures follow E*TRADE's documented shapes; do the first run with `--dry-run`, check the numbers, then replace the fixtures with anonymised real responses
- [x] N-PORT fund holdings connector (issuer daily files where available). SEC N-PORT filings via the series Atom feed, live run 2026-11-08: VOO 96.5% of net assets resolved to companies (CONTAINS edges with verbatim evidence, migration 0007). Issuer daily files not done; leveraged/derivative funds like TSLL understated (see connector README)
- [~] Contributions and gains for the year ([ADR 0028](decisions/0028-transactions-contributions-and-gains.md), accepted 2026-12-20; out of phase at Cameron's request). Built: the E*TRADE sync also reads each account's transactions from 1 January of last year (a fourth read endpoint; invariant 7 and ADR 0017 updated), migration 0027 (applied; `account_transaction`, `transaction_sync`, `realized_gain`), the Gains & Losses CSV import (`connectors/etrade_gains/`, Settings > Import realized gains), `GET /portfolio/year` (money in and out, IRA contributions, dividends, interest, fees, realized and unrealized gain per account and in total; point-in-time tested) and the "Your <year>" card on Portfolio; checked in a browser on real data (desktop and phone width; unrealized only until the first sync and import). First `--dry-run` 2026-12-21: paging fixed (E*TRADE's `moreTransactions` is false on full pages), cash <-> margin sweeps excluded, IRA contributions by tax year from E*TRADE's "TY" notes; every type seen is classified. Open: a full (non-dry) sync; replacing the made-up fixtures with anonymised real responses; the first real Gains & Losses file (its layout is undocumented); lots (behind E*TRADE's per-position `lotsDetails` link, not followed, so `lot` is empty)
- [~] Intraday prices and a prices worker ([ADR 0022](decisions/0022-prices-worker-delayed-minute-bars.md), accepted 2026-12-19; out of phase at Cameron's request). Built: `connectors/alpaca_prices/` (Alpaca's consolidated feed, 15 minutes delayed, free; minute bars and corrections for your holdings; REST gap fill), migration 0023 (applied; `intraday_bar`), `python -m stockpad.orchestration.prices_worker` (Compose service `prices-worker`, profile `workers`) which streams by day and runs Massive's daily closes and splits and dividends each night. Daily closes caught up 2026-12-19 (2026-11-09 to 12-18). Live run: 407 after-hours bars filled, stream subscribed. Home shows the latest price per holding (the newer of the newest close and the newest minute bar, as of HH:MM ET, 15 min delayed), the portfolio at those prices and the change since the previous close, updated live over `GET /feed/stream` (`event: prices`); checked in a browser on real data (desktop and phone width). Since 2026-12-20 the stream also carries the ticker tape's market watchlist (`core/market.py`, `GET /market/tape`; holdings first, 30 symbols at most). Open: no market-hours bars seen live yet
- [x] Daily prices connector. Massive prices + splits/dividends (migration 0006, ADR 0006); verified live for 2026-11-02 to 11-06, closes match E*TRADE. Backfilled 2026-11-07: about 499 days, 4.9M bars
- [x] Exposure by company / sector / country through ETFs. `python -m stockpad.graph`: funded look-through by company, SIC industry/division and country, plus economic exposure including swaps (TSLL: Tesla 99% of the portfolio, not 8.6%). Point-in-time tested; reconciles to the broker total. SIC is coarse (see sec_sic README); fund data is quarterly and stale (as-of dates shown)
**Ships:** exposure through your ETFs.
**Gate:** look-through totals reconcile to within 1% of real portfolio value.

## Phase 2 — Exposure X-ray
Supply-chain links and filing extraction were removed; see [ADR 0001](decisions/0001-remove-supply-chain-graph.md).
Frontend: [ADR 0008](decisions/0008-frontend-phase-2-access-routing-review-page.md) (proposed: access, routing, review page).
- [~] Resolver + review queue. Done: cascade (identifier, ticker, exact name, guarded trigram fuzzy) with confidence, review queue and CLI (`python -m stockpad.entities.review`), wired into N-PORT; VOO 98% of net assets resolved. Review page in the UI done 2026-11-08 (`#review` in `frontend/`, backed by `GET /review`, `POST /review/{id}/accept|reject`; the API's first writes, no login). Open: LLM disambiguation step, precision gate, and Cameron working through the queue
- [x] Concentration flags, Herfindahl (`python -m stockpad.xray`; Tesla 99.1% economic, effective number of companies 2.2). Signal rows wait for the Phase 4 table
- [x] Exposure view (replaced the Sankey; Cameron chose stacked bars 2026-11-08). Separate app in `frontend/` (React, TypeScript, plain SVG; ADR 0003). Redone 2026-11-07 as one drill-down chart: portfolio (by holding, or by company including swaps) → holding (stock, collateral, swaps owed, every company ranked) → filed evidence in a drawer; KPI tiles and flags above, caveats below. The companies, industries, countries and fund-remainder tables were removed. Run `make api` and `make frontend`. Checked in a browser against real data (light, dark, phone width); no component tests yet (only the data layer has unit tests)
- [~] Labelled ETF-holdings sample in tests/gold/resolution/. Done: 150-row sample with silver labels (OpenFIGI CUSIP to ticker to SEC company) and the evaluation (`python -m stockpad.entities.eval --source etf_holdings`): precision 100% on the 127 links scored. Open: Cameron reviews the labels (`reviewed` column) before the gate means anything
**Ships:** "what you're really exposed to".
**Gate:** entity-resolution precision on ETF holdings ≥ 90% on a labelled sample. **Paused by Cameron 2026-11-08:** waiting on his review of the gold labels and the review queue; resume with `python -m stockpad.entities.eval --source etf_holdings`. Cameron decided 2026-12-19 to keep the labels as questionable (unreviewed silver labels) for now rather than review them: precision figures from them are provisional, the 21 rows without a label stay unscored, and the gate stays unpassed (the evaluation refuses to pass on unreviewed labels unless run with `--allow-unreviewed`).

## Phase 3 — Attribution + news feed
Frontend: [ADR 0009](decisions/0009-frontend-phase-3-home-attribution-feed.md) (accepted 2026-11-08) and
[ADR 0016](decisions/0016-frontend-simplification-for-other-users.md) (accepted 2026-11-08, done the same day,
out of phase at Cameron's request): the app is readable without the project context. Home is portfolio first
(`GET /portfolio/holdings`: value, the latest day's change, each holding with its look-through note, what stands out,
the top of the feed, one line on why it moved); the attribution moved to its own "Why it moved" page; the pages are
Home, Holdings, News, Why it moved, Settings (Why it moved and Home's line about it removed at Cameron's request
2026-12-19; the attribution API and CLI remain); default wording is plain language (`frontend/src/lib/labels.ts`);
every page has an empty state. Settings holds the Import page (`POST /import/holdings`: E*TRADE export or plain
`ticker,quantity[,value]` rows, new `connectors/positions_csv/`, unresolved symbols fixed inline) and the follow-up
runs (fund holdings, prices, splits and dividends, industry codes, filing lists) with progress. Checked in a browser on
real data (light, dark, phone width); the follow-up runs ran end to end on the real database (they classified 18
companies that lacked an industry). Not exercised live: an import through the page (the integration tests cover both
formats and the unresolved path); importing would add an account to the real database. Home page built: `#home` (the default page) shows a day's split as diverging bars, the companies the unexplained part came through, the cached explanation as cited sentences that open each source in a drawer (with a button to write one), and the news feed polled every 5 minutes; `?date=` makes a day linkable. Backed by `GET /portfolio/attribution`, `GET /portfolio/attribution/days`, `POST /portfolio/attribution/explain` (the only call that can reach the LLM) and `GET /feed`. Checked in a browser on real data (light, dark, phone width); no component tests yet.
- [~] Filing ingestion (10-K/10-Q/8-K) as documents for attribution. Done: the filing list with acceptance time (`known_at`), form, 8-K item numbers and an EDGAR link, for the 491 companies you hold or hold through funds (`python -m stockpad.connectors.sec_filings`; migration 0016; 76,221 filings). Filings page added 2026-11-08 at Cameron's request (`#filings`, `GET /filings`; by holding, company, kind and window, linked from each holding). Kept current since 2026-12-19 by the filings worker ([ADR 0021](decisions/0021-filings-worker.md), accepted; `python -m stockpad.orchestration.filings_worker`, Compose service `filings-worker`, profile `workers`): polls EDGAR's latest-filings feed every 10 minutes (`connectors/sec_current`) and re-reads only the companies that filed, with a full sweep daily, at start and after a gap; the first sweep caught up 682 filings (newest 2026-12-18). The big banks' older history was read from SEC's extra files back to 2024-11-01 (`--older`, 341 filings). Open: fetching the text for the days that need explaining (done on demand, not for every filing)
- [x] Factor returns (French library), rolling loadings. French connector (`python -m stockpad.connectors.french`; five factors, RF and momentum, to 2026-10-30 since the rerun of 2026-12-19, loadings refitted the same day; rerun monthly by hand, not yet scheduled; migration 0014; `known_at` is a 45-day-lag stand-in, see its README). Rolling 252-day loadings on market, size, value and momentum (`python -m stockpad.factors`; migration 0015; every estimate carries n, standard errors and R2, refused under 120 days). Checked on your holdings: VOO market beta 0.98, R2 0.99. Splits and dividends backfilled to 2024-11-01 for this. Not done: a sector factor, and the look-through roll-up (both belong to daily attribution)
- [~] Daily attribution with look-through roll-up. Done: daily split of the portfolio change into market, size, value, momentum, baseline and specific parts that sum exactly to the dollar change (`python -m stockpad.attribution [date]`); betas for a day come from the 252 days before it; known-time reads; point-in-time tested. Limits shown in the output: factors lag by about a month, so the newest days cannot be explained yet; days before the one holdings snapshot are pro forma (today's positions). Look-through roll-up done 2026-11-08 (`python -m stockpad.attribution DATE --lookthrough`): each company inside a holding is decomposed on its own loadings and weighted by the exposure paths (TSLL reaches Tesla at 2.0x, VOO its 490 companies); the difference between a holding and its companies (fees, swap financing, cash, constituents without prices) is shown separately. On 2026-07-23 TSLL's -$3,552 reconciles to -$3,534 from its companies, and Tesla's own unexplained part is -$2,924. Weights are today's, so earlier days are pro forma. ETF stand-in factors for the days the library has not published ([ADR 0023](decisions/0023-etf-stand-in-factors.md), accepted 2026-12-19): recent days up to the last close are split, flagged with a dollar uncertainty; reviewed for look-ahead. Open: sector factor
- [~] News ingest / cluster / tag / type. Sources and matching: [ADR 0015](decisions/0015-news-sources-and-matching.md) (accepted 2026-11-08, option C). Built and tested: `connectors/massive_news/` (unfiltered feed, raw first, one `document` row per article, migration 0019); matching by our resolver with Massive's tags as a hint, written to `document_entity` with confidence; review-queue routing only for mentions in your exposure graph; story clusters (trigram headline similarity within 48 hours, a shared company); keyword event types; impact scoring; news stories in the attribution explanations. `python -m stockpad.connectors.massive_news START_DATE` then `python -m stockpad.news`. Backfilled and tagged 2026-11-08: 134,386 articles (2024-11-11 to 2026-11-08, seven publishers); 89,412 (67%) have an accepted company tag, 63,067 with the company in the headline; 240 distinct mentions in the review queue; law-firm solicitations (12,184) and "should you buy" opinion pieces (8,827) typed apart and kept out of explanations. Two rounds of fixes, each followed by a full re-tag (see `docs/runbooks/news-pipeline.md`): stop-list, vendor agreement at 0.6, one queue item per surface, summary-only relevance 0.4; then the name normaliser v5 ("AMAZON COM INC" now matches Amazon: 19 stories became 911; ETF evaluation unchanged at 127 of 127), capped confidence in the queue, headline-first event types. Hand check: 30 of 30 random accepted tags name the right company (not the gate). Open: the gold sample in `tests/gold/news/` and its precision gate; event types are rough (unmeasured); a re-tag that keeps the feed live; LLM disambiguation; embeddings for clustering. Second source and worker added 2026-11-08 ([ADR 0018](decisions/0018-alpaca-news-second-source.md), accepted): Alpaca's news (Benzinga's newsroom and fiscal.ai summaries; Massive stopped carrying Benzinga on 2026-06-18) in `connectors/alpaca_news/`, streamed over its WebSocket with a REST poll every 5 minutes for gaps, and a bounded backfill with its own cursor; migration 0021 (applied) indexes news links so an article Massive already stored is skipped; story grouping now spans sources and starts from shared companies; `python -m stockpad.orchestration.news_worker` (Compose service `news-worker`, profile `workers`) streams, polls both sources and tags whatever arrived, the untagged articles being the queue. Tested live: 307 articles for 2026-11-08, 7 skipped as already stored, 335 tagged in one sweep; the stream authenticates and subscribes on the free plan. Breaking tech news for any tech company, held or not, added 2026-12-21 out of phase at Cameron's request ([ADR 0027](decisions/0027-explore-breaking-tech-news-and-search.md), accepted): `GET /news/breaking`, `GET /search`, SEC industry codes for every company, News folded into Explore's tabs; law-firm "to secure counsel" mailings now typed as solicitations (2,892 re-typed)
- [~] Impact scoring, grounded explanations with citations. Done: grounded explanation for the days the factors do not explain (`python -m stockpad.attribution --explain [N]`): finds the 10-K, 10-Q and 8-K filings and typed news stories public between the previous close and that day's close for companies at least 1% of the portfolio, drops exhibit-only 8-Ks, then Claude (given each company's own move and unexplained part from the look-through roll-up) writes at most 3 sentences citing numbered documents; every cited id is checked against the prompt, bad answers are rejected not repaired, no filing means no call, answers are cached on prompt text, prompt version and model (migration 0017). Works without a key (lists the filings). Run against the real API on 2026-11-08 for your 5 biggest unexplained days (3 had filings, 2 had none); prompt 1.0.0 let the model use outside knowledge to link TSLL to Tesla, fixed in 1.1.0 by telling it which holding gives exposure to each company. Reading filing text done 2026-12-19: 8-K item text and press releases fetched from EDGAR for the days being explained (`connectors/sec_filing_text`, migration 0024, prompt 1.4.0); checked live on 2026-07-23 (Tesla's two 8-Ks). Explanations paused by Cameron (no summaries yet; the Anthropic key in `.env` is also rejected). Open: impact scoring, the 20-day spot-check gate
- [~] News sentiment labels ([ADR 0020](decisions/0020-news-sentiment-labels.md), accepted 2026-11-11; out of phase at Cameron's request, sentiment is Phase 7). Built: migration 0022 (applied; `document_sentiment`, `news_meta.vendor_sentiment`, drops the unused `document_entity.sentiment`); Massive's `insights` kept at ingest and read back from raw for 135,815 stored articles (`python -m stockpad.connectors.massive_news --reparse-insights`); FinBERT (`ProsusAI/finbert`, the `nlp` extra, GPU when present) labels every company tag from both sources (`python -m stockpad.news_sentiment`), and the news worker labels new articles after each tagging sweep (its Docker image carries the extra and runs on the GPU, about 2,900 tags a second; the model cached in the `hf-cache` volume); Massive labels on backfilled articles are marked hindsight; `--check` prints FinBERT against Massive. Open: a hand-labelled sample in `tests/gold/news/` (including fiscal.ai summaries) before the labels are used in impact scoring. Shown 2026-11-11 at Cameron's request, marked unverified: a tone chip per story on Home and News (`/feed` items carry `tone`), and stories now arrive live (`GET /feed/stream`, Server-Sent Events fed by the worker's `NOTIFY news_updated`) with an arrival animation; checked in a browser against real data
**Ships:** Home page with "why it moved" + second-order feed.
**Gate:** residual explanations cite a real item on most high-residual days (spot-check 20).

## Phase 4 — Alerts v1
Frontend: [ADR 0010](decisions/0010-frontend-phase-4-alerts-inbox-feedback.md) (proposed).
- [ ] signal table, alerts service (score, dedupe, tier, cooldown, schedule)
- [ ] Discord/Telegram + email digest adapters
- [ ] Feedback buttons
**Ships:** you stop opening the app to check things.
**Gate:** < ~3 urgent alerts/week at chosen thresholds, most rated useful.

## Phase 5 — Event timeline + typical trends
Frontend: [ADR 0011](decisions/0011-frontend-phase-5-timeline-event-studies.md) (proposed).
- [~] Calendars, event-study engine, portfolio event risk, timeline UI. Calendars and a first timeline view done 2026-12-20, out of phase at Cameron's request ([ADR 0025](decisions/0025-whats-coming-calendar.md), accepted): Alpha Vantage earnings (needs `ALPHA_VANTAGE_API_KEY`), the Fed, BLS, BEA and Census schedules (`connectors/econ_calendar`), rule-based options expiry, NYSE holidays, jobless claims and ISM; migration 0026; `calendar-worker`; `GET /portfolio/upcoming`; "What's coming" on Home in place of Filings Today. Later the same day: your declared dividends, expected 10-K/10-Q filings (estimated) and an All / Mine / Earnings / Economy / Market filter. Open: event-study engine, portfolio event risk
**Gate:** point-in-time tests pass (no look-ahead in any event-study query).

## Phase 6 — Smart-money signals
Frontend: [ADR 0012](decisions/0012-frontend-phase-6-entity-page-smart-money.md) (proposed; adds the Entity page).
A light version came early, out of phase at Cameron's request: the company sheet ([ADR 0026](decisions/0026-company-sheet-and-visual-refresh.md), accepted 2026-12-20; `GET /companies/{id}`, opened from any ticker). The Entity page should grow from it.
- [ ] Form 4, 13F, short interest, congressional disclosures; cluster logic
**Gate:** historical lead/lag results recorded per signal type on your holdings.

## Phase 7 — Social sentiment
Frontend: [ADR 0013](decisions/0013-frontend-phase-7-social-sentiment.md) (proposed).
- [~] Reddit, StockTwits, HN; attention z-scores, tone classifier, quality weighting, divergence detector. Reddit started 2026-12-20, out of phase at Cameron's request ([ADR 0024](decisions/0024-reddit-social-sentiment-v1.md), accepted): Arctic Shift posts from fifteen investing subreddits (`connectors/arctic_shift`, migration 0025, `social-worker`), tagged with the shared matcher plus bare tickers with finance context, FinBERT tone, attention against each company's own 30 days, a "What's popping" card (on Home, moved to its own Explore page 2026-12-20; every company the subreddits discuss over the latest day or week, from 3 posts with fewer than 5 greyed, the stocks you own directly marked "Yours", not those only inside a fund; it replaced the "On Reddit" card and holding chips 2026-12-20). Comments not reachable (the archive times out); the archive runs about 2.5 days behind. Open: StockTwits, HN, quality weighting, divergence detector, lead/lag, the social-text gold sample
**Gate:** entity-resolution precision on social text ≥ 90% on a labelled sample.

## Phase 8 — Workflow-builder nodes + conditioning
Frontend: [ADR 0014](decisions/0014-frontend-phase-8-workflow-builder-nodes.md) (proposed).
- [ ] Expose modules as typed nodes in the trading platform; conditional event studies

## Later (out of v1)
Scenario/what-if engine · diversification/reallocation suggestions · thesis tracker · contribution sizing.

## Parking lot
Out-of-phase ideas noted while working go here instead of being built.

- News source health check (ADR 0018): articles per day, tag rate, median delay and last article
  per publisher, with a warning when one drops sharply or goes quiet. Massive's Benzinga stopped on
  2026-06-18 and went unnoticed for five months.
- News trust by source and type instead of one flat credibility: filing, wire release, newsroom
  report, opinion. Measure fiscal.ai (AI-written) separately in the news gold sample.
- Group news by event (company, event type, time window, anchored on the 8-K) rather than by
  headline similarity; needs a labelled check of event types first. Only 482 of about 130,700
  stories held more than one publisher on 2026-11-08.
- Material 8-Ks in the feed, and wire RSS (GlobeNewswire, Business Wire, PR Newswire) once each
  feed's terms are read: [ADR 0019](decisions/0019-8k-news-and-wire-rss.md) (proposed: 8-Ks now,
  wires held until their terms allow it). 78% of material 8-Ks for your companies had no news story
  within a day (2024-11 to 2026-06).

- Other derivatives in look-through: only swaps with a ticker reference are handled. Futures,
  options and forwards in N-PORT (`futureDeriv`, `optionSwaptionWarrantDeriv`, `forwardDeriv`),
  and swaps on indexes or baskets, are stored but not turned into exposure.
- Ticker history windows (blocker for Phase 3 and 5 return series, see ADR 0006): aliases have no
  real validity dates, so old price bars can attach to a ticker's current owner.
- Version holdings and cash like edges (known_at in the key). A corrected re-import of the same
  snapshot currently overwrites values and keeps the old `known_at`, so the correction looks
  known from the earlier time. Rare; matters once re-imports become routine.
- Route name-based fund-constituent matches (confidence 0.95) through the Phase 2 review queue;
  invariant 6 says anything under the accept threshold shouldn't go straight into the graph.
- Learned CUSIP/ISIN aliases inherit the name match's confidence (done); store it as a column
  once the resolver exists, instead of encoding it in the alias source.
- Funds held inside funds are counted as companies, not looked through.
- When the `signal` table lands (Phase 4), have the API read concentration flags from `signal`
  rows instead of calling the module directly, so there is one source of truth.
- Enforce "no edge without evidence" in the database (a deferred constraint) or with an invariant
  checker rule; today only the writers' convention does.
- Auth in front of the API (Tailscale or an auth proxy) before any frontend ships; it returns real
  holdings and has no login.
- Make `tests/gold/resolution/` cover more than VOO large caps (smaller, foreign and renamed
  companies, other ETFs) so the precision gate is not measured on the easy case.
- Follow-up runs after an import (ADR 0016) are one worker thread inside the API process with
  in-memory progress. Move them to Dagster (`orchestration/`) with a `holdings.imported` trigger
  once Dagster is wired; the step list in `api/pipeline.py` is the asset list.
- E*TRADE API sync (ADR 0017) follow-ups: a "Sync from E*TRADE" flow on the Import page (two
  endpoints: start sign-on, finish with the code) that also starts the follow-up runs; options and
  bonds (they block the import today); the transactions endpoint; reading `lot` anywhere.
- Summarise a fund's small companies instead of hiding them (Cameron 2026-12-21 chose a 1% bar
  for the unfiltered feed): one line per fund such as "VOO: 40 stories today, mostly
  financials". Companies under 1% were 60% of the feed's stories.
- Let the reader tune the feed: the 1% bar as a setting, and follow / mute per company. Belongs
  with Phase 4's alert tiers and feedback.
- Sharing one StockPad instance between several people (login, per-account API parameter, per-user
  LLM budget, licences reviewed) would change the v1 non-goal; ADR 0016 option L, needs its own ADR.
