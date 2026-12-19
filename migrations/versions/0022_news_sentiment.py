"""Sentiment labels on news, per article, company and labeller (ADR 0020).

`document_sentiment` holds one label per company tag and labeller (FinBERT, or Massive's own
`insights`), with the version that wrote it. It cascades from `document_entity`: when a re-tag drops
a company, its labels go too. `hindsight` marks a label that may have been written after the
article was known (Massive's labels on backfilled articles); point-in-time reads exclude those.

`news_meta.vendor_sentiment` keeps Massive's `insights` as sent (NULL: not read yet; `[]`: none).
`document_entity.sentiment` was never filled and is replaced by the new table.

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE news_meta ADD COLUMN vendor_sentiment jsonb;
        ALTER TABLE document_entity DROP COLUMN sentiment;

        CREATE TABLE document_sentiment (
            doc_id      bigint      NOT NULL,
            entity_id   bigint      NOT NULL,
            labeller    text        NOT NULL,
            version     text        NOT NULL,
            label       text        NOT NULL CHECK (label IN ('positive', 'negative', 'neutral')),
            score       numeric     NOT NULL CHECK (score BETWEEN -1 AND 1),
            probability numeric,
            scored_text text,
            reasoning   text,
            hindsight   boolean     NOT NULL,
            computed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (doc_id, entity_id, labeller),
            FOREIGN KEY (doc_id, entity_id)
                REFERENCES document_entity (doc_id, entity_id) ON DELETE CASCADE
        );
        CREATE INDEX document_sentiment_entity ON document_sentiment (entity_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE document_sentiment;
        ALTER TABLE document_entity ADD COLUMN sentiment numeric;
        ALTER TABLE news_meta DROP COLUMN vendor_sentiment;
        """
    )
