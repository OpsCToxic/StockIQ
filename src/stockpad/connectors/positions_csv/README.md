# positions_csv

Imports a plain list of positions, for anyone whose broker does not produce the E*TRADE layout.
Used by the Import page (`POST /import/holdings` with `format: "rows"`, ADR 0016); there is no CLI.

- **Input:** `ticker,quantity[,value][,cost]` per line, header optional. Column names are matched
  loosely: symbol/ticker, quantity/qty/shares, value/market value, cost/cost basis. A `CASH` row
  is the cash balance (its quantity or value is the amount). `$` and thousands separators are
  stripped.
- **Pricing:** a row without a value is valued at the newest close StockPad already knows for that
  company (`price_bar_valid`, known by the import time). No close means the import is refused with
  the tickers listed, so no number is invented; load prices first or give a value.
- **Point-in-time:** `as_of` is the time the caller gives, or the import time; `known_at` is the
  import time. Both are stored on every row.
- **Safety checks (nothing is written):** a symbol the resolver cannot match to exactly one
  entity (queued for review by the API), a symbol listed twice, a non-positive quantity, a missing
  quantity column, two symbols for the same company (ADR 0006).
- **Raw first, idempotent:** the pasted text is stored as the raw payload; the document key is
  the `as_of` time plus a content hash; rows upsert on (account, security, as_of). The account is
  `manual` / `Imported positions` unless named.
- **Shared writer:** `connectors/snapshot.py` does the resolver step and the upsert for this
  connector and for `etrade_csv`.
- **Fixture:** `tests/fixtures/positions_csv/positions.csv`.
