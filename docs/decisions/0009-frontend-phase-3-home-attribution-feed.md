# 0009 — Frontend, Phase 3: Home page (attribution and second-order feed)

- **Status:** Accepted (Cameron, 2026-11-08): B, D, F and H as recommended
- **Date:** 2026-11-08

## Context
Phase 3 ships the Home page: "why it moved" plus the second-order news feed (docs/roadmap.md).
Attribution splits the daily change into market, sector, factor and residual parts, rolled up with
look-through weights, and an LLM writes a 3-sentence explanation from the retrieved items, citing them
(docs/architecture.md, "Attribution"). The feed ranks news by
`impact = exposure_dollars × severity × novelty × source_credibility` and shows the exposure path
and a one-line "why this matters to you".

Frontend questions:
1. How to draw a decomposition that can have negative parts.
2. How to show LLM text so the reader can tell it apart from the numbers and check each claim.
3. How the feed updates (news polls every 5 minutes).
4. How pages fetch and cache data, now that there are several pages and shared queries.

## Options
**Attribution chart**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Waterfall (start value → each part → end), signed bars | Reads as "how we got from yesterday to today"; handles negatives | Takes more width; on a phone it needs to run vertically | SVG, small |
| B. Diverging horizontal bars, one per part, sorted | Compact; works at phone width; same bar style as the Exposure page | Doesn't show the running total | SVG, small |
| C. Stacked bar | Matches Exposure | Stacking breaks with mixed signs | — |

**LLM explanation display**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| D. Explanation in its own labelled block; each sentence ends with numbered citations that open the item (reusing `EvidenceDrawer`) | Grounding is checkable; keeps the evidence drawer as the one provenance pattern | Needs the API to return sentence-to-citation mapping | API shape |
| E. Plain paragraph with a source list underneath | Simple | Can't tell which claim rests on which source | — |

**Feed freshness**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| F. Poll `GET /feed?since=` every 5 min while the tab is visible | Matches the source cadence; no new infra | Up to 5 minutes behind | None |
| G. `WS /stream` now | Real-time | Builds the stream before Phase 4 has signals worth pushing | Build time |

**Data fetching**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| H. TanStack Query over the generated types | Caching, dedupe, refetch-on-focus, polling built in | A dependency | Small bundle |
| I. Keep hand-written `useEffect` fetches | No dependency | Each page re-implements cancellation, stale data and polling (as `App.tsx` already does) | Build time per page |

## Decision
Accepted: **B** (diverging bars, with the start→end totals as text above; waterfall later if wanted),
**D** (cited sentences), **F** (polling), **H** (TanStack Query).

## Consequences
- The attribution endpoint returns each part with value and share of the move, the residual, the
  loading window (252 days) and the as-of, plus `explanation: [{sentence, citations: [doc_id]}]`.
  If no item passes the relevance check, the UI says "no matching news found" instead of an
  explanation (honest-statistics invariant).
- LLM text is labelled as generated and never shown without citations; the cache key
  (document hash + prompt version) shows up in the drawer for debugging.
- Feed items show the exposure path (e.g. you → VOO → AAPL, 7.1%) and link to the summary and
  original URL only, never full article text (invariant 7).
- `?date=` lives in the URL, so a past day's attribution is linkable and point-in-time.
- Revisit G when Phase 4 needs push.

## Implementation notes (2026-11-08)
- **Explanations are read, not written, by the page.** `GET /portfolio/attribution` returns an
  explanation only if one is already cached; it never calls the LLM. A separate
  `POST /portfolio/attribution/explain?date=` writes one (and caches it), behind a "Write an
  explanation" button that says it calls Claude. This keeps an ordinary page view free.
- **Citations are numbered documents.** The model cites `[1]`, `[2]`... (filings and news in one
  list, no database ids in the prompt); the API splits the text into sentences, each with the
  numbers it cites, and returns the numbered documents. The drawer shows what is stored (form, items
  and time for a filing; headline, summary, publisher for news) and the link, never full text.
- **The company roll-up is shown too:** the companies the unexplained part came through (the
  look-through roll-up), which the original proposal did not mention.
- **A ten-minute snapshot.** Loading prices for every company inside the funds takes several
  seconds, so the API builds one snapshot and reuses it for ten minutes; the first request after
  that is slow (about 15 s).
- **"Why this matters to you"** is a fixed sentence (company, share of the portfolio, the holdings
  that reach it), not LLM text.
- **TanStack Query** pinned at `^5.59.0`.

