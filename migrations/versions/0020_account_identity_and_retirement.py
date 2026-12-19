"""Accounts get a source identity and can be retired (ADR 0017, the E*TRADE API connector).

`external_id` ties an account to the broker's own account, so a renamed account stays one row.
`retired_at` is a known time: from then on the account's snapshots stop counting, because another
source reports the same money (the CSV account once the API syncs) or the broker closed it. Reads
as of an earlier time still count it, so history does not change (invariant 2).

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE account ADD COLUMN external_id text;
        ALTER TABLE account ADD COLUMN retired_at timestamptz;
        ALTER TABLE account ADD COLUMN retired_reason text;
        CREATE UNIQUE INDEX account_external ON account (broker, external_id)
            WHERE external_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX account_external;
        ALTER TABLE account DROP COLUMN retired_reason;
        ALTER TABLE account DROP COLUMN retired_at;
        ALTER TABLE account DROP COLUMN external_id;
        """
    )
