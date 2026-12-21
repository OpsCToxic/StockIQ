# 0026 — The company sheet and a DeFi-style refresh of Home

- **Status:** Accepted (Cameron, 2026-12-20: "I like all of these", on the list below). The company
  sheet is out of phase: it is a light version of ADR 0012's Entity page (Phase 6).
- **Date:** 2026-12-20

## Context
Cameron asked for the app to look more modern and "DeFi", in particular What's popping and its
details, a way into one company, and a calendar for What's coming. Home already had the dark navy
skin; what it lacked was the token-dashboard vocabulary: an icon per asset, small trend lines,
split bars instead of sentences, and glow on what is live or unusual.

## Options
| Option | Pros | Cons |
|---|---|---|
| A. Restyle only (CSS) | No API change | Spark lines and prices need data the API did not send |
| B. Restyle plus small API additions, and one company endpoint | Every piece reads stored data; one place for a company | A new endpoint ahead of Phase 6 |
| C. Build the full Entity page now (ADR 0012) | The designed page | Smart-money data does not exist yet; much larger |

## Decision
B.

- **API (display only, nothing fetched):** `GET /social/trending` items carry `series` (posts per
  day over the latest 30 days of Reddit data, from `Attention.series`) and `price` (the newest
  close, the change from the one before and about 30 trading days of closes, split-adjusted, from
  `api/quotes.py`). `/feed` items and `/portfolio/upcoming` earnings carry `company_id`.
  `GET /companies/{id}` (`api/company.py`) returns the closes, how the portfolio reaches the
  company (each holding's share, swaps apart; a fund you hold counts at its own value), its Reddit
  buzz over the latest week of data, its news of the last 14 days, its latest filings and its
  expected earnings, all known by now.
- **Company sheet:** clicking a ticker in What's popping, the news, the calendar, the holdings
  table or the ticker tape slides one panel in from the right: token badge, close, day change,
  30-day line, exposure chips, and tabs Buzz · News · Filings · Upcoming.
- **What's popping:** token badges, a 30-day spark line of posts, a heat badge that glows from 2×
  the usual, a tone split bar (hatched under 8 labelled posts). An opened row shows four tiles, the
  latest close, the posts a day, the subreddit mix as one stacked bar, the top posts as cards, and
  a button to the sheet.
- **What's coming:** a calendar of the 45 days that fills the card (from this week, weekends
  dimmed, closures hatched, today outlined; a clicked day opens a small card over it). The list
  stays as the other view. A countdown to the next big date was tried and removed the same day
  (Cameron), with the day list that sat under the grid; one earnings date per company and day
  (Alpha Vantage lists GOOG and GOOGL apart).
- **Everywhere:** glass cards with a blue-to-violet edge and a faint glow on hover or when live; a
  ticker tape of your holdings under the app bar (paused on hover, still under reduced motion);
  money that counts and flashes cyan or coral when prices update; skeleton shimmer while loading.

## Consequences
- Prices beside Reddit are the latest close; Reddit runs days behind, so the two are not the same
  moment. The sheet says which close it shows.
- The sheet's change "since <date>" is the price change between the first and last close shown, without dividends, and says so. Rows under 5 posts show no ratio and no glow, sort last under "Rising", and the sheet shows no buzz under 3 posts (invariant 5). The price uses the same ticker as the one shown beside it.
- Monogram badges stand in for logos: no logo service, no third-party calls, no licensing.
- When Phase 6 builds the Entity page, it should grow from the sheet rather than sit beside it.
