"""Imports an E*TRADE Gains & Losses download (realized gains, one account) as CSV (ADR 0028).

Each row is one closed lot: what was sold, how many, when it was bought and sold, the proceeds, the
cost, the gain and whether it was short or long term. The figures are E*TRADE's own, the ones its
tax forms use, so nothing is recomputed here.

E*TRADE does not document the file's layout, and it differs between its pages and views. So the
header row is found by its column names, not its position: the first row naming a symbol, a sale
date, proceeds, a cost and a gain. Where the file offers both, the wash-sale adjusted cost and gain
are used. Rows before the header (titles, totals) and summary rows after it are skipped. A file
whose columns cannot be found is refused with the columns it does have, so the aliases below can be
extended from the real file.

One import is one account's whole tax year: a file with sales in several years is refused unless
the year is given (and then a sale outside it is refused), so a newer import of the year can safely
replace the older one. Nothing is deleted: the reader takes, per account and year, the newest
import known at its as-of time.
"""

import csv
import hashlib
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.etrade_gains.models import GainsExport, GainsRecord, RealizedLot

NY = ZoneInfo("America/New_York")

# Normalised column names (lower case, letters and digits only), best first.
COLUMNS: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol", "securitysymbol", "ticker", "tickersymbol"),
    "qty": ("quantity", "qty", "quantitysold", "shares", "sharessold"),
    "acquired": ("dateacquired", "acquireddate", "acquisitiondate", "dateopened", "opendate"),
    "sold": ("datesold", "solddate", "saledate", "dateofsale", "dateclosed", "closedate"),
    "proceeds": ("totalproceeds", "proceeds", "netproceeds", "salesproceeds", "saleproceeds"),
    "cost": (
        "adjustedcostbasis",
        "adjustedcost",
        "costbasis",
        "totalcostbasis",
        "acquisitioncost",
        "totalcost",
        "cost",
    ),
    "gain": (
        "adjustedgainloss",
        "adjustedgain",
        "gainloss",
        "realizedgainloss",
        "totalgainloss",
        "gain",
    ),
    "term": ("capitalgainsstatus", "term", "holdingperiod", "shortlongterm", "gainlossterm"),
    "wash": (
        "washsalelossdisallowed",
        "washsaledisallowed",
        "washsaleadjustment",
        "washsaleadjustmentamount",
        "disallowedloss",
    ),
    "record": ("recordtype",),
    "account": ("account", "accountnumber", "accountname"),
}
REQUIRED = ("symbol", "sold", "proceeds", "cost", "gain")
DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%d-%b-%Y", "%b %d, %Y", "%m-%d-%Y")
TOLERANCE = Decimal("0.05")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _columns(header: list[str]) -> dict[str, int]:
    names = [_norm(h) for h in header]
    found: dict[str, int] = {}
    for field, aliases in COLUMNS.items():
        for alias in aliases:
            if alias in names:
                found[field] = names.index(alias)
                break
    return found


def _num(value: str) -> Decimal | None:
    """'$1,234.50', '(12.00)', '-12', '--' or ''."""
    raw = value.strip()
    if raw in ("", "--", "-", "N/A", "n/a"):
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    cleaned = re.sub(r"[$,()\s]", "", raw)
    try:
        number = Decimal(cleaned)
    except InvalidOperation as e:
        raise ValueError(f"not a number: {value!r}") from e
    return -number if negative else number


def _date(value: str) -> date | None:
    raw = value.strip()
    if not raw or raw.upper() in ("VARIOUS", "--", "N/A"):
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=NY).date()
        except ValueError:
            continue
    raise ValueError(f"not a date: {value!r}")


def _term(value: str) -> str | None:
    lowered = value.lower()
    if "short" in lowered:
        return "short"
    if "long" in lowered:
        return "long"
    return None


def parse_export(body: bytes) -> GainsExport:
    text_ = body.decode("utf-8-sig")
    if body[:2] == b"PK":
        raise ValueError("this is an Excel file; download the Gains & Losses as CSV instead")
    rows = list(csv.reader(io.StringIO(text_)))

    header_at = None
    col: dict[str, int] = {}
    for i, row in enumerate(rows[:50]):
        found = _columns(row)
        if all(f in found for f in REQUIRED):
            header_at, col = i, found
            break
    if header_at is None:
        widest = max(rows[:50], key=len, default=[])
        raise ValueError(
            "no realized gains table found: expected columns for the symbol, date sold, "
            f"proceeds, cost basis and gain/loss. The widest row has: {widest}"
        )

    def cell(row: list[str], field: str) -> str:
        i = col.get(field)
        return row[i] if i is not None and i < len(row) else ""

    lots: list[RealizedLot] = []
    accounts: set[str] = set()
    for row in rows[header_at + 1 :]:
        if not any(c.strip() for c in row):
            continue
        record = cell(row, "record").strip().lower()
        if record and record not in ("sell", "sale", "sold"):
            continue  # E*TRADE's per-symbol "Summary" rows repeat the lots under them
        symbol = cell(row, "symbol").strip().upper()
        sold = cell(row, "sold").strip()
        if not symbol or not sold or symbol.startswith("TOTAL"):
            continue  # totals and footnotes
        proceeds, cost, gain = (_num(cell(row, f)) for f in ("proceeds", "cost", "gain"))
        if proceeds is None or cost is None or gain is None:
            raise ValueError(f"a {symbol} sale has no proceeds, cost or gain: {row}")
        sold_on = _date(sold)
        if sold_on is None:
            raise ValueError(f"a {symbol} sale has no date sold: {row}")
        wash = _num(cell(row, "wash")) if "wash" in col else None
        # The gain must be the proceeds less the cost, allowing for a disallowed wash-sale loss.
        if abs(proceeds - cost - gain) > TOLERANCE and (
            wash is None or abs(proceeds - cost + abs(wash) - gain) > TOLERANCE
        ):
            raise ValueError(
                f"{symbol} sold {sold_on}: proceeds {proceeds} less cost {cost} is not the gain "
                f"{gain}; the columns may have been read wrongly"
            )
        if "account" in col and cell(row, "account").strip():
            accounts.add(cell(row, "account").strip())
        qty = _num(cell(row, "qty")) if "qty" in col else None
        lots.append(
            RealizedLot(
                symbol=symbol,
                qty=abs(qty) if qty is not None else Decimal(0),
                acquired_on=_date(cell(row, "acquired")) if "acquired" in col else None,
                sold_on=sold_on,
                proceeds=proceeds,
                cost_basis=cost,
                wash_sale=wash,
                gain=gain,
                term=_term(cell(row, "term")) if "term" in col else None,
            )
        )
    if len(accounts) > 1:
        raise ValueError(
            f"this file covers {len(accounts)} accounts; download one account at a time so each "
            "account's gains stay with it"
        )
    if not lots:
        raise ValueError("the file has a gains table but no sales in it")
    return GainsExport(lots=lots)


def _tax_year(export: GainsExport, given: int | None) -> int:
    """The one tax year an import stands for."""
    years = export.years
    if given is None:
        if len(years) > 1:
            raise ValueError(
                f"the file has sales in {', '.join(map(str, years))}; download one tax year at a "
                "time, or choose the tax year to import"
            )
        return years[0]
    outside = [lot for lot in export.lots if lot.sold_on.year != given]
    if outside:
        first = outside[0]
        raise ValueError(
            f"{len(outside)} sales are not in {given} (for example {first.symbol} sold "
            f"{first.sold_on}); download only {given}'s gains and losses"
        )
    return given


class EtradeGainsConnector(BaseConnector[GainsRecord]):
    name = "etrade_gains"
    schedule = "batch"

    def __init__(self, source: Path | bytes, account_id: int, tax_year: int | None = None) -> None:
        # A path on disk (the CLI) or the file's bytes (uploaded through the Import page).
        self._source = source
        self.account_id = account_id
        self.tax_year = tax_year  # None: the one year the file's sales are in
        self.imported: GainsExport | None = None
        self.account_name = ""
        self.source_id = ""  # the raw payload's key, set by fetch

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        body = self._source if isinstance(self._source, bytes) else self._source.read_bytes()
        self.tax_year = _tax_year(parse_export(body), self.tax_year)  # fail before storing
        digest = hashlib.sha256(body).hexdigest()[:16]
        # The account and year are part of the key: the same file given to two accounts is two
        # imports.
        self.source_id = f"account{self.account_id}-{self.tax_year}-{digest}"
        now = datetime.now(NY)
        raw = RawPayload(
            source_id=self.source_id,
            ext="csv",
            body=body,
            fetched_at=now,
            published_at=now,
            kind="etrade_gains_csv",
        )
        last = self._source.name if isinstance(self._source, Path) else "upload"
        return [raw], {"last_file": last}

    def parse(self, raw: RawPayload) -> list[GainsRecord]:
        export = parse_export(raw.body)
        _tax_year(export, self.tax_year)
        return [export]

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[GainsRecord]) -> None:
        (export,) = records
        account = conn.execute(
            text("SELECT name, retired_at FROM account WHERE id = :a"), {"a": self.account_id}
        ).one_or_none()
        if account is None:
            raise ValueError(f"no account with id {self.account_id}")
        if account.retired_at is not None:
            raise ValueError(f"'{account.name}' no longer counts towards the portfolio")
        self.account_name = str(account.name)
        known_at = stored.raw.fetched_at  # when StockPad got the file
        for seq, lot in enumerate(export.lots):
            conn.execute(
                text(
                    """
                    INSERT INTO realized_gain (
                        account_id, tax_year, seq, symbol, qty, acquired_on, sold_on, proceeds,
                        cost_basis, wash_sale, gain, term, known_at, doc_id)
                    VALUES (:a, :y, :seq, :sy, :q, :acq, :sold, :p, :c, :w, :g, :t, :k, :doc)
                    ON CONFLICT (account_id, doc_id, seq) DO NOTHING
                    """
                ),
                {
                    "a": self.account_id,
                    "y": self.tax_year,
                    "seq": seq,
                    "sy": lot.symbol,
                    "q": lot.qty,
                    "acq": lot.acquired_on,
                    "sold": lot.sold_on,
                    "p": lot.proceeds,
                    "c": lot.cost_basis,
                    "w": lot.wash_sale,
                    "g": lot.gain,
                    "t": lot.term,
                    "k": known_at,
                    "doc": stored.doc_id,
                },
            )
        self.imported = export
