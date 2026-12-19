"""Find company mentions in a headline and a short summary (ADR 0015, "Matching" steps 1 and 3).

A dictionary scan against our own entity names plus cashtags and exchange-tagged tickers, no NER
model. What this module finds are surface mentions; deciding which company each one is, and how
sure we are, is the resolver's job (`tagging.py`).

Bare-word tickers (AI, ALL, NOW, IT...) are never extracted: a ticker counts only as a cashtag
(`$TSLA`) or next to an exchange (`NASDAQ: TSLA`), so invariant 6 holds by construction and no
stop-list is needed. A company name made of one word (Apple, Block, Target) is also a common word,
so the tagging stage trusts it only with finance context in the text or a second signal.
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import Connection, text

from stockiq.entities.names import normalize_name

CASHTAG = re.compile(r"(?<![A-Za-z0-9$])\$([A-Z]{1,5})\b")
EXCHANGE = re.compile(
    r"\b(?:NASDAQ|NYSE(?:\s+American|\s+Arca)?|AMEX|OTCQB|OTCQX|OTC)\s*[:\-]\s*"
    r"([A-Z]{1,5}(?:\.[A-Z])?)\b"
)
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9&'’]*")
MAX_NAME_TOKENS = 5
# Words that make a one-word company name read as a company and not as everyday English.
FINANCE_WORDS = frozenset(
    "stock stocks share shares earnings quarter quarterly revenue profit profits ceo cfo investor "
    "investors nasdaq nyse analyst analysts dividend ipo acquisition guidance outlook shareholders "
    "sec etf".split()
)


@dataclass(frozen=True)
class SurfaceMention:
    kind: str  # "cashtag" | "exchange_ticker" | "name"
    surface: str  # the text as written
    key: str  # an upper-case ticker, or a normalised name
    in_headline: bool
    single_word: bool = False
    finance_context: bool = True  # finance words appear in the text (matters for one-word names)


AMBIGUOUS_NAMES_FILE = Path(__file__).parents[2] / "entities" / "ambiguous_names.txt"


def load_ambiguous_names(path: Path = AMBIGUOUS_NAMES_FILE) -> frozenset[str]:
    """Names that are never a company mention: exchanges, indexes and everyday phrases."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(
        normalize_name(s) for s in map(str.strip, lines) if s and not s.startswith("#")
    )


class NameIndex:
    """The normalised company names we can recognise in text."""

    def __init__(self, names: set[str]) -> None:
        self.names = names

    @classmethod
    def load(cls, conn: Connection) -> "NameIndex":
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT a.alias FROM entity_alias a JOIN entity e ON e.id = a.entity_id
                WHERE a.kind = 'name' AND a.valid_to IS NULL AND e.type = 'company'
                """
            )
        ).scalars()
        return cls({str(r) for r in rows if r} - load_ambiguous_names())


def _tokens(text_: str) -> list[tuple[str, str]]:
    """(original, normalised) word pairs, the way names are normalised."""
    out = []
    for original in TOKEN.findall(text_):
        norm = re.sub(r"['’]", "", original.casefold())
        out.append((original, norm))
    return out


def _name_mentions(text_: str, index: NameIndex, in_headline: bool) -> list[SurfaceMention]:
    words = _tokens(text_)
    found: list[SurfaceMention] = []
    i = 0
    while i < len(words):
        for n in range(min(MAX_NAME_TOKENS, len(words) - i), 0, -1):
            window = words[i : i + n]
            key = normalize_name(" ".join(w[1] for w in window))
            if n > 1 and normalize_name(" ".join(w[1] for w in window[:-1])) == key:
                continue  # the last word adds nothing ("Tesla Inc", "apple and"): try the shorter
            if key in index.names:
                single = n == 1
                if single and not window[0][0][0].isupper():
                    continue  # "apple" in running text is a fruit
                found.append(
                    SurfaceMention("name", " ".join(w[0] for w in window), key, in_headline, single)
                )
                i += n
                break
        else:
            i += 1
            continue
    return found


def extract(title: str, summary: str | None, index: NameIndex) -> list[SurfaceMention]:
    """Surface mentions in the headline and the summary, each marked by where it was found."""
    out: list[SurfaceMention] = []
    seen: set[tuple[str, str]] = set()
    finance = bool(
        FINANCE_WORDS & {w.casefold() for w in re.findall(r"[A-Za-z]+", f"{title} {summary or ''}")}
    )
    for part, in_headline in ((title, True), (summary or "", False)):
        for pattern, kind in ((CASHTAG, "cashtag"), (EXCHANGE, "exchange_ticker")):
            for m in pattern.finditer(part):
                mention = SurfaceMention(kind, m.group(1), m.group(1).upper(), in_headline)
                if (mention.kind, mention.key) not in seen:
                    seen.add((mention.kind, mention.key))
                    out.append(mention)
        for mention in _name_mentions(part, index, in_headline):
            if ("name", mention.key) not in seen:
                seen.add(("name", mention.key))
                out.append(replace(mention, finance_context=finance))
    return out
