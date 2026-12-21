"""Print the look-through exposure: `python -m stockpad.graph [ISO_DATETIME]` (default: now)."""

import sys
from datetime import UTC, datetime

from stockpad.core.db import get_engine
from stockpad.graph.exposure import look_through
from stockpad.graph.report import render

if __name__ == "__main__":
    when = datetime.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    with get_engine().connect() as conn:
        print(render(look_through(conn, when)))
