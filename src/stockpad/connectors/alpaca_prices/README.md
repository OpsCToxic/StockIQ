# Alpaca minute bars

One-minute bars for the securities you hold, from Alpaca's consolidated (SIP) data, 15 minutes
delayed on the free plan (ADR 0022). For showing the portfolio during the day; Massive's daily
closes (`connectors/massive`) stay the record for history, attribution and point-in-time reads.

- **Stream:** `wss://stream.data.alpaca.markets/v2/delayed_sip`, subscribed to `bars` and
  `updatedBars` (late-trade corrections) for the held tickers. One connection per feed per account.
- **Gap fill:** `GET https://data.alpaca.markets/v2/stocks/bars?timeframe=1Min&feed=sip&adjustment=raw`,
  paged by `next_page_token`. `feed=sip` works on the free plan for data older than 15 minutes;
  `delayed_sip` is not a REST feed.
- **Verified 2026-12-19 with the paper key:** `delayed_sip` stream and snapshot answer; real-time
  `sip` is refused (HTTP 403 "subscription does not permit querying recent SIP data", stream 409
  "insufficient subscription"). A live run filled 407 bars of Friday's after-hours session and
  subscribed. The stream's bar messages follow Alpaca's documented shape; none have been seen live
  during market hours yet.
- **Keys:** `ALPACA_API_KEY`, `ALPACA_API_SECRET` (the news keys). They can place paper trades, so
  this client only reaches the market-data hosts, and `test_the_alpaca_keys_only_reach_market_data`
  fails if a trading host or path appears in either Alpaca package.
- **Rate:** REST at 1 request a second (the plan allows 200 a minute, shared with news).
- **Raw first:** each pushed frame (`alpaca_bars_stream`) and each REST page (`alpaca_bars_rest`)
  is stored gzipped before its bars are written; `parse(raw)` re-reads either.
- **Table:** `intraday_bar`, keyed on (security, ticker, minute). `known_at` is when the bar reached
  us. A bar that arrives again unchanged keeps its first `known_at`; a correction replaces the
  values and takes the new `known_at`. Only held tickers are stored; the security comes from the
  holding itself.
- **Fixtures:** `tests/fixtures/alpaca_prices/rest_bars_VOO_TSLL.json` (real, 2026-12-18 close).
