"""Money moving through each account, and realized gains (ADR 0028).

`account_transaction` holds one row per broker transaction (E*TRADE's transactions endpoint):
deposits and contributions, withdrawals, buys, sells, dividends, interest and fees, stored as the
broker sent them. What kind of money movement each one is (a contribution, a dividend, ...) is
decided when it is read, from `type` and `description`, so the rules can improve without a
re-parse. Versioned like edges: a transaction the broker later changes gets a new row with the
later `known_at`, keyed on the account, the broker's own transaction id and `known_at`; a reader
takes the newest version known by its as-of time, so an earlier answer does not change.

`transaction_sync` records, per account and sync, which dates were asked for and whether the broker
refused, so "no contributions" can be told apart from "history not read".

`realized_gain` holds one row per closed lot from the broker's Gains & Losses export: what was
sold, when it was bought and sold, proceeds, cost, the gain and whether it was short or long term.
One import is one account's whole tax year (`tax_year`), so a newer import for the same account and
year replaces the older one. Nothing is deleted: a reader takes, per account and year, the newest
import known by its as-of time, so an earlier answer does not change.

`known_at` on all three is when StockPad received the data (the sync or the import), so a read as
of an earlier time leaves them out (invariant 2).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE account_transaction (
            id               bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id       bigint      NOT NULL REFERENCES account (id),
            source_id        text        NOT NULL,
            transaction_date date        NOT NULL,
            post_date        date,
            type             text        NOT NULL,
            description      text,
            symbol           text,
            security_type    text,
            qty              numeric,
            price            numeric,
            amount           numeric     NOT NULL,
            fee              numeric,
            known_at         timestamptz NOT NULL,
            doc_id           bigint      REFERENCES document (id),
            UNIQUE (account_id, source_id, known_at)
        );
        CREATE INDEX account_transaction_date ON account_transaction (account_id, transaction_date);

        CREATE TABLE transaction_sync (
            account_id       bigint      NOT NULL REFERENCES account (id),
            doc_id           bigint      NOT NULL REFERENCES document (id),
            window_start     date        NOT NULL,
            window_end       date        NOT NULL,
            transactions     integer     NOT NULL,
            error            text,
            known_at         timestamptz NOT NULL,
            PRIMARY KEY (account_id, doc_id)
        );

        CREATE TABLE realized_gain (
            id               bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id       bigint      NOT NULL REFERENCES account (id),
            tax_year         integer     NOT NULL,
            seq              integer     NOT NULL,
            symbol           text        NOT NULL,
            qty              numeric     NOT NULL,
            acquired_on      date,
            sold_on          date        NOT NULL,
            proceeds         numeric     NOT NULL,
            cost_basis       numeric     NOT NULL,
            wash_sale        numeric,
            gain             numeric     NOT NULL,
            term             text,
            known_at         timestamptz NOT NULL,
            doc_id           bigint      NOT NULL REFERENCES document (id),
            UNIQUE (account_id, doc_id, seq)
        );
        CREATE INDEX realized_gain_year ON realized_gain (account_id, tax_year, known_at);
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TABLE realized_gain; DROP TABLE transaction_sync; DROP TABLE account_transaction"
    )
