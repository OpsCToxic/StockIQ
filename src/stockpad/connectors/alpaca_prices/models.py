from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class MinuteBar(BaseModel):
    ticker: str
    ts: datetime  # start of the minute, UTC
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    vwap: Decimal | None = None
    trades: int | None = None
