# etrade_gains

Realized gains from E*TRADE's Gains & Losses download, one account at a time (ADR 0028).

- **Run:** Settings > Import realized gains (choose the account, then the CSV), or
  `python -m stockpad.connectors.etrade_gains PATH ACCOUNT_ID [TAX_YEAR]` (without ACCOUNT_ID it
  lists the accounts). Needs Postgres, MinIO and migration 0027.
- **One tax year per import:** the year is the one the file's sales are in; a file with sales in
  several years is refused unless TAX_YEAR is given, and then a sale outside it is refused.
- **Download:** E*TRADE > Portfolios > Gains & Losses, one account and tax year, as **CSV**. An
  Excel file is refused.
- **Layout:** not documented by E*TRADE, so the header row is found by column names: the first row
  (of the first 50) naming a symbol, a date sold, proceeds, a cost and a gain, in any of the
  spellings in `COLUMNS`. The wash-sale adjusted cost and gain are used where the file gives both.
  Rows before the header, "Summary" record types, totals and blank rows are skipped. A file whose
  columns are not found is refused with its widest row, so the aliases can be extended.
- **Checks (nothing is written):** every row's proceeds less cost must equal its gain, allowing a
  disallowed wash-sale loss; a file covering more than one account; a sale without a date or
  amounts.
- **Raw first:** stored at `raw/etrade_gains/...` keyed on the account and a hash of the file.
- **Point-in-time:** `known_at` is the import time. Nothing is deleted: per account and year, a
  reader uses the newest import of that year known by its as-of time, so re-importing a corrected
  file replaces the year from then on.
- **Not checked without the columns:** summary rows are recognised only by a "Record Type" column,
  several accounts only by an account column. Check the first real file by eye.
- **Figures:** E*TRADE's own, as on its tax forms; it calls them estimates until the 1099-B.
- **Fixtures:** `tests/fixtures/etrade_gains/` are made up (an expanded view with record types,
  and a plain table). Replace them with an anonymised real download.
