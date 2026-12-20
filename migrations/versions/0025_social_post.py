"""Reddit posts for social sentiment (ADR 0024).

Each post is a `document` (source `reddit`: the title, the first 500 characters of its text, the
link) plus one `social_post` row with what is specific to it. Company tags go to `document_entity`
and FinBERT's tone to `document_sentiment`, like news. `known_at` is when we first saw the post, or
its creation time for one first seen more than two hours late (`backfilled`), as for news
(ADR 0015). `tagged_at` empty means the tagging sweep has not read it yet.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE social_post (
            doc_id        bigint      PRIMARY KEY REFERENCES document (id) ON DELETE CASCADE,
            source        text        NOT NULL,
            subreddit     text        NOT NULL,
            author        text        NOT NULL,
            created_at    timestamptz NOT NULL,
            known_at      timestamptz NOT NULL,
            backfilled    boolean     NOT NULL,
            score         integer,
            num_comments  integer,
            upvote_ratio  numeric,
            flair         text,
            tagged_at     timestamptz
        );
        CREATE INDEX social_post_known ON social_post (known_at);
        CREATE INDEX social_post_untagged ON social_post (doc_id) WHERE tagged_at IS NULL;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE social_post")
