# 0017 — E*TRADE API connector: holdings from the API, one account per E*TRADE account

- **Status:** Accepted (Cameron, 2026-11-08): the read-only exception, B for accounts, command line
  first. Reopens [ADR 0002](0002-etrade-sign-on.md), which was superseded when the connector was dropped.
- **Date:** 2026-11-08

## Context
Holdings came from a file: the E*TRADE positions CSV (`connectors/etrade_csv`), downloaded and
imported by hand. Cameron now has a production E*TRADE API key and asked for the portfolio to load
from the API instead ("Data sources and ingestion" in docs/architecture.md).

Three things had to be settled before building it:

- **Invariant 7 says brokerage scopes are read-only.** E*TRADE has no read-only key. The key that
  reads positions can also place orders. ADR 0002 left this open and said Cameron must approve an
  exception.
- **Double counting.** The portfolio is the sum of every account's newest snapshot. The CSV import
  wrote one combined account, `All brokerage accounts`. If the API then writes its own accounts, the
  same money is counted twice. ADR 0002 said to settle this rule first.
- **Sign-on.** OAuth 1.0a with a browser step. An access token stops working at midnight US
  Eastern, and after two idle hours it must be renewed.

What E*TRADE's documentation says the API returns: the accounts list, each account's positions
(quantity, market value, total cost, security type, and tax lots with `lotsRequired=true`) and its
balance (cash and total account value). **No live response has been seen yet**: the parser and the
fixtures follow the documented shape, with made-up values.

## Options
**Read-only**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| Exception: the code only reads | Direct access with the key E*TRADE gives | The key itself can trade; safety rests on the code and on keeping the key private | Free |
| Do not build it | Invariant 7 stays whole | Holdings stay a manual download | Free |

**Accounts**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. One combined account | No schema change; the API writes a newer snapshot into the CSV's account | Loses per-account detail and lots | None |
| B. One row per E*TRADE account, the CSV account retired | Per-account positions and lots; accounts that close are handled | A migration, and every reader of "the portfolio" must skip retired accounts, point in time | Migration 0020; three readers changed |

**Where it runs**
| Option | Pros | Cons | Cost |
|---|---|---|---|
| Command line first | A verified live sync before a page is built on unconfirmed response shapes | No button in the app yet | None |
| Command line and Import page | One place to import | Two more endpoints and a page built before any live run | Frontend work |

## Decision
Cameron chose the exception, option B, and the command line first.

**The read-only exception (invariant 7).** `connectors/etrade/client.py` is the only code that may
use the E*TRADE key. It has no general request method: it can call the two sign-on endpoints, the
accounts list, a portfolio page and a balance, all GET. A unit test fails if any other E*TRADE
path, or the word for the trading endpoints, appears in the package. The key and secret stay in
`.env`; request and access tokens stay in memory and are never written to disk, the database or a
log. This is an exception for E*TRADE only. The brokerage aggregator question is unchanged.

**One source per broker.** An account written by an API sync carries `account.external_id`
(a hash of the account number, so a renamed account stays one row and the number is not stored in
the table). An account written by a file import has none. For one broker the two never both count:
- The first API sync retires the broker's file-import accounts (`account.retired_at`, a known
  time). Their history is kept.
- After that, a file import for that broker is refused with the reason.
- An account E*TRADE reports as closed is retired the same way. An account merely missing from the
  list is left alone, so a short response cannot drop money; the run warns about it.
- The run prints the retired account's last total beside the new accounts' total, because the
  API may not return everything the CSV covered. Replaying a sync fetched before a later file
  import is refused: the retirement is stamped with the fetch time and would discard that import.

**Point in time (invariant 2).** `retired_at` is when StockPad learned the account was replaced: the
sync's fetch time. Every reader counts an account at time `t` only if `retired_at` is null or later
than `t`, so a read as of a date before the first sync still shows the CSV portfolio. The rule
lives in one place, `graph/snapshots.py`, used by exposure, the holdings list and attribution. The
same security in two accounts is added up into one holding.

**Raw first (invariant 4).** One sync is one raw payload: a bundle of E*TRADE's response bodies as
text. It is stored before parsing, and a failed or dry-run sync keeps it, so
`python -m stockpad.connectors.etrade --replay` can import it later without a new sign-on. `as_of`
and `known_at` are both the fetch time.

**All or nothing.** The sync refuses, for every account at once: an account whose positions plus
cash differ from E*TRADE's own account value by more than the larger of $1 and 0.25% (the two
numbers come from calls moments apart); an option, bond or index position (importing one by its
ticker would count it as the company's stock); a symbol the resolver does not accept (queued for
review, as the CSV import does).

**Not chosen now:** storing the access token so a second sync the same day needs no sign-on (it
would be a secret at rest; `--replay` covers the case that matters), the sandbox (it returns canned
data), and an Import page button.

## Consequences
- New `connectors/etrade/` (client, connector, models, CLI, README) and migration 0020
  (`account.external_id`, `retired_at`, `retired_reason`). `lot` is filled for the first time.
- `graph/snapshots.py` replaces three copies of the newest-snapshot query; `graph/exposure.py`,
  `api/positions.py`, `modules/attribution/daily.py` and `lookthrough.py` read through it.
- The CSV import still works until the first API sync. After it, E*TRADE holdings come only from
  the API; going back to files would need a decision here. The plain-rows import (`manual` broker)
  is not affected.
- A sync needs a browser sign-on every time, so it cannot be scheduled unattended.
- Risk: a leaked key can trade. Keep `.env` private, and regenerate the key at E*TRADE if it leaks.
- Not verified against a live response. The first run should be `--dry-run`; real, anonymised
  responses then replace the made-up fixtures.
- The transactions endpoint was added as a fourth read endpoint by ADR 0028 (2026-12-20).
- Open: which cash figure matches the
  CSV's (`Totals.cashBalance` is used when present, the dry run prints which); options and bonds.

**Revisit if:** the daily sign-on proves impractical (an aggregator, still on hold), E*TRADE offers
read-only keys, or a broker other than E*TRADE is needed.
