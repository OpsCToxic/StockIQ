# 0018 — Alpaca (Benzinga) as a second news source, per-source workers, a swept tagging queue

- **Status:** Accepted (Cameron, 2026-11-08): option B for the source, the WebSocket stream with
  REST polling as the gap filler, and option Q for the queue. Cameron chose to run Alpaca beside
  Massive with a worker per source and a tagging queue, set up the Alpaca account, asked for the
  build, and then asked to stream from Alpaca rather than only poll. Two defaults below are his to
  change: fiscal.ai articles are kept, and the backfill starts at 2024-11-11.
- **Date:** 2026-11-08

## Context
News comes from one vendor today, Massive (ADR 0015; docs/architecture.md, "Data sources and
ingestion" and "News pipeline and second-order feed"). Three findings from 2026-11-08 make that
too thin:

- **Massive dropped publishers without notice.** Its responses contain no Benzinga articles after
  2026-06-18 (about 65 to 85 a weekday before that, zero the next day), no Investing.com after
  mid-July and no MarketWatch after April. The raw pages show the cut is Massive's, not our parser's.
  For the last 30 days the free feed has been Zacks (about 304 a day, mostly previews and
  stock-pick pieces), The Motley Fool (about 103) and GlobeNewswire releases (about 81).
- **Coverage of real events is low.** Of 8,920 material 8-Ks (items 1.01, 2.01, 2.02, 5.02, 7.01,
  8.01) filed by companies in your exposure graph from 2024-11-15 to 2026-06-15, only 22% had a
  confidently tagged article between 12 hours before and 24 hours after the filing. While Massive
  still carried a slice of Benzinga (about 31 a day), that slice covered 10.8% of events with a
  median 99 minutes after the filing, against 11.1% at 275 minutes for The Motley Fool.
- **Nothing runs on a schedule.** Every fetch and every tagging run is started by hand.

Alpaca's market-data API resells Benzinga news. Tested with Cameron's paper-trading key on
2026-11-08 (UTC 2026-11-09):
- `GET https://data.alpaca.markets/v1beta1/news` answers on the free plan, header auth
  (`APCA-API-KEY-ID`, `APCA-API-SECRET-KEY`), rate limit 200 calls a minute, 50 articles a page,
  paged by `next_page_token`, `start`/`end` filters, history back to 2015-01-01.
- The free plan's "15 minute delay via API" applies to market data, not news: the newest article
  was about 6 minutes old at 07:26 UTC.
- Volume is far above the docs' "130+ a day": 6,034 articles on 2026-11-05 (2,977 Benzinga, 3,057
  fiscal.ai), 767 on 2025-06-10 (Benzinga only). fiscal.ai writes short summaries of stories from
  other sites (Newsfile releases, TradingView, Barchart, moomoo) and links to them; it appeared
  recently. Before about 2019 the source field is empty.
- Each article: integer id, headline, summary (often empty for Benzinga's one-line items such as
  analyst rating changes), author, created_at, updated_at, url, symbols, source, content. Content
  is empty unless asked for.
- The WebSocket stream (`wss://stream.data.alpaca.markets/v1beta1/news`) accepted auth and a
  subscription to every symbol on the free plan, although the pricing page limits free WebSockets
  to 30 symbols (that limit is written for market data). No message arrived in the first minutes
  at night, so delivery had not been seen when this was written.
- Alpaca's market-data pages state no news licence terms beyond its general Terms and Conditions,
  which were not read for this ADR. Pricing page: <https://alpaca.markets/data>; docs:
  <https://docs.alpaca.markets/us/docs/historical-news-data>.

## Options

**Source**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Massive only (today) | Nothing to build | Publishers vanish silently; 22% event coverage; no fast newswire | Free |
| B. A + Alpaca news | Benzinga's newsroom and fiscal.ai, minutes after publication; history to 2015; its own rate limit (200 a minute) apart from Massive's 5 | A second account and terms; about 10x the article volume to tag; overlap with Massive's old Benzinga articles | Free (paper account) |
| C. A + Benzinga direct, or Massive's paid Benzinga feed | Same newsroom, contractual terms | Monthly fee, no published price for personal use | Paid |
| D. A + wire RSS (GlobeNewswire, Business Wire, PR Newswire) | The companies' own words | Each feed's terms unread; no tickers; separate ADR | Free |

**Delivery**
| Option | Pros | Cons |
|---|---|---|
| Poll REST every minute | One call a minute of 200; restart-safe with a cursor; same code for backfill and live | Up to a minute late |
| WebSocket stream, REST poll every 5 minutes as gap filler | Seconds late; the poll covers disconnects, since the stream does not replay | Two paths to the same rows (the upsert absorbs repeats); a long-lived connection to keep alive; `websockets` becomes a direct dependency |

**Queue between ingest and tagging**
| Option | Pros | Cons |
|---|---|---|
| Q. The database: a worker sweeps articles whose `tagged_at` is empty | Exists already; survives restarts; every source feeds it; no new service | One tagging worker at a time; up to a sweep interval late |
| R. Redis Streams, an `ingested` event per article | Several workers; seconds late | A second source of truth to keep in step with the table; not needed at about 1,000 to 6,000 articles a day |

## Decision
**B, streamed with a REST gap filler, with queue Q.** Alpaca adds a fast newsroom Massive no
longer carries, on a separate rate limit, for free. Cameron chose the stream for speed; the REST
poll stays because the stream does not replay what it missed. The database already is a queue:
tagging only takes articles not yet tagged, oldest known first, so one sweeping worker serves every
source, and a pushed batch wakes it within seconds.

## Consequences
- **Stream** (`connectors/alpaca_news/stream.py`): each pushed batch is one raw object, then the
  same parse and upsert as the poll; articles are known when they arrived. A dropped connection
  reconnects with backoff from 1 second up to 5 minutes; refused keys (401 to 403) stop the stream
  and the poll carries on alone, every minute. `websockets` is now a direct dependency (it was
  already locked as part of `uvicorn[standard]`, version 17.4).
- **Connector `connectors/alpaca_news/`** (standard contract): REST, fetched in time windows
  (a day while backfilling, then from the cursor to now). Every page of a window is followed before
  the cursor moves, because Alpaca sorts by update time, not publication time; the last window
  restarts 10 minutes back so late-indexed articles are not missed. Each window's pages are one raw
  object. One `document` per article (headline, summary, publisher, link; the content field is
  never requested or stored, invariant 7), idempotent on Alpaca's id, with `news_meta`; the
  vendor's symbols are a hint only, as with Massive. Same known-time rule as ADR 0015: seen within
  two hours of publication means live and known when fetched; older is a backfill.
- **Overlap with Massive:** an Alpaca article whose URL another source already stored (Massive's
  Benzinga articles up to 2026-06-18) gets no `document` row; its raw page is still kept. Migration
  0021 adds an index on news URLs for that lookup.
- **Publishers:** `benzinga` is stored as "Benzinga", the name Massive used, so counts by publisher
  line up across sources; fiscal.ai as "fiscal.ai".
- **Story grouping** now considers every news source, not only Massive, so a Benzinga story and a
  GlobeNewswire release can join. The candidate query starts from companies the new article shares
  (an indexed join) instead of scanning every headline in the 48-hour window, because the window
  grows from about 400 articles to several thousand.
- **Worker `python -m stockpad.orchestration.news_worker`:** one process that holds Alpaca's
  stream, polls each source on its own interval (Massive every 5 minutes, Alpaca every 5 minutes
  beside the stream), and sweeps the tagging queue every minute or 5 seconds after the stream
  stores something. The sweep runs in a thread, so a long one does not stall the stream's pings. A failing source is logged and retried next round; it does not stop the others.
  It also runs in Docker Compose as the `news-worker` service under the `workers` profile, so
  `make up` does not start it. Dagster stays the target for batch jobs (parking lot).
- **Settings:** `ALPACA_API_KEY` and `ALPACA_API_SECRET` (paper-trading keys, prefix PK). The
  client only calls the news endpoint. Paper keys can place paper trades; nothing here may call a
  trading endpoint, and live-account keys never go in this project.
- **Cost and load:** free. A two-year backfill is roughly 15,000 to 30,000 calls (about 2 to 3
  hours at 200 a minute) and on the order of a million articles; tagging them takes hours (about
  25 minutes per 134,000 today).
- **Defaults Cameron can change:** fiscal.ai is kept (it carries Newsfile and other releases
  Massive lacks, but it is AI-written and its precision is unmeasured; rank it with the rest until
  the gold sample says otherwise). The backfill starts at 2024-11-11, matching Massive's news and
  the price history; Alpaca goes back to 2015.
- **Not done here:** per-source credibility weights, per-source health checks, and event-level
  grouping (see the parking lot).

**Revisit if:** Alpaca's free plan drops news or its terms forbid storing summaries; tagging cannot
keep up with the volume; the gold sample shows fiscal.ai's tags are much worse than Benzinga's;
or a sweep a few seconds after each pushed batch turns out too slow for alerts (then option R).
