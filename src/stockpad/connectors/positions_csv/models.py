from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class Row(BaseModel):
    symbol: str
    qty: Decimal
    value: Decimal | None  # market value if the row gave one; else priced at import
    cost_basis: Decimal | None  # total cost, if the row gave one


class Positions(BaseModel):
    as_of: datetime  # when these positions were true: the time of the import unless given
    account_name: str
    rows: list[Row]
    cash: Decimal


PositionsRecord = Positions
