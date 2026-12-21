"""Holdings straight from the E*TRADE API (ADR 0017): every open account's positions, lots and
cash in one sync, and its transactions since the start of last year (ADR 0028).

One sync is one raw payload, a bundle of E*TRADE's responses exactly as they arrived (the accounts
list, each account's portfolio pages, its balance and its transaction pages). The bundle is stored
before anything is parsed, so a sync that fails to parse can be replayed from storage without
signing in again. A transactions call that E*TRADE refuses is recorded in the bundle and reported;
it does not stop the holdings import.

Each E*TRADE account becomes its own account row, keyed on a hash of the account number. The
import is all or nothing across accounts: it refuses an account whose positions plus cash do not
add up to E*TRADE's own account value, a position it cannot place (an option, a bond), and a symbol
that does not map to exactly one entity. The first successful sync retires the account the CSV
import used, so nothing is counted twice (`connectors/snapshot.py`).
"""

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Connection, text

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.etrade.client import TRANSACTIONS_PAGE, EtradeClient, error_reason
from stockpad.connectors.etrade.models import (
    EtradeAccount,
    EtradeLot,
    EtradePosition,
    EtradeRecord,
    EtradeSync,
    EtradeTransaction,
)
from stockpad.connectors.snapshot import (
    Lot,
    Position,
    live_accounts,
    resolve_symbols,
    retire_accounts,
    write_snapshot,
)
from stockpad.entities.resolver import Mention, Resolution

BROKER = "etrade"  # the same broker the CSV import writes, so the two can never both count
BUNDLE_VERSION = 2  # 2 added transactions; version 1 bundles still replay, without them
MAX_PAGES = 100
NY = ZoneInfo("America/New_York")
# Stocks, ETFs, mutual funds and money-market funds. An option or bond would need its own
# exposure model; importing one by its ticker would count it as the company's stock.
SUPPORTED_TYPES = {"EQ", "MF", "MMF"}
# The portfolio and the balance are two calls moments apart, so during market hours the two
# totals drift a little. Anything larger than this means a position or the cash is missing.
TOLERANCE_ABS = Decimal("1.00")
TOLERANCE_REL = Decimal("0.0025")
ZERO = Decimal(0)


def account_key(account_id: str) -> str:
    """The account's identity in StockPad: stable across syncs, and not the account number."""
    return hashlib.sha256(f"etrade:{account_id}".encode()).hexdigest()[:32]


def transactions_window(fetched_at: datetime) -> tuple[date, date]:
    """The start of last year to today, US Eastern: this year and last in full, and inside the
    two years of history E*TRADE serves."""
    today = fetched_at.astimezone(NY).date()
    return date(today.year - 1, 1, 1), today


def build_bundle(
    fetched_at: datetime,
    accounts: bytes,
    portfolios: dict[str, list[bytes]],
    balances: dict[str, bytes],
    transactions: dict[str, list[bytes]] | None = None,
    transaction_errors: dict[str, str] | None = None,
) -> bytes:
    """The raw payload of one sync. Response bodies are kept as text, unparsed."""
    start, end = transactions_window(fetched_at)
    return json.dumps(
        {
            "version": BUNDLE_VERSION,
            "fetched_at": fetched_at.isoformat(),
            "accounts": accounts.decode("utf-8"),
            "portfolios": {k: [p.decode("utf-8") for p in v] for k, v in portfolios.items()},
            "balances": {k: v.decode("utf-8") for k, v in balances.items()},
            "transactions_window": [start.isoformat(), end.isoformat()],
            "transactions": {
                k: [p.decode("utf-8") for p in v] for k, v in (transactions or {}).items()
            },
            "transaction_errors": transaction_errors or {},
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


def _transaction_list(body: str) -> dict[str, Any]:
    return _loads(body).get("TransactionListResponse") or {}


def _next_marker(page_body: str) -> str | None:
    """The marker for the next page, or None at the end. E*TRADE's `moreTransactions` says false
    on a full page with more behind it (seen 2026-12-21: 50 of 101 sent, "more" false), so a full
    page means ask again, as its documentation's paging note says: stop on a short page."""
    response = _transaction_list(page_body)
    marker = response.get("marker")
    if not marker:
        return None
    count = response.get("transactionCount")
    full = isinstance(count, Decimal) and count >= TRANSACTIONS_PAGE
    if str(response.get("moreTransactions")).lower() == "true" or full:
        return str(marker)
    return None


def _epoch_date(value: Any) -> date | None:
    """E*TRADE's dates are epoch milliseconds; the day is the US Eastern one."""
    if not isinstance(value, Decimal) or value <= 0:
        return None
    return datetime.fromtimestamp(float(value) / 1000, UTC).astimezone(NY).date()


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


def _number(value: Any) -> Decimal | None:
    return value if isinstance(value, Decimal) else None


def _parse_transactions(name: str, pages: list[str]) -> list[EtradeTransaction]:
    seen: dict[str, EtradeTransaction] = {}
    for page in pages:
        rows = _transaction_list(page).get("Transaction") or []
        for t in [rows] if isinstance(rows, dict) else rows:
            source_id = _text(t.get("transactionId"))
            day = _epoch_date(t.get("transactionDate"))
            if source_id is None or day is None:
                raise ValueError(f"a transaction in '{name}' has no id or date: {t!r}")
            # The list example spells these in lower case, the details model in title case.
            brokerage = t.get("brokerage") or t.get("Brokerage") or {}
            product = brokerage.get("product") or brokerage.get("Product") or {}
            symbol = _text(product.get("symbol"))
            seen[source_id] = EtradeTransaction(
                source_id=source_id,
                transaction_date=day,
                post_date=_epoch_date(t.get("postDate")),
                type=_text(t.get("transactionType")) or "Unknown",
                description=_text(t.get("description")),
                symbol=symbol.upper() if symbol else None,
                security_type=_text(product.get("securityType")),
                qty=_number(brokerage.get("quantity")),
                price=_number(brokerage.get("price")),
                amount=_decimal(t.get("amount"), f"{name} transaction {source_id} amount"),
                fee=_number(brokerage.get("fee")),
            )
    return sorted(seen.values(), key=lambda t: (t.transaction_date, t.source_id))


def _parse_account(
    row: dict[str, Any],
    pages: list[str],
    balance_body: str | None,
    transaction_pages: list[str] | None = None,
    transactions_error: str | None = None,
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
            f"cannot import '{name}': it holds positions StockPad does not handle yet "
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
        transactions=_parse_transactions(name, transaction_pages or []),
        transactions_error=transactions_error,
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
    if bundle.get("version") not in (1, BUNDLE_VERSION):
        raise ValueError(f"unknown E*TRADE bundle version: {bundle.get('version')!r}")
    accounts: list[EtradeAccount] = []
    closed: list[tuple[str, str]] = []
    transactions = bundle.get("transactions", {})
    errors = bundle.get("transaction_errors", {})
    for row in _account_rows(bundle["accounts"]):
        if _is_closed(row):
            closed.append((account_key(str(row["accountId"])), _name(row)))
            continue
        key = str(row["accountIdKey"])
        accounts.append(
            _parse_account(
                row,
                bundle["portfolios"].get(key, []),
                bundle["balances"].get(key),
                transactions.get(key, []),
                errors.get(key),
            )
        )
    if not accounts:
        raise ValueError("E*TRADE returned no open accounts")
    window = bundle.get("transactions_window")
    return EtradeSync(
        fetched_at=datetime.fromisoformat(bundle["fetched_at"]),
        accounts=accounts,
        closed=closed,
        transactions_window=(date.fromisoformat(window[0]), date.fromisoformat(window[1]))
        if window
        else None,
    )


_VERSION_FIELDS = (
    "transaction_date",
    "post_date",
    "type",
    "description",
    "symbol",
    "security_type",
    "qty",
    "price",
    "amount",
    "fee",
)


def write_transactions(
    conn: Connection,
    account_id: int,
    transactions: list[EtradeTransaction],
    known_at: datetime,
    doc_id: int | None,
) -> int:
    """Store each transaction as a version, like edges: a new row only when it differs from the
    version in effect at `known_at`. A transaction E*TRADE later corrects gets a second row with
    the later time, so a read as of before the correction still sees what was known then. A replay
    of the same sync, or an older one, adds nothing that was already known. Returns how many
    versions were added."""
    versions: dict[str, list[tuple[datetime, tuple[Any, ...]]]] = {}
    for r in conn.execute(
        text(
            f"""
            SELECT source_id, known_at, {", ".join(_VERSION_FIELDS)} FROM account_transaction
            WHERE account_id = :a ORDER BY known_at
            """  # noqa: S608  (the field names are the constants above)
        ),
        {"a": account_id},
    ):
        versions.setdefault(str(r.source_id), []).append(
            (r.known_at, tuple(getattr(r, f) for f in _VERSION_FIELDS))
        )
    written = 0
    for t in transactions:
        values = tuple(getattr(t, f) for f in _VERSION_FIELDS)
        earlier = [v for when, v in versions.get(t.source_id, []) if when <= known_at]
        if earlier and earlier[-1] == values:
            continue
        row = conn.execute(
            text(
                """
                INSERT INTO account_transaction (
                    account_id, source_id, transaction_date, post_date, type, description,
                    symbol, security_type, qty, price, amount, fee, known_at, doc_id)
                VALUES (:a, :sid, :d, :pd, :ty, :de, :sy, :st, :q, :p, :am, :f, :k, :doc)
                ON CONFLICT (account_id, source_id, known_at) DO NOTHING
                RETURNING id
                """
            ),
            {
                "a": account_id,
                "sid": t.source_id,
                "d": t.transaction_date,
                "pd": t.post_date,
                "ty": t.type,
                "de": t.description,
                "sy": t.symbol,
                "st": t.security_type,
                "q": t.qty,
                "p": t.price,
                "am": t.amount,
                "f": t.fee,
                "k": known_at,
                "doc": doc_id,
            },
        ).one_or_none()
        written += row is not None
    return written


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
        self.transactions_written = 0  # new or corrected transactions this run stored

    async def _transaction_pages(
        self, client: EtradeClient, key: str, start: date, end: date
    ) -> tuple[list[bytes], str | None]:
        """The pages, and why the list is incomplete (None when it is not)."""
        pages: list[bytes] = []
        marker: str | None = None
        seen: set[str] = set()
        while True:
            if len(pages) >= MAX_PAGES:
                return pages, f"stopped after {MAX_PAGES} pages; older transactions were not read"
            body = await client.transactions_page(key, start, end, marker)
            if body is None:
                return pages, None
            pages.append(body)
            marker = _next_marker(body.decode("utf-8"))
            if marker is None or marker in seen:
                return pages, None
            seen.add(marker)

    async def _download(self, client: EtradeClient) -> bytes:
        fetched_at = datetime.now(UTC)
        start, end = transactions_window(fetched_at)
        accounts = await client.accounts()
        portfolios: dict[str, list[bytes]] = {}
        balances: dict[str, bytes] = {}
        transactions: dict[str, list[bytes]] = {}
        transaction_errors: dict[str, str] = {}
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
            try:
                transactions[key], short = await self._transaction_pages(client, key, start, end)
                if short:
                    transaction_errors[key] = short
            except httpx.HTTPStatusError as e:
                # Holdings still import; the run reports that this account's history is missing.
                transaction_errors[key] = (
                    f"HTTP {e.response.status_code}. {error_reason(e.response.text)}"
                )
        return build_bundle(
            fetched_at, accounts, portfolios, balances, transactions, transaction_errors
        )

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
        known_at = sync.fetched_at  # when StockPad got the data; also the snapshot's as_of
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
            account_id = write_snapshot(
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
            if sync.transactions_window is not None:
                self.transactions_written += write_transactions(
                    conn, account_id, account.transactions, known_at, stored.doc_id
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO transaction_sync (account_id, doc_id, window_start, window_end,
                                                      transactions, error, known_at)
                        VALUES (:a, :doc, :s, :e, :n, :err, :k)
                        ON CONFLICT (account_id, doc_id) DO NOTHING
                        """
                    ),
                    {
                        "a": account_id,
                        "doc": stored.doc_id,
                        "s": sync.transactions_window[0],
                        "e": sync.transactions_window[1],
                        "n": len(account.transactions),
                        "err": account.transactions_error,
                        "k": known_at,
                    },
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
