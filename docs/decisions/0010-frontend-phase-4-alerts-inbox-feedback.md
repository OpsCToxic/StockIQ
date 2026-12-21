# 0010 — Frontend, Phase 4: Alerts inbox, feedback and live updates

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
Phase 4 adds the `signal` table, the alerts service, Discord/Telegram and email adapters, and
feedback buttons (docs/roadmap.md). Alerts are tiered (Urgent push, Notable digest, FYI in-app),
and each one carries an exposure path, its triggering signals and source links
(docs/architecture.md, "Alerts service"). Feedback tunes the materiality weights, so the gate
("most rated useful") depends on feedback being easy to give.

Frontend questions:
1. Where you rate an alert: in the app, in the chat message, or both.
2. Whether the inbox updates live.
3. Where the alerts service gets its weights and thresholds from.

Constraint: ADR 0008 proposes the API is reachable only on the tailnet, so anything that needs a
public callback URL is out.

## Options
**Feedback capture**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. In-app only (useful / not useful / mute entity, on each alert) | One place, simple | Needs you to open the app, which is what Phase 4 is meant to stop | Small |
| B. Buttons on the Discord or Telegram message, plus in-app | Rate where you read it | Discord buttons need a bot; over the Gateway (outbound WebSocket) no public endpoint is needed, while HTTP interactions need a public URL ([Discord docs](https://docs.discord.com/developers/platform/interactions), [aiointeractions FAQ](https://aiointeractions.readthedocs.io/en/stable/faq.html)). Telegram inline buttons can use long polling | A long-lived bot worker |
| C. Signed links in the email digest | Works anywhere | A link has to be public to be clickable off-tailnet, or it just fails | — |

**Live inbox**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| D. `WS /stream` pushing new alerts and status changes | Real-time badge and inbox | Reconnect logic; the first stateful connection | Moderate |
| E. Poll `GET /alerts?since=` every 60 s while visible | Same pattern as the feed (ADR 0009) | Up to a minute behind; urgent alerts already push through chat | None |

## Decision
Proposed: **B** (Gateway-connected Discord bot or Telegram long polling, inside the delivery adapter,
plus the same three actions in-app) and **E** (polling). Build `WS /stream` when the workflow builder
(Phase 8) or a live price view needs it.

## Consequences
- `POST /alerts/{id}/feedback` is the only write path; the chat bot calls the same function, so
  feedback from either place lands in `alert.feedback` identically and is idempotent per alert.
- The inbox groups by tier, then time; each alert opens to its exposure path (reusing the Exposure
  drill-down links from ADR 0008), its triggering signals with their `n` and strength, and source links.
- Muting an entity or category writes a cooldown rule through `/rules`, not a frontend-only setting.
- Modules still never notify (invariant 3); the UI reads `alert` rows only.
- Revisit C if the API is ever exposed through an auth proxy (ADR 0008 option B).
