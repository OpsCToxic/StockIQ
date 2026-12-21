"""Market-wide release dates from the agencies' own schedules (ADR 0025).

Four official pages, read once a day, stored raw before parsing (invariant 4). All are US
government publications; each request carries the descriptive User-Agent.

- Fed (federalreserve.gov/monetarypolicy/fomccalendars.htm): FOMC decisions, the second day of
  the meeting at 2:00 PM ET, marking those with projections (*).
- BLS (bls.gov/schedule/<year>/home.htm, this year and next): CPI, the jobs report, PPI, JOLTS,
  the Employment Cost Index.
- BEA (bea.gov/news/schedule/full): GDP estimates, Personal Income and Outlays (PCE inflation).
- Census (census.gov/economic-indicators/calendar-listview.html): advance retail sales, durable
  goods.

Checked 2026-12-20: the Fed page lists 2027; BLS's 2027 page is out; BEA's covers 2026 only
(2027 not published yet); Census lists the next weeks. A page that fails is logged and the others
still load.
"""

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Connection

from stockpad.connectors.base import BaseConnector, Cursor, RawPayload, StoredPayload
from stockpad.connectors.calendar_events import CalendarEvent, store_events

FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS_URL = "https://www.bls.gov/schedule/{year}/home.htm"
BEA_URL = "https://www.bea.gov/news/schedule/full"
CENSUS_URL = "https://www.census.gov/economic-indicators/calendar-listview.html"
KIND_PAGE = "econ_calendar_page"

_MONTH_NAMES = (
    "January February March April May June July August September October November December"
)
MONTHS = {m: i for i, m in enumerate(_MONTH_NAMES.split(), start=1)}
_MONTH = "|".join(MONTHS)
_MONTH_ABBR = {m[:3]: i for m, i in MONTHS.items()}
BLS_KEEP = {
    "Consumer Price Index": ("cpi", "Consumer prices (CPI)"),
    "Employment Situation": ("jobs", "Jobs report"),
    "Producer Price Index": ("ppi", "Producer prices (PPI)"),
    "Job Openings and Labor Turnover Survey": ("jolts", "Job openings (JOLTS)"),
    "Employment Cost Index": ("eci", "Employment cost index"),
}
CENSUS_KEEP = {
    "Advance Monthly Sales for Retail and Food Services": ("retail_sales", "Retail sales"),
    "Advance Report on Durable Goods": ("durable_goods", "Durable goods orders"),
}


def _plain(fragment: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _time(value: str) -> str | None:
    """'08:30 AM' -> '08:30 ET'; blank -> None."""
    m = re.search(r"(\d{1,2}):(\d{2})\s*([AP]M)", value or "", re.I)
    if not m:
        return None
    hour = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
    return f"{hour:02d}:{m.group(2)} ET"


_FOMC_DAYS = re.compile(
    rf"\b({_MONTH}|[A-Z][a-z]{{2}})(?:/({_MONTH}|[A-Z][a-z]{{2}}))?"
    # not a range followed by a year ("January 25-26, 2028" in a note is next year's)
    r"\s+(\d{1,2})-(\d{1,2})(\*?)(?!,?\s*\d{4})"
)


def parse_fed(page: str) -> list[CalendarEvent]:
    """FOMC decision days from the meetings calendar: `January 26-27`, `Apr/May 28-1`, `17-18*`."""
    text_ = _plain(page)
    out = []
    years = list(re.finditer(r"(\d{4}) FOMC Meetings", text_))
    for i, y in enumerate(years):
        year = int(y.group(1))
        section = text_[y.end() : years[i + 1].start() if i + 1 < len(years) else len(text_)]
        section = section.split(" Note:")[0]  # notes name next year's dates
        for m in _FOMC_DAYS.finditer(section):
            first, second, _, end_day, star = m.groups()
            month_name = second or first
            month = MONTHS.get(month_name) or _MONTH_ABBR.get(month_name[:3])
            if month is None:
                continue
            day = date(year, month, int(end_day))
            out.append(
                CalendarEvent(
                    source="fed",
                    source_ref=f"fomc:{day.isoformat()}",
                    kind="fomc",
                    title="Fed rate decision (FOMC)" + (" with projections" if star else ""),
                    scheduled_date=day,
                    scheduled_time="14:00 ET",
                    confirmed=True,
                    url=FED_URL,
                    detail={"projections": bool(star)},
                )
            )
    return out


_BLS_ROW = re.compile(
    r'date-cell"><p>\w+,\s*(\w+)\s+(\d{1,2}),\s*(\d{4})</p></td>\s*'
    r'<td class="time-cell"><p>([^<]*)</p></td>\s*'
    r'<td class="desc-cell"><p><strong>([^<]+)</strong>([^<]*)',
    re.S,
)


def parse_bls(page: str) -> list[CalendarEvent]:
    out = []
    for month, day, year, time_, name, period in _BLS_ROW.findall(page):
        keep = BLS_KEEP.get(html.unescape(name).strip())
        if keep is None or month not in MONTHS:
            continue
        kind, title = keep
        when = date(int(year), MONTHS[month], int(day))
        out.append(
            CalendarEvent(
                source="bls",
                source_ref=f"{kind}:{when.isoformat()}",
                kind=kind,
                title=title,
                scheduled_date=when,
                scheduled_time=_time(html.unescape(time_)),
                confirmed=True,
                url=BLS_URL.format(year=year),
                detail={"period": _plain(period).removeprefix("for ").strip() or None},
            )
        )
    return out


_BEA_ROW = re.compile(
    r'release-date">([^<]+)</div>\s*<small[^>]*>([^<]*)</small>.*?release-title[^>]*>([^<]+)<', re.S
)


def parse_bea(page: str) -> list[CalendarEvent]:
    """GDP and PCE dates. The page is one year's schedule without the year: it is the latest year
    the titles name (January's releases describe the year before)."""
    rows = [(d.strip(), t, html.unescape(title).strip()) for d, t, title in _BEA_ROW.findall(page)]
    years = [int(y) for _, _, title in rows for y in re.findall(r"\b(20\d\d)\b", title)]
    if not years:
        return []
    year = max(years)
    out = []
    for day_text, time_, title in rows:
        m = re.match(rf"({_MONTH})\s+(\d{{1,2}})", day_text)
        if not m:
            continue
        if title.startswith(("Gross Domestic Product", "GDP")):
            kind, label = "gdp", "GDP"
        elif title.startswith("Personal Income and Outlays"):
            kind, label = "pce", "PCE inflation (personal income and outlays)"
        else:
            continue
        when = date(year, MONTHS[m.group(1)], int(m.group(2)))
        out.append(
            CalendarEvent(
                source="bea",
                source_ref=f"{kind}:{when.isoformat()}",
                kind=kind,
                title=label,
                scheduled_date=when,
                scheduled_time=_time(time_),
                confirmed=True,
                url=BEA_URL,
                detail={"release": title},
            )
        )
    return out


_CENSUS_ROW = re.compile(
    r'<a href="[^"]*">([^<]+)</a></td>\s*<td sorttable_customkey="(\d{8})(\d{4})">[^<]*</td>\s*'
    r"<td>([^<]*)</td>\s*<td>([^<]*)</td>",
    re.S,
)


def parse_census(page: str) -> list[CalendarEvent]:
    out = []
    for name, ymd, _, time_, period in _CENSUS_ROW.findall(page):
        title_ = " ".join(html.unescape(name).split())
        keep = next((v for k, v in CENSUS_KEEP.items() if title_.startswith(k)), None)
        if keep is None:
            continue
        kind, title = keep
        when = date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:]))
        out.append(
            CalendarEvent(
                source="census",
                source_ref=f"{kind}:{when.isoformat()}",
                kind=kind,
                title=title,
                scheduled_date=when,
                scheduled_time=_time(time_),
                confirmed=True,
                url=CENSUS_URL,
                detail={"period": html.unescape(period).strip() or None},
            )
        )
    return out


@dataclass(frozen=True)
class Page:
    source: str
    url: str


PARSERS = {"fed": parse_fed, "bls": parse_bls, "bea": parse_bea, "census": parse_census}


class EconCalendarConnector(BaseConnector[CalendarEvent]):
    name = "econ_calendar"
    schedule = "batch"

    def __init__(self, client: Any, now: datetime | None = None) -> None:
        self._client = client
        self._now = now
        self.changed = 0
        self.failed: list[str] = []  # pages that could not be fetched this run

    def pages(self, today: date) -> list[Page]:
        return [
            Page("fed", FED_URL),
            Page("bls", BLS_URL.format(year=today.year)),
            Page("bls", BLS_URL.format(year=today.year + 1)),
            Page("bea", BEA_URL),
            Page("census", CENSUS_URL),
        ]

    async def fetch(self, since: Cursor) -> tuple[list[RawPayload], Cursor]:
        now = self._now or datetime.now(UTC)
        payloads = []
        self.failed = []
        for page in self.pages(now.date()):
            try:
                response = await self._client.get(page.url)
            except Exception as exc:  # one agency's page down must not stop the others
                self.failed.append(f"{page.url}: {type(exc).__name__}")
                continue
            digest = hashlib.sha256(response.content).hexdigest()[:12]
            payloads.append(
                RawPayload(
                    source_id=f"{page.source}-{now:%Y-%m-%d}-{digest}",
                    ext="html",
                    body=response.content,
                    fetched_at=now,
                    url=page.url,
                    published_at=now,
                    kind=KIND_PAGE,
                )
            )
        return payloads, {"last_run": now.isoformat()}

    def parse(self, raw: RawPayload) -> list[CalendarEvent]:
        source = raw.source_id.split("-", 1)[0]
        return PARSERS[source](raw.body.decode("utf-8", errors="replace"))

    def upsert(self, conn: Connection, stored: StoredPayload, records: list[CalendarEvent]) -> None:
        self.changed += store_events(conn, records, stored.doc_id, stored.raw.fetched_at)
