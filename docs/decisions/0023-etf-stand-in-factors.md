# 0023 — ETF stand-in factor returns for the days the factor library has not published

- **Status:** Accepted (Cameron, 2026-12-19: "lets do these now" for the ETF stand-ins; the ETF
  pairs below are measured defaults for Cameron to change)
- **Date:** 2026-12-19

## Context
Daily attribution splits each holding's return into market, size, value and momentum using the
Kenneth French factors (docs/architecture.md, "Attribution"). The library publishes about a month
late: on 2026-12-19 its newest day was 2026-10-30, so the 34 trading days since could not be split
at all, and the Phase 3 spot check could not cover recent days.

Candidate stand-ins were measured on the 493 days where both ETF prices and published factors exist
(2024-11-12 to 2026-10-30). Held-out R2 is over the last 60 days, fitted on the rest:

| Factor | Candidates (held-out R2) | Chosen |
|---|---|---|
| Mkt-RF | VTI - RF 0.99, SPY - RF 0.98 | VTI - RF |
| SMB | IWM - SPY 0.78, IJR - SPY 0.67, small minus large style 0.76 | IWM - SPY |
| HML | VTV - VUG 0.57, IVE - IVW 0.45, IWD - IWF 0.36, average of large and small value-growth 0.46 | VTV - VUG |
| MOM | MTUM - VTI 0.46, MTUM - SPY 0.44 | MTUM - VTI |

RF barely moves (0.02% a day), so it is carried forward.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Wait for the library | Exact factors | The newest month or two is never explained | Free |
| B. Re-estimate everything on ETF factors | One consistent model | Throws away the published factors; weaker value and momentum everywhere | Free |
| C. Stand-ins only for unpublished days, each calibrated on the published factor (factor = a + b * spread over the last 252 days known by `as_of`); betas still fitted on published days only | Recent days split; published days unchanged; quality measured and shown | Value and momentum stand-ins are rough | Free |

## Decision
C (`modules/attribution/standin.py`):

- Stand-ins exist only for trading days after the newest published day (the calendar is SPY's
  bars); a published day always keeps its published value.
- Each factor's calibration carries n, in-sample R2 and the residual standard deviation. A day
  needs all four stand-ins; a day an ETF has no price for stays in the calendar and cannot be
  attributed, so the next day never becomes a two-day return.
- Betas are fitted on published days only (`daily.beta_history`, `AttributionData.published`), in
  both the portfolio and the look-through attribution.
- A stand-in day is flagged `estimated` and carries `factor_sd`: one standard deviation, in
  dollars, of the factor parts' error (each stand-in's residual s.d. times the portfolio's dollar
  beta to it, factors taken as independent). The CLI, the API (`estimated_factors`, `stand_ins`,
  `factor_sd`) and the explanation prompt all say so.
- Point in time (invariant 2): ETF bars, dividends, splits and published factors are all read by
  known time; tested in `tests/pit/test_standin_pit.py`.

Reviewed by the quant reviewer on 2026-12-19: no look-ahead, no path for a stand-in into a beta.
Its three fixes (missing ETF days, flagging stand-in days downstream, reporting a spread) are in.

## Consequences
- On 2026-12-18 the split is market +$755, size +$33, value +$36, momentum -$30, specific +$345,
  each part uncertain by about $64: usable, and honest about it.
- Stand-in days still rank among the "days the factors explain least"; they are marked, not
  separated. Separate them if they crowd out published days.
- `load_factors` keeps only days with all five series, so if one French file lagged the others,
  its published days would be replaced by stand-ins too. The two files are fetched together, so
  this has not happened.
- Revisit the ETF pairs if a calibration's R2 falls, or if a better value or momentum proxy is
  found.
