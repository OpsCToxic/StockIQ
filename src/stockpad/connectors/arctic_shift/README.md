# Arctic Shift (Reddit posts)

Posts from investing subreddits for social sentiment (ADR 0004, ADR 0024).

- **Endpoint:** `GET https://arctic-shift.photon-reddit.com/api/posts/search?subreddit=...&after=<unix>&limit=100&sort=asc`.
  No key. A descriptive User-Agent; one request a second.
- **Subreddits:** wallstreetbets, stocks, investing, StockMarket, options, pennystocks, and since
  2026-12-20 ValueInvesting, dividends, smallstreetbets, swingtrading, investing_discussion, Daytrading,
  StocksAndTrading, wallstreetbetsELITE, SecurityAnalysis (`SUBREDDITS`; stockstobuytoday left out as
  mostly promotion).
- **Cursor:** per subreddit, the newest `created_utc` seen minus one second (so posts sharing it are
  not skipped; the repeat is absorbed by the upsert). 35 days back on first start (the worker's
  `FIRST_START`), for a 30-day baseline.
- **Limits seen 2026-12-19:** a heavy query answers 422 "Timeout. Maybe slow down a bit"; comment
  queries on r/wallstreetbets did, so posts only. The archive ran about 2.5 days behind Reddit.
  About 150 posts a day across the first six (measured 2026-12-17).
- **Raw first:** each page is stored as sent. A kept post becomes a `document` (title, first 500
  characters of its text, link) and a `social_post` row; never the whole body (invariant 7).
- **Removals:** a post removed by moderators or Reddit, deleted, or by a deleted author is not
  stored or counted. Later removals are not re-checked yet.
- **Known time:** first seen within two hours of creation is known when fetched; otherwise
  `backfilled`, creation time standing in (as for news, ADR 0015).
- **Fixtures:** `posts_full_sample.json` (real, 2026-12-15: eight kept posts, two removed). The older
  samples keep only a few fields.
