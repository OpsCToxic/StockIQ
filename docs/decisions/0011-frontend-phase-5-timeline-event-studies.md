# 0011 — Frontend, Phase 5: Timeline and typical-trend cards

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
Phase 5 adds calendars, the event-study engine, portfolio event risk and a timeline UI
(docs/roadmap.md). The timeline lists `calendar_event` rows for holdings and fund constituents above
a weight cutoff; macro events apply to everything. Event studies give abnormal returns from day −10
to +10 with n, mean, median and IQR. Guardrails: show n and spread, grey out n < 8, never phrase
averages as predictions (docs/architecture.md, "Event timeline + typical trends"; invariant 5).
Earnings dates shift and have to be re-checked daily.

Frontend questions:
1. Layout: agenda list, calendar grid, or a time axis.
2. How a typical-trend card shows spread and small samples honestly.
3. Time zones and unconfirmed dates.

## Options
**Layout**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Agenda list grouped by day, each row with exposure % and an event-risk strip on top (5/10/30-day % of exposure) | Works on a phone; easy to scan; shows the exposure next to each event | Gaps between events aren't visible | Small |
| B. Month calendar grid | Familiar | Cramped on a phone; exposure is hard to show | Moderate |
| C. Horizontal time axis (swim lanes per holding) | Shows clustering | Doesn't fit a phone; needs zoom | Larger; possibly ECharts |

**Typical-trend card**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| D. Median line over a shaded IQR band, day −10..+10, with n and the date range in the title; n < 8 drawn greyed with "too few past events" | Spread is visible before the average; follows the guardrail | Some readers still read the line as a forecast | SVG, small |
| E. Bar of mean return only | Compact | Hides spread; looks like a prediction | — |

## Decision
Proposed: **A** and **D**.

## Consequences
- Card wording is fixed in one component: "In the n past [event]s since [year], the median move from
  day −1 to +1 was X (half fell between P25 and P75)." Never "expect", "will" or "likely".
- Unconfirmed dates show as "expected ~date" with a dashed marker; times display in US/Eastern
  (market time), labelled, whatever the browser time zone.
- The event-study endpoint returns `n`, `p25`, `median`, `p75`, `computed_at` and the sample window;
  the UI greys out n < 8 itself and doesn't rely on the API to filter (defence in depth).
- Past views of the timeline (`?as_of=`) only show events and studies known by then; covered by
  `tests/pit/` on the API side.
- Revisit C if the agenda gets too long to scan (many constituents above the cutoff).
