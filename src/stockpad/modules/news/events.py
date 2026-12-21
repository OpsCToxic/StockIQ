"""Event typing for news: keyword rules, not the LLM (invariant 8: high-volume classification uses
the cheap path).

An article gets the first matching type from the spec's list: M&A, regulatory, litigation, labor,
supply disruption, guidance (results and outlook), product, macro. The matching rule's name is
stored with the type, so a wrong label can be traced to the rule that made it. These rules are
coarse and their accuracy has not been measured: a labelled sample comes before anyone relies on
the types for more than ranking.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    event_type: str
    name: str
    pattern: re.Pattern[str]


def _rule(event_type: str, name: str, pattern: str) -> Rule:
    return Rule(event_type, name, re.compile(pattern, re.IGNORECASE))


# Order matters: the first match wins, so the more specific types come first.
RULES: tuple[Rule, ...] = (
    _rule(
        "solicitation",
        "law_firm",
        r"\b(law firm|investor (alert|news|reminder|notice)|"
        r"shareholder (alert|action|reminder|rights)|"
        r"class action (lawsuit )?(against|deadline|reminder|filed)|"
        r"(investors?|shareholders?) (that|who) (lost|suffered|incurred)|"
        r"recover (your|their) (losses|investment)s?|"
        r"to secure counsel)\b",
    ),
    _rule(
        "opinion",
        "buy_or_not",
        r"\b(better buy|should you buy|should you\?|reasons to buy|stocks? to buy|"
        r"buy and hold|is it (time|too late) to buy|time to buy|worth buying|no-brainer|"
        r"millionaire|forever|i'd buy|i'm buying|could make you)",
    ),
    _rule(
        "m_and_a",
        "deal",
        r"\b(acquir\w*|acquisition|merger|merges?|takeover|buyout|tender offer|divest\w*|"
        r"spin-?off)\b",
    ),
    _rule(
        "regulatory",
        "regulator",
        r"\b(SEC|FDA|FTC|DOJ|NHTSA|FCC|regulators?|regulatory|antitrust|investigation|"
        r"recall\w*|tariffs?|sanctions?|export (ban|controls?))\b",
    ),
    _rule(
        "litigation",
        "court",
        r"\b(lawsuits?|sues?|sued|settle(s|d|ment)?|class[- ]action|court|judge|ruling|verdict|"
        r"indict\w*|subpoena\w*)\b",
    ),
    _rule(
        "labor",
        "workforce",
        r"\b(strikes?|union|layoffs?|laid off|job cuts|hiring freeze|walkout)\b",
    ),
    _rule(
        "supply_disruption",
        "supply",
        r"\b(shortages?|supply chain|disruptions?|production (halt|pause|cut)|factory "
        r"(fire|shutdown)|shipment delay\w*|outage)\b",
    ),
    _rule(
        "guidance",
        "results",
        r"\b(guidance|outlook|forecasts?|earnings|quarterly results|revenue|profit|EPS|deliveries|"
        r"beats?|misses?|estimates?)\b",
    ),
    _rule(
        "product",
        "launch",
        r"\b(launch\w*|unveil\w*|rolls? out|rollout|new (model|product|version)|robotaxi|"
        r"release[sd]?)\b",
    ),
    _rule(
        "macro",
        "macro",
        r"\b(the Fed|Federal Reserve|interest rates?|inflation|CPI|jobs report|recession|GDP|"
        r"oil prices?|stock market (today|midday))\b",
    ),
)


def classify(title: str, summary: str | None) -> tuple[str | None, str]:
    """The event type and the name of the rule that gave it, or (None, "none").

    The headline says what the story is about, so it is read first; the summary only
    decides when the headline matches nothing ("Company X Announces Earnings Release" is
    results news even if its summary mentions an acquisition).
    """
    for text in (title, summary or ""):
        for rule in RULES:
            if rule.pattern.search(text):
                return rule.event_type, rule.name
    return None, "none"
