# 0022 — A prices worker: delayed minute bars from Alpaca by day, Massive closes at night

- **Status:** Accepted (Cameron, 2026-12-19): he asked for real-time prices, chose Alpaca's
  consolidated feed (15 minutes delayed, free) over the paid real-time feed and IEX, and asked for
  its own worker. Out of phase: intraday prices are in the architecture's pollers but in no phase.
- **Date:** 2026-12-19

## Context
Prices came only from Massive's free plan (ADR 0005): daily closes, served once a session is
complete (after midnight New York time), fetched by hand. On 2026-12-19 the newest close was
2026-11-06. Cameron wants prices during the day.

Checked 2026-12-19 with the paper-trading key already used for news (ADR 0018):

| Feed | Free plan | Delay | Coverage |
|---|---|---|---|
| Alpaca `delayed_sip` (stream; REST `feed=sip` for data older than 15 min) | Yes | 15 minutes | All US exchanges |
| Alpaca `iex` | Yes | Real time | IEX only (about 2–3% of volume); VOO closed 2 cents off |
| Alpaca `sip` real time | No (403 / 409) | Real time | All exchanges; Algo Trader Plus, $99 a month |
| Massive | Yes | Next day | Daily closes only |

The free plan allows one stream connection per feed and, per the docs, 30 symbols.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. IEX real time | Live | Not the consolidated price; thin names lag | Free |
| B. Consolidated, 15 minutes delayed | Exact prices | A quarter-hour late | Free |
| C. Consolidated real time | Exact and live; unlimited symbols | Paid | $99/month |

## Decision
B, in a `prices-worker` (`python -m stockpad.orchestration.prices_worker`, Compose service under
the `workers` profile):

- Streams one-minute bars and late-trade corrections for the tickers you hold (every live
  account's newest snapshot) from `delayed_sip`, into a new `intraday_bar` table (migration 0023).
  Each connection first fills the gap since the newest stored bar, at most a day back, over REST.
  Holdings are re-read every 30 minutes while bars arrive and a change resubscribes.
- Each night, once the session is complete, runs Massive's daily closes and splits and dividends
  with the existing connectors. `price_bar` stays the record for history, attribution and every
  point-in-time read; `intraday_bar` is for showing the portfolio during the day.
- Sends `NOTIFY prices_updated` after storing bars. The pages will get it over the existing
  Server-Sent Events stream (one connection per page for news and prices), not a WebSocket: the
  data only flows to the page.
- The Alpaca keys can place paper trades. They stay limited to two clients,
  `connectors/alpaca_news/client.py` and `connectors/alpaca_prices/client.py`, which reach only
  Alpaca's market-data hosts; a unit test fails if a trading host or path appears in either.

## Consequences
- Prices during the day are about 15 minutes old, consolidated, for your holdings only (not your
  funds' constituents, which would pass the 30-symbol limit).
- `known_at` on a minute bar is when it reached us; a correction moves it. Nothing point-in-time
  reads `intraday_bar` yet; anything that does needs a `tests/pit` test first.
- Minute bars are kept indefinitely (about 1,600 rows a trading day). A TimescaleDB retention
  policy can drop old ones if that ever matters.
- Home shows it (built the same day): `GET /portfolio/holdings` gives each holding a latest price,
  the newer of its newest close and newest minute bar known at the read time, with its change
  since the last close before it (labelled "since last close", Cameron 2026-12-19; on a weekday
  evening the session's last regular minute stands in until the official close arrives); the
  portfolio value is shares x latest price, and the gain since buying follows it. `GET /feed/stream` sends `event: prices` on `prices_updated`, and
  the page fetches the holdings again. Point-in-time tested (`tests/pit/test_latest_price_pit.py`).
- Upgrading to option C is a feed name change (`delayed_sip` to `sip`) and a paid subscription.

## Update 2026-12-20: the market watchlist (Cameron)
- The ticker tape shows the general market before your holdings: SPY, QQQ, DIA, IWM and nine of
  the largest US companies (`core/market.py`, one list for the worker and the API).
- The stream subscribes to your holdings (by ticker) and then that list, at most 30 symbols, the
  free plan's limit; a listed ticker you hold is subscribed once. Today that is 17 symbols.
- `GET /market/tape` reads prices by ticker, not by company: one company can carry several tickers
  at once (GOOGL, GOOG and the GOOGM/GOOGN notes; JPM and its preferreds; META and METAM), and
  reading by company took two closes from two tickers (GOOGL showed -85%). Point-in-time tested
  (`tests/pit/test_market_tape_pit.py`). Display only, like the holdings' minute bars.
