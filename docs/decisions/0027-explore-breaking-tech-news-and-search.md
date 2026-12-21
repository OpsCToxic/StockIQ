# 0027 — Explore: breaking tech news, a company search, and News folded into Explore

- **Status:** Accepted (Cameron, 2026-12-21: "lets make News about breaking news for any tech
  stocks", "merge News and Explore into one page for looking deeper into companies and funds", and
  the four choices below). Out of phase: market-wide news is not a v1 module; the personal feed
  ([architecture, News pipeline](../architecture.md#news-pipeline-and-second-order-feed)) is
  unchanged.
- **Date:** 2026-12-21

## Context
The app's feeds are about Cameron's money: the second-order feed ranks news by exposure, and since
2026-12-21 counts companies from 1% of the portfolio (0.1% inside one holding). Cameron also wants
to follow tech as a market, held or not, and one place to look into any company or fund. Two pages
did half of that each: News (his own feed and filings) and Explore (What's popping on Reddit).

What the data allows:
- Our tagger already matches companies in every article, held or not: about 2,600 companies and
  6,700 stories a week. A market-wide feed needs no new source.
- "Tech" needs an industry for every company. SEC industry (SIC) codes were stored only for the
  491 companies in the look-through; the other ~7,500 needed one fetch of SEC submissions (the
  existing `sec_sic` connector, ~5 requests a second).
- No Nasdaq-100 constituents are stored (QQQ's N-PORT filing is not loaded).
- Funds are almost never news subjects: in 30 days, 0 stories for TSLL, 1 for QQQI, and 150 vendor
  tags for VOO, mostly evergreen opinion pieces. So "news about a fund" means news about what it
  holds or the market it follows.

## Options
| Question | Options | Chosen |
|---|---|---|
| What counts as tech | A. SEC industry code plus a size floor · B. a hand-kept list · C. Nasdaq-100 from QQQ's filing | A |
| Where the personal history and filings go | A. Portfolio page · B. tabs on the merged page · C. Home card only | B |
| Name of the merged page | Explore · Markets · Discover | Explore |
| How to look deeper into one company or fund | A. a search box that opens the company sheet (ADR 0026) · B. a full company page (ADR 0012's Entity page) | A |

A (SIC plus size) is automatic and broad, but SIC is coarse: Tesla (motor vehicles), Amazon
(catalog retail) and Netflix (video rental) are not tech by it, and some odd codes are (radio and
TV equipment covers Qualcomm). B is quiet but needs upkeep and misses newcomers. C is big names
only, includes non-tech (PepsiCo, Costco) and lags about 60 days.

## Decision
- **Explore** (`#explore`) is one page: a search box for any company or fund, and four tabs:
  **Breaking tech** (the default), **My news**, **Filings** and **What's popping**. The nav is
  Home · Portfolio · Explore with Settings as a gear; `#news` and `#filings` land on their tabs.
  Home's news card is **My News Today**, linking to My news.
- **Breaking tech** (`GET /news/breaking?since=&limit=&cursor=`, `modules/news/breaking.py`): the
  newest stories, one per event as it first broke, about companies whose SEC industry is
  computers (3570–3579), communications equipment (3661–3669), electronic components and
  semiconductors (3670–3679), computer wholesale (5045) or software and data services (7370–7379),
  and which traded at least $50M a day on average over the last 30 days. Opinion pieces and
  law-firm solicitations are left out. Accepted tags only (confidence 0.9, relevance 0.5). Paged
  by a cursor that pins the first page's window, as `/feed`. A story about a company you reach
  says how much of your portfolio it is and through which holding.
- **Industry codes for every company:** `python -m stockpad.connectors.sec_sic --all` fetches the
  ones not classified yet, in batches that each commit. Raw payloads are stored first; edges are
  known from the fetch time, never backdated.
- **Search** (`GET /search?q=`): an exact ticker first, then tickers that start with it, then
  names that contain it, then fuzzy names; the most traded first among equals. "Yours" marks what
  you hold yourself (a stock or a fund), as What's popping does, not companies only inside a fund.
- While building it, Rosen Law Firm's "Encourages … Investors to Secure Counsel" mailings turned
  out to be typed as litigation (severity 0.7). The solicitation rule now matches "to secure
  counsel", and the 2,892 stored ones were re-typed with the same rule.

## Consequences
- Code: `modules/news/breaking.py`, `api/breaking.py` (both endpoints), `sec_sic --all`;
  frontend `Explore.tsx` (tabs and search), `News.tsx` (the three news cards), `Search.tsx`;
  the `news` page is gone from the router (aliases keep old links).
- Data: about 7,500 more IN_SECTOR edges with evidence and raw SEC submissions in MinIO. Industry
  codes are refreshed only when the command is rerun; a company's change of industry is caught
  then.
- Point-in-time: the industry, the prices behind the size floor and the articles are read as
  known by the request time. Industry codes fetched on 2026-12-21 are known from then, so an
  earlier date sees fewer tech companies; this feed is for reading now, not for back-tests.
- Quality: keyword event typing misses many opinion pieces ("Nvidia Stock Is on Track to Do
  Something…" is typed guidance), so Breaking tech still carries some commentary. The parking
  lot's "news trust by source and type" would fix it; revisit if commentary dominates.
- The first request after the API starts waits for the portfolio snapshot (about 12 s), as the
  other news endpoints do.
- Revisit the size floor or the code list if the feed is too thin or too noisy, or if a better
  classification (GICS, or the Nasdaq-100) becomes available for free.

## Update 2026-12-21: every sector, filtered by sector
Cameron, the same day: "Can we make breaking news and be able to filter by industry?" Breaking
news now covers every company above the size floor, and `GET /news/breaking?sector=` filters it
to one sector; without `sector` it shows all. Explore opens on Tech, as before, with All and the
other sectors one tap away (`#explore?sector=healthcare`); the tab is "Breaking news".

SIC's ~400 industry codes are grouped by hand into ten familiar sectors plus Other
(`SECTORS` in `modules/news/breaking.py`, first match wins): Tech (the codes above), Healthcare
(drugs, medical devices, health services, biological research), Communication & media (publishing,
telecom and broadcasting, film and video), Real estate (real estate, REITs), Financials (banks,
brokers, insurers, investment offices), Energy (coal, oil and gas, refining, pipelines),
Utilities, Consumer (food, drink, apparel, cars, retail, hotels, leisure), Materials (mining,
lumber, paper, chemicals, metals) and Industrials (construction, machinery, electrical equipment,
aerospace, transport, engineering services). It is a rough GICS look-alike, not GICS: Tesla and
Amazon land in Consumer, Netflix in Communication & media, Qualcomm (radio and TV equipment) in
Tech. A unit test pins the familiar cases. The response lists the sectors, so the filter and the
grouping cannot drift apart; the sector is part of the cursor.

## Update 2026-12-21: one scroll of cards, and the market's winners and losers (Cameron)
- Explore is one page of cards instead of four tabs: the search, then Top winners beside Top
  losers, Breaking news beside What's popping, My news beside Filings (one column on narrow
  screens). The long lists scroll inside their cards. Buttons at the top scroll to a card;
  `?tab=mine` and the old `#news` and `#filings` scroll to theirs.
- Each card's filters live in the URL under their own names so the cards cannot collide on one
  page: Breaking uses `bwindow` and `sector`, My news `window` and `holding`, Filings `fwindow`,
  `form`, `company` and the same `holding` as My news. A card changing its filter keeps the
  others' (`lib/route.ts` `exploreHash`).
- Winners and losers (`GET /market/movers`, `api/movers.py`): the biggest moves between the two
  newest daily closes known, across every US company, not only yours (Cameron chose the whole
  market). Left out: funds and other exchange-traded products, commodity and volatility pools
  (SIC 6221), stocks that closed under $5 the day before, and stocks that traded under $50
  million that day; one ticker per company, the one that traded most. A split known by then is
  applied to the earlier close. Each mover carries the newest story about it since the previous
  close, which may not be why it moved. Daily closes, so the cards name the session; not live.
  Read by known time and point-in-time tested (`tests/pit/test_movers_pit.py`). Display only.
- The same day: a Day / Week / Month choice for both cards (`window=`, `#explore?mwindow=`). A
  week is the newest session against the one 5 sessions earlier, a month 21, counted in stored
  sessions; with too few stored nothing is ranked. Every split in between is applied. The price
  floor is on the earlier close and the volume floor on the newest day.
- Not built, noted as ideas: unusual volume, 52-week highs and lows, a sector heatmap, movers
  inside your own funds.

