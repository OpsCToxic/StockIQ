# Alpha Vantage (earnings calendar)

Expected company earnings dates for "What's coming" (ADR 0025).

- **Endpoint:** `GET https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=6month&apikey=...`,
  one CSV of every expected US company report for six months: symbol, name, reportDate,
  fiscalDateEnding, estimate, currency, timeOfTheDay (pre-market, post-market or empty).
- **Key:** `ALPHA_VANTAGE_API_KEY` in `.env` (free from alphavantage.co). Without it the calendar
  worker skips this source. The key can only go in the query string: HTTP errors are re-raised
  without the URL, the stored URL leaves it out, and httpx's request log is turned down.
- **Cadence:** twice a day by the calendar worker; one call each time.
- **Refusals:** when the limit is hit or the key is wrong, Alpha Vantage sends a JSON note instead of
  CSV; that is an error, not an empty calendar.
- **Raw first:** the CSV is stored before parsing. Each row becomes a `calendar_event` keyed
  `TICKER:fiscal period end`, so a moved date updates in place. The company is the one the ticker
  belongs to that day.
- **Meaning:** a date is Alpha Vantage's expectation, not a company announcement (`confirmed` is
  false).
- **Fixture:** `tests/fixtures/alpha_vantage/earnings_calendar_3month_trimmed.csv` (from the demo
  key, 2026-12-20).
