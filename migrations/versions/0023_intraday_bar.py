"""Minute bars for the holdings during the day (ADR 0022).

`intraday_bar` holds one-minute bars from Alpaca's consolidated feed, 15 minutes delayed, for the
securities you hold. They are for showing the portfolio during the day; the daily closes in
`price_bar` (Massive) stay the record for history, attribution and every point-in-time read.
`ts` is the start of the minute; `known_at` is when the bar reached us (about 15 minutes after the
minute, later for a bar filled in over REST). A late-trade correction from Alpaca replaces the
bar's values and moves `known_at` to when the correction arrived.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE intraday_bar (
            security_id bigint      NOT NULL REFERENCES entity (id),
            ticker      text        NOT NULL,
            ts          timestamptz NOT NULL,
            o           numeric     NOT NULL,
            h           numeric     NOT NULL,
            l           numeric     NOT NULL,
            c           numeric     NOT NULL,
            v           numeric     NOT NULL,
            vwap        numeric,
            trades      integer,
            source      text        NOT NULL,
            known_at    timestamptz NOT NULL,
            doc_id      bigint      REFERENCES document (id),
            PRIMARY KEY (security_id, ticker, ts)
        );
        """
    )
    op.execute(
        "SELECT create_hypertable('intraday_bar', 'ts', chunk_time_interval => INTERVAL '7 days')"
    )


def downgrade() -> None:
    op.execute("DROP TABLE intraday_bar")
