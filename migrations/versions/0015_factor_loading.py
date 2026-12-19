"""Rolling factor loadings: how each holding moves with the market, size, value and momentum.

One row per factor per estimate. `as_of` is when the estimate was made (the only data it used was
known by then); `window_end` is the last trading day in the sample. `const` is the intercept
(daily alpha). `n`, `stderr` and `r_squared` travel with every beta so a number is never shown
without its precision.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE factor_loading (
            security_id  bigint      NOT NULL REFERENCES entity (id),
            ticker       text        NOT NULL,
            factor       text        NOT NULL,
            beta         numeric     NOT NULL,
            stderr       numeric     NOT NULL,
            n            integer     NOT NULL,
            r_squared    numeric     NOT NULL,
            window_start date        NOT NULL,
            window_end   date        NOT NULL,
            as_of        timestamptz NOT NULL,
            PRIMARY KEY (security_id, factor, window_end, as_of)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE factor_loading")
