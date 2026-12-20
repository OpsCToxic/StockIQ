"""Arctic Shift posts: parsing real pages, honouring removals, and paging by cursor."""

import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from stockiq.connectors.arctic_shift.connector import (
    EXCERPT_CHARS,
    PAGE_LIMIT,
    ArcticShiftPostsConnector,
    is_removed,
    parse_page,
)

FIX = Path(__file__).parents[2] / "fixtures" / "arctic_shift"
BODY = (FIX / "posts_full_sample.json").read_bytes()


def test_parse_keeps_real_posts_and_drops_the_removed_ones() -> None:
    posts = parse_page(BODY)
    raw = json.loads(BODY)["data"]
    assert len(raw) == 10 and len(posts) == 8  # two were removed by moderators
    first = posts[0]
    assert first.subreddit == "stocks" and first.url.startswith("https://www.reddit.com/r/stocks/")
    assert first.created_at.tzinfo is UTC
    assert all(len(p.excerpt) <= EXCERPT_CHARS for p in posts)  # never the whole body
    assert any("$MARA" in p.title for p in posts)


def test_removed_and_deleted_posts_are_recognised() -> None:
    assert is_removed({"removed_by_category": "moderator", "author": "a", "selftext": ""})
    assert is_removed({"author": "a", "selftext": "[removed]"})
    assert is_removed({"author": "[deleted]", "selftext": "hi"})
    assert not is_removed({"author": "a", "selftext": "real text", "removed_by_category": None})


class FakeArchive:
    """Serves `pages[subreddit]` in order; an exhausted subreddit returns an empty page."""

    def __init__(self, pages: dict[str, list[list[dict[str, Any]]]]) -> None:
        self.pages = {k: list(v) for k, v in pages.items()}
        self.asked: list[tuple[str, int]] = []

    async def get(self, url: str, params: dict[str, Any]) -> httpx.Response:
        sub, after = params["subreddit"], int(params["after"])
        self.asked.append((sub, after))
        rows = self.pages[sub].pop(0) if self.pages.get(sub) else []
        return httpx.Response(200, json={"data": rows}, request=httpx.Request("GET", url))


def _rows(start: int, n: int) -> list[dict[str, Any]]:
    return [{"id": f"p{start + i}", "created_utc": start + i} for i in range(n)]


FLOOR = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp())


def test_each_subreddit_pages_from_its_own_cursor_one_second_back() -> None:
    first, second = _rows(FLOOR + 1000, PAGE_LIMIT), _rows(FLOOR + 2000, 3)
    archive = FakeArchive({"stocks": [first, second], "options": []})
    c = ArcticShiftPostsConnector(archive, date(2026, 11, 1), subreddits=("stocks", "options"))
    payloads, cursor = asyncio.run(c.fetch({"options": FLOOR + 5000}))
    assert archive.asked[0] == ("stocks", FLOOR)  # no cursor yet: from the start date
    newest = FLOOR + 1000 + PAGE_LIMIT - 1
    assert archive.asked[1] == ("stocks", newest - 1)  # one second back, so none is skipped
    assert ("options", FLOOR + 5000) in archive.asked  # its own cursor
    assert cursor == {"stocks": FLOOR + 2002 - 1, "options": FLOOR + 5000}
    assert len(payloads) == 2 and c.caught_up


def test_hitting_the_page_cap_is_not_caught_up() -> None:
    archive = FakeArchive({"stocks": [_rows(FLOOR + i * 1000, PAGE_LIMIT) for i in range(1, 5)]})
    c = ArcticShiftPostsConnector(archive, date(2026, 11, 1), subreddits=("stocks",), max_pages=2)
    asyncio.run(c.fetch({}))
    assert not c.caught_up
