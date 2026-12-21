"""Import an E*TRADE Gains & Losses CSV into one account:
`python -m stockpad.connectors.etrade_gains PATH ACCOUNT_ID [TAX_YEAR]`.

Without ACCOUNT_ID, lists the accounts to choose from. TAX_YEAR is needed only when the file has
sales in more than one year (then only that year's are accepted)."""

import asyncio
import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text

from stockpad.connectors.etrade_gains.connector import EtradeGainsConnector
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.storage import S3RawStore

USAGE = "usage: python -m stockpad.connectors.etrade_gains PATH ACCOUNT_ID [TAX_YEAR]"


def _list_accounts() -> None:
    with get_engine().connect() as conn:
        rows = conn.execute(
            text("SELECT id, broker, name FROM account WHERE retired_at IS NULL ORDER BY name")
        ).all()
    print("Accounts:")
    for r in rows:
        print(f"  {r.id}  {r.broker}  {r.name}")


async def main(path: Path, account_id: int, tax_year: int | None) -> None:
    connector = EtradeGainsConnector(path, account_id, tax_year)
    with get_engine().begin() as conn:  # one transaction: all rows or none
        await connector.run(conn, S3RawStore(get_settings()))
    export = connector.imported
    assert export is not None
    total = sum((lot.gain for lot in export.lots), Decimal(0))
    print(
        f"imported {len(export.lots)} closed lots into '{connector.account_name}' "
        f"for {connector.tax_year}; realized {total}"
    )


if __name__ == "__main__":
    if len(sys.argv) == 2:
        _list_accounts()
        raise SystemExit(USAGE)
    if len(sys.argv) not in (3, 4):
        raise SystemExit(USAGE)
    year = int(sys.argv[3]) if len(sys.argv) == 4 else None
    asyncio.run(main(Path(sys.argv[1]), int(sys.argv[2]), year))
