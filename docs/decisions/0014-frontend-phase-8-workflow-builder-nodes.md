# 0014 — Frontend, Phase 8: Workflow-builder nodes and conditional event studies

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
Phase 8 exposes the modules as typed nodes in the trading platform and adds conditional event
studies (docs/roadmap.md). The nodes are Sources (Holdings, Entity Signals, News Feed, Calendar),
Transforms (Exposure Filter, Event Study, Sentiment Z-Score, Insider Cluster), Logic (Threshold,
AND/OR, Cooldown) and Sinks (Alert, Digest, Webhook), and they call the same API
(docs/architecture.md, "API, frontend, workflow builder"). ADR 0003 keeps the dashboard as a separate app;
the trading platform hosts the builder. Custom alert rules (e.g.
`insider_cluster_buy AND attention_z < 0 → urgent`) already exist as `/rules` CRUD from Phase 4.

Frontend questions:
1. How the trading platform learns what nodes exist and their input/output types.
2. Whether a rule built from nodes and a rule written in `/rules` are the same thing.
3. Where conditional event studies are shown.

## Options
**Node definitions**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. `GET /nodes` manifest: each node's id, inputs, outputs and params as JSON Schema, generated from the same Pydantic models as the endpoints | The trading platform needs no StockPad-specific code per node; types can't drift (same reason as the generated client in ADR 0003) | A manifest to version | Moderate |
| B. Hand-written node code in the trading platform per endpoint | No new endpoint | Drifts from the API; every module change needs a platform change | Ongoing |

**Rule storage**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| C. A node graph compiles to the `/rules` format; the alerts service runs only `/rules` | One rule engine; rules made either way behave the same | Node graphs must be expressible as rules | Small |
| D. A separate runtime for node graphs | More expressive | Two engines; breaks "alerts service is the only notifier" (invariant 3) | Large |

**Conditional event studies**: shown on the existing typical-trend card (ADR 0011) as a condition
picker ("all", "with insider buying", "with a sentiment spike"), and each split keeps its own n
and greys out on its own when n < 8.

## Decision
Proposed: **A** and **C**; conditioning lives on the existing card.

## Consequences
- Sink nodes (Alert, Digest, Webhook) only create rules; delivery still goes through the alerts
  service. A Webhook sink is a delivery adapter, not something a module calls.
- Node graphs that use Transform nodes that query by time must pass `as_of` through, so backtesting a
  rule in the builder is point-in-time.
- Conditioning cuts samples quickly; expect most splits to be greyed out at first, and the card says so
  instead of hiding the split.
- Revisit D only if rules regularly need more than `/rules` can express.
