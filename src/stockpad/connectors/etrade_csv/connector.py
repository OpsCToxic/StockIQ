"""Imports an E*TRADE "Portfolio > Download" positions CSV.

The file has several sections (account summary, positions, a CASH row, a TOTAL row, and a
"Generated at ..." footer). Positions are stored as of the footer time. The import refuses a file
whose positions plus cash do not add up to the file's own TOTAL value, and refuses symbols that do
not map to exactly one entity, rather than loading a partial portfolio.

The export has no per-lot detail and no account number; the account is named by the caller.
"""

import csv
import hashlib
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Connection

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.etrade_csv.models import CsvExport, CsvPosition, CsvRecord
from stockpad.connectors.snapshot import Position, resolve_symbols, write_snapshot
from stockpad.entities.resolver import Mention, Resolution

BROKER = "etrade"
NY = ZoneInfo("America/New_York")
HEADER_PREFIX = "Symbol,Last Price"
TOLERANCE = Decimal("0.05")


def _num(value: str) -> Decimal:
    try:
        return Decimal(value.strip() or "0")
    except InvalidOperation as e:
        raise ValueError(f"not a number: {value!r}") from e


def parse_export(body: bytes, account_name: str | None = None) -> CsvExport:
    text_ = body.decode("utf-8-sig")
    lines = text_.splitlines()

    generated_at = None
    for line in lines:
        if line.startswith("Generated at "):
            stamp = line.removeprefix("Generated at ").removesuffix(" ET").strip()
            generated_at = datetime.strptime(stamp, "%b %d %Y %I:%M %p").replace(tzinfo=NY)
    if generated_at is None:
        raise ValueError("no 'Generated at ...' footer; cannot tell when this snapshot was taken")

    header_at = next((i for i, ln in enumerate(lines) if ln.startswith(HEADER_PREFIX)), None)
    if header_at is None:
        raise ValueError("no positions table found (expected a 'Symbol,Last Price $,...' header)")
    header = next(csv.reader([lines[header_at]]))
    col = {name.strip(): i for i, name in enumerate(header)}
    for needed in ("Quantity", "Price Paid $", "Total Gain $", "Value $"):
        if needed not in col:
            raise ValueError(f"positions table is missing the {needed!r} column")

    positions: list[CsvPosition] = []
    cash = Decimal("0")
    total_value: Decimal | None = None
    for row in csv.reader(lines[header_at + 1 :]):
        if not row or not row[0].strip():
            if positions or total_value is not None:
                break  # blank line ends the table
            continue
        symbol = row[0].strip().upper()
        if symbol == "TOTAL":
            total_value = _num(row[col["Value $"]])
        elif symbol == "CASH":
            cash = _num(row[col["Value $"]])
        else:
            positions.append(
                CsvPosition(
                    symbol=symbol,
                    qty=_num(row[col["Quantity"]]),
                    price_paid=_num(row[col["Price Paid $"]]),
                    value=_num(row[col["Value $"]]),
                    total_gain=_num(row[col["Total Gain $"]]),
                )
            )
    if total_value is None:
        raise ValueError("no TOTAL row; cannot check the file adds up")

    summed = sum((p.value for p in positions), Decimal("0")) + cash
    if abs(summed - total_value) > TOLERANCE:
        raise ValueError(f"positions + cash = {summed} but the file's TOTAL is {total_value}")

    if account_name is None:
        summary = next(csv.reader([lines[lines.index("Account Summary") + 2]]))
        account_name = summary[0]
    return CsvExport(
        generated_at=generated_at,
        account_name=account_name,
        positions=positions,
        cash=cash,
        total_value=total_value,
    )


class EtradeCsvConnector(BaseConnector[CsvRecord]):
    name = "etrade_csv"
    schedule = "batch"

    def __init__(self, source: Path | bytes, account_name: str | None = None) -> None:
        # A path on disk (the CLI) or the file's bytes (uploaded through the Import page).
        self._source = source
        self._account_name = account_name
        self.imported: CsvExport | None = None
        self.unresolved: list[tuple[Mention, Resolution]] = []
        self.source_id = ""  # the raw payload's key, set by fetch

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        body = self._source if isinstance(self._source, bytes) else self._source.read_bytes()
        export = parse_export(body, self._account_name)  # fail before anything is stored

        digest = hashlib.sha256(body).hexdigest()[:16]
        self.source_id = f"{export.generated_at:%Y%m%dT%H%M}-{digest}"
        raw = RawPayload(
            source_id=self.source_id,
            ext="csv",
            body=body,
            fetched_at=datetime.now(NY),
            published_at=export.generated_at,
            kind="etrade_positions_csv",
        )
        last = self._source.name if isinstance(self._source, Path) else "upload"
        return [raw], {"last_file": last}

    def parse(self, raw: RawPayload) -> list[CsvRecord]:
        return [parse_export(raw.body, self._account_name)]

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[CsvRecord]) -> None:
        (export,) = records
        known_at = stored.raw.fetched_at  # when StockPad got the file; never earlier than as_of
        resolved = resolve_symbols(conn, [p.symbol for p in export.positions], known_at)
        self.unresolved = resolved.unresolved
        if self.unresolved:
            # A partial portfolio would be wrong, so nothing is imported. The caller queues these
            # for review (this transaction rolls back) so they can be fixed and re-imported.
            names = "; ".join(f"{m.ticker}: {r.method}" for m, r in self.unresolved)
            raise ValueError(
                f"cannot import, unresolved symbols: {names}. They are queued for review: "
                "python -m stockpad.entities.review list"
            )
        write_snapshot(
            conn,
            broker=BROKER,
            account_name=export.account_name,
            as_of=export.generated_at,
            known_at=known_at,
            doc_id=stored.doc_id,
            positions=[Position(p.symbol, p.qty, p.value, p.cost_basis) for p in export.positions],
            cash=export.cash,
            resolved=resolved.by_symbol,
        )
        self.imported = export
