"""Breaking news: the newest stories about any sizeable company, held or not, by sector (ADR 0027).

Explore's market-wide feed, beside the personal one ranked by your exposure (`scoring.py`).

- Sector: the company's SEC industry (SIC) code, grouped into the familiar sectors in SECTORS
  (first match wins, the rest is "other"). SIC is coarse and the grouping approximate: Tesla is
  consumer (motor vehicles), Amazon consumer (catalog retail), Netflix communication (video).
- Sizeable: an average of at least MIN_DOLLAR_VOLUME traded a day over the last LIQUIDITY_DAYS,
  so microcap press releases do not flood it.
- One story per event: the first article of each story in the window (the moment it broke),
  newest first. Opinion pieces and law-firm solicitations are left out.

Point-in-time: articles, industry edges and prices are read as known by `as_of`. Industry codes
fetched on 2026-12-21 are known from then, so an earlier `as_of` sees fewer companies.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, text

# (key, label, SIC ranges). Order matters: the first sector whose ranges hold the code wins.
SECTORS: tuple[tuple[str, str, tuple[tuple[int, int], ...]], ...] = (
    ("tech", "Tech", ((3570, 3579), (3661, 3669), (3670, 3679), (5045, 5045), (7370, 7379))),
    (
        "healthcare",
        "Healthcare",
        ((2833, 2836), (3841, 3851), (5047, 5047), (5122, 5122), (8000, 8099), (8731, 8734)),
    ),
    (
        "communication",
        "Communication & media",
        ((2710, 2741), (4800, 4899), (7810, 7841)),
    ),
    ("real_estate", "Real estate", ((6500, 6599), (6798, 6798))),
    ("financials", "Financials", ((6000, 6499), (6700, 6799))),
    ("energy", "Energy", ((1200, 1399), (2900, 2999), (4600, 4699), (5170, 5172))),
    ("utilities", "Utilities", ((4900, 4999),)),
    (
        "consumer",
        "Consumer",
        (
            (2000, 2399),
            (2500, 2599),
            (3000, 3199),
            (3630, 3652),
            (3711, 3716),
            (3900, 3999),
            (5200, 5999),
            (7000, 7099),
            (7200, 7299),
            (7500, 7599),
            (7900, 7999),
        ),
    ),  # fmt: skip
    (
        "materials",
        "Materials",
        ((1000, 1099), (1400, 1499), (2400, 2499), (2600, 2699), (2800, 2899), (3200, 3399)),
    ),
    (
        "industrials",
        "Industrials",
        (
            (1500, 1799),
            (3400, 3599),
            (3600, 3699),
            (3700, 3799),
            (3800, 3840),
            (4000, 4599),
            (4700, 4799),
            (7380, 7389),
            (8700, 8748),
        ),
    ),  # fmt: skip
)
OTHER = ("other", "Other")
SECTOR_KEYS = tuple(key for key, _, _ in SECTORS) + (OTHER[0],)
MIN_DOLLAR_VOLUME = 50_000_000
LIQUIDITY_DAYS = 30  # calendar days of daily bars averaged
LEFT_OUT = ("opinion", "solicitation")


def sector_of(sic: int) -> str:
    """The sector key for a 4-digit SIC code (the same grouping the query uses)."""
    for key, _, ranges in SECTORS:
        if any(low <= sic <= high for low, high in ranges):
            return key
    return OTHER[0]


def _sector_case() -> str:
    """SECTORS as a SQL CASE over a column named `sic` (constants only, no user input)."""
    whens = []
    for key, _, ranges in SECTORS:
        test = " OR ".join(f"sic BETWEEN {low} AND {high}" for low, high in ranges)
        whens.append(f"WHEN {test} THEN '{key}'")
    return "CASE " + " ".join(whens) + f" ELSE '{OTHER[0]}' END"


@dataclass(frozen=True)
class BreakingStory:
    article_id: int
    entity_id: int
    company: str
    sector: str  # a SECTORS key, or "other"
    industry: str  # the SIC description, e.g. "Semiconductors & Related Devices"
    headline: str
    summary: str | None
    url: str
    publisher: str | None
    published_at: datetime
    event_type: str | None


def breaking_stories(
    conn: Connection,
    start: datetime,
    as_of: datetime,
    after: tuple[datetime, int] | None,
    limit: int,
    sector: str | None = None,
) -> tuple[list[BreakingStory], int]:
    """Up to `limit` stories known in (start, as_of], newest first, after the `after` key
    (published time, article id) when paging; and how many the whole window holds. With `sector`
    (a SECTOR_KEYS key), only companies in that sector; without one, every sector."""
    rows = conn.execute(
        text(
            f"""
            WITH industry AS (
                SELECT DISTINCT ON (g.src_id) g.src_id AS entity_id, s.name,
                       CAST(substring(s.name FROM 5 FOR 4) AS int) AS sic
                FROM edge g JOIN entity s ON s.id = g.dst_id
                WHERE g.type = 'IN_SECTOR' AND g.known_at <= :as_of AND g.valid_from <= :as_of
                  AND s.name ~ '^SIC [0-9]{{4}} '
                ORDER BY g.src_id, g.valid_from DESC, g.known_at DESC
            ),
            liquid AS (
                SELECT security_id FROM price_bar_valid
                WHERE known_at <= :as_of AND ts > CAST(:as_of AS timestamptz) - :days
                GROUP BY security_id HAVING avg(c * v) >= :min_volume
            ),
            sized AS (
                SELECT i.entity_id, substring(i.name FROM 10) AS industry,
                       {_sector_case()} AS sector
                FROM industry i JOIN liquid l ON l.security_id = i.entity_id
            ),
            picked AS (
                SELECT * FROM sized
                WHERE CAST(:sector AS text) IS NULL OR sector = CAST(:sector AS text)
            ),
            hit AS (
                SELECT DISTINCT ON (d.id) d.id, de.entity_id, p.industry, p.sector,
                       COALESCE(m.cluster_id, d.id) AS story, d.title, d.summary, d.url,
                       d.publisher, m.known_at, m.event_type
                FROM document d
                JOIN news_meta m ON m.doc_id = d.id
                JOIN document_entity de ON de.doc_id = d.id
                JOIN picked p ON p.entity_id = de.entity_id
                WHERE de.confidence >= 0.9 AND de.relevance >= 0.5
                  AND m.known_at > :start AND m.known_at <= :as_of
                  AND (m.event_type IS NULL OR m.event_type <> ALL(:left_out))
                ORDER BY d.id, de.relevance DESC, de.confidence DESC, de.entity_id
            ),
            first AS (
                SELECT DISTINCT ON (story) * FROM hit ORDER BY story, known_at, id
            ),
            counted AS (
                SELECT f.*, e.name AS company, count(*) OVER () AS total
                FROM first f JOIN entity e ON e.id = f.entity_id
            )
            SELECT * FROM counted
            WHERE CAST(:after_t AS timestamptz) IS NULL
               OR (known_at, id) < (CAST(:after_t AS timestamptz), CAST(:after_id AS bigint))
            ORDER BY known_at DESC, id DESC
            LIMIT :limit
            """  # noqa: S608  (constant sector ranges, no user input)
        ),
        {
            "start": start,
            "as_of": as_of,
            "days": timedelta(days=LIQUIDITY_DAYS),
            "min_volume": MIN_DOLLAR_VOLUME,
            "sector": sector,
            "left_out": list(LEFT_OUT),
            "after_t": after[0] if after else None,
            "after_id": after[1] if after else None,
            "limit": limit,
        },
    ).all()
    stories = [
        BreakingStory(
            article_id=int(r.id),
            entity_id=int(r.entity_id),
            company=r.company,
            sector=r.sector,
            industry=r.industry,
            headline=r.title,
            summary=r.summary,
            url=r.url,
            publisher=r.publisher,
            published_at=r.known_at,
            event_type=r.event_type,
        )
        for r in rows
    ]
    total = int(rows[0].total) if rows else 0
    return stories, total
