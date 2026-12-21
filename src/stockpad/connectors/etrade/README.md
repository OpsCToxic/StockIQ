# etrade

Holdings straight from the E*TRADE API: every open account's positions, tax lots and cash
(ADR 0017), and its transactions (ADR 0028). Replaces the CSV download for E*TRADE.

**Not yet run against the live API.** The parser follows E*TRADE's documented response shapes. Do
the first run with `--dry-run` and check its numbers against the E*TRADE site.

- **Run:**
  - `python -m stockpad.connectors.etrade --dry-run`: sign in, fetch, keep the raw responses, print
    what would be imported. Writes no holdings.
  - `python -m stockpad.connectors.etrade --replay`: import the newest stored sync without signing in
    (after a dry run, or after a failed import has been fixed).
  - `python -m stockpad.connectors.etrade`: sign in, fetch and import in one go.

  Needs Postgres, MinIO, the entity seed and migration 0020.
- **Key:** `ETRADE_PRODUCTION_CONSUMER_KEY` and `ETRADE_PRODUCTION_CONSUMER_SECRET` in `.env`. The
  sandbox is not supported; it returns canned data.
- **The key can trade.** E*TRADE has no read-only key (an approved exception to invariant 7).
  `client.py` can only call the endpoints below, all GET, and a unit test fails if another path
  appears in this package. Never add an endpoint here without a new ADR.
- **Endpoints:** `/oauth/request_token`, `/oauth/access_token`, `/v1/accounts/list`,
  `/v1/accounts/{key}/portfolio` (`totalsRequired`, `lotsRequired`, paged by `nextPageNo`),
  `/v1/accounts/{key}/balance` (`realTimeNAV`), `/v1/accounts/{key}/transactions` (ADR 0028;
  `startDate`/`endDate` as MMDDYYYY, 50 a page, paged by `marker`, 204 when empty). Its
  `moreTransactions` says false on a full page with more behind it, so a full page is always
  followed by another request. Limit: 2
  requests per second.
- **Sign-on:** OAuth 1.0a. The command opens the E*TRADE page; you sign in, accept and type the
  code back. The request token lasts 5 minutes. The access token stops at midnight US Eastern and
  is kept in memory only, so every sync starts with a sign-on.
- **Raw first:** one sync is one JSON bundle of the response bodies as text, stored at
  `raw/etrade/yyyy/mm/dd/<time>-<hash>.json` before parsing. It contains your account numbers.
- **Point-in-time:** `as_of` and `known_at` are both the time StockPad asked. A replay keeps the
  original time.
- **Accounts:** one `account` row per E*TRADE account, named `<description> ...<last four>`, keyed
  on a hash of the account number (`external_id`). The same security in two accounts shows as one
  holding everywhere.
- **No double counting:** the first import retires the CSV import's account (`retired_at`; history
  kept, and reads as of an earlier time still use it). After that the E*TRADE CSV import is
  refused. An account E*TRADE reports as closed is retired too.
- **Hand-over check:** the run prints the CSV account's last total next to the new accounts'
  total. A gap larger than the market moved means the API did not return an account the CSV
  covered, and that money would stop being counted. An account E*TRADE simply leaves out of its
  list (not closed) keeps counting from its last snapshot, with a warning. Replaying a sync that
  is older than a later file import is refused.
- **Safety checks (nothing is written for any account):** positions plus cash differ from
  E*TRADE's own account value by more than the larger of $1 and 0.25%; an option, bond or index
  position; a symbol the resolver does not accept (queued for review; accept it, then `--replay`).
- **Cash:** the portfolio response's `Totals.cashBalance` when present, otherwise the balance's
  `Computed.cashBalance`. The run prints which. Unconfirmed against the site's cash figure.
- **Cost basis:** E*TRADE's `totalCost` per position and per lot.
- **Lots:** stored in `lot` (lot id, acquired date, remaining quantity, cost). A lot without an
  acquisition date is counted in the output and not stored. Nothing reads lots yet.
- **Idempotent:** the document key is the fetch time plus a content hash; rows upsert on account,
  security and `as_of`. A replay changes nothing.
- **After an import:** new symbols need the follow-up runs (fund holdings, prices, industry codes,
  filing lists): Settings > Import > run again, or each connector's command. The API process
  caches the attribution snapshot, so restart it to see the new holdings there.
- **Transactions (ADR 0028):** from 1 January of last year to today (US Eastern), in the same
  bundle (version 2; version 1 bundles replay without them). Stored as sent in
  `account_transaction`, keyed on the account and `transactionId`; what each one counts as is
  decided when read (`api/year.py`). A call E*TRADE refuses, or a list cut off at 100 pages, is
  recorded in `transaction_sync` and printed; the holdings still import. Versioned like edges: a
  transaction E*TRADE corrects gets a second row with the later sync's `known_at`, and a sync that
  sees nothing new adds nothing. The run prints each account's
  transaction types: E*TRADE does not document them, so check them against `classify`.
- **Lots are not fetched:** E*TRADE returns them behind each position's `lotsDetails` link, which
  the sync does not follow, so `lot` stays empty (seen in the 2026-12-20 sync).
- **Limits:** options and bonds block the import; the sync cannot run unattended.
- **Fixtures:** `tests/fixtures/etrade/` follow the documented shapes with made-up accounts and
  numbers (the transactions ones follow the documentation's XML example; no JSON sample exists). Replace them with anonymised real responses after the first live run.
