# 0016 — Frontend simplification for other users: Home, navigation, import page

- **Status:** Accepted (Cameron, 2026-11-08): A, D, F, H under K, as proposed
- **Date:** 2026-11-08

## Context
Cameron asked how to simplify the UI so people other than him could get value from it: Home should
show their portfolio, recent events and news about their holdings. Today the app is built for the
person who built the pipeline.

What a newcomer sees (`frontend/src/App.tsx`, `frontend/src/components/Home.tsx`):
- **Home leads with the hardest thing.** The first block is a factor attribution for a day about a
  month old (factor returns lag, so `newest_explainable_day` is stale), preceded by three caveats
  about pro forma holdings, factor lag and 252-day windows. The feed, the most readable part, is
  at the bottom. The portfolio value appears only on the Exposure page.
- **No holdings list anywhere.** The Exposure drill-down shows holdings as bar segments; there is
  no table of "what you own, what it is worth, how it moved today".
- **Internal tools in the main nav.** Review (the entity-resolution queue) sits next to Home. The
  "Write an explanation" button says it calls Claude.
- **Vocabulary.** Herfindahl, effective companies, R², pro forma, loadings, economic basis, swap
  notional, `known_at`, cache key are all on default views.
- **No way in.** Holdings arrive only through `python -m stockpad.connectors.etrade_csv PATH`
  (E*TRADE layout only), after `make up`, `make migrate`, the SEC ticker seed, and then N-PORT,
  prices and filings runs for the tickers. Every page assumes data exists; there are no empty states.

Constraints from the architecture and roadmap:
- Multi-user SaaS is a v1 non-goal (AGENTS.md, docs/architecture.md "Overview"). The API has no
  login and binds to 127.0.0.1; ADR 0008 proposes Tailscale for access.
- Honest statistics (invariant 5): caveats may move, not disappear. Terms (invariant 7): the Massive
  free plan and Arctic Shift are for personal, non-commercial use, so a shared public instance would
  need different licences. LLM cost control (invariant 8): explanations are cached per prompt, so a
  second reader of the same day is free, but a second portfolio is not.
- Phase 5 (calendar) and Phase 6 (Entity page, ADR 0012) are not built, so "recent events" can only
  be news and filings today.
- The `account` table already keys holdings by account, so one database can hold several people's
  portfolios; the API has no portfolio parameter.

## Options
**Home page**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Portfolio first: value and today's change, holdings table (value, share, today's move, look-through note), what stands out (existing flags as sentences), news feed, "coming up" placeholder, and one sentence linking to a separate "Why it moved" page | Answers "how am I doing, what should I look at" with data that is fresh daily (prices); the stale attribution stops being the first impression | A new `GET /portfolio/holdings` endpoint (or a slimmer exposure response); a fourth page | Medium |
| B. Keep the layout, reorder: feed first, attribution last, caveats collapsed | Smallest change | Still no holdings list or value on Home; still one page doing two jobs | Small |
| C. Status quo | None | Home is unreadable without the project context | None |

**Vocabulary and caveats**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| D. Plain-language pass: rename default-view labels ("You are spread across about 2 companies" for effective companies; "how well the market explains it" for R²; "as if you held today's positions" for pro forma); collapse the per-section caveats into one "About these numbers" block per page; keep technical fields in drawers and `<details>` | Honest statistics kept, one click away instead of above the chart | Two names for one thing (UI label, API key); must not soften "no measurable edge" wording | Small |
| E. Glossary tooltips on the existing terms | No renaming | Readers still meet the term first | Small |

**Navigation**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| F. Home · Holdings (today's Exposure) · News · Why it moved; later Timeline, Alerts. Review, import and connector status move under a Settings page | Main nav is only things a reader looks at; internal tools still reachable | Review loses a top-level link (Cameron uses it today) | Small; `route.ts` page list |
| G. Keep Home · Exposure · Review | Nothing changes | Internal tool stays in a reader's face | None |

**Getting holdings in**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| H. Import page: upload a brokerage CSV (E*TRADE parser first, generic `ticker,quantity[,cost]` second) or paste rows; the API runs the existing connector (raw first, same safety checks, unmatched symbols shown inline with a search box backed by `GET /review/search`), then shows pipeline progress (fund constituents, prices, filings) per ticker | The one change that lets anyone else use the app; reuses `EtradeCsvConnector` and the review search that already exist; honours raw-first | A multipart upload endpoint and a background job; the API's third write; the pipeline runs (N-PORT per fund, filings per company) need a job runner, which is Dagster's role and is not wired | Large |
| I. Documented CLI setup only (README with the six commands) | No code | Nobody but a developer gets past it | Small |
| J. Brokerage aggregator (SnapTrade / Plaid) | No files to download | Paid per connection; on hold since 2026-11-02 (roadmap Phase 0) | Paid |

**Who the other users are**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| K. Single-tenant: each person runs their own copy (Docker Compose), with their own API keys. Needs only A, D, F, H | Keeps the SaaS non-goal, the personal-use licences, and no-login access over Tailscale | Setup burden per person; no shared Postgres or price cache | Docs and an install script |
| L. One instance, several portfolios: login, per-account API parameter, per-user LLM budget, licences reviewed | One deployment; shared prices and fund data | Changes the v1 non-goal, ADR 0008's access decision, and the terms posture (Massive free plan is personal use); auth code | Large; an ADR of its own |

## Decision
Proposed: **A**, **D**, **F**, **H**, under **K** (single-tenant). Reasoning: A, D and F make the app
readable for anyone, including Cameron, at small cost and without touching the pipeline. H is the
only option that lets a second person start at all, and it reuses connectors that exist. K keeps
the roadmap's non-goal and the licences intact; L is a separate decision with its own ADR if
Cameron wants it. Empty states on every page ("Import your holdings to start") are part of A and H.

## Consequences
- **API.** `GET /portfolio/holdings` (per holding: name, ticker, value, share, today's change from
  the newest two `price_bar` closes, biggest look-through company); `POST /import/holdings`
  (multipart CSV or pasted rows, raw stored first, returns the import's document id and unmatched
  symbols); `GET /import/{id}` for progress. The import is the API's third write after review and
  explain and keeps the connector's all-or-nothing transaction.
- **Pipeline runs after import** (N-PORT for new funds, prices if a ticker has none, filings for new
  companies) need a job runner. Either wire the Dagster definitions in `orchestration/` to a
  `holdings.imported` trigger, or run the connectors in a background task in the API process for
  the PoC and note the debt. This is the part of H that costs the most.
- **Frontend.** Pages become home, holdings, news, moved, settings in `route.ts`; Review and Import
  live under settings. Home's attribution block shrinks to one sentence and a link. Default labels
  are renamed; technical fields stay in drawers. The caveat text moves into one `<details>` per page
  and is not removed (invariant 5).
- **Vocabulary mapping** goes in a single `frontend/src/lib/labels.ts` so the API keys stay as
  they are and the UI words can be reviewed in one place.
- **Not changed.** No login, localhost binding, personal-use licences, the LLM-call button (it
  moves to the "Why it moved" page). Timeline and Entity pages stay in Phases 5 and 6; Home shows a
  "Coming up" placeholder only if it says the feature is not built yet.
- **Revisit** if Cameron chooses L, or when Phase 4 alerts give Home a natural "what happened
  since you last looked" block, which would replace the "what stands out" flags.
- **Phase note.** This work is out of the current phase (2, with 3 in progress); it is parked in
  docs/roadmap.md until Cameron schedules it.

## Implementation notes (2026-11-08)
- **JSON, not multipart.** The page reads the file in the browser and posts its text as JSON
  (`python-multipart` was not a dependency, and JSON keeps the same-origin posture the other
  writes rely on). The API still stores the bytes raw first (invariant 4).
- **One shared writer.** `connectors/snapshot.py` does the resolver step and the holdings upsert
  for both `etrade_csv` (which now also accepts bytes) and the new `positions_csv`. A row without a
  value is priced at the newest stored close; with no close the import is refused and says so.
- **Savepoint, not two transactions.** The import runs inside a savepoint of the request's
  transaction; on an unresolved symbol it rolls back to the savepoint and queues the symbol in the
  same request, so tests can roll everything back and the CLI behaviour is unchanged.
- **Holdings endpoint.** `GET /portfolio/holdings` reuses `look_through` and `concentration`; the
  day's change is the sum over holdings priced on the newest close date, and the holdings without a
  price that day are named, not guessed. Value stays the broker's figure from the snapshot.
- **Runner.** `api/pipeline.py`: one daemon thread, a queue, in-memory progress; a step whose
  connector refuses to start (no key, no SEC user agent) is `skipped` with the reason. Ran end to
  end on the real database: funds, prices and filings were already current, 7,390 corporate actions
  seen, 18 companies classified. Parked: move to Dagster.
- **Wording.** `frontend/src/lib/labels.ts` (unit-tested) holds every default-view sentence; the
  API keys and labels are unchanged. The attribution's "Unexplained by the factors" reads
  "Specific to your companies (not the market)" on the page.
- **Routes.** `#exposure` and `#review` still work (`holdings` and `settings?section=review`).
- **Price paid (Cameron, 2026-11-08).** Home's table and the Holdings page show the price paid per
  share, the shares held and the gain since purchase, from the broker's total cost in the
  snapshot (`api/positions.py`, shared by both endpoints). Rows imported without a cost show no
  figure rather than a guess. Dividends received are not part of the gain.
