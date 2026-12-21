# 0028 — Transactions, contributions and gains: E*TRADE's transactions list and Gains & Losses

- **Status:** Accepted (Cameron, 2026-12-20: "see contributions for the year for all of my
  accounts, as well as realized vs unrealized profit"; transactions from the E*TRADE API, a fourth
  read endpoint; realized gains from E*TRADE's Gains & Losses download). Out of phase: no roadmap
  phase covers it.
- **Date:** 2026-12-20

## Context
StockPad stores holdings snapshots with E*TRADE's cost per position, so unrealized gain was
already known. Contributions and realized gains need what happened between snapshots: deposits,
IRA contributions, buys and sells. Nothing stored them. Cameron's three E*TRADE accounts (two Roth
IRAs, one individual brokerage) sync through the API (ADR 0017), whose client was limited to three
read endpoints because E*TRADE keys cannot be made read-only (invariant 7).

Checked 2026-12-20:
- E*TRADE's List Transactions (`GET /v1/accounts/{key}/transactions`) is a read call: dates as
  `MMDDYYYY`, up to 50 a page, paged by `marker`, about two years of history, 204 when empty. Its
  documentation names a "Transaction types" table that is not on the page; the only type it shows
  is `Transfer`. No sample JSON response is published (XML only).
- E*TRADE's Gains & Losses page downloads realized gains per lot, as CSV or Excel. Its columns are
  not documented anywhere we could reach; descriptions mention "Adjusted Gain/Loss" and "Capital
  Gains Status" ("Short Term"/"Long Term"). E*TRADE calls its figures estimates until the 1099-B.
- Realized gain can be computed from transactions by matching sales to buys, but only for buys
  inside the two years the API serves, and only first-in first-out unless the lots chosen are known.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Transactions from the API (fourth read endpoint) | Automatic for every account on each sync | Widens the E*TRADE exception (ADR 0017) by one read call; types undocumented | Free |
| B. Transactions from E*TRADE's CSV history download | No change to the exception | By hand; another undocumented format | Free |
| C. Realized gains computed first-in first-out | Automatic | Wrong where specific lots were sold or buys predate the history | Free |
| D. Realized gains from the Gains & Losses download | E*TRADE's own figures, as on the tax forms | By hand, once per account and year | Free |

## Decision
**A and D** (Cameron). The client gains one read endpoint, `transactions.json`, and still has no
general request method; the unit test that guards the package now allows exactly four `.json`
reads and no order path. Gains & Losses is imported per account through Settings (or
`python -m stockpad.connectors.etrade_gains PATH ACCOUNT_ID`).

How it works:
- **Sync:** each sync asks for every open account's transactions from 1 January of last year to
  today (US Eastern), stored raw in the sync bundle (version 2; version 1 still replays). A refused
  call is recorded and reported, and the holdings still import. Rows go to `account_transaction`,
  keyed on the account and E*TRADE's transaction id; `transaction_sync` records the window and any
  refusal per account and sync. Transactions are versioned like edges: a transaction E*TRADE
  later changes gets a second row with the later `known_at` (unique on account, transaction id
  and `known_at`), so a read as of before the correction still sees what was known then.
- **Kinds are read-time:** a transaction is stored as sent (type, description, amounts). What it
  counts as (deposit, withdrawal, buy, sell, dividend, interest, fee) is decided when read
  (`api/year.py` `classify`), so the rules can be fixed after the first real sync without a
  re-parse. Anything not recognised is shown by its own type name, not guessed.
- **Gains & Losses:** the header row is found by column names (several spellings), the adjusted
  cost and gain are preferred, summary and total rows are skipped, and each row must satisfy
  proceeds − cost = gain (allowing a disallowed wash-sale loss). Excel files and multi-account files
  are refused. One import is one account's whole tax year (`tax_year`): a file with sales in
  several years is refused unless a year is chosen, and then any sale outside it is refused. Rows
  go to `realized_gain`; nothing is deleted, and a reader takes per account and year the newest
  import of that year known at its as-of time.
- **Point in time:** `known_at` is the sync or import time. A transaction E*TRADE later corrects
  takes the later sync's time; an older replay never overwrites a newer row.
- **Read:** `GET /portfolio/year?year=&as_of=` (money in and out, income, bought and sold, realized
  and unrealized, per account and in total, with what is missing); a "Your <year>" card on the
  Portfolio page under the summary; "Import realized gains" in Settings; `GET /accounts` for the
  account picker. Transactions and realized gains are events, so an account closed during the year
  still counts for that year; its value and unrealized gain do not. Coverage joins every sync known
  by the as-of time, and a year whose last synced day is more than three days behind is "partial".
  The headline is net money in, since a transfer between two of Cameron's accounts adds to both
  gross figures. A total over only some accounts says how many it covers.
- **Reviewed** by the quant reviewer (2026-12-20): no look-ahead; its should-fix findings (lost
  corrections, closed accounts dropped, partial-year imports, gross headline, stale syncs shown
  as full, unknown term shown as $0) were fixed before merge.

## Consequences
- Migration 0027 (`account_transaction`, `transaction_sync`, `realized_gain`). Invariant 7 in
  AGENTS.md and ADR 0017 now say four read endpoints.
- Not verified against a live response: the transactions fixtures follow the documented example
  with made-up values, and the Gains & Losses fixtures are guesses at the layout. The first
  `--dry-run` sync prints each account's transaction types; adjust `classify` to them and replace
  the fixtures with anonymised real responses. The first real Gains & Losses file will either
  import or be refused with its column names, which then go into the aliases.
- Money in counts IRA contributions by the date the cash arrived; the tax-year figure comes from
  E*TRADE's "TY" notes (see First real response). No contribution-limit check is shown.
- A transfer between two of Cameron's accounts is money out of one and into the other; net money
  in counts only new money, gross money in and out include it. A transfer that straddles 1 January
  splits across the two years.
- A Gains & Losses file without a "Record Type" or account column cannot be checked for summary
  rows or several accounts; check the first real file by eye.
- Unrealized gain is since buying (E*TRADE's cost), not since the year began: there is no holdings
  snapshot from 1 January to compare with.
- Still open: lots. E*TRADE returns them behind a per-position `lotsDetails` link the sync does not
  follow, so `lot` stays empty (seen in the 2026-12-20 sync bundle).

## First real response (2026-12-21)
The first `--dry-run` sync showed:
- **Paging:** E*TRADE sent 50 of 101 transactions with `moreTransactions: false`, so the sync now
  asks again after any full page (the documentation's own rule: stop on a short page) and stops on
  a short page, a 204 or a repeated marker.
- **Types seen:** Bought, Sold, Dividend, Qualified Dividend, Interest Income, Contribution,
  Transfer, Online Transfer. All are classified; none fell to "other".
- **IRA contributions come in pairs:** the cash ("Contribution", "ACH DEPOSIT REFID:…") and a $0
  note ("TY 2026 $ 3000 INDIVID CONTRIB - CURR YR; …"). The note is not counted as money; it gives
  `contributions_for_year`, the IRA's contributions for the tax year wherever dated (notes dated
  from 1 January of the year to the end of the next). This answers the April-deadline question
  from E*TRADE's own words.
- **Cash <-> margin sweeps:** "Transfer" rows "TRNSFR CASH TO MARGIN" / "TRNSFR MARGIN TO CASH"
  in pairs (24 in the brokerage's newest 50, $86,110.89 each way) move money inside one account;
  they are `internal`, not money in or out.

**Revisit if:** E*TRADE's transaction types prove too ambiguous to classify (then the transactions
detail endpoint's category, which would be a fifth endpoint and a new decision), the Gains & Losses
download cannot be read as CSV, or a second broker is added.
