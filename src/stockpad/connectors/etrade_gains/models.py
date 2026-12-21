from datetime import date
from decimal import Decimal

from pydantic import BaseModel


class RealizedLot(BaseModel):
    symbol: str
    qty: Decimal  # 0 when the file has no quantity column
    acquired_on: date | None  # None for "VARIOUS"
    sold_on: date
    proceeds: Decimal
    cost_basis: Decimal  # the wash-sale adjusted cost where the file gives it
    wash_sale: Decimal | None  # loss disallowed by a wash sale, as the file shows it
    gain: Decimal  # E*TRADE's (adjusted) gain or loss
    term: str | None  # "short", "long", or None when the file does not say


class GainsExport(BaseModel):
    lots: list[RealizedLot]

    @property
    def years(self) -> list[int]:
        return sorted({lot.sold_on.year for lot in self.lots})


GainsRecord = GainsExport
