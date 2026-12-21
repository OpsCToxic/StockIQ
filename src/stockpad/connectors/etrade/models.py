from datetime import date, datetime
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


class EtradeTransaction(BaseModel):
    """One transaction as E*TRADE sent it. What kind of money movement it is (a contribution, a
    dividend) is decided when it is read (`api/year.py`), not here."""

    source_id: str  # E*TRADE's transactionId
    transaction_date: date  # US Eastern
    post_date: date | None
    type: str  # E*TRADE's transactionType, e.g. "Bought", "Dividend", "Transfer"
    description: str | None
    symbol: str | None
    security_type: str | None
    qty: Decimal | None
    price: Decimal | None
    amount: Decimal  # cash in (+) or out (-) of the account
    fee: Decimal | None


class EtradeAccount(BaseModel):
    external_id: str  # a hash of the account number: stable, and not the number itself
    name: str  # E*TRADE's description plus the last four digits
    positions: list[EtradePosition]
    lots: list[EtradeLot]
    lots_without_date: int  # lots E*TRADE gave no acquisition date for; not stored
    cash: Decimal
    cash_source: str  # which field of which response the cash came from
    reported_total: Decimal  # E*TRADE's own account value, from the balance response
    transactions: list[EtradeTransaction] = []
    # Why the transactions could not be read (E*TRADE's error), or None. Holdings still import.
    transactions_error: str | None = None

    @property
    def total_value(self) -> Decimal:
        return sum((p.market_value for p in self.positions), Decimal(0)) + self.cash


class EtradeSync(BaseModel):
    fetched_at: datetime  # when StockPad asked; the as_of and known_at of every row
    accounts: list[EtradeAccount]
    closed: list[tuple[str, str]]  # (external_id, name) of accounts E*TRADE reports as closed
    # The dates the transactions were asked for; None for a sync from before ADR 0028.
    transactions_window: tuple[date, date] | None = None


EtradeRecord = EtradeSync
