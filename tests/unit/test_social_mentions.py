"""Which tickers count in a Reddit post (invariant 6): bare ones only with finance context."""

from stockiq.entities.mentions import NameIndex
from stockiq.modules.sentiment.social import AMBIGUOUS_TICKERS, extract_post, shouting

INDEX = NameIndex({"tesla", "nvidia"})


def _keys(title: str, excerpt: str = "") -> set[tuple[str, str]]:
    return {(m.kind, m.key) for m in extract_post(title, excerpt, INDEX)}


def test_a_bare_ticker_counts_with_finance_context() -> None:
    assert ("bare_ticker", "NVDA") in _keys("Bought NVDA calls before earnings")


def test_a_bare_ticker_without_finance_context_does_not_count() -> None:
    assert ("bare_ticker", "NVDA") not in _keys("NVDA is my cat's name")


def test_ambiguous_words_never_count_bare_but_count_as_cashtags() -> None:
    keys = _keys("ALL IN on $ALL? buying shares of IT and AI", "")
    assert ("bare_ticker", "ALL") not in keys and ("bare_ticker", "AI") not in keys
    assert ("cashtag", "ALL") in keys
    assert {"AI", "ALL", "NOW", "IT", "ON", "DD", "YOLO"} <= AMBIGUOUS_TICKERS


def test_a_shouting_post_gives_no_bare_tickers() -> None:
    assert shouting("AND THE NEXT IS. HUGE MOVE")
    assert not any(k == "bare_ticker" for k, _ in _keys("BUY THE DIP NOW SHARES MOON", ""))


def test_a_cashtag_is_not_counted_twice_as_a_bare_ticker() -> None:
    kinds = [m.kind for m in extract_post("$TSLA shares: TSLA to the moon", "", INDEX)]
    assert kinds.count("cashtag") == 1 and "bare_ticker" not in kinds


def test_company_names_still_count() -> None:
    assert ("name", "tesla") in _keys("Tesla deliveries beat, shares up")
