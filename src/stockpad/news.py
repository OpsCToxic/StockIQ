"""The second-order news feed: `python -m stockpad.news [DAYS] [TOP]`.

Clusters and types any new articles, then ranks the last DAYS days (default 3) of stories by impact
on your portfolio, including companies you hold only through a fund or a swap. Signal rows wait for
the Phase 4 table, so this prints.
"""

import sys
from datetime import UTC, datetime, timedelta

from stockpad.core.db import get_engine
from stockpad.graph.exposure import exposure_entity_ids, look_through, material_companies
from stockpad.modules.news.cluster import Processed, process_new
from stockpad.modules.news.scoring import score_stories

CHUNK = 2000


def main(argv: list[str]) -> int:
    days = int(argv[0]) if argv else 3
    top = int(argv[1]) if len(argv) > 1 else 10
    now = datetime.now(UTC)
    with get_engine().connect() as conn:
        x = look_through(conn, now)
    exposure_ids = exposure_entity_ids(x)
    total = Processed()
    while True:  # one transaction per chunk, so a failure keeps everything before it
        with get_engine().begin() as conn:
            done = process_new(conn, exposure_ids, limit=CHUNK)
        if not done.articles:
            break
        total += done
        print(f"  ... {total.articles} articles processed", flush=True)
    if total.articles:
        print(
            f"processed {total.articles} new articles: {total.tagged} matched a company, "
            f"{total.joined_a_story} joined an earlier story, {total.typed} got an event type, "
            f"{total.queued} mentions sent to review"
        )
    with get_engine().connect() as conn:
        stories = score_stories(
            conn, material_companies(x), float(x.total_value), now - timedelta(days=days), now, now
        )
    if not stories:
        print(f"No news in the last {days} days for the companies that matter to your portfolio.")
        return 0
    print(f"Top {min(top, len(stories))} of {len(stories)} stories, last {days} days:")
    for s in stories[:top]:
        print(
            f"  {s.impact:>9,.0f}  {s.published_at:%Y-%m-%d %H:%M} UTC  {s.company}"
            f" [{s.event_type or 'untyped'}] via {', '.join(s.via)}"
        )
        print(f"             {s.headline}  ({s.publisher or 'unknown'})")
    print("Impact is a relative ranking, not dollars at risk.")
    print("Severity and source weights are assumed, not measured.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
