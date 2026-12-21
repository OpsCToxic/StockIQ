"""Dates that are coming: company earnings and market-wide releases (ADR 0025).

`calendar_event` holds one row per scheduled event from a source: a company's expected earnings
report (Alpha Vantage), an FOMC decision (the Fed), a BLS, BEA or Census release. Keyed on the
source and its own reference, so a daily refresh updates an event in place when its date moves.
`known_at` is when we first saw the event; `updated_at` when its date or details last changed. The
raw pages and files stay in object storage, so earlier versions of a shifting date can be read
back. Dates that follow fixed rules (options expiry, market holidays, weekly jobless claims, the
ISM surveys) are computed when read and are not stored.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE calendar_event (
            id              bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source          text        NOT NULL,
            source_ref      text        NOT NULL,
            kind            text        NOT NULL,
            entity_id       bigint      REFERENCES entity (id),
            ticker          text,
            title           text        NOT NULL,
            scheduled_date  date        NOT NULL,
            scheduled_time  text,
            confirmed       boolean     NOT NULL DEFAULT false,
            detail          jsonb,
            url             text,
            doc_id          bigint      REFERENCES document (id),
            known_at        timestamptz NOT NULL,
            updated_at      timestamptz NOT NULL,
            UNIQUE (source, source_ref)
        );
        CREATE INDEX calendar_event_date ON calendar_event (scheduled_date);
        CREATE INDEX calendar_event_entity ON calendar_event (entity_id, scheduled_date);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE calendar_event")
