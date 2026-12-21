# StockPad frontend

A separate app (ADR 0003): React, TypeScript, Vite; charts are plain SVG/HTML. Pages (ADR 0016):

- **Home** (`#home`, the default): the portfolio first. Value, the latest day's change, one row per
  holding on one line (price and change, value, share of your money with a bar, shares, paid per
  share, gain since), with account tabs (All accounts, or one account) beside the total when you
  have more than one, cash in the footer, and as many lines as fit on a big screen with pages for
  the rest (Cameron 2026-12-20), and what it really is once a
  fund is opened up ("Really Tesla at 2.0x, through swaps"), "What's coming" (a 45-day calendar filling
  the card, a clicked day opening over it, or a list), and today's news. With no holdings it says how to
  import them.
- **Everywhere** (ADR 0026): a ticker tape of your holdings under the app bar, and the company
  sheet (`components/CompanySheet.tsx`, `GET /companies/{id}`) that slides in from any ticker.
  Shared visuals (token badge, spark line, tone bar, skeleton, animated number) are in
  `components/Visuals.tsx`; the refresh's styles are in `src/refresh.css`, loaded after
  `styles.css`.
- **Explore** (`#explore`, ADR 0027): one scroll of cards since 2026-12-21 (`components/Explore.tsx`): the market's top winners and losers (`components/Movers.tsx`, `GET /market/movers`), then the cards that were tabs, each keeping its own filters in the URL (`exploreHash`). In detail: a search box for any company or fund (`components/Search.tsx`,
  `GET /search`) that opens the company sheet, and four tabs (`?tab=`): Breaking news (the
  default; the newest stories about any company trading at least $50M a day, held or not, by
  sector with Tech first or All, `GET /news/breaking?sector=`), My news (your feed: Today, 3 or 7 days newest first, or Top this month,
  with the holding filter; `#news` lands here), Filings (`#filings` lands here) and What's popping
  (every company the investing subreddits talk about, moved off Home on 2026-12-20). The news
  cards are in `components/News.tsx`.
- **Portfolio** (`#portfolio`; `#holdings` and `#exposure` still work): the drill-down. Portfolio
  (by holding, or by company including swaps) → holding (stock, collateral, swaps owed, every
  company ranked) → filed evidence in a drawer. `#portfolio?open=ID` opens one holding (the company
  sheet links there). Its value is at the latest prices, the same as Home's
  (`/portfolio/exposure?prices=latest`); an "Earlier date" control beside it reads the past.
- **Settings** (`#settings`, the gear in the app bar; `#review` still lands on its review section): the Import page
  (paste `ticker,quantity[,value]` rows or an E*TRADE export; unresolved symbols are fixed inline;
  the follow-up runs show their progress), the review queue, and how the app is wired.

The "Why it moved" page (`#moved`) was removed at Cameron's request on 2026-12-19, with Home's
line about it; `#moved` now lands on Home. The attribution endpoints and
`python -m stockpad.attribution` are unchanged.

One frame for every page (Cameron 2026-12-21): the app bar and tape keep Home's width everywhere,
pages open on their content (no title or intro; each card's ⓘ, `components/InfoTip.tsx`, holds the
explanation), and every filter is the same pill toggle (`components/Segmented.tsx`) in a `.toolbar`
row. The nav is Home · Portfolio · Explore with Settings as a gear; Import shows in the app
bar only until there are holdings.

Wording is plain by default. `src/lib/labels.ts` is the one place the API's keys and flags become
sentences (effective number of companies → "spread across about 2 companies"), so the words can be reviewed together. Technical terms stay in the notes and drawers.

## Look
A DeFi-dashboard skin (2026-11-08): dark by default with a light/dark switch in the app bar (the
choice is stored in this browser), near-black navy surfaces with an electric-blue accent gradient,
gradient-edged cards, pill navigation in a sticky bar, and monospace
tabular numerals for money. It is a look only: nothing connects a wallet or moves money.
All colours are tokens at the top of `src/styles.css`. Gains and losses are a cyan and coral pair,
not green and red: green/red failed the colour-blind check (deutan delta E under 4), this pair
passes in both themes, and the sign is always in the text. No web fonts are loaded; the stacks
fall back to system fonts.

## Run
```
make api        # FastAPI on 127.0.0.1:8000 (needs Postgres up and .env loaded)
make frontend   # Vite on 127.0.0.1:5173; it proxies /api to the backend
```
Both bind to localhost only. The API has no login: put it behind Tailscale or an auth proxy before
exposing it anywhere (docs/architecture.md, "Security").

## Typed API client
`src/api/schema.d.ts` is generated from the backend's OpenAPI spec, so the types cannot drift:
```
cd frontend && npm run gen:api
```
(it runs `scripts/export_openapi.py`, which needs the Python environment and `.env` loaded; the
spec and generated types are committed so the app builds without a running backend.)

## Checks
`make frontend-check` runs the typecheck, the unit tests (`vitest`: the data layer, routing and the
wording) and a production build. There are no component tests; pages were checked in a browser
against real data (light, dark, phone width).

## Notes
- Money arrives as decimal strings; `src/lib/format.ts` is the one place they become numbers.
- Chart colours are the validated categorical palette (dataviz skill), one hue per holding by id,
  never cycled; beyond eight holdings the rest are grey. Colours live in `src/styles.css` as tokens
  for light and dark, re-validated against the skin's card surfaces (`#ffffff`, `#0b101b`). "Not looked through" is hatched as well as grey, and every chart has a table.
- A holding's bar: stock and collateral run left to right; what a fund owes on its swaps steps
  back underneath and lands on the 100% line (what you hold), so a fund with swaps (for now, TSLL)
  visibly runs past 100%. The twelve largest companies get their own segment and the rest fold
  into one; the ranked list below names every company (`src/lib/drill.ts`, unit-tested).
- The app asks the API for `top=1000` companies per fund so the drill-down is complete; the
  `/portfolio/exposure` cap was raised to match.
- The Import page sends the file's text as JSON (no multipart upload), stores it raw on the server
  and polls `GET /import/{id}` every 3 seconds while the follow-up runs are going.
- `STOCKPAD_API=http://127.0.0.1:8001 npm run dev` points the dev proxy at another backend.
