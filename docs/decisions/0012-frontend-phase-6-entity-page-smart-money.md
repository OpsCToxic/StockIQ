# 0012 — Frontend, Phase 6: Entity page and smart-money signals

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
Phase 6 adds Form 4, 13F, short interest and congressional disclosures, with cluster logic
(docs/roadmap.md). The architecture lists an Entity page (`GET /entities/{id}`) but no phase builds
it; smart money is the first module whose output is per company, not per portfolio, so the page
is needed here. Known facts about the data:
- Form 4 lands ~2 business days after the trade; open-market buys (code P) are separate from sells,
  exercises and 10b5-1 trades; a cluster is 3+ insiders within 30 days.
- 13F is quarterly, ≤45 days after quarter end, long US equity only.
- Congressional amounts are ranges, disclosed up to ~45 days late, and returns are measured from
  the **disclosure date** (docs/architecture.md, "Smart-money signals").
- The gate records lead/lag per signal type; where there's no edge the UI must say "no measurable
  edge" (invariant 5).

Frontend questions:
1. What the Entity page is built around.
2. How to show two dates (trade vs disclosed) without suggesting you could have acted on the trade date.
3. How to show amount ranges.

## Options
**Page structure**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. One Entity page: header with your exposure (direct + through which funds, reusing Exposure components), then sections per signal type, each with its lead/lag verdict | One place per company; every later module (sentiment, timeline) adds a section | Long page | Moderate |
| B. A separate Smart Money page per signal type, across all holdings | Easy to compare across companies | Doesn't answer "what's going on with X" | Moderate |

**Dates**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| C. Plot on the disclosure date; trade date as secondary text ("traded Oct 2, disclosed Nov 14") | Matches what was knowable (point-in-time) | Markers land later than the trade | None |
| D. Plot on the trade date | Familiar from news sites | Implies look-ahead | — |

**Ranges**: draw congressional amounts as range bars ($15k–$50k), never as midpoints.

## Decision
Proposed: **A** (plus a compact cross-holding "recent clusters" list on Home) and **C**, with ranges
shown as ranges.

## Consequences
- The Entity page becomes the shared page for later phases (Phase 7 adds sentiment, Phase 5's events
  link here). It's routed at `/entity/:id` (ADR 0008).
- Each signal section shows its lead/lag result with n and spread, or "no measurable edge" when
  that's the finding. No buy/sell language (non-goal: reallocation suggestions).
- 13F sections show the quarter and filing lag next to the data ("as of Jun 30, filed Aug 14").
- The 13F manager watchlist is still an open question for Cameron; the UI shows all holders until it's
  decided.
- Revisit B if cross-company comparison turns out to be what's used most.
