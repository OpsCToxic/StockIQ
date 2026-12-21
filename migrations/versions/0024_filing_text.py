"""The text of 8-K filings, for attribution explanations.

`filing_text` holds the plain text of an 8-K's main document and its EX-99 exhibits (usually the
press release), fetched from EDGAR when an explanation for that day is written, not for every
filing. `known_at` is the filing's acceptance time: the text was public from then. The raw HTML
stays in object storage (`document.raw_uri`); this is the parsed text.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE filing_text (
            filing_id   bigint      NOT NULL REFERENCES filing (id) ON DELETE CASCADE,
            filename    text        NOT NULL,
            doc_type    text        NOT NULL,
            text        text        NOT NULL,
            known_at    timestamptz NOT NULL,
            doc_id      bigint      REFERENCES document (id),
            PRIMARY KEY (filing_id, filename)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE filing_text")
