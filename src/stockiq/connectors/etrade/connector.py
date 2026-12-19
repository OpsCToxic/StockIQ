"""Holdings straight from the E*TRADE API (ADR 0017): every open account's positions, lots and
cash in one sync.

One sync is one raw payload, a bundle of E*TRADE's responses exactly as they arrived (the accounts
list, each account's portfolio pages and its balance). The bundle is stored before anything is
parsed, so a sync that fails to parse can be replayed from storage without signing in again.

Each E*TRADE account becomes its own account row, keyed on a hash of the account number. The
import is all or nothing across accounts: it refuses an account whose positions plus cash do not
add up to E*TRADE's own account value, a position it cannot place (an option, a bond), and a symbol
that does not map to exactly one entity. The first successful sync retires the account the CSV
import used, so nothing is counted twice (`connectors/snapshot.py`).
"""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection

from stockiq.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockiq.connectors.etrade.client import EtradeClient
from stockiq.connectors.etrade.models import (
    EtradeAccount,
    EtradeLot,
    EtradePosition,
    EtradeRecord,
    EtradeSync,
)
from stockiq.connectors.snapshot import (
    Lot,
    Position,
    live_accounts,
    resolve_symbols,
    retire_accounts,
    write_snapshot,
)
from stockiq.entities.resolver import Mention, Resolution

BROKER = "etrade"  # the same broker the CSV import writes, so the two can never both count
BUNDLE_VERSION = 1
MAX_PAGES = 100
# Stocks, ETFs, mutual funds and money-market funds. An option or bond would need its own
# exposure model; importing one by its ticker would count it as the company's stock.
SUPPORTED_TYPES = {"EQ", "MF", "MMF"}
# The portfolio and the balance are two calls moments apart, so during market hours the two
# totals drift a little. Anything larger than this means a position or the cash is missing.
TOLERANCE_ABS = Decimal("1.00")
TOLERANCE_REL = Decimal("0.0025")
ZERO = Decimal(0)


def account_key(account_id: str) -> str:
    """The account's identity in StockIQ: stable across syncs, and not the account number."""
    return hashlib.sha256(f"etrade:{account_id}".encode()).hexdigest()[:32]


def build_bundle(
    fetched_at: datetime,
    accounts: bytes,
    portfolios: dict[str, list[bytes]],
    balances: dict[str, bytes],
) -> bytes:
    """The raw payload of one sync. Response bodies are kept as text, unparsed."""
    return json.dumps(
        {
            "version": BUNDLE_VERSION,
            "fetched_at": fetched_at.isoformat(),
            "accounts": accounts.decode("utf-8"),
            "portfolios": {k: [p.decode("utf-8") for p in v] for k, v in portfolios.items()},
            "balances": {k: v.decode("utf-8") for k, v in balances.items()},
        },
        indent=1,
    ).encode("utf-8")


def _loads(body: str) -> Any:
    return json.loads(body, parse_float=Decimal, parse_int=Decimal)


def _account_rows(accounts_body: str) -> list[dict[str, Any]]:
    try:
        rows = _loads(accounts_body)["AccountListResponse"]["Accounts"]["Account"]
    except (KeyError, TypeError) as e:
        raise ValueError("the accounts list has no AccountListResponse.Accounts.Account") from e
    return list(rows)


def _is_closed(row: dict[str, Any]) -> bool:
    return str(row.get("accountStatus", "")).upper() == "CLOSED"


def _name(row: dict[str, Any]) -> str:
    label = row.get("accountDesc") or row.get("accountName") or row.get("accountType") or "Account"
    return f"{str(label).strip()} ...{str(row['accountId'])[-4:]}"


def _decimal(value: Any, what: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{what} is missing or not a number: {value!r}")
    return value


def _next_page(page_body: str) -> str | None:
    portfolios = _loads(page_body).get("PortfolioResponse", {}).get("AccountPortfolio") or [{}]
    following = portfolios[0].get("nextPageNo")
    return str(following) if following else None


def _parse_account(
    row: dict[str, Any], pages: list[str], balance_body: str | None
) -> EtradeAccount:
    name = _name(row)
    held: dict[str, EtradePosition] = {}
    lots: list[EtradeLot] = []
    lots_without_date = 0
    unsupported: list[str] = []
    totals: dict[str, Any] = {}
    for page in pages:
        response = _loads(page).get("PortfolioResponse", {})
        totals = response.get("Totals") or totals
        for portfolio in response.get("AccountPortfolio") or []:
            for p in portfolio.get("Position") or []:
                product = p.get("Product") or {}
                symbol = str(product.get("symbol", "")).strip().upper()
                kind = str(product.get("securityType", "")).upper()
                if kind not in SUPPORTED_TYPES or not symbol:
                    unsupported.append(f"{symbol or p.get('symbolDescription')} ({kind or '?'})")
                    continue
                cost = p.get("totalCost")
                position = EtradePosition(
                    symbol=symbol,
                    qty=_decimal(p.get("quantity"), f"{name} {symbol} quantity"),
                    market_value=_decimal(p.get("marketValue"), f"{name} {symbol} marketValue"),
                    cost_basis=cost if isinstance(cost, Decimal) else None,
                )
                earlier = held.get(symbol)
                if earlier is not None:  # E*TRADE can list one symbol twice; holding is one row
                    both = earlier.cost_basis is not None and position.cost_basis is not None
                    position = EtradePosition(
                        symbol=symbol,
                        qty=earlier.qty + position.qty,
                        market_value=earlier.market_value + position.market_value,
                        cost_basis=(earlier.cost_basis or ZERO) + (position.cost_basis or ZERO)
                        if both
                        else None,
                    )
                held[symbol] = position
                for lot in p.get("positionLot") or []:
                    acquired = lot.get("acquiredDate")
                    if not isinstance(acquired, Decimal) or acquired <= 0:
                        lots_without_date += 1
                        continue
                    lot_cost = lot.get("totalCost")
                    lots.append(
                        EtradeLot(
                            symbol=symbol,
                            lot_id=str(lot["positionLotId"]),
                            acquired_at=datetime.fromtimestamp(float(acquired) / 1000, UTC),
                            qty=_decimal(lot.get("remainingQty"), f"{name} {symbol} lot quantity"),
                            cost_basis=lot_cost if isinstance(lot_cost, Decimal) else None,
                        )
                    )
    if unsupported:
        raise ValueError(
            f"cannot import '{name}': it holds positions StockIQ does not handle yet "
            f"(only stocks and funds): {', '.join(unsupported)}"
        )

    if balance_body is None:
        raise ValueError(f"no balance response for '{name}'; cannot check the account adds up")
    computed = _loads(balance_body).get("BalanceResponse", {}).get("Computed") or {}
    reported = (computed.get("RealTimeValues") or {}).get("totalAccountValue")
    if not isinstance(reported, Decimal):
        raise ValueError(
            f"the balance for '{name}' has no total account value; cannot check it adds up"
        )
    # The portfolio page's own cash figure when it gives one (the number the CSV export showed),
    # otherwise the balance's.
    if isinstance(totals.get("cashBalance"), Decimal):
        cash, cash_source = totals["cashBalance"], "portfolio Totals.cashBalance"
    elif isinstance(computed.get("cashBalance"), Decimal):
        cash, cash_source = computed["cashBalance"], "balance Computed.cashBalance"
    else:
        raise ValueError(f"no cash balance in E*TRADE's responses for '{name}'")

    account = EtradeAccount(
        external_id=account_key(str(row["accountId"])),
        name=name,
        positions=list(held.values()),
        lots=lots,
        lots_without_date=lots_without_date,
        cash=cash,
        cash_source=cash_source,
        reported_total=reported,
    )
    allowed = max(TOLERANCE_ABS, abs(reported) * TOLERANCE_REL)
    if abs(account.total_value - reported) > allowed:
        raise ValueError(
            f"'{name}' does not add up: positions "
            f"{account.total_value - cash} + cash {cash} ({cash_source}) = {account.total_value}, "
            f"but E*TRADE's account value is {reported}"
        )
    return account


def parse_bundle(body: bytes) -> EtradeSync:
    bundle = json.loads(body)
    if bundle.get("version") != BUNDLE_VERSION:
        raise ValueError(f"unknown E*TRADE bundle version: {bundle.get('version')!r}")
    accounts: list[EtradeAccount] = []
    closed: list[tuple[str, str]] = []
    for row in _account_rows(bundle["accounts"]):
        if _is_closed(row):
            closed.append((account_key(str(row["accountId"])), _name(row)))
            continue
        key = str(row["accountIdKey"])
        accounts.append(
            _parse_account(row, bundle["portfolios"].get(key, []), bundle["balances"].get(key))
        )
    if not accounts:
        raise ValueError("E*TRADE returned no open accounts")
    return EtradeSync(
        fetched_at=datetime.fromisoformat(bundle["fetched_at"]), accounts=accounts, closed=closed
    )


class EtradeConnector(BaseConnector[EtradeRecord]):
    name = "etrade"
    schedule = "batch"

    def __init__(self, source: EtradeClient | bytes) -> None:
        # A signed-in client (a live sync), or a stored bundle's bytes (a replay: re-parse what
        # was already fetched, without calling E*TRADE).
        self._source = source
        self.raw: RawPayload | None = None  # set by fetch; kept so a failed import can be replayed
        self.imported: EtradeSync | None = None
        self.retired: list[str] = []  # accounts this run stopped counting
        # File-import accounts this run replaces: (name, snapshot time, last total), so the
        # hand-over can be checked by eye. A gap means the API did not return some of the money.
        self.replaced: list[tuple[str, datetime, Decimal]] = []
        # Linked accounts E*TRADE did not list this time (not closed either). They keep counting
        # from their last snapshot; a short response must not drop money.
        self.missing: list[tuple[str, datetime]] = []
        self.unresolved: list[tuple[Mention, Resolution]] = []

    async def _download(self, client: EtradeClient) -> bytes:
        fetched_at = datetime.now(UTC)
        accounts = await client.accounts()
        portfolios: dict[str, list[bytes]] = {}
        balances: dict[str, bytes] = {}
        for row in _account_rows(accounts.decode("utf-8")):
            if _is_closed(row):
                continue
            key = str(row["accountIdKey"])
            pages: list[bytes] = []
            page: str | None = None
            seen: set[str] = set()
            while len(pages) < MAX_PAGES:
                body = await client.portfolio_page(key, page)
                if body is None:
                    break
                pages.append(body)
                page = _next_page(body.decode("utf-8"))
                if page is None or page in seen:
                    break
                seen.add(page)
            portfolios[key] = pages
            balances[key] = await client.balance(key, str(row.get("institutionType", "BROKERAGE")))
        return build_bundle(fetched_at, accounts, portfolios, balances)

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        if isinstance(self._source, bytes):
            body = self._source
        else:
            body = await self._download(self._source)
        # Only the envelope is read here: the bundle is stored even if its contents do not parse.
        fetched_at = datetime.fromisoformat(json.loads(body)["fetched_at"])
        digest = hashlib.sha256(body).hexdigest()[:16]
        self.raw = RawPayload(
            source_id=f"{fetched_at:%Y%m%dT%H%M%S}-{digest}",
            ext="json",
            body=body,
            fetched_at=fetched_at,
            published_at=fetched_at,
            kind="etrade_api_sync",
        )
        return [self.raw], {"last_sync": fetched_at.isoformat()}

    def parse(self, raw: RawPayload) -> list[EtradeRecord]:
        return [parse_bundle(raw.body)]

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[EtradeRecord]) -> None:
        (sync,) = records
        known_at = sync.fetched_at  # when StockIQ got the data; also the snapshot's as_of
        symbols = sorted({p.symbol for a in sync.accounts for p in a.positions})
        resolved = resolve_symbols(conn, symbols, known_at)
        self.unresolved = resolved.unresolved
        if self.unresolved:
            # A partial portfolio would be wrong, so nothing is imported. The caller queues these
            # for review (this transaction rolls back) and the stored bundle can be replayed.
            names = "; ".join(f"{m.ticker}: {r.method}" for m, r in self.unresolved)
            raise ValueError(f"cannot import, unresolved symbols: {names}")

        before = live_accounts(conn, BROKER)
        unlinked = [a for a in before if a.external_id is None]
        # Retirement is stamped with this sync's fetch time. Replaying an old sync over a file
        # import made after it would discard that import and change past answers.
        newer = [a.name for a in unlinked if a.known_at > known_at]
        if newer:
            raise ValueError(
                f"cannot import a sync fetched at {known_at:%Y-%m-%d %H:%M %Z}: {newer} was "
                "imported from a file after that. Run a new sync instead of replaying this one."
            )
        self.replaced = [(a.name, a.snapshot_as_of, a.total) for a in unlinked]
        reported = {a.external_id for a in sync.accounts} | {key for key, _ in sync.closed}
        self.missing = [
            (a.name, a.snapshot_as_of)
            for a in before
            if a.external_id is not None and a.external_id not in reported
        ]
        for account in sync.accounts:
            write_snapshot(
                conn,
                broker=BROKER,
                account_name=account.name,
                external_id=account.external_id,
                as_of=sync.fetched_at,
                known_at=known_at,
                doc_id=stored.doc_id,
                positions=[
                    Position(p.symbol, p.qty, p.market_value, p.cost_basis)
                    for p in account.positions
                ],
                lots=[
                    Lot(lot.symbol, lot.lot_id, lot.acquired_at, lot.qty, lot.cost_basis)
                    for lot in account.lots
                ],
                cash=account.cash,
                resolved=resolved.by_symbol,
            )
        self.retired = retire_accounts(
            conn,
            broker=BROKER,
            known_at=known_at,
            reason="replaced by the E*TRADE API sync",
        )
        if sync.closed:
            self.retired += retire_accounts(
                conn,
                broker=BROKER,
                known_at=known_at,
                reason="E*TRADE reports the account closed",
                external_ids=[external_id for external_id, _ in sync.closed],
            )
        self.imported = sync
