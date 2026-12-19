from stockiq.entities.names import GENERIC, distinctive_tokens, normalize_name


def test_dotted_initials_collapse() -> None:
    assert normalize_name("NXP Semiconductors N.V.") == normalize_name("NXP Semiconductors NV")
    assert (
        normalize_name("W.W. GRAINGER, INC.") == normalize_name("WW Grainger Inc") == "ww grainger"
    )


def test_cos_and_companies_are_legal_forms() -> None:
    assert normalize_name("Marsh & McLennan Cos Inc") == normalize_name(
        "MARSH & MCLENNAN COMPANIES, INC."
    )
    assert normalize_name("Estee Lauder Cos Inc/The") == normalize_name(
        "ESTEE LAUDER COMPANIES INC"
    )


def test_a_name_made_only_of_legal_words_is_kept_not_emptied() -> None:
    assert normalize_name("Companies Inc") == "companies"
    assert normalize_name("The Co") == "co"


def test_distinctive_tokens_drop_generic_words() -> None:
    assert distinctive_tokens("hartford financial services group") == {"hartford"}
    assert distinctive_tokens("pnc financial services group") == {"pnc"}
    assert distinctive_tokens("a o smith") == {"a", "o", "smith"}
    assert "group" in GENERIC and "tesla" not in GENERIC


def test_backslash_state_tags_are_stripped_too() -> None:
    assert normalize_name("US BANCORP \\DE\\") == normalize_name("US Bancorp") == "us bancorp"


def test_a_trailing_dot_com_is_not_part_of_the_name() -> None:
    assert normalize_name("AMAZON COM INC") == "amazon"
    assert normalize_name("Amazon.com, Inc.") == "amazon"
    assert normalize_name("Wix.com Ltd.") == "wix"


def test_the_and_left_by_and_co_is_dropped() -> None:
    assert normalize_name("JPMORGAN CHASE & CO") == "jpmorgan chase"
    assert normalize_name("ELI LILLY & Co") == "eli lilly"
    assert normalize_name("WELLS FARGO & COMPANY/MN") == "wells fargo"


def test_and_inside_a_name_stays() -> None:
    assert normalize_name("Procter & Gamble Co") == "procter and gamble"
    assert normalize_name("Johnson & Johnson") == "johnson and johnson"


def test_a_name_is_never_emptied_by_the_trailing_rule() -> None:
    assert normalize_name("Com") == "com"
    assert normalize_name("And Co") == "and"
