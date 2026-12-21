"""Shared by the calendar connectors (ADR 0025): the event shape and its idempotent upsert.

An event is keyed on its source and the source's own reference (`TSLA:2026-12-31` for a company's
quarter, `cpi:2027-01-13` for a release), so a daily refresh moves an event whose date changed
instead of adding a second one. `known_at` is kept from the first time it was seen; `updated_at`
moves only when something about it changes.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, text


@dataclass(frozen=True)
class CalendarEvent:
    source: str  # alpha_vantage | fed | bls | bea | census
    source_ref: str
    kind: str  # earnings | fomc | cpi | jobs | ppi | jolts | eci | gdp | pce | retail_sales | ...
    title: str
    scheduled_date: date
    scheduled_time: str | None = None  # "08:30 ET", "pre-market", "post-market"
    ticker: str | None = None
    confirmed: bool = False
    url: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def store_events(conn: Connection, events: list[CalendarEvent], doc_id: int, now: datetime) -> int:
    """Insert new events and update changed ones. Returns how many were new or changed.

    The company of an earnings event is the one its ticker belongs to on `now` (ticker aliases
    with validity windows, invariant 6's exact-identifier step); a ticker we do not know is kept
    without a company.
    """
    changed = 0
    for e in events:
        row = conn.execute(
            text(
                """
                INSERT INTO calendar_event
                    (source, source_ref, kind, entity_id, ticker, title, scheduled_date,
                     scheduled_time, confirmed, detail, url, doc_id, known_at, updated_at)
                VALUES (
                    :source, :ref, :kind,
                    (SELECT a.entity_id FROM entity_alias a JOIN entity en ON en.id = a.entity_id
                     WHERE CAST(:ticker AS text) IS NOT NULL AND a.kind = 'ticker'
                       AND a.alias = :ticker AND a.valid_from <= :now
                       AND (a.valid_to IS NULL OR a.valid_to > :now)
                     ORDER BY en.type = 'company' DESC, a.entity_id LIMIT 1),
                    :ticker, :title, :d, :t, :confirmed, CAST(:detail AS jsonb), :url, :doc,
                    :now, :now
                )
                ON CONFLICT (source, source_ref) DO UPDATE SET
                    kind = EXCLUDED.kind, entity_id = EXCLUDED.entity_id, title = EXCLUDED.title,
                    scheduled_date = EXCLUDED.scheduled_date,
                    scheduled_time = EXCLUDED.scheduled_time, confirmed = EXCLUDED.confirmed,
                    detail = EXCLUDED.detail, url = EXCLUDED.url, doc_id = EXCLUDED.doc_id,
                    updated_at = EXCLUDED.updated_at
                WHERE (calendar_event.scheduled_date, calendar_event.scheduled_time,
                       calendar_event.title, calendar_event.detail, calendar_event.entity_id)
                      IS DISTINCT FROM
                      (EXCLUDED.scheduled_date, EXCLUDED.scheduled_time, EXCLUDED.title,
                       EXCLUDED.detail, EXCLUDED.entity_id)
                RETURNING id
                """
            ),
            {
                "source": e.source,
                "ref": e.source_ref,
                "kind": e.kind,
                "ticker": e.ticker,
                "title": e.title,
                "d": e.scheduled_date,
                "t": e.scheduled_time,
                "confirmed": e.confirmed,
                "detail": json.dumps(e.detail, sort_keys=True),
                "url": e.url,
                "doc": doc_id,
                "now": now,
            },
        ).first()
        changed += row is not None
    return changed
