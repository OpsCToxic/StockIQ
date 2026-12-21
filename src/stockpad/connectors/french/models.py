from datetime import date
from decimal import Decimal

from pydantic import BaseModel


class FactorReturn(BaseModel):
    factor: str  # Mkt-RF, SMB, HML, RMW, CMA, RF or MOM
    date: date
    ret: Decimal  # a decimal fraction: the library publishes percent, we store percent / 100
