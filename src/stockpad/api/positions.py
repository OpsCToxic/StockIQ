"""The positions in the newest holdings snapshot known by a time: quantity, the broker's value
and what was paid. Shared by the holdings and exposure endpoints so "price paid" means the same
thing on every page. Point-in-time: a snapshot counts only if it was known by `as_of`.

`snapshot_positions` gives one row per security: the same security held in two accounts is added
up. Its cost is the total across accounts, or None if any account's import had no cost for it.
`account_positions` keeps the accounts apart, for Home's table grouped by account."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from stockpad.graph.snapshots import LIVE_SNAPSHOTS

ZERO = Decimal(0)


@dataclass(frozen=True)
class Position:
    security_id: int
    ticker: str
    name: str
    kind: str  # the entity type: "company" or "fund"
    qty: Decimal
    market_value: Decimal
    cost_basis: Decimal | None  # total paid, as the broker reported; None if the import had none

    @property
    def price_paid(self) -> Decimal | None:
        if self.cost_basis is None or not self.qty:
            return None
        return (self.cost_basis / self.qty).quantize(Decimal("0.0001"))

    @property
    def gain(self) -> Decimal | None:
        return None if self.cost_basis is None else self.market_value - self.cost_basis

    @property
    def gain_share(self) -> Decimal | None:
        if self.cost_basis is None or not self.cost_basis:
            return None
        return ((self.market_value - self.cost_basis) / self.cost_basis).quantize(
            Decimal("0.000001")
        )


def snapshot_positions(conn: Connection, as_of: datetime) -> list[Position]:
    rows = conn.execute(
        text(
            f"""
            WITH live AS ({LIVE_SNAPSHOTS})
            SELECT h.security_id, max(h.ticker) AS ticker, sum(h.qty) AS qty,
                   sum(h.market_value) AS market_value,
                   CASE WHEN count(h.cost_basis) = count(*) THEN sum(h.cost_basis) END
                       AS cost_basis,
                   e.name, e.type
            FROM holding h
            JOIN live ON live.account_id = h.account_id AND live.snap = h.as_of
            JOIN entity e ON e.id = h.security_id
            WHERE h.known_at <= :t
            GROUP BY h.security_id, e.name, e.type
            ORDER BY sum(h.market_value) DESC NULLS LAST
            """  # noqa: S608  (a constant query fragment, no user input)
        ),
        {"t": as_of},
    ).all()
    return [
        Position(
            security_id=int(r.security_id),
            ticker=str(r.ticker or r.name),
            name=str(r.name),
            kind=str(r.type),
            qty=Decimal(str(r.qty)),
            market_value=Decimal(str(r.market_value)),
            cost_basis=None if r.cost_basis is None else Decimal(str(r.cost_basis)),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class AccountPosition:
    security_id: int
    qty: Decimal
    market_value: Decimal
    cost_basis: Decimal | None


@dataclass(frozen=True)
class Account:
    account_id: int
    broker: str
    name: str
    cash: Decimal
    positions: list[AccountPosition]


def account_positions(conn: Connection, as_of: datetime) -> list[Account]:
    """Every live account's newest snapshot known by `as_of`, kept apart: its positions (one row
    per security) and its cash. The same snapshots `snapshot_positions` adds up."""
    accounts = conn.execute(
        text(
            f"""
            WITH live AS ({LIVE_SNAPSHOTS})
            SELECT a.id, a.broker, a.name, live.snap,
                   (SELECT c.amount FROM cash_balance c
                    WHERE c.account_id = a.id AND c.as_of = live.snap AND c.known_at <= :t)
                       AS cash
            FROM live JOIN account a ON a.id = live.account_id
            ORDER BY a.id
            """  # noqa: S608  (a constant query fragment, no user input)
        ),
        {"t": as_of},
    ).all()
    rows = conn.execute(
        text(
            f"""
            WITH live AS ({LIVE_SNAPSHOTS})
            SELECT h.account_id, h.security_id, sum(h.qty) AS qty,
                   sum(h.market_value) AS market_value,
                   CASE WHEN count(h.cost_basis) = count(*) THEN sum(h.cost_basis) END
                       AS cost_basis
            FROM holding h
            JOIN live ON live.account_id = h.account_id AND live.snap = h.as_of
            WHERE h.known_at <= :t
            GROUP BY h.account_id, h.security_id
            ORDER BY h.account_id, sum(h.market_value) DESC NULLS LAST
            """  # noqa: S608  (a constant query fragment, no user input)
        ),
        {"t": as_of},
    ).all()
    by_account: dict[int, list[AccountPosition]] = {}
    for r in rows:
        by_account.setdefault(int(r.account_id), []).append(
            AccountPosition(
                security_id=int(r.security_id),
                qty=Decimal(str(r.qty)),
                market_value=Decimal(str(r.market_value)),
                cost_basis=None if r.cost_basis is None else Decimal(str(r.cost_basis)),
            )
        )
    return [
        Account(
            account_id=int(a.id),
            broker=str(a.broker),
            name=str(a.name),
            cash=Decimal(str(a.cash)) if a.cash is not None else ZERO,
            positions=by_account.get(int(a.id), []),
        )
        for a in accounts
    ]
