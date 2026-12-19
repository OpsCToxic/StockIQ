import pytest

from stockiq.modules.news.events import RULES, classify
from stockiq.modules.news.mentions import NameIndex, extract, load_ambiguous_names
from stockiq.modules.news.scoring import SEVERITY, Story

INDEX = NameIndex({"tesla", "apple", "meta platforms", "nvidia", "advanced micro devices"})


def keys(title: str, summary: str | None = None) -> list[tuple[str, str]]:
    return [(m.kind, m.key) for m in extract(title, summary, INDEX)]


def test_a_cashtag_is_a_ticker_mention() -> None:
    assert keys("Why $TSLA fell today") == [("cashtag", "TSLA")]


def test_an_exchange_tagged_ticker_is_a_ticker_mention() -> None:
    assert ("exchange_ticker", "NVDA") in keys(
        "Nvidia Corporation (NASDAQ: NVDA) announces results"
    )
    assert keys("Company (NYSE American: ABC) announces") == [("exchange_ticker", "ABC")]


def test_a_bare_word_that_looks_like_a_ticker_is_never_a_mention() -> None:
    # AI, ALL, NOW, IT: invariant 6. No cashtag and no exchange next to them means no mention.
    assert keys("AI demand is up and ALL signs point NOW to IT") == []


def test_a_company_name_is_found_by_the_dictionary_with_the_longest_match_first() -> None:
    found = extract("Advanced Micro Devices and Meta Platforms report", None, INDEX)
    assert [(m.key, m.single_word) for m in found] == [
        ("advanced micro devices", False),
        ("meta platforms", False),
    ]


def test_a_suffix_on_the_name_does_not_break_the_match() -> None:
    assert keys("Tesla, Inc. said on Tuesday") == [("name", "tesla")]


def test_a_lower_case_one_word_name_is_not_a_company() -> None:
    assert keys("I ate an apple and a pear") == []
    assert keys("Apple unveils a new device") == [("name", "apple")]


def test_a_one_word_name_records_whether_the_text_reads_as_finance() -> None:
    plain = extract("Apple unveils a new device", None, INDEX)[0]
    finance = extract("Apple stock rises after earnings", None, INDEX)[0]
    assert plain.single_word and plain.finance_context is False
    assert finance.finance_context is True


def test_each_mention_says_whether_it_was_in_the_headline() -> None:
    found = extract("Markets rally", "Nvidia was among the leaders", INDEX)
    assert [(m.key, m.in_headline) for m in found] == [("nvidia", False)]
    found = extract("Nvidia leads", "Nvidia was among the leaders", INDEX)
    assert [(m.key, m.in_headline) for m in found] == [("nvidia", True)]  # once, from the headline


def test_the_same_company_is_not_returned_twice() -> None:
    assert keys("Tesla and Tesla again", "Tesla") == [("name", "tesla")]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Microsoft to acquire AI startup in $2 billion deal", "m_and_a"),
        ("FDA approves new drug after review", "regulatory"),
        ("NHTSA opens investigation into Tesla driver-assist system", "regulatory"),
        ("Judge dismisses lawsuit against chipmaker", "litigation"),
        ("Auto workers begin strike at three plants", "labor"),
        ("Factory fire halts production at key supplier", "supply_disruption"),
        ("Tesla Beat Wall Street's Delivery Estimate by Nearly 74,000 Vehicles", "guidance"),
        ("Nvidia raises outlook after record quarterly results", "guidance"),
        ("Apple unveils new iPhone at September event", "product"),
        ("Stock market today: the Fed holds interest rates", "macro"),
    ],
)
def test_headlines_get_the_expected_event_type(title: str, expected: str) -> None:
    event_type, rule = classify(title, None)
    assert event_type == expected and rule != "none"


def test_the_first_matching_rule_wins_so_specific_types_beat_general_ones() -> None:
    assert classify("Company to acquire rival; also reports earnings", None)[0] == "m_and_a"


def test_a_headline_that_matches_nothing_is_untyped_and_says_so() -> None:
    assert classify("Kymera Therapeutics to Participate in Conferences", "A note.") == (
        None,
        "none",
    )


@pytest.mark.parametrize(
    "title",
    [
        "Should You Buy Nvidia Stock Before Nov. 17?",
        "Corning vs. QuantumScape: Which Technology Stock Is a Better Buy in 2026?",
        "2 Reasons to Buy Nvidia Stock in the Wake of DeepSeek",
        "Billionaire Bill Ackman Is Buying Uber Stock. Should You?",
        "Five dividend stocks to hold forever",
    ],
)
def test_buy_or_not_pieces_are_opinion_not_company_news(title: str) -> None:
    assert classify(title, None) == ("opinion", "buy_or_not")


def test_the_headline_decides_before_the_summary() -> None:
    # The summary mentions an acquisition, but the headline is about results.
    title = "Carriage Services Announces Third Quarter Earnings Release and Conference Call"
    assert classify(title, "It closed an acquisition last year.")[0] == "guidance"
    # A market recap that names companies is macro, whatever its summary says.
    recap = "Stock Market Today: Dow Futures Fall As Trump Halts Talks"
    assert classify(recap, "SAP agreed to a merger.")[0] == "macro"


def test_the_summary_is_read_as_well_as_the_headline() -> None:
    assert classify("Tesla in focus", "The company will launch a new model next month.")[0] == (
        "product"
    )


def test_matching_ignores_case_and_matches_whole_words_only() -> None:
    assert classify("TARIFFS ROCK AUTO MAKERS", None)[0] == "regulatory"
    assert classify("The mergers desk is busy", None)[0] is None  # 'mergers' is not 'merger(s)'


def test_the_stop_list_holds_the_evidence_based_names_and_normalises_them() -> None:
    names = load_ambiguous_names()
    assert {"nasdaq", "nyse", "news", "dow", "esg", "quantum computing"} <= names
    assert "tesla" not in names and "block" not in names  # merely common names are not stopped


@pytest.mark.parametrize(
    "title",
    [
        "TLX Investor News: If You Have Suffered Losses in Telix Pharmaceuticals Ltd.",
        "Pomerantz Law Firm Announces the Filing of a Class Action Against Flywire Corporation",
        "LRN COURT ALERT: Stride, Inc. Investors that Lost Money May have been Affected by Fraud",
        "RBGLY DEADLINE: ROSEN, A TRUSTED AND LEADING LAW FIRM, Encourages Investors to Act",
        "SHAREHOLDER ALERT: Faruqi & Faruqi Investigates Claims on Behalf of Investors",
    ],
)
def test_law_firm_mailings_are_solicitations_not_company_news(title: str) -> None:
    assert classify(title, None) == ("solicitation", "law_firm")


def test_a_real_court_story_is_still_litigation() -> None:
    assert classify("Judge dismisses lawsuit against chipmaker", None)[0] == "litigation"


def test_a_solicitation_counts_for_almost_nothing_in_the_ranking() -> None:
    assert (
        SEVERITY["solicitation"] < 0.1 <= min(v for k, v in SEVERITY.items() if k != "solicitation")
    )


def test_every_rule_names_a_type_that_has_a_severity_and_rule_names_are_unique() -> None:
    assert {r.event_type for r in RULES} <= set(SEVERITY)
    assert len({r.name for r in RULES}) == len(RULES)


def test_impact_is_the_product_of_its_four_factors() -> None:
    from datetime import UTC, datetime

    s = Story(
        1, 1, 1, "Tesla", "guidance", "h", "u", "p", datetime(2026, 7, 22, tzinfo=UTC), ("TSLL",),
        exposure_dollars=18000.0, severity=1.0, novelty=0.5, credibility=0.7,
    )  # fmt: skip
    assert s.impact == pytest.approx(18000 * 1.0 * 0.5 * 0.7)


def test_a_trailing_word_that_normalises_away_does_not_dodge_the_one_word_checks() -> None:
    # "apple and" normalises to "apple"; it must still be judged as the one word "apple".
    assert keys("I ate an apple and a pear") == []
    found = extract("Apple Inc. and Tesla Inc. report", None, INDEX)
    assert [(m.surface, m.single_word) for m in found] == [("Apple", True), ("Tesla", True)]
