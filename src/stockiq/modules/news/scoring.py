"""Rank news by how much it could matter to your money (the second-order feed).

    impact = exposure_dollars x severity x novelty x source_credibility

- exposure_dollars: what the portfolio has riding on the company, by economic exposure, through
  every holding that reaches it (a fund, a swap, a direct holding).
- severity: how much an event type tends to matter, a fixed table below.
- novelty: 1 for the first article of a story, then 1 / (1 + earlier articles in the story).
- source_credibility: one flat value for now.

Severity and credibility are assumptions, not measurements, and the score is for ranking, not for
sizing a loss. It is a relative number: do not read it as dollars at risk.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, text

from stockiq.graph.exposure import MaterialCompany

# Law-firm "investor alert" mailings are not news about the company: they barely count.
SOLICITATION_SEVERITY = 0.05
SEVERITY = {
    "guidance": 1.0,
    "m_and_a": 1.0,
    "regulatory": 0.8,
    "supply_disruption": 0.8,
    "litigation": 0.7,
    "product": 0.5,
    "labor": 0.5,
    "macro": 0.3,
    "solicitation": SOLICITATION_SEVERITY,
    "opinion": 0.1,  # "should you buy" pieces: about the stock, not news from the company
}
UNTYPED_SEVERITY = 0.1
DEFAULT_CREDIBILITY = 0.7  # no publisher is trusted more than another yet


@dataclass(frozen=True)
class Story:
    article_id: int  # the document id
    cluster_id: int
    entity_id: int
    company: str
    event_type: str | None
    headline: str
    url: str
    publisher: str | None
    published_at: datetime
    via: tuple[str, ...]
    exposure_dollars: float
    severity: float
    novelty: float
    credibility: float
    summary: str | None = None

    @property
    def impact(self) -> float:
        return self.exposure_dollars * self.severity * self.novelty * self.credibility


def score_stories(
    conn: Connection,
    companies: dict[int, MaterialCompany],
    total_value: float,
    start: datetime,
    end: datetime,
    as_of: datetime,
) -> list[Story]:
    """Stories known in (start, end] and by `as_of`, best first, one per company and story.

    Only accepted tags count (confidence 0.9 or more) and only where the company is a real subject
    of the article (relevance 0.5 or more: named in the headline, or in the summary).
    """
    if not companies:
        return []
    rows = conn.execute(
        text(
            """
            SELECT d.id, COALESCE(m.cluster_id, d.id) AS cluster_id, de.entity_id, d.title, d.url,
                   d.publisher, d.summary, m.known_at, m.event_type,
                   (SELECT count(*) FROM document p
                    JOIN news_meta pm ON pm.doc_id = p.id
                    JOIN document_entity pe ON pe.doc_id = p.id AND pe.entity_id = de.entity_id
                                           AND pe.confidence >= 0.9
                    WHERE COALESCE(pm.cluster_id, p.id) = COALESCE(m.cluster_id, d.id)
                      AND (pm.known_at, p.id) < (m.known_at, d.id)) AS earlier
            FROM document d
            JOIN news_meta m ON m.doc_id = d.id
            JOIN document_entity de ON de.doc_id = d.id
            WHERE de.entity_id = ANY(:ids) AND de.confidence >= 0.9 AND de.relevance >= 0.5
              AND m.known_at > :start
              AND m.known_at <= LEAST(CAST(:end AS timestamptz), CAST(:as_of AS timestamptz))
            ORDER BY m.known_at, d.id
            """
        ),
        {"ids": list(companies), "start": start, "end": end, "as_of": as_of},
    ).all()
    seen: set[tuple[int, int]] = set()
    stories: list[Story] = []
    for r in rows:
        key = (r.cluster_id, r.entity_id)
        if key in seen:
            continue  # the rest of a story already shown for this company
        seen.add(key)
        company = companies[r.entity_id]
        stories.append(
            Story(
                article_id=r.id,
                cluster_id=r.cluster_id,
                entity_id=r.entity_id,
                company=company.name,
                event_type=r.event_type,
                headline=r.title,
                url=r.url,
                publisher=r.publisher,
                published_at=r.known_at,
                via=company.via,
                exposure_dollars=company.share * total_value,
                severity=SEVERITY.get(r.event_type or "", UNTYPED_SEVERITY),
                novelty=1.0 / (1 + r.earlier),
                credibility=DEFAULT_CREDIBILITY,
                summary=r.summary,
            )
        )
    return sorted(stories, key=lambda s: s.impact, reverse=True)
