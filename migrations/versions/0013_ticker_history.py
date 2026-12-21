"""Ticker history: record which tickers were looked up, and read prices only inside ticker windows.

SEC files say who owns a ticker today, so every ticker alias started life as "valid from unknown"
(ADR 0006). The Massive ticker-events lookup (connectors/massive/ticker_events.py) gives real
windows for the companies we track; `ticker_lookup` records what each lookup returned, including
"nothing found", so a missing history is visible instead of silently assumed.

`price_bar_valid` and `corporate_action_valid` are what analytics read: a row counts only while the
ticker was an alias of its entity. Bars stay in `price_bar` untouched (they can be re-derived from
the raw payloads, so nothing is deleted).

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ticker_lookup (
            entity_id  bigint      NOT NULL REFERENCES entity (id),
            ticker     text        NOT NULL,
            status     text        NOT NULL CHECK (status IN ('ok', 'no_events', 'not_found')),
            n_events   integer     NOT NULL DEFAULT 0,
            checked_at timestamptz NOT NULL,
            doc_id     bigint      REFERENCES document (id),
            PRIMARY KEY (entity_id, ticker)
        );

        CREATE VIEW price_bar_valid AS
        SELECT p.*
        FROM price_bar p
        WHERE EXISTS (
            SELECT 1 FROM entity_alias a
            WHERE a.kind = 'ticker' AND a.entity_id = p.security_id AND a.alias = p.ticker
              AND p.ts >= a.valid_from AND (a.valid_to IS NULL OR p.ts < a.valid_to)
        );

        CREATE VIEW corporate_action_valid AS
        SELECT c.*
        FROM corporate_action c
        WHERE EXISTS (
            SELECT 1 FROM entity_alias a
            WHERE a.kind = 'ticker' AND a.entity_id = c.security_id AND a.alias = c.ticker
              AND (c.ex_date::timestamp AT TIME ZONE 'America/New_York') >= a.valid_from
              AND (a.valid_to IS NULL
                   OR (c.ex_date::timestamp AT TIME ZONE 'America/New_York') < a.valid_to)
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP VIEW corporate_action_valid;
        DROP VIEW price_bar_valid;
        DROP TABLE ticker_lookup;
        """
    )
