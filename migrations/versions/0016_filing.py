"""SEC filings (10-K, 10-Q, 8-K) as dated documents, to attach to attribution explanations.

One row per filing, from the company's SEC submissions list. `known_at` is the acceptance time:
nothing about a filing is public before it. `doc_id` is the stored submissions payload the row came
from. The filing text is not stored here; `url` points to it on EDGAR (invariant 7: no relationship
extraction, links over copies).

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE filing (
            id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            entity_id        bigint      NOT NULL REFERENCES entity (id),
            accession        text        NOT NULL,
            form             text        NOT NULL,
            items            text[]      NOT NULL DEFAULT '{}',
            report_date      date,
            primary_document text,
            description      text,
            url              text        NOT NULL,
            known_at         timestamptz NOT NULL,
            doc_id           bigint      REFERENCES document (id),
            UNIQUE (entity_id, accession)
        );
        CREATE INDEX filing_entity_known ON filing (entity_id, known_at);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE filing")
