# Economic calendar (agency schedules)

Market-wide release dates for "What's coming" (ADR 0025), from the agencies' own pages, read twice
a day by the calendar worker with the descriptive User-Agent. Raw first.

| Source | Page | Kept |
|---|---|---|
| Fed | federalreserve.gov/monetarypolicy/fomccalendars.htm | FOMC decisions: the second day, 2:00 PM ET; `*` = with projections |
| BLS | bls.gov/schedule/<year>/home.htm (this year and next) | CPI, jobs report, PPI, JOLTS, Employment Cost Index |
| BEA | bea.gov/news/schedule/full | GDP estimates, Personal Income and Outlays (PCE) |
| Census | census.gov/economic-indicators/calendar-listview.html | Advance retail sales, durable goods |

- **Quirks seen 2026-12-20:** BEA's page has no year in its rows (taken from the titles; January's
  releases describe the year before) and covers 2026 only. The Fed page has a note naming next
  year's January meeting ("January 25-26, 2028"), which is not read as this year's. BLS's iCalendar
  file ends with 2026, so the yearly pages are read instead. Census titles run on ("Advance Report
  on Durable Goods--Manufacturers' Shipments..."), so they match by prefix.
- **Failures:** a page that cannot be fetched is logged and retried in an hour; the others load.
- **Fixtures:** `tests/fixtures/econ_calendar/` (the four pages, 2026-12-20).
- Dates that follow fixed rules (options expiry, holidays, jobless claims, ISM) are not here:
  `modules/timeline/calendar.py` computes them.
