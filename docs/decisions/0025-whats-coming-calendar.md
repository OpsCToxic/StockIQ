# 0025 — What's coming: earnings from Alpha Vantage, market dates from the agencies and by rule

- **Status:** Accepted (Cameron, 2026-12-20: replace Filings Today on Home with what's coming;
  earnings dates from Alpha Vantage; every market-wide date family, "and anything else that
  generally swings the market"). Out of phase: the calendar is Phase 5's.
- **Date:** 2026-12-20

## Context
Home showed today's filings. Cameron wants the dates ahead instead: when his companies report, and
the releases that move the whole market. SEC does not publish future filing dates. Checked
2026-12-20:

- Alpha Vantage's `EARNINGS_CALENDAR` returns every expected US company report for the next 3, 6
  or 12 months in one CSV (1,713 rows for 3 months; Tesla, Microsoft and Meta on 2027-01-27). It
  needs a free key; the public `demo` key is for trying it only.
- The Fed's meetings page lists 2027 (with projections marked). BLS publishes a yearly schedule
  page (2027 is out) and an iCalendar file that ends with 2026. BEA's full schedule covers 2026;
  2027 is not published yet. The Census indicator calendar lists retail sales and durable goods.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Estimate report dates from each company's own filing history | No signup | Off by days; labelled estimates | Free |
| B. Alpha Vantage's calendar | Dates for every company, with EPS estimates and before/after the bell | A key; its dates are expectations, not company announcements | Free key |
| C. Both | Coverage where Alpha Vantage has none | More to explain | Free key |

## Decision
B for earnings, with the agencies' own schedules and fixed rules for the rest:

- **Sources, twice a day** (`calendar-worker`): Alpha Vantage (6 months, one call; skipped with a
  log line until `ALPHA_VANTAGE_API_KEY` is set), and the Fed, BLS (this year and next), BEA and
  Census pages (`connectors/econ_calendar`). Raw first; `calendar_event` (migration 0026) keyed on
  source and reference, so a moved date updates in place (`known_at` kept, `updated_at` moves).
  The key goes only in the request URL; HTTP errors are re-raised without it and httpx's request
  log is turned down (invariant 7).
- **By rule, computed when read** (`modules/timeline/calendar.py`): monthly options expiry and
  quarterly quad witching (also when S&P indexes rebalance), NYSE holidays and early closes by
  NYSE's usual rules, weekly jobless claims (Wednesday in a holiday week), and the ISM factory and
  services surveys (usually the first and third business day). Marked `by_rule`.
- **`GET /portfolio/upcoming?days=`**: earnings of the companies at least 1% of the portfolio, every
  market-wide date, each with an importance (high: Fed, CPI, jobs, earnings at 5% or more; medium:
  PPI, GDP, PCE, retail sales, quad witching, closures, other earnings; low: the rest). Importance
  is how widely a release is watched, not a forecast.
- **Home**: "What's coming" replaces Filings Today: the next 45 days by day, as chips, "Key dates"
  or "Everything". The Filings page is unchanged.

## Consequences
- Earnings dates are Alpha Vantage's expectations until a company announces; they can move, and
  the daily refresh follows. Earlier versions stay in the raw files, so an event study can read the
  date as it was known (the point-in-time skill's "earnings dates move").
- BEA's 2027 dates appear once BEA publishes them; BLS's 2027 page is read already.
- The rules can miss an exception (a special closure, a moved ISM date): they are marked.
- Not built: portfolio event risk (share of exposure with an event in the next 5/10/30 days) and
  event studies; both are Phase 5.

## Update 2026-12-20: your dividends and expected filings, and a category filter (Cameron)
- **Dividends:** declared dividends of what you hold, from Massive's dividends already stored nightly
  in `corporate_action` (ex-date, pay date, amount; known from the declaration). Each shows the
  amount per share and your amount (per share times your shares). Only declared ones: nothing is
  projected.
- **Expected filings:** SEC publishes no future dates, so a 10-K or 10-Q of a company at 1% or more
  of the portfolio is estimated 52 weeks after the same form a year earlier, and moved onto the
  company's expected earnings date when one is within 14 days (companies file around their
  earnings). None is shown once the company has filed that form again within 60 days of the
  estimate. Marked estimates.
- **Filter:** All, Mine (your companies' earnings and expected filings, your dividends), Earnings,
  Economy (the Fed and the releases) and Market (closures, half days, options expiry), in place of
  Key dates / Everything. `GET /portfolio/upcoming` events carry `category` and `mine`.

