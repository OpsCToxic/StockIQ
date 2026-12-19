from stockiq.modules.news.sentiment import scored_text


def test_a_company_in_the_headline_gets_the_headline_and_its_summary_sentences() -> None:
    summary = "Tesla beat estimates. Rivals struggled. Tesla shares rose 3%. Analysts were split."
    assert scored_text("Tesla deliveries beat", summary, "Tesla") == (
        "Tesla deliveries beat Tesla beat estimates. Tesla shares rose 3%."
    )


def test_a_company_named_only_in_the_summary_does_not_inherit_another_companys_headline() -> None:
    summary = "Ford won the contract. GM lost the bid after a long fight."
    assert scored_text("Ford wins big contract", summary, "GM") == (
        "GM lost the bid after a long fight."
    )


def test_matching_ignores_case_and_keeps_cashtags() -> None:
    assert scored_text("Why $TSLA fell today", None, "$tsla") == "Why $TSLA fell today"


def test_a_surface_not_found_anywhere_falls_back_to_the_headline() -> None:
    # The tagger can match a normalised name that is not spelled the same way in the text.
    assert scored_text("Amazon.com opens stores", "More stores soon.", "AMAZON COM") == (
        "Amazon.com opens stores"
    )


def test_at_most_three_summary_sentences() -> None:
    summary = " ".join(f"Apple item {i}." for i in range(6))
    assert scored_text("Apple news", summary, "Apple").count("Apple item") == 3
