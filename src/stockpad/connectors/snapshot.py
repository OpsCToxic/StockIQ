"""Writing one holdings snapshot: shared by every connector that imports positions.

A snapshot is all of an account's positions and cash as of one moment. The writer resolves each
symbol to exactly one company or fund, refuses a partial portfolio (a missing symbol would make
every share wrong), and upserts idempotently on (account, security, as_of). `known_at` is when
StockPad received the data, never earlier than `as_of` (point-in-time, invariant 2).

One source per broker (ADR 0017). An account linked to the broker's own account (`external_id`,
written by an API sync) and an unlinked one (a file import) would report the same money twice, so
when the first linked snapshot of a broker lands its unlinked accounts are retired, and a later
file import for that broker is refused. A retired account keeps its history and still counts in
reads as of a time before `retired_at`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from stockpad.entities.resolver import Mention, Resolution, resolve


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: Decimal
    market_value: Decimal
    cost_basis: Decimal | None


@dataclass(frozen=True)
class Lot:
    symbol: str
    source_id: str  # the broker's own lot id
    acquired_at: datetime
    qty: Decimal
    cost_basis: Decimal | None


@dataclass
class Resolved:
    by_symbol: dict[str, int]
    unresolved: list[tuple[Mention, Resolution]]


def resolve_symbols(conn: Connection, symbols: list[str], known_at: datetime) -> Resolved:
    """Map each ticker to one entity with the resolver; whatever is not accepted is returned so
    the caller can queue it for review."""
    out = Resolved({}, [])
    for symbol in symbols:
        mention = Mention(ticker=symbol)
        result = resolve(conn, mention, known_at)
        if result.accepted and result.entity_id is not None:
            out.by_symbol[symbol] = result.entity_id
        else:
            out.unresolved.append((mention, result))
    return out


def _account(conn: Connection, broker: str, name: str, external_id: str | None) -> int:
    if external_id is None:
        linked = conn.execute(
            text(
                "SELECT count(*) FROM account "
                "WHERE broker = :b AND external_id IS NOT NULL AND retired_at IS NULL"
            ),
            {"b": broker},
        ).scalar_one()
        if linked:
            raise ValueError(
                f"cannot import: {broker} accounts are synced from its API, and a file import "
                "would be counted on top of them. Run the API sync instead."
            )
        row = conn.execute(
            text(
                """
                INSERT INTO account (broker, name) VALUES (:b, :n)
                ON CONFLICT (broker, name) DO UPDATE SET name = EXCLUDED.name
                RETURNING id, retired_at, retired_reason
                """
            ),
            {"b": broker, "n": name},
        ).one()
    else:
        row = conn.execute(
            text(
                """
                INSERT INTO account (broker, name, external_id) VALUES (:b, :n, :x)
                ON CONFLICT (broker, external_id) WHERE external_id IS NOT NULL
                DO UPDATE SET name = EXCLUDED.name
                RETURNING id, retired_at, retired_reason
                """
            ),
            {"b": broker, "n": name, "x": external_id},
        ).one()
    if row.retired_at is not None:
        raise ValueError(
            f"cannot import into '{name}': it was retired on {row.retired_at:%Y-%m-%d} "
            f"({row.retired_reason}) and no longer counts towards the portfolio"
        )
    return int(row.id)


def write_snapshot(
    conn: Connection,
    *,
    broker: str,
    account_name: str,
    as_of: datetime,
    known_at: datetime,
    doc_id: int,
    positions: list[Position],
    cash: Decimal,
    resolved: dict[str, int],
    external_id: str | None = None,
    lots: Sequence[Lot] = (),
) -> int:
    """Upsert the account, its positions, its cash and any lots for one `as_of`. Returns the
    account id.

    Raises ValueError if a symbol has no entity, two symbols map to one company (holding is one
    row per entity, ADR 0006), or the account may not be written (see the module docstring)."""
    missing = [p.symbol for p in positions if p.symbol not in resolved]
    if missing:
        raise ValueError(f"cannot import, unresolved symbols: {missing}")
    by_entity: dict[int, list[str]] = {}
    for p in positions:
        by_entity.setdefault(resolved[p.symbol], []).append(p.symbol)
    clashes = [syms for syms in by_entity.values() if len(syms) > 1]
    if clashes:
        raise ValueError(f"cannot import, several symbols map to one company: {clashes}")

    account_id = _account(conn, broker, account_name, external_id)
    if positions:
        conn.execute(
            text(
                """
                INSERT INTO holding
                    (account_id, security_id, as_of, qty, cost_basis, ticker, market_value,
                     known_at, doc_id)
                VALUES (:a, :s, :as_of, :qty, :cost, :ticker, :mv, :known, :doc)
                ON CONFLICT (account_id, security_id, as_of) DO UPDATE
                  SET qty = EXCLUDED.qty, cost_basis = EXCLUDED.cost_basis,
                      ticker = EXCLUDED.ticker, market_value = EXCLUDED.market_value
                """
            ),
            [
                {
                    "a": account_id,
                    "s": resolved[p.symbol],
                    "as_of": as_of,
                    "qty": p.qty,
                    "cost": p.cost_basis,
                    "ticker": p.symbol,
                    "mv": p.market_value,
                    "known": known_at,
                    "doc": doc_id,
                }
                for p in positions
            ],
        )
    if lots:
        conn.execute(
            text(
                """
                INSERT INTO lot
                    (account_id, security_id, source_id, acquired_at, qty, cost_basis, as_of,
                     known_at, doc_id)
                VALUES (:a, :s, :sid, :acquired, :qty, :cost, :as_of, :known, :doc)
                ON CONFLICT (account_id, source_id, as_of) DO UPDATE
                  SET security_id = EXCLUDED.security_id, acquired_at = EXCLUDED.acquired_at,
                      qty = EXCLUDED.qty, cost_basis = EXCLUDED.cost_basis
                """
            ),
            [
                {
                    "a": account_id,
                    "s": resolved[lot.symbol],
                    "sid": lot.source_id,
                    "acquired": lot.acquired_at,
                    "qty": lot.qty,
                    "cost": lot.cost_basis,
                    "as_of": as_of,
                    "known": known_at,
                    "doc": doc_id,
                }
                for lot in lots
            ],
        )
    conn.execute(
        text(
            """
            INSERT INTO cash_balance (account_id, as_of, amount, known_at, doc_id)
            VALUES (:a, :as_of, :amt, :known, :doc)
            ON CONFLICT (account_id, as_of) DO UPDATE SET amount = EXCLUDED.amount
            """
        ),
        {"a": account_id, "as_of": as_of, "amt": cash, "known": known_at, "doc": doc_id},
    )
    return int(account_id)


@dataclass(frozen=True)
class LiveAccount:
    name: str
    external_id: str | None
    snapshot_as_of: datetime
    known_at: datetime  # when that snapshot was received
    total: Decimal  # its positions plus cash


def live_accounts(conn: Connection, broker: str) -> list[LiveAccount]:
    """A broker's accounts that count right now, with their newest snapshot. For a writer to
    check a hand-over before it retires anything; not a point-in-time read."""
    rows = conn.execute(
        text(
            """
            WITH snap AS (
                SELECT account_id, max(as_of) AS as_of, max(known_at) AS known_at FROM (
                    SELECT account_id, as_of, known_at FROM holding
                    UNION ALL
                    SELECT account_id, as_of, known_at FROM cash_balance
                ) s GROUP BY account_id
            )
            SELECT a.name, a.external_id, snap.as_of, snap.known_at,
                   coalesce((SELECT sum(h.market_value) FROM holding h
                             WHERE h.account_id = a.id AND h.as_of = snap.as_of), 0)
                 + coalesce((SELECT c.amount FROM cash_balance c
                             WHERE c.account_id = a.id AND c.as_of = snap.as_of), 0) AS total
            FROM account a JOIN snap ON snap.account_id = a.id
            WHERE a.broker = :b AND a.retired_at IS NULL
            ORDER BY a.name
            """
        ),
        {"b": broker},
    ).all()
    return [
        LiveAccount(str(r.name), r.external_id, r.as_of, r.known_at, Decimal(r.total)) for r in rows
    ]


def retire_accounts(
    conn: Connection,
    *,
    broker: str,
    known_at: datetime,
    reason: str,
    external_ids: Sequence[str] | None = None,
) -> list[str]:
    """Stop a broker's accounts counting from `known_at`; returns the names newly retired.

    With `external_ids`, those linked accounts (the broker reports them closed). Without, every
    unlinked account of the broker (file imports that a linked sync now replaces). An account that
    is already retired keeps its first `retired_at`, so a replay never moves it."""
    if external_ids is None:
        which, params = "external_id IS NULL", {}
    else:
        which, params = "external_id = ANY(:ids)", {"ids": list(external_ids)}
    rows = conn.execute(
        text(
            f"""
            UPDATE account SET retired_at = :t, retired_reason = :r
            WHERE broker = :b AND retired_at IS NULL AND {which}
            RETURNING name
            """  # noqa: S608  (`which` is one of two constants above)
        ),
        {"t": known_at, "r": reason, "b": broker, **params},
    ).all()
    return [str(r.name) for r in rows]
