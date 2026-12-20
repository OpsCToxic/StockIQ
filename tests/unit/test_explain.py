import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from stockiq.core.config import DEFAULT_EXPLANATION_MODEL, Settings
from stockiq.core.llm import AnthropicExplainer, LlmRefused, LlmTruncated
from stockiq.modules.attribution.daily import DayAttribution, HoldingAttribution
from stockiq.modules.attribution.explain import (
    MAX_EXCERPT_CHARS,
    MAX_SENTENCES,
    SCHEMA,
    SYSTEM_PROMPT,
    Company,
    Evidence,
    build_prompt,
    describe,
    excerpt,
    item_text,
    passes_filter,
    validate,
    window_for,
)
from stockiq.modules.attribution.lookthrough import (
    CompanyContribution,
    HoldingLookThrough,
    LookThroughDay,
)

ALLOWED = {1, 2}


def answer(**over: Any) -> str:
    base = {
        "explanation": "Tesla filed its results after the close [1].",
        "cited_ids": [1],
        "found_relevant": True,
    }
    return json.dumps({**base, **over})


def test_a_well_formed_answer_is_accepted() -> None:
    parsed, why = validate(answer(), ALLOWED)
    assert why == "" and parsed is not None and parsed["cited_ids"] == [1]


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ("not json", "not valid JSON"),
        (json.dumps({"explanation": "x"}), "wrong fields"),
        (answer(explanation="  "), "empty explanation"),
        (answer(cited_ids=[99], explanation="Results [99]."), "not in the prompt"),
        (answer(explanation="Results [12]."), "not in the prompt"),  # cited only inline
        (answer(cited_ids=[]), "cites none"),
        (answer(found_relevant=False), "none is relevant"),
        (answer(cited_ids=["1"]), "list of integers"),
        (answer(found_relevant="yes"), "boolean"),
    ],
)
def test_a_bad_answer_is_refused_with_a_reason(raw: str, fragment: str) -> None:
    parsed, why = validate(raw, ALLOWED)
    assert parsed is None and fragment in why


def test_an_answer_longer_than_three_sentences_is_refused() -> None:
    long = " ".join(f"Sentence {n} [1]." for n in range(MAX_SENTENCES + 1))
    parsed, why = validate(answer(explanation=long), ALLOWED)
    assert parsed is None and "sentences" in why


def test_dollar_amounts_with_decimals_do_not_count_as_sentence_breaks() -> None:
    text = "The specific part was -$2,930.63 [1]. Tesla filed results [1]. Nothing else."
    parsed, _ = validate(answer(explanation=text), ALLOWED)
    assert parsed is not None


def test_saying_nothing_was_found_is_a_valid_answer() -> None:
    raw = answer(
        explanation="No listed filing explains this move.", cited_ids=[], found_relevant=False
    )
    parsed, why = validate(raw, ALLOWED)
    assert parsed is not None and why == ""


def test_an_exhibit_only_8k_is_dropped_and_everything_else_kept() -> None:
    assert not passes_filter("8-K", ["9.01"])
    assert passes_filter("8-K", ["2.02", "9.01"])
    assert passes_filter("8-K", [])  # no items listed: we cannot say it is only an exhibit
    assert passes_filter("10-Q", [])
    assert passes_filter("10-K", ["9.01"])


def test_the_window_runs_from_one_close_to_the_next_across_a_dst_change() -> None:
    start, end = window_for(date(2026, 3, 9), date(2026, 3, 6))  # clocks changed on Sunday the 8th
    assert start == datetime(2026, 3, 6, 21, 0, tzinfo=UTC)  # 4 PM EST
    assert end == datetime(2026, 3, 9, 20, 0, tzinfo=UTC)  # 4 PM EDT


EVIDENCE = Evidence(
    "filing:60521",
    "filing",
    "Tesla, Inc.",
    datetime(2026, 7, 22, 20, 35, tzinfo=UTC),
    "https://x",
    form="8-K",
    items=["2.02", "9.01"],
)
NEWS = Evidence(
    "news:99",
    "news",
    "Tesla, Inc.",
    datetime(2026, 7, 22, 15, 15, tzinfo=UTC),
    "https://y",
    headline="Tesla Beat Wall Street's Delivery Estimate",
    summary="Tesla delivered 480,126 vehicles in Q2.",
    publisher="The Motley Fool",
    event_type="guidance",
)


def make_day() -> DayAttribution:
    holding = HoldingAttribution(
        "Direxion TSLL",
        "TSLL",
        9768.0,
        -0.12,
        dict.fromkeys(("market", "size", "value", "momentum", "baseline", "specific"), 0.0)
        | {"specific": -2930.63},
        252,
        0.42,
    )
    dollars = {
        "market": -500.0,
        "size": 0.0,
        "value": 0.0,
        "momentum": 0.0,
        "baseline": 0.0,
        "specific": -2930.63,
    }
    return DayAttribution(date(2026, 7, 23), 19885.0, -3430.63, dollars, [holding], [], True)


def test_the_prompt_carries_the_numbers_the_filings_and_nothing_else() -> None:
    companies = {
        1: Company("Tesla, Inc.", 0.905, ("TSLL", "VOO")),
        2: Company("Apple Inc.", 0.03, ("VOO",)),  # no filing today, so it is not mentioned
    }
    prompt = build_prompt(make_day(), [EVIDENCE], companies)
    assert "Tesla, Inc.: 90.5% of your portfolio, through TSLL, VOO" in prompt
    assert "Apple" not in prompt
    assert "Date: 2026-07-23" in prompt
    assert "-$2,930.63" in prompt and "-$3,430.63" in prompt
    assert "[1] Tesla, Inc.: 8-K accepted 2026-07-22 20:35 UTC (Wed 16:35 New York)" in prompt
    assert "2.02 Results of operations" in prompt


def test_the_filing_description_names_the_item_labels() -> None:
    assert "9.01 Financial statements and exhibits" in describe(EVIDENCE, 1)


def test_the_system_prompt_limits_filings_to_their_excerpts_and_forbids_predictions() -> None:
    assert "For a filing without an excerpt, never say what" in SYSTEM_PROMPT
    assert "You have not read any article" in SYSTEM_PROMPT
    assert "nothing beyond it" in SYSTEM_PROMPT
    assert "No predictions and no advice" in SYSTEM_PROMPT
    assert "Do not use outside knowledge about what a fund holds" in SYSTEM_PROMPT
    assert SCHEMA["additionalProperties"] is False


def test_the_model_comes_from_settings_with_a_default() -> None:
    s = Settings(postgres_user="u", postgres_password="p", postgres_db="d", explanation_model="")  # type: ignore[arg-type]
    assert s.explanation_model_id == DEFAULT_EXPLANATION_MODEL
    s2 = Settings(
        postgres_user="u",
        postgres_password="p",
        postgres_db="d",
        explanation_model=" claude-haiku-5-5 ",
    )  # type: ignore[arg-type]
    assert s2.explanation_model_id == "claude-haiku-5-5"


class FakeMessages:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.response


def fake_client(stop: str = "end_turn", text: str = "{}") -> tuple[Any, FakeMessages]:
    response = SimpleNamespace(
        stop_reason=stop,
        stop_details={"category": "cyber"},
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=700, output_tokens=90, cache_read_input_tokens=512),
        model="claude-opus-5-5",
    )
    messages = FakeMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def test_the_request_uses_structured_output_low_effort_and_the_fallback_but_no_forced_tool() -> (
    None
):
    client, messages = fake_client(text='{"ok": true}')
    result = AnthropicExplainer("", "claude-opus-5-5", client=client).complete(
        "SYS", "USER", SCHEMA
    )
    (call,) = messages.calls
    assert call["model"] == "claude-opus-5-5"
    assert call["betas"] == ["server-side-fallback-2026-07-01"] and call["fallbacks"] == "default"
    assert call["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["messages"] == [{"role": "user", "content": "USER"}]
    assert "thinking" not in call and "tool_choice" not in call and "temperature" not in call
    assert (result.text, result.input_tokens, result.cache_read_tokens) == (
        '{"ok": true}',
        700,
        512,
    )


def test_a_refusal_and_a_truncated_answer_raise_instead_of_returning_text() -> None:
    client, _ = fake_client(stop="refusal")
    with pytest.raises(LlmRefused):
        AnthropicExplainer("", "m", client=client).complete("s", "u", SCHEMA)
    client, _ = fake_client(stop="max_tokens")
    with pytest.raises(LlmTruncated):
        AnthropicExplainer("", "m", client=client).complete("s", "u", SCHEMA)


def test_no_key_and_no_client_is_an_error_not_a_silent_skip() -> None:
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        AnthropicExplainer("  ", "m")


def test_a_news_story_is_described_with_its_headline_publisher_summary_and_type() -> None:
    line = describe(NEWS, 2)
    assert line.startswith(
        "[2] Tesla, Inc.: news (The Motley Fool), published 2026-07-22 15:15 UTC"
    )
    assert 'type guidance: "Tesla Beat Wall Street\'s Delivery Estimate"' in line
    assert "summary: Tesla delivered 480,126 vehicles in Q2." in line


def test_filings_and_news_share_one_numbering_and_no_database_id_reaches_the_prompt() -> None:
    companies = {1: Company("Tesla, Inc.", 0.905, ("TSLL",))}
    prompt = build_prompt(make_day(), [EVIDENCE, NEWS], companies)
    assert "[1] Tesla, Inc.: 8-K" in prompt and "[2] Tesla, Inc.: news" in prompt
    assert "60521" not in prompt and "news:99" not in prompt  # refs never reach the prompt
    assert prompt == build_prompt(make_day(), [EVIDENCE, NEWS], companies)  # same input, same text


def test_the_system_prompt_lets_a_headline_be_reported_but_not_beyond_it() -> None:
    assert "attributed to it" in SYSTEM_PROMPT and "nothing beyond it" in SYSTEM_PROMPT
    assert "not a cause" in SYSTEM_PROMPT


def _lookthrough_day() -> LookThroughDay:
    parts = ("market", "size", "value", "momentum", "baseline", "specific")

    def company(
        entity_id: int, name: str, exposure: float, ret: float, specific: float
    ) -> CompanyContribution:
        dollars = dict.fromkeys(parts, 0.0) | {"specific": specific}
        return CompanyContribution(entity_id, name, "X", "swap", exposure, ret, dollars, True)

    holding = HoldingLookThrough(
        "TSLL",
        "TSLL",
        9768.0,
        -3552.0,
        [
            company(1, "Tesla, Inc.", 24507.69, -0.1452, -2924.31),
            company(2, "Apple Inc.", 300.0, -0.01, -2.0),
        ],
        -18.23,
        0.0,
    )
    return LookThroughDay(date(2026, 7, 23), [holding], {}, -18.23, -3552.0, True)


def test_the_prompt_names_the_companies_behind_the_unexplained_part_when_given_them() -> None:
    companies = {1: Company("Tesla, Inc.", 0.905, ("TSLL",))}
    prompt = build_prompt(make_day(), [EVIDENCE], companies, _lookthrough_day())
    assert (
        "Tesla, Inc. moved -14.52% that day on $24,508 of your exposure; "
        "the part of it the factors do not explain was -$2,924.31"
    ) in prompt
    assert "(fees, financing, cash) was -$18.23" in prompt
    assert prompt.index("Apple Inc.") > prompt.index("Tesla, Inc. moved")  # biggest first


def test_without_a_roll_up_the_prompt_has_no_company_lines() -> None:
    prompt = build_prompt(make_day(), [EVIDENCE], {1: Company("Tesla, Inc.", 0.9, ("TSLL",))})
    assert "Through the companies" not in prompt


def test_the_system_prompt_ties_the_company_numbers_to_the_unexplained_part() -> None:
    assert "which company the unexplained part came through" in SYSTEM_PROMPT
    assert "fees, financing and cash, not news" in SYSTEM_PROMPT


EIGHT_K = (
    "UNITED STATES SECURITIES AND EXCHANGE COMMISSION Form 8-K ... Written communications "
    "Item 2.02 Results of Operations and Financial Condition. On October 21, 2026, Tesla released "
    "its financial results for the quarter, attached as Exhibit 99.1. "
    "Item 9.01 Financial Statements and Exhibits. 99.1 Press release SIGNATURE Tesla, Inc."
)
PRESS = "Tesla reports third quarter revenue of $28.1 billion, up 12% year over year."


def test_an_8k_excerpt_keeps_the_item_text_and_the_press_release_and_drops_boilerplate() -> None:
    assert item_text(EIGHT_K).startswith("Item 2.02 Results of Operations")
    assert "SIGNATURE" not in item_text(EIGHT_K) and "Form 8-K" not in item_text(EIGHT_K)
    text = excerpt([("8-K", EIGHT_K), ("EX-99.1", PRESS)])
    assert text.startswith("Item 2.02") and "Press release: Tesla reports third quarter" in text


def test_an_excerpt_is_capped_and_empty_without_text() -> None:
    assert len(excerpt([("8-K", EIGHT_K), ("EX-99.1", PRESS * 500)])) == MAX_EXCERPT_CHARS
    assert excerpt([]) == ""


def test_an_excerpt_is_quoted_in_the_prompt_as_an_excerpt() -> None:
    e = Evidence(
        "filing:1", "filing", "Tesla, Inc.", datetime(2026, 10, 21, 20, 41, tzinfo=UTC), "u",
        form="8-K", items=["2.02"], excerpt="Tesla reports revenue of $28.1 billion",
    )  # fmt: skip
    assert 'Excerpt of its text: """Tesla reports revenue of $28.1 billion"""' in describe(e, 1)
    assert "Excerpt" not in describe(EVIDENCE, 1)  # a filing without text is described as before


def test_a_stand_in_day_says_the_split_is_approximate() -> None:
    from dataclasses import replace

    companies = {1: Company("Tesla, Inc.", 0.905, ("TSLL",))}
    day = replace(make_day(), estimated=True, factor_sd=64.47)
    prompt = build_prompt(day, [EVIDENCE], companies)
    assert "estimates from ETFs" in prompt and "about $64.47" in prompt
    assert "estimates from ETFs" not in build_prompt(make_day(), [EVIDENCE], companies)
