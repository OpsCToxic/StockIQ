# 0008 — Frontend, Phase 2: access, app shell, and the review queue page

- **Status:** Proposed (Cameron decides)
- **Date:** 2026-11-08

## Context
ADR 0003 settled React + TypeScript as a separate app in `frontend/`. The Exposure page has shipped
(`frontend/src/App.tsx`): one page, no router, view state held in `useState`, data fetched with a
hand-written `get()` in `src/api/client.ts`, charts in plain SVG. Phase 2 still has one open frontend
item, "Review queue page in the UI" (docs/roadmap.md), and it raises three questions the first page
did not:

1. **Access.** The API returns real holdings and has no login. It binds to 127.0.0.1, and the
   parking lot says to put Tailscale or an auth proxy in front of it "before any frontend ships".
   The frontend has shipped, but only on localhost. docs/architecture.md ("Security, compliance,
   cost") says to expose it only over Tailscale or behind an auth proxy.
2. **App shell.** A second page needs navigation and URLs you can bookmark. Later phases add
   Home, Timeline, Entity and Alerts (docs/architecture.md, "API, frontend, workflow builder").
3. **First write endpoint.** A review decision writes `entity_alias` rows (`source = 'review'`)
   and updates `review_queue`. Until now the API has been read-only.

There is also a wording conflict: ADR 0003 says "ECharts or D3", while the architecture and
the frontend README say plain SVG.

## Options
**Access**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Tailscale tailnet only; API and Vite/static stay on the host's tailnet address | No login code; device-level auth; works from a phone | Every device needs the Tailscale client | Free Personal plan: 6 users, unlimited user devices since the April 2026 change ([activepieces](https://www.activepieces.com/blog/tailscale-pricing-plans-costs-and-features-2026), [usagepricing](https://www.usagepricing.com/blueprint/tailscale)); personal, non-commercial use only, which fits the operating constraint |
| B. Auth proxy (oauth2-proxy / Caddy + forward auth) on a public host | Works from any browser | Public attack surface; another service to patch | Free software; a domain + TLS |
| C. Login inside FastAPI (sessions/JWT) | Self-contained | Writing auth code for one user; easy to get wrong | Build time |

**App shell / routing**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| D. React Router (data router) | Standard; nested layouts; URL holds view state (`/exposure/holding/12`) | A dependency and its upgrade churn | Small bundle |
| E. Hand-rolled hash router (`#/review`) | No dependency; enough for about 6 pages | Re-implements params, back/forward and focus handling | Build time |
| F. Stay single-page, tabs in state | Nothing to add | No deep links; breaks once Alerts links to a specific item | None |

**Writes**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| G. `POST /review/{id}/decision` that runs the same function the CLI (`python -m stockpad.entities.review`) runs | One code path; CLI and UI cannot drift | Needs CSRF protection once it's reachable beyond localhost | Small |
| H. Separate UI-only write path | — | Two ways to write aliases, breaks "curated" semantics | — |

## Decision
Proposed: **A** (Tailscale), **D** (React Router), **G** (shared decision function). Charts stay
plain SVG; amend ADR 0003 so it says the same as the architecture (bring in ECharts/D3 only when a
chart needs zoom, brushing or more than a few thousand points).

## Consequences
- Tailscale closes the parking-lot item "Auth in front of the API". `make api` and `make frontend`
  keep binding to 127.0.0.1 by default; a documented opt-in binds to the tailnet address.
- Write endpoints require a same-origin check (the Vite proxy already serves everything as one origin)
  and are idempotent per `review_queue` row.
- The existing drill-down view state (`View` in `App.tsx`) moves into the URL, so a holding or
  company can be linked to from alerts later.
- The review page shows the mention, the candidates with confidence and method, and the source line;
  accept / pick another / reject. Provisional matches (ADR 0007) link here.
- Revisit if StockPad becomes multi-user (then C, with real accounts).
