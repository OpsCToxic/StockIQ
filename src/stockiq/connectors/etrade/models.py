from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class EtradeLot(BaseModel):
    symbol: str
    lot_id: str  # E*TRADE's positionLotId
    acquired_at: datetime
    qty: Decimal  # what is left of the lot
    cost_basis: Decimal | None


class EtradePosition(BaseModel):
    symbol: str
    qty: Decimal
    market_value: Decimal
    cost_basis: Decimal | None  # E*TRADE's totalCost


class EtradeAccount(BaseModel):
    external_id: str  # a hash of the account number: stable, and not the number itself
    name: str  # E*TRADE's description plus the last four digits
    positions: list[EtradePosition]
    lots: list[EtradeLot]
    lots_without_date: int  # lots E*TRADE gave no acquisition date for; not stored
    cash: Decimal
    cash_source: str  # which field of which response the cash came from
    reported_total: Decimal  # E*TRADE's own account value, from the balance response

    @property
    def total_value(self) -> Decimal:
        return sum((p.market_value for p in self.positions), Decimal(0)) + self.cash


class EtradeSync(BaseModel):
    fetched_at: datetime  # when StockIQ asked; the as_of and known_at of every row
    accounts: list[EtradeAccount]
    closed: list[tuple[str, str]]  # (external_id, name) of accounts E*TRADE reports as closed


EtradeRecord = EtradeSync
