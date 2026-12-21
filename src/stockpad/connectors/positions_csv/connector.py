"""Imports a plain list of positions: `ticker,quantity[,value][,cost]` rows, pasted into the
Import page or saved from any broker that cannot export the E*TRADE layout.

The header is optional and column names are matched loosely (symbol/ticker, quantity/shares/qty,
value/market value, cost/cost basis). A row whose symbol is CASH is the cash balance. A row
without a value is priced at the newest close StockPad knows for that ticker, so the file never
carries a price that nobody filed; if there is no close yet, the import is refused and the caller
is told to load prices first. Positions are stored as of the time the caller gives (the import
time by default), and `known_at` is the import time.
"""

import csv
import hashlib
import io
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.positions_csv.models import Positions, PositionsRecord, Row
from stockpad.connectors.snapshot import Position, resolve_symbols, write_snapshot
from stockpad.entities.resolver import Mention, Resolution

BROKER = "manual"
DEFAULT_ACCOUNT = "Imported positions"

SYMBOL_NAMES = ("symbol", "ticker")
QTY_NAMES = ("quantity", "qty", "shares", "units")
VALUE_NAMES = ("value", "market value", "value $", "market value $")
COST_NAMES = ("cost", "cost basis", "total cost", "price paid")


def _num(value: str) -> Decimal:
    cleaned = value.strip().replace("$", "").replace(",", "")
    try:
        return Decimal(cleaned or "0")
    except InvalidOperation as e:
        raise ValueError(f"not a number: {value!r}") from e


KNOWN_NAMES = frozenset(SYMBOL_NAMES + QTY_NAMES + VALUE_NAMES + COST_NAMES)


def _looks_like_header(cells: list[str]) -> bool:
    """A header names at least one column we know; `AAPL,ten` is a bad row, not a header."""
    return any(c.strip().lower() in KNOWN_NAMES for c in cells)


def _column(header: list[str], names: tuple[str, ...]) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def parse_rows(body: bytes, as_of: datetime, account_name: str | None = None) -> Positions:
    """Rows to positions. Raises ValueError with a message the Import page can show."""
    text_ = body.decode("utf-8-sig")
    lines = [ln for ln in text_.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("no rows: paste one position per line, like `AAPL,10`")
    rows = list(csv.reader(io.StringIO("\n".join(lines)), skipinitialspace=True))
    rows = [[c.strip() for c in r] for r in rows if any(c.strip() for c in r)]

    sym_i, qty_i = 0, 1
    val_i: int | None = 2
    cost_i: int | None = None
    if _looks_like_header(rows[0]):
        header, rows = rows[0], rows[1:]
        sym_i = _column(header, SYMBOL_NAMES) or 0
        qty_col = _column(header, QTY_NAMES)
        if qty_col is None:
            raise ValueError("the header has no quantity column (quantity, qty or shares)")
        qty_i = qty_col
        val_i = _column(header, VALUE_NAMES)
        cost_i = _column(header, COST_NAMES)
    if not rows:
        raise ValueError("a header but no positions under it")

    out: list[Row] = []
    cash = Decimal(0)
    seen: set[str] = set()
    for n, cells in enumerate(rows, start=1):
        if len(cells) <= max(sym_i, qty_i):
            raise ValueError(f"line {n}: expected at least a symbol and a quantity")
        symbol = cells[sym_i].upper().lstrip("$")
        if not symbol:
            raise ValueError(f"line {n}: empty symbol")
        value = (
            _num(cells[val_i])
            if val_i is not None and len(cells) > val_i and cells[val_i]
            else None
        )
        if symbol == "CASH":
            amount = value if value is not None else _num(cells[qty_i])
            cash += amount
            continue
        if symbol in seen:
            raise ValueError(f"line {n}: {symbol} appears twice; combine the rows")
        seen.add(symbol)
        qty = _num(cells[qty_i])
        if qty <= 0:
            raise ValueError(f"line {n}: {symbol} has quantity {qty}; it must be positive")
        cost = (
            _num(cells[cost_i])
            if cost_i is not None and len(cells) > cost_i and cells[cost_i]
            else None
        )
        out.append(Row(symbol=symbol, qty=qty, value=value, cost_basis=cost))
    if not out and not cash:
        raise ValueError("no positions found")
    return Positions(as_of=as_of, account_name=account_name or DEFAULT_ACCOUNT, rows=out, cash=cash)


def newest_closes(
    conn: Connection, entity_ids: list[int], known_at: datetime
) -> dict[int, tuple[datetime, Decimal]]:
    """The newest close known by `known_at` for each entity, over any ticker it has had."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ON (security_id) security_id, ts, c
            FROM price_bar_valid
            WHERE security_id = ANY(:ids) AND known_at <= :t
            ORDER BY security_id, ts DESC
            """
        ),
        {"ids": entity_ids, "t": known_at},
    ).all()
    return {int(r.security_id): (r.ts, Decimal(r.c)) for r in rows}


class PositionsCsvConnector(BaseConnector[PositionsRecord]):
    name = "positions_csv"
    schedule = "batch"

    def __init__(
        self, body: bytes, account_name: str | None = None, as_of: datetime | None = None
    ) -> None:
        self._body = body
        self._account_name = account_name
        self._as_of = as_of
        self.imported: Positions | None = None
        self.unresolved: list[tuple[Mention, Resolution]] = []
        self.unpriced: list[str] = []
        self.priced_at: dict[str, datetime] = {}  # symbol -> the close date used for its value
        self.source_id = ""  # the raw payload's key, set by fetch

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = datetime.now(UTC)
        as_of = self._as_of or now
        parse_rows(self._body, as_of, self._account_name)  # fail before anything is stored
        digest = hashlib.sha256(self._body).hexdigest()[:16]
        self.source_id = f"{as_of:%Y%m%dT%H%M%S}-{digest}"
        raw = RawPayload(
            source_id=self.source_id,
            ext="csv",
            body=self._body,
            fetched_at=now,
            published_at=as_of,
            kind="positions_csv",
        )
        return [raw], {"last_import": now.isoformat()}

    def parse(self, raw: RawPayload) -> list[PositionsRecord]:
        as_of = raw.published_at or raw.fetched_at
        return [parse_rows(raw.body, as_of, self._account_name)]

    def upsert(
        self, conn: Connection, stored: StoredPayload, records: list[PositionsRecord]
    ) -> None:
        (positions,) = records
        known_at = stored.raw.fetched_at
        resolved = resolve_symbols(conn, [r.symbol for r in positions.rows], known_at)
        self.unresolved = resolved.unresolved
        if self.unresolved:
            names = ", ".join(m.ticker or "?" for m, _ in self.unresolved)
            raise ValueError(f"cannot import, unresolved symbols: {names}")

        need_price = [r for r in positions.rows if r.value is None]
        closes = newest_closes(conn, [resolved.by_symbol[r.symbol] for r in need_price], known_at)
        self.unpriced = [r.symbol for r in need_price if resolved.by_symbol[r.symbol] not in closes]
        if self.unpriced:
            raise ValueError(
                "cannot import, no price known yet for: "
                + ", ".join(self.unpriced)
                + ". Load daily prices first, or give each row a value."
            )
        out: list[Position] = []
        for r in positions.rows:
            value = r.value
            if value is None:
                ts, close = closes[resolved.by_symbol[r.symbol]]
                value = (r.qty * close).quantize(Decimal("0.01"))
                self.priced_at[r.symbol] = ts
            out.append(Position(r.symbol, r.qty, value, r.cost_basis))
        write_snapshot(
            conn,
            broker=BROKER,
            account_name=positions.account_name,
            as_of=positions.as_of,
            known_at=known_at,
            doc_id=stored.doc_id,
            positions=out,
            cash=positions.cash,
            resolved=resolved.by_symbol,
        )
        self.imported = positions
