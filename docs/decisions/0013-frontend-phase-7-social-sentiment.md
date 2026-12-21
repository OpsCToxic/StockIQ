# 0013 — Frontend, Phase 7: Social sentiment views

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
Phase 7 adds Reddit (Arctic Shift, ADR 0004), StockTwits and Hacker News, with attention z-scores,
a tone classifier, quality weighting and a divergence detector (docs/roadmap.md). Attention and tone
are tracked separately; attention is mentions and unique authors per hour as a z-score against the
entity's own 30-day baseline (docs/architecture.md, "Social sentiment"). Terms: Reddit content is
personal and non-commercial; Arctic Shift states no terms; removals must be honoured.

Frontend questions:
1. One combined "sentiment" chart, or attention and tone shown separately.
2. How much post text to show.
3. Whether hourly series still fit plain SVG.

## Options
**Charts**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Two aligned small charts on the Entity page: attention z (bars, ±2 band marked) above tone (bull ratio line with sample-size shading); divergence markers shared across both | Matches the architecture's separation; a spike with no tone change is visible | Two charts to read | SVG |
| B. One combined score | Simple | Mixes volume with direction; hides low-sample tone | — |

**Post display**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| C. Show title/first ~200 chars, author age/karma flags, score, and a link; drop items the source has removed | Enough context; respects removals and the "links not content" spirit of invariant 7 | Need to click through for the full post | None |
| D. Full post bodies | Self-contained | Stores and redisplays content; harder to honour removals | — |

**Rendering**: 30 days × 24 hours = 720 points per series is fine in SVG; no chart library needed.

## Decision
Proposed: **A** and **C**, staying on plain SVG.

## Consequences
- Tone is greyed out when an hour has too few unique authors (threshold set with the classifier),
  the same idea as n < 8 for event studies.
- The lead/lag verdict per entity sits above the charts, saying "no measurable edge" where true.
- Bare-word ticker matches (invariant 6) are shown with their match reason on hover, so false
  positives are easy to spot and send to the review page (ADR 0008).
- Revisit the chart library if multi-entity overlays or zooming over long history are needed.
