# Massive news connector

The unfiltered Massive news feed, stored as documents (ADR 0015, option C). This connector only
ingests; matching articles to companies is a separate stage (`modules/news`, run by
`python -m stockpad.news`).

- **Endpoint:** `GET https://api.massive.com/v2/reference/news`, no `ticker`, `order=asc`,
  `sort=published_utc`, `limit=1000`, `published_utc.gte=<cursor>`; `next_url` is followed only when
  a page is full. **Auth:** Bearer header on every page.
- **Free plan (tested 2026-11-08):** news is included; history goes back to at least 2024-01-01.
  The two-year backfill was 134,386 articles (about 185 a day) from seven publishers, mostly
  GlobeNewswire, The Motley Fool, Benzinga, Zacks and Investing.com. 5 calls a minute, shared
  with the prices connector: do not run both at once.
- **Cadence:** a two-year backfill is about 125 calls; after that a poll every 5 minutes is one
  call. `python -m stockpad.connectors.massive_news START_DATE` runs until caught up.
- **Raw first:** each page is stored as returned; each article is then one `document` row (headline,
  short summary, publisher, link) plus a `news_meta` row. Never the article body (invariant 7).
  Idempotent on Massive's article id.
- **Sentiment:** each article's `insights` (Massive's own label and reason per ticker) are kept in
  `news_meta.vendor_sentiment` (ADR 0020). `python -m stockpad.connectors.massive_news
  --reparse-insights` fills them from raw for older articles, with no calls to Massive. On
  2026-11-11, 135,739 of 135,815 stored articles had them. The reasons quote the price move after
  the news, so on backfilled articles they may be written with hindsight.
- **Terms:** personal, non-commercial use (ADR 0005). Retention on cancelling the plan is
  unchecked.

## Point in time

An article first seen within two hours of its publication is live: known when we fetched it. An
older one is a backfill with no true availability time, so its publication time stands in and
`news_meta.backfilled` is true. Read news by `news_meta.known_at`.

## Known quirks

- The cursor uses `gte`, not `gt`: a page boundary can fall between articles that share a
  timestamp, and `gt` would skip the rest. The repeat of the last article is absorbed by the upsert.
- `tickers` on an article include every symbol a market-recap piece lists; they are a hint, not a
  statement that the article is about each company.
- Seven publishers, two of which (GlobeNewswire press releases and Motley Fool opinion pieces)
  make up 70%: coverage of company news is narrower than a newswire. Measure gaps against 8-K
  filings before paying for anything (ADR 0015, "Revisit if").
