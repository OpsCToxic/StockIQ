"""Grounded explanations for the days the factors do not explain (Phase 3, attribution step 5).

For a day with a large specific move, find the filings and news stories that became public between
the previous close and that day's close, for the companies that matter to the portfolio. A cheap
filter drops what cannot explain anything. Only then, and only if something is left, a short
explanation is written by the LLM from those documents alone.

Rules (invariant 8 and the llm-explanations skill):
- The LLM sees only the retrieved documents. For a filing that is the form, the 8-K item labels and
  the time; for a news story the headline, the provider's short summary, the publisher and the
  time. It has not read filings or articles, and the prompt says so.
- The documents are numbered 1, 2, 3... in the prompt, filings and news alike. The model cites those
  numbers. Every cited number must be one in the prompt, or the answer is rejected, not repaired.
  Database ids never reach the model, so the same documents always give the same prompt.
- No relevant document means no LLM call. Nothing is invented to fill the gap.
- Answers are cached on the exact prompt text, the prompt version and the model. Change the prompt,
  the schema, the model or the filter and PROMPT_VERSION must change with it.
- No predictions, no advice.

The text of a filing or an article is not read.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from stockiq.connectors.sec_filings.connector import ITEM_LABELS
from stockiq.core.llm import Explainer, LlmRefused, LlmResult, LlmTruncated
from stockiq.graph.exposure import MaterialCompany as Company
from stockiq.graph.exposure import look_through, material_companies
from stockiq.modules.attribution.daily import AttributionData, DayAttribution
from stockiq.modules.attribution.lookthrough import LookThroughDay

PROMPT_VERSION = "1.3.0"
NY = ZoneInfo("America/New_York")
MIN_EXPOSURE = 0.01  # a company matters if it is at least this share of the portfolio
MAX_FILINGS = 12
MAX_NEWS = 8
MAX_SENTENCES = 3
MAX_SUMMARY_CHARS = 300
EXHIBITS_ONLY = {"9.01"}
NEWS_MIN_CONFIDENCE = 0.9
NEWS_MIN_RELEVANCE = 0.5

SYSTEM_PROMPT = """You explain why a stock portfolio moved on one day in a way market factors \
did not account for. You are given the numbers for that day and a numbered list of documents \
that became public between the previous close and that day's close: SEC filings and news stories.

Rules:
- Use only the numbered documents and the numbers you are given. Use no outside knowledge about \
the companies or the market.
- You have NOT read any filing or article. For a filing you know only its form, the 8-K item \
labels, the company and the time the SEC accepted it. Never say what a filing announced or \
contained. For a news story you know only the headline, the provider's short summary, the \
publisher and the time. You may say what a headline reported, attributed to it ("a headline \
reported ..."), and nothing beyond it.
- Write at most 3 sentences. Cite each document you rely on as [n] right after the claim, using \
its number from the list.
- If no listed document could plausibly relate to the move, set found_relevant to false and say \
that no listed document explains it. Do not guess. A story published in the window is not a cause: \
describe the timing, not causation.
- You may be given each company's own move that day and the part of it the market factors do \
not explain. Use those numbers to say which company the unexplained part came through. The \
difference between a holding and its companies is fees, financing and cash, not news.
- You are told which holdings give the portfolio exposure to each company. Link a company to a \
holding only through that. Do not use outside knowledge about what a fund holds or tracks.
- Describe only. No predictions and no advice. Do not say what will happen next.
- Quote dollar amounts exactly as given."""

SCHEMA = {
    "type": "object",
    "properties": {
        "explanation": {"type": "string"},
        "cited_ids": {"type": "array", "items": {"type": "integer"}},
        "found_relevant": {"type": "boolean"},
    },
    "required": ["explanation", "cited_ids", "found_relevant"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Evidence:
    ref: str  # "filing:123" or "news:456": database ids, kept out of the prompt
    kind: str  # "filing" | "news"
    company: str
    known_at: datetime
    url: str
    form: str = ""
    items: list[str] = field(default_factory=list)
    headline: str = ""
    summary: str = ""
    publisher: str = ""
    event_type: str = ""


@dataclass(frozen=True)
class Explanation:
    day: date
    status: str  # ok | no_evidence | no_relevant | rejected | no_llm | not_generated | ...
    text: str
    cited: list[Evidence]
    evidence: list[Evidence]
    cached: bool = False
    reason: str = ""
    usage: LlmResult | None = None
    notes: list[str] = field(default_factory=list)
    cache_key: str = ""  # sha256 of the prompt, for debugging in the UI
    model: str = ""
    prompt_version: str = ""


def relevant_companies(conn: Connection, as_of: datetime) -> dict[int, Company]:
    """Companies at least 1% of the portfolio by economic exposure, and how each is reached."""
    return material_companies(look_through(conn, as_of), MIN_EXPOSURE)


def window_for(day: date, previous: date) -> tuple[datetime, datetime]:
    """From the previous close to this day's close, both 4 PM New York."""
    close = time(16, 0)
    start = datetime.combine(previous, close, tzinfo=NY).astimezone(UTC)
    end = datetime.combine(day, close, tzinfo=NY).astimezone(UTC)
    return start, end


def passes_filter(form: str, items: list[str]) -> bool:
    """Drop 8-Ks that only attach exhibits (item 9.01 alone); keep everything else."""
    return not (form.startswith("8-K") and items and set(items) <= EXHIBITS_ONLY)


def find_filings(
    conn: Connection,
    companies: dict[int, Company],
    start: datetime,
    end: datetime,
    report_as_of: datetime,
) -> list[Evidence]:
    if not companies:
        return []
    rows = conn.execute(
        text(
            """
            SELECT f.id, e.name, f.form, f.items, f.known_at, f.url, f.entity_id
            FROM filing f JOIN entity e ON e.id = f.entity_id
            WHERE f.entity_id = ANY(:ids) AND f.known_at > :start AND f.known_at <= :end
              AND f.known_at <= :report
            ORDER BY f.known_at, f.id
            """
        ),
        {"ids": list(companies), "start": start, "end": end, "report": report_as_of},
    ).all()
    kept = [r for r in rows if passes_filter(r.form, list(r.items))]
    # The companies that matter most to the portfolio come first when there are too many.
    kept.sort(key=lambda r: (-companies[r.entity_id].share, r.known_at, r.id))
    return [
        Evidence(
            f"filing:{r.id}", "filing", r.name, r.known_at, r.url, form=r.form, items=list(r.items)
        )
        for r in kept[:MAX_FILINGS]
    ]


def find_news(
    conn: Connection,
    companies: dict[int, Company],
    start: datetime,
    end: datetime,
    report_as_of: datetime,
) -> list[Evidence]:
    """The first article of each story that is about a company that matters and has an event type.

    Accepted tags only (confidence 0.9 or more), and only where the company is a real subject of
    the article. Articles with no event type are opinion and recap pieces: dropped before the LLM.
    """
    if not companies:
        return []
    rows = conn.execute(
        text(
            """
            SELECT d.id, d.title, d.summary, d.publisher, d.url, m.known_at, m.event_type,
                   de.entity_id, e.name
            FROM document d
            JOIN news_meta m ON m.doc_id = d.id
            JOIN document_entity de ON de.doc_id = d.id
            JOIN entity e ON e.id = de.entity_id
            WHERE de.entity_id = ANY(:ids) AND de.confidence >= :conf AND de.relevance >= :rel
              AND m.event_type IS NOT NULL AND m.event_type NOT IN ('solicitation', 'opinion')
              AND COALESCE(m.cluster_id, d.id) = d.id
              AND m.known_at > :start AND m.known_at <= :end AND m.known_at <= :report
            ORDER BY m.known_at, d.id
            """
        ),
        {
            "ids": list(companies),
            "conf": NEWS_MIN_CONFIDENCE,
            "rel": NEWS_MIN_RELEVANCE,
            "start": start,
            "end": end,
            "report": report_as_of,
        },
    ).all()
    best: dict[int, Any] = {}
    for r in rows:  # an article about two of your companies is shown once, for the bigger one
        old = best.get(r.id)
        if old is None or companies[r.entity_id].share > companies[old.entity_id].share:
            best[r.id] = r
    chosen = sorted(
        best.values(),
        key=lambda r: (-companies[r.entity_id].share, r.known_at, r.id),
    )
    return [
        Evidence(
            f"news:{r.id}",
            "news",
            r.name,
            r.known_at,
            r.url,
            headline=r.title,
            summary=(r.summary or "")[:MAX_SUMMARY_CHARS],
            publisher=r.publisher or "",
            event_type=r.event_type,
        )
        for r in chosen[:MAX_NEWS]
    ]


def find_evidence(
    conn: Connection,
    companies: dict[int, Company],
    start: datetime,
    end: datetime,
    report_as_of: datetime,
) -> list[Evidence]:
    """Filings first, then news stories."""
    return [
        *find_filings(conn, companies, start, end, report_as_of),
        *find_news(conn, companies, start, end, report_as_of),
    ]


def describe(e: Evidence, n: int) -> str:
    at = e.known_at.astimezone(UTC)
    local = e.known_at.astimezone(NY)
    when = f"{at:%Y-%m-%d %H:%M} UTC ({local:%a %H:%M} New York)"
    if e.kind == "news":
        summary = f" - summary: {e.summary}" if e.summary else ""
        return (
            f"[{n}] {e.company}: news ({e.publisher or 'unknown publisher'}), published {when}, "
            f'type {e.event_type}: "{e.headline}"{summary}'
        )
    items = "; ".join(f"{i} {ITEM_LABELS.get(i, 'other')}" for i in e.items)
    suffix = f" - items: {items}" if items else ""
    return f"[{n}] {e.company}: {e.form} accepted {when}{suffix}"


def money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def build_prompt(
    day: DayAttribution,
    evidence: list[Evidence],
    companies: dict[int, Company],
    lookthrough: LookThroughDay | None = None,
) -> str:
    explained = day.change - day.dollars["specific"]
    holdings = "; ".join(
        f"{h.ticker} {h.day_return:+.2%} (specific {money(h.dollars['specific'])})"
        for h in day.holdings
    )
    exposure = {c.name: c for c in companies.values()}
    exposure_lines = [
        f"{name}: {exposure[name].share:.1%} of your portfolio, through "
        f"{', '.join(exposure[name].via) or 'a holding'}"
        for name in dict.fromkeys(e.company for e in evidence)
        if name in exposure
    ]
    lines = [
        f"Date: {day.day}",
        f"Portfolio change that day: {money(day.change)} on {money(day.start_value)[1:]} at the "
        f"previous close.",
        f"Market factors (market, size, value, momentum, baseline) account for {money(explained)}; "
        f"the part they do not explain is {money(day.dollars['specific'])}.",
        f"By holding: {holdings}.",
        *_lookthrough_lines(lookthrough),
        "",
        "How the portfolio is exposed to the companies in the documents below:",
        *exposure_lines,
        "",
        "Documents made public between the previous close and this day's close:",
        *[describe(e, n) for n, e in enumerate(evidence, start=1)],
    ]
    return "\n".join(lines)


def _lookthrough_lines(lt: LookThroughDay | None) -> list[str]:
    """The companies behind the unexplained part: their own move and their own specific dollars."""
    if lt is None:
        return []
    parts = [
        f"{c.name} moved {c.day_return:+.2%} that day on ${c.exposure:,.0f} of your exposure; "
        f"the part of it the factors do not explain was {money(c.dollars['specific'])}"
        for c in lt.top_by_specific(3)
    ]
    if not parts:
        return []
    return [
        "Through the companies inside your holdings: " + "; ".join(parts) + ".",
        f"What the companies do not account for in your holdings (fees, financing, cash) was "
        f"{money(lt.fund_difference)}.",
    ]


@dataclass(frozen=True)
class Sentence:
    text: str  # the sentence without its [n] markers
    citations: list[int]  # the numbers it cites, in order, each once


_MARKER = re.compile(r"\s*\[(\d+)\]")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[$])")


def split_sentences(explanation: str) -> list[Sentence]:
    """The explanation as sentences, each with the document numbers it cites.

    The marker may come before or after the full stop ("... results [1]." or "... results. [1]"):
    a marker that opens a sentence belongs to the sentence before it.
    """
    parts = _SENTENCE_BREAK.split(explanation.strip())
    sentences: list[Sentence] = []
    for part in parts:
        cited = list(dict.fromkeys(int(m) for m in _MARKER.findall(part)))
        clean = _MARKER.sub("", part).strip()
        clean = re.sub(r"\s+([.!?,;])", r"", clean)
        if clean:
            sentences.append(Sentence(clean, cited))
    return sentences


def cache_key(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()


def validate(raw: str, allowed: set[int]) -> tuple[dict[str, object] | None, str]:
    """The parsed answer, or None and why it was refused. A bad answer is never repaired."""
    try:
        answer = json.loads(raw)
    except json.JSONDecodeError:
        return None, "not valid JSON"
    if not isinstance(answer, dict) or set(answer) != {
        "explanation",
        "cited_ids",
        "found_relevant",
    }:
        return None, "wrong fields"
    explanation, cited, found = answer["explanation"], answer["cited_ids"], answer["found_relevant"]
    if not isinstance(explanation, str) or not explanation.strip():
        return None, "empty explanation"
    if not isinstance(cited, list) or not all(isinstance(i, int) for i in cited):
        return None, "cited_ids is not a list of integers"
    if not isinstance(found, bool):
        return None, "found_relevant is not a boolean"
    inline = {int(m) for m in re.findall(r"\[(\d+)\]", explanation)}
    unknown = (set(cited) | inline) - allowed
    if unknown:
        return None, f"cites numbers that were not in the prompt: {sorted(unknown)}"
    if found and not cited:
        return None, "says a document is relevant but cites none"
    if not found and cited:
        return None, "cites documents but says none is relevant"
    if len(re.split(r"(?<=[.!?])\s+(?=[A-Z\[$])", explanation.strip())) > MAX_SENTENCES:
        return None, f"more than {MAX_SENTENCES} sentences"
    return answer, ""


def explain_day(
    conn: Connection,
    data: AttributionData,
    day: DayAttribution,
    companies: dict[int, Company],
    explainer: Explainer | None,
    lookthrough: LookThroughDay | None = None,
    *,
    model: str | None = None,
    generate: bool = True,
) -> Explanation:
    """Explain one day. With `generate=False` (or no explainer) only a cached answer is returned:
    the LLM is never called, and a day with no cached answer is `not_generated`. `model` names
    the model whose cache to read when there is no explainer."""
    calendar = list(data.factors.index)
    previous = calendar[calendar.index(day.day) - 1]
    start, end = window_for(day.day, previous)
    evidence = find_evidence(conn, companies, start, end, data.report_as_of)
    if not evidence:
        return Explanation(
            day.day,
            "no_evidence",
            "No 10-K, 10-Q, substantive 8-K or typed news story from the companies that matter to "
            "your portfolio became public in this window.",
            [],
            [],
        )
    model_id = explainer.model if explainer is not None else model
    if model_id is None:
        note = "Documents in the window; no LLM key is set, so none is explained."
        return Explanation(day.day, "no_llm", note, [], evidence)

    prompt = build_prompt(day, evidence, companies, lookthrough)
    key = cache_key(prompt)
    allowed = set(range(1, len(evidence) + 1))
    row = conn.execute(
        text(
            "SELECT response FROM llm_cache "
            "WHERE cache_key = :k AND prompt_version = :v AND model = :m"
        ),
        {"k": key, "v": PROMPT_VERSION, "m": model_id},
    ).first()
    if row is None and (explainer is None or not generate):
        return Explanation(
            day.day,
            "not_generated",
            "No explanation has been written for this day yet.",
            [],
            evidence,
            cache_key=key,
            model=model_id,
            prompt_version=PROMPT_VERSION,
        )
    assert explainer is not None or row is not None
    usage: LlmResult | None = None
    cached = row is not None
    if row is not None:
        stored = row[0]
        raw = json.dumps(stored["answer"])
        rejected = stored.get("rejected", "")
    else:
        assert explainer is not None
        try:
            usage = explainer.complete(SYSTEM_PROMPT, prompt, SCHEMA)
        except LlmRefused as exc:
            return Explanation(
                day.day, "refused", "", [], evidence, reason=str(exc),
                cache_key=key, model=model_id, prompt_version=PROMPT_VERSION,
            )  # fmt: skip
        except LlmTruncated as exc:
            return Explanation(
                day.day, "truncated", "", [], evidence, reason=str(exc),
                cache_key=key, model=model_id, prompt_version=PROMPT_VERSION,
            )  # fmt: skip
        raw, rejected = usage.text, ""
    answer, why = validate(raw, allowed)
    if answer is None and not rejected:
        rejected = why
    if row is None:
        stored_answer = json.loads(raw) if answer is not None else {"raw": raw}
        assert usage is not None
        conn.execute(
            text(
                """
                INSERT INTO llm_cache (cache_key, prompt_version, model, response,
                                       input_tokens, output_tokens, cache_read_tokens)
                VALUES (:k, :v, :m, CAST(:r AS jsonb), :i, :o, :c)
                ON CONFLICT DO NOTHING
                """
            ),
            {
                "k": key,
                "v": PROMPT_VERSION,
                "m": model_id,
                "r": json.dumps({"answer": stored_answer, "rejected": rejected}),
                "i": usage.input_tokens,
                "o": usage.output_tokens,
                "c": usage.cache_read_tokens,
            },
        )
    if answer is None:
        return Explanation(
            day.day, "rejected", "", [], evidence, cached=cached, reason=rejected, usage=usage,
            cache_key=key, model=model_id, prompt_version=PROMPT_VERSION,
        )  # fmt: skip
    cited_numbers = set(answer["cited_ids"])  # type: ignore[call-overload]
    return Explanation(
        day.day,
        "ok" if answer["found_relevant"] else "no_relevant",
        str(answer["explanation"]),
        [e for n, e in enumerate(evidence, start=1) if n in cited_numbers],
        evidence,
        cached=cached,
        usage=usage,
        cache_key=key,
        model=model_id,
        prompt_version=PROMPT_VERSION,
    )
