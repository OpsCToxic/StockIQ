"""Sentiment labels on news (ADR 0020): `python -m stockpad.news_sentiment [--massive] [--check]`.

With no flag, labels every company tag that FinBERT has not labelled at its current version (and
writes Massive's own labels for those articles), in chunks, one transaction each; safe to stop and
rerun. Needs the `nlp` extra; uses the GPU when there is one.

- `--massive`: write Massive's labels for every tagged article that has them (run after
  `python -m stockpad.connectors.massive_news --reparse-insights`). Needs no model.
- `--check`: how often FinBERT agrees with Massive on the same accepted tags, all and live only
  (live labels cannot carry hindsight). An agreement rate, not accuracy: neither is ground truth.
"""

import argparse
import sys
import time

from stockpad.core.config import get_settings
from stockpad.core.db import get_engine
from stockpad.modules.news.sentiment import (
    LABELS,
    Labelled,
    agreement,
    label_massive,
    label_pending,
)

CHUNK = 20_000


def run_finbert() -> None:
    from stockpad.modules.news.finbert import FinBert

    model = FinBert(get_settings().finbert_model)
    print(f"{model.version} on {model.device}", flush=True)
    total, start = Labelled(), time.monotonic()
    while True:
        with get_engine().begin() as conn:
            done = label_pending(conn, model, limit=CHUNK)
        if not done.finbert:
            break
        total += done
        rate = total.finbert / (time.monotonic() - start)
        print(
            f"  {total.finbert} tags labelled ({rate:,.0f}/s), {total.massive} Massive labels",
            flush=True,
        )
    print(f"done: {total.finbert} FinBERT labels, {total.massive} Massive labels")


def run_massive() -> None:
    after: int | None = 0
    written = 0
    while after is not None:
        with get_engine().begin() as conn:
            after, n = label_massive(conn, after)
        written += n
        if after is not None:
            print(f"  up to document {after}: {written} Massive labels", flush=True)
    print(f"done: {written} Massive labels written")


def print_check() -> None:
    with get_engine().connect() as conn:
        for title, live in (("All tagged articles", False), ("Live articles only", True)):
            table = agreement(conn, live_only=live)
            n = sum(table.values())
            print(f"\n{title} (accepted tags, confidence >= 0.9): {n} labelled by both")
            if not n:
                continue
            print(f"  {'Massive / FinBERT':<18}" + "".join(f"{lab:>10}" for lab in LABELS))
            for m in LABELS:
                print(f"  {m:<18}" + "".join(f"{table.get((m, f), 0):>10}" for f in LABELS))
            same = sum(table.get((lab, lab), 0) for lab in LABELS)
            flips = table.get(("positive", "negative"), 0) + table.get(("negative", "positive"), 0)
            print(f"  agree {same / n:.0%}; opposite calls {flips / n:.1%}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m stockpad.news_sentiment")
    parser.add_argument("--massive", action="store_true", help="write Massive's labels only")
    parser.add_argument("--check", action="store_true", help="FinBERT vs Massive agreement")
    args = parser.parse_args(argv)
    if args.massive:
        run_massive()
    elif not args.check:
        run_finbert()
    if args.check:
        print_check()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
