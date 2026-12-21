"""The general-market watchlist: what the ticker tape shows besides your holdings.

The four broad index funds (S&P 500, Nasdaq 100, Dow, Russell 2000) and the largest US companies
by market value. The prices worker streams their minute bars with your holdings', so the tape moves
during the day; Massive's daily closes already cover every ticker. Edit the list here: both the
worker and `GET /market/tape` read it. Alpaca's free stream takes at most 30 symbols, and your
holdings come first.
"""

from sqlalchemy import Connection, text

INDEXES = ("SPY", "QQQ", "DIA", "IWM")
LEADERS = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "JPM")
MARKET_TAPE = INDEXES + LEADERS


def market_securities(conn: Connection, tickers: tuple[str, ...] = MARKET_TAPE) -> dict[str, int]:
    """Ticker -> entity for the watchlist, from each ticker's current alias. A ticker with no
    current alias is left out rather than guessed."""
    rows = conn.execute(
        text(
            """
            SELECT DISTINCT ON (alias) alias, entity_id FROM entity_alias
            WHERE kind = 'ticker' AND valid_to IS NULL AND alias = ANY(:t)
            ORDER BY alias, entity_id
            """
        ),
        {"t": list(tickers)},
    ).all()
    found = {str(r.alias): int(r.entity_id) for r in rows}
    return {t: found[t] for t in tickers if t in found}
