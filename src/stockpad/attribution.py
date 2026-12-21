"""Explain portfolio moves by factor:
`python -m stockpad.attribution [YYYY-MM-DD] [--lookthrough] [--explain [N]]`.

With a date: that day's split. Without: the last year of days that can be explained, with the days
the factors explain least. `--explain` then looks for filings that became public around the N
largest unexplained days (default 5) and, if ANTHROPIC_API_KEY is set, has Claude write a short
explanation from them. Without a key it lists the filings. `--lookthrough` (with a date) rolls the
day up to the companies inside your funds and swaps. Signal rows wait for the Phase 4 table,
so this prints.
"""

import sys
from datetime import UTC, date, datetime, timedelta

import httpx

from stockpad.connectors.sec_filing_text.connector import fetch_for_explanation
from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.core.llm import AnthropicExplainer, Explainer
from stockpad.graph.exposure import look_through, material_companies
from stockpad.modules.attribution.daily import (
    PARTS,
    AttributionData,
    DayAttribution,
    Unattributable,
    attribute_day,
    attribute_range,
    load_attribution_data,
)
from stockpad.modules.attribution.explain import (
    MIN_EXPOSURE,
    day_window,
    describe,
    explain_day,
    filing_ids,
)
from stockpad.modules.attribution.lookthrough import (
    LookThroughDay,
    attribute_day_lookthrough,
    load_lookthrough_data,
)


def money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def show_day(a: DayAttribution) -> None:
    flag = "  [stand-in factors]" if a.estimated else ""
    print(f"{a.day}: {money(a.change)} on ${a.start_value:,.2f}{flag}")
    if a.factor_sd is not None:
        print(
            f"  (stand-ins: the factor and specific parts are each uncertain by about "
            f"${a.factor_sd:,.2f}, one standard deviation)"
        )
    for part in PARTS:
        print(f"  {part:<9} {money(a.dollars[part])}")
    for h in a.holdings:
        print(
            f"    {h.ticker:<5} {h.day_return:+.2%}  "
            f"(betas from {h.n} days, R2 {h.r_squared:.2f}); "
            f"specific {money(h.dollars['specific'])}"
        )
    for name, why in a.skipped:
        print(f"    skipped {name}: {why}")


def show_lookthrough(r: LookThroughDay) -> None:
    print(f"\nThrough the companies inside your holdings ({r.day}):")
    for h in r.holdings:
        print(
            f"  {h.ticker}: {money(h.actual_change)} on ${h.start_value:,.2f}; "
            f"companies add up to {money(h.actual_change - h.fund_difference)}, "
            f"fund difference {money(h.fund_difference)}"
        )
        if h.uncovered_weight:
            print(f"    (no price for exposure worth {h.uncovered_weight:.1%} of this holding)")
    print("  Biggest company contributions (all holdings combined):")
    for c in r.top_companies(6):
        total = sum(c.dollars.values())
        flag = "" if c.has_loadings else "  [no loadings: all shown as specific]"
        print(
            f"    {c.name} ({c.ticker}): {c.day_return:+.2%} on ${c.exposure:,.2f} of exposure = "
            f"{money(total)}; its own specific part {money(c.dollars['specific'])}{flag}"
        )
    print(
        f"  Companies in total: market {money(r.dollars['market'])}, size "
        f"{money(r.dollars['size'])}, value {money(r.dollars['value'])}, momentum "
        f"{money(r.dollars['momentum'])}, specific {money(r.dollars['specific'])}; "
        f"fund difference {money(r.fund_difference)}"
    )


def banner(data: AttributionData, days: list[DayAttribution]) -> None:
    last = max(d.day for d in days) if days else None
    stand_ins = data.stand_ins
    if stand_ins is None:
        print(
            f"Factors are known to {data.factors.index[-1]}; the newest explainable day is {last}."
        )
    else:
        print(
            f"Published factors end on {stand_ins.published_to}; later days, to {last}, use ETF "
            "stand-ins (ADR 0023), calibrated on the published factors:"
        )
        for c in stand_ins.calibrations.values():
            print(
                f"  {c.factor:<7} ~ {c.spread:<11} in-sample R2 {c.r_squared:.2f}, typical daily "
                f"error {c.residual_sd:.3%}, over {c.n} days"
            )
    if any(d.pro_forma for d in days):
        print(
            f"PRO FORMA: days before the holdings snapshot ({data.snapshot_as_of:%Y-%m-%d}) are "
            "explained as if you held today's positions then."
        )


def explain_top(data: AttributionData, days: list[DayAttribution], count: int) -> None:
    settings = get_settings()
    key = settings.anthropic_api_key.get_secret_value()
    explainer: Explainer | None = None
    if key.strip():
        explainer = AnthropicExplainer(key, settings.explanation_model_id)
    else:
        print("ANTHROPIC_API_KEY is not set: listing filings only, no explanation written.")
    top = sorted(days, key=lambda x: abs(x.dollars["specific"]), reverse=True)[:count]
    with get_engine().begin() as conn:
        x = look_through(conn, data.report_as_of)
        companies = material_companies(x, MIN_EXPOSURE)
        lt_data = load_lookthrough_data(conn, data, x)
        print(f"Companies at least 1% of your portfolio: {len(companies)}.")
        for d in top:
            rolled = attribute_day_lookthrough(lt_data, d.day)
            lt = rolled if isinstance(rolled, LookThroughDay) else None
            if explainer is not None:  # the 8-Ks' text, fetched only for days being explained
                ids = filing_ids(conn, companies, *day_window(data, d.day), data.report_as_of)
                try:
                    fetched = fetch_for_explanation(conn, settings, ids)
                    if fetched:
                        print(f"  ({d.day}: fetched {fetched} filing documents from EDGAR)")
                except httpx.HTTPError as exc:
                    print(f"  ({d.day}: could not fetch filing text, explaining without it: {exc})")
            result = explain_day(conn, data, d, companies, explainer, lt)
            print(f"\n{d.day}: specific {money(d.dollars['specific'])} of a {money(d.change)} day")
            if result.status == "unavailable":
                print(f"  Stopped: {result.reason}")
                break  # every later call would fail the same way
            if result.text:
                print(f"  [{result.status}{', cached' if result.cached else ''}] {result.text}")
            else:
                print(f"  [{result.status}] {result.reason}")
            for n, e in enumerate(result.evidence, start=1):
                print(f"    {describe(e, n)}")
            if result.usage:
                u = result.usage
                print(f"    ({u.model}: {u.input_tokens} in, {u.output_tokens} out)")
    print(
        "\nDescribes what was filed, not why prices moved. Article text is never read; filing "
        "text only as excerpts of 8-Ks."
    )


def main(argv: list[str]) -> int:
    count = 0
    lookthrough = "--lookthrough" in argv
    argv = [a for a in argv if a != "--lookthrough"]
    if "--explain" in argv:
        i = argv.index("--explain")
        argv = argv[:i] + argv[i + 1 :]
        count = int(argv.pop(i)) if len(argv) > i and argv[i].isdigit() else 5
    report = datetime.now(UTC)
    with get_engine().connect() as conn:
        data = load_attribution_data(conn, report)
    if data is None:
        print("No holdings snapshot or factor returns yet.")
        return 1
    if argv:
        result = attribute_day(data, date.fromisoformat(argv[0]))
        if isinstance(result, Unattributable):
            print(f"{result.day}: cannot be explained: {result.reason}")
            return 1
        banner(data, [result])
        show_day(result)
        if lookthrough:
            with get_engine().connect() as conn:
                lt = load_lookthrough_data(conn, data, look_through(conn, report))
            rolled = attribute_day_lookthrough(lt, result.day)
            if isinstance(rolled, Unattributable):
                print(f"look-through: cannot be explained: {rolled.reason}")
            else:
                show_lookthrough(rolled)
        return 0
    end = data.factors.index[-1]
    days = attribute_range(data, end - timedelta(days=365), end)
    if not days:
        print("No day could be explained.")
        return 1
    banner(data, days)
    share = sum(abs(d.dollars["specific"]) for d in days) / sum(abs(d.change) for d in days)
    print(f"{len(days)} days. Specific moves are {share:.0%} of the size of all moves.")
    print("Days the factors explain least:")
    for d in sorted(days, key=lambda x: abs(x.dollars["specific"]), reverse=True)[:5]:
        stand_in = f"  [stand-in factors, +/- ${d.factor_sd:,.0f}]" if d.factor_sd else ""
        print(
            f"  {d.day}: specific {money(d.dollars['specific'])} of a {money(d.change)} day"
            f"{stand_in}"
        )
    print("Past relationships, not predictions.")
    if count:
        explain_top(data, days, count)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
