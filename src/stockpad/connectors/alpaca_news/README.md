# Alpaca news connector

Alpaca's market-data news: Benzinga's newsroom and fiscal.ai summaries, the second news source
beside Massive (ADR 0018). This connector only ingests; matching articles to companies is the same
stage as for Massive (`modules/news`), run by the news worker or `python -m stockpad.news`.

- **Endpoints:** `GET https://data.alpaca.markets/v1beta1/news` (no `symbols`, `sort=asc`,
  `limit=50`, `start`/`end`, `include_content=false`, paged by `next_page_token`) and the WebSocket
  `wss://stream.data.alpaca.markets/v1beta1/news` (auth message, then
  `{"action":"subscribe","news":["*"]}`; news frames have `"T":"n"`).
- **Auth:** `ALPACA_API_KEY` and `ALPACA_API_SECRET` from a paper-trading account (prefix PK). Paper
  keys can place paper trades, so only `client.py` holds them and it only reaches news. Never use
  live-account keys here.
- **Free plan (tested 2026-11-08):** news is included and not delayed (the newest article was
  about 6 minutes old at 2:26 a.m. Eastern); 200 calls a minute, separate from Massive's limit;
  history back to 2015-01-01; the stream accepted a subscription to every symbol.
- **Volume:** far above the docs' "130+ a day": 6,034 on 2026-11-05 (2,977 Benzinga, 3,057
  fiscal.ai), 767 on 2025-06-10 (Benzinga only), 307 over a weekend day. Before about 2019 the
  `source` field is empty.
- **Cadence:** the stream pushes articles as Alpaca has them. It does not replay what it missed
  while disconnected, so the REST endpoint is polled every 5 minutes beside it (every minute with
  `--no-stream`). Backfill: `python -m stockpad.connectors.alpaca_news START_DATE`, a day per
  window, up to about 120 calls for a busy day.
- **Raw first:** each polled window, and each pushed batch, is one raw object, with any `content`
  field removed. Each article is one `document` row (headline, summary, publisher, link) plus
  `news_meta`, idempotent on Alpaca's id. Never the article body (invariant 7).
- **Terms:** Alpaca's general Terms and Conditions; no news-specific licence terms were found on its
  market-data pages, and the Terms were not read for ADR 0018. Personal, non-commercial use.

## Point in time

Same rule as Massive: an article first seen within two hours of its publication is live and known
when we fetched it (or when the stream delivered it); an older one is a backfill whose publication
time stands in, with `news_meta.backfilled` true.

## Known quirks

- Alpaca sorts by update time, not publication time, so the cursor only moves once every page of a
  window has been read. Each poll restarts 10 minutes back for articles indexed late.
- An article whose link another news source already stored is skipped. In practice these are
  Massive's Benzinga articles up to 2026-06-18, and fiscal.ai summaries of GlobeNewswire releases
  that link to the release itself (7 of 314 on the first live day).
- Benzinga's one-line items (analyst rating changes, "exec says" headlines) have an empty summary,
  stored as no summary.
- fiscal.ai is AI-written and links to other sites (Newsfile, TradingView, Barchart, moomoo). Its
  tagging precision is unmeasured; it is ranked like any other publisher until the gold sample says
  otherwise.
