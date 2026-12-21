---
description: Run the gate checks for a roadmap phase and report pass/fail with evidence
argument-hint: "<phase number>"
---
Run the gate for phase $ARGUMENTS as defined in docs/roadmap.md.

1. Run `make lint test` and `make gate PHASE=$ARGUMENTS`; capture results.
2. For gate criteria that need judgment or manual data (e.g. reconciliation to the real portfolio,
   spot-checking 20 attribution days, alert usefulness ratings), say exactly what Cameron needs to
   check or provide — don't mark them passed.
3. For phases touching analytics, ask the quant-reviewer subagent to review the phase's code.
4. Check docs/architecture.md against what the phase actually built:
   - tables in `migrations/versions/` vs "Core tables" (names and columns)
   - routes in `src/stockpad/api/` vs "API, frontend, workflow builder"
   - packages in `src/stockpad/connectors/` vs "Data sources and ingestion" (cadence, limits)
   - ADRs in `docs/decisions/` marked accepted vs the sections they change
   - module behaviour in `src/stockpad/modules/` vs "Analytics modules" and the resolver cascade
   List each mismatch with file evidence and the proposed edit. Don't edit architecture.md until
   Cameron approves; drift counts as "needs Cameron", and no drift counts as a pass.
5. Report: each criterion → pass / fail / needs Cameron, with evidence, including the
   architecture check. Only update roadmap.md status when every criterion passes.
