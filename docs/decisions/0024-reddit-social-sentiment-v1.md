# 0024 — Reddit social sentiment, first version: posts, attention against each company's own month, chips and a card on Home

- **Status:** Accepted (Cameron, 2026-12-19: Phase 7 sentiment now, out of phase; Reddit only;
  shown as a social card and chips on Home's holdings). The thresholds and subreddits below are
  defaults for Cameron to change. Supersedes ADR 0013's display proposal for now (no Entity page yet).
- **Date:** 2026-12-20

## Context
Phase 7 (docs/roadmap.md) adds social sentiment; Reddit comes from the Arctic Shift archive
(ADR 0004). Measured on 2026-12-19/20:

- Six investing subreddits (r/wallstreetbets, r/stocks, r/investing, r/StockMarket, r/options,
  r/pennystocks) carry about 290 posts a day (164 on r/wallstreetbets on 2026-12-15).
- Many r/wallstreetbets posts are removed by moderators (`removed_by_category: moderator`, text
  `[removed]`).
- Comment queries on r/wallstreetbets answer 422 "Timeout. Maybe slow down a bit"; comments are not
  reliably reachable.
- The archive ran about 2.5 days behind Reddit (newest post 2026-12-17 18:06 UTC on 2026-12-20).
  ADR 0004 expected minutes.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Posts only, daily attention against each company's own 30 days, FinBERT tone | Works with what the archive serves; honest about volume | No comments; daily, not hourly; days behind | Free |
| B. Posts and comments, hourly z-scores (the architecture's design) | Richer, faster | Comments time out; hourly counts would be mostly zero at this volume | Free |
| C. Wait for StockTwits or the official API | Live, cashtag-native | Access unverified (StockTwits) or declined (ADR 0004) | ? |

## Decision
A:

- **Ingest** (`connectors/arctic_shift`, `orchestration/social_worker.py`, Compose `social-worker`):
  posts from the six subreddits every 15 minutes, a cursor per subreddit, 35 days back on first
  start. Raw pages first; each kept post is a `document` (title, first 500 characters, link;
  invariant 7) plus a `social_post` row (migration 0025). Removed and deleted posts are not stored
  or counted. Known time as for news (ADR 0015): with the archive's lag nearly every post is
  `backfilled`, its creation time standing in.
- **Tagging** (`modules/sentiment/social.py`): the shared matcher, moved from `modules/news` to
  `entities/mentions.py` and `entities/tagging.py` so both modules can use it (invariant 3). Bare
  tickers count only with finance words in the post, never one on
  `entities/ambiguous_tickers.txt`, and not from a post that is mostly capitals. Only tags at 0.9 or
  more count; unsure ones in the exposure graph go to the review queue as `reddit`.
- **Tone:** FinBERT per post and company (ADR 0020's model), on the title and the excerpt sentences
  naming the company. Unverified, not a forecast.
- **Attention:** posts in the latest 24 hours of data against the company's own average over the
  30 days before (only whole days the archive covers), as a ratio and a z-score, with authors and
  counts. Nothing shown under 5 posts; tone greyed under 8 labelled posts (invariant 5).
- **Display:** `GET /portfolio/social` (companies from 0.1% of the portfolio). Home gets an "On
  Reddit" card (the most-discussed of your companies, their top posts) and a quiet line under each
  holding for the company it reaches that is discussed most. Both say where the data ends. Live
  over the shared stream (`event: social`).

## Consequences
- Whether Reddit attention or tone leads prices is not tested; the roadmap's lead/lag test comes
  later and must say "no measurable edge" where true.
- The Phase 7 gate (precision on social text at 90% or more on a labelled sample) has no sample
  yet. Bare tickers are the main risk; the ambiguous list will grow from what the review queue
  shows.
- Post scores are as first fetched, not refreshed after 36 hours, and later removals are not
  re-checked. Both are open.
- If the archive stays days behind, "On Reddit" describes the week, not the day; revisit the
  source (StockTwits, or the official API) if that matters.

## Update 2026-12-20: "What's popping" replaces the card and the chips (Cameron)
- Home's "On Reddit" card and the Reddit chips under holdings are gone. In their place, "What's
  popping" lists every company the six subreddits talk about, held or not, as one ranked list
  (`GET /social/trending?window=day|week`, up to 50 companies, 5+ posts each); the ones you reach
  are marked with your share and the holdings that reach them. `GET /portfolio/social` was
  removed.
- The card defaults to the latest week of data, because at about 150 posts a day only one company
  had 5+ posts in the latest 24 hours (14 over the week). A week is compared with the company's own
  average per week over the 30 days before, whole weeks only (4 at most); with less history it
  shows "New". The 24-hour view is unchanged.
- Each row opens to its subreddits, tone counts and top posts. "Rising" orders by the jump against
  the company's own usual, new ones first. The same thresholds apply (5 posts, tone from 8 labelled).

## Update 2026-12-20: more subreddits, a lower bar (Cameron)
- Only 14 companies had 5+ posts in a week: about 1,000 posts, 28% naming a company, and most
  companies named once or twice. Nine subreddits were added (r/ValueInvesting, r/dividends,
  r/smallstreetbets, r/swingtrading, r/investing_discussion, r/Daytrading, r/StocksAndTrading,
  r/wallstreetbetsELITE, r/SecurityAnalysis), each starting 35 days back from its own cursor.
  r/stockstobuytoday was left out as mostly stock promotion.
- A company is listed from 3 posts (`MIN_POSTS`); under 5 (`FEW_POSTS`) its row is greyed as too
  few to read much into (invariant 5). Tone still needs 8 labelled posts.
- "Yours" marks only the stocks you own directly; a company reached only through a fund keeps its
  share and path in the opened row but is not marked.
- Later the same day, "What's popping" moved from Home to a new Explore page (`#explore`, 25 rows
  before "Show all"), so Home stays about your own stocks, news and dates (Cameron).

## Update 2026-12-21: every post in the company sheet (Cameron)
- The company sheet's Buzz tab lists every post about the company in the latest week of data,
  newest first, 30 at a time (`GET /social/posts?company=&tone=&cursor=`; keyset paging on
  posting time, so posts arriving meanwhile never shift a later page), with an All / Positive /
  Negative / Neutral filter and the count of each. It showed only the three top-scored before.
- Ordered by time, not score: scores are as the archive first served them, minutes after posting,
  and are not re-read (still open, see Consequences), so ranking by them would mislead. The three
  top-scored stay as the preview on What's popping rows.
- Known-time read like the rest (`modules/sentiment/social.py` `company_posts`), point-in-time
  tested.

