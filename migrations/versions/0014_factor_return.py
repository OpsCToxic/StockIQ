"""Daily factor returns (Kenneth French data library) for attribution.

`ret` is a decimal fraction (the library publishes percent). `known_at` is when the return could
have been known: the library posts a month's data in the following month, so it is the month end
plus a 45-day lag, never later than the moment we fetched it (connectors/french/README.md).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE factor_return (
            factor   text        NOT NULL,
            date     date        NOT NULL,
            ret      numeric     NOT NULL,
            source   text        NOT NULL,
            known_at timestamptz NOT NULL,
            doc_id   bigint      REFERENCES document (id),
            PRIMARY KEY (factor, date)
        );
        CREATE INDEX factor_return_known ON factor_return (factor, known_at);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE factor_return")
