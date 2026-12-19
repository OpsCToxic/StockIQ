"""News articles, their entity tags, story clusters and event types (Phase 3).

Only the headline, the provider's short description and the link are stored, never the full
article (invariant 7). `published_at` is when the article became public, which is its known time.
Tags carry a confidence (invariant 6): the provider's ticker tags are resolved through the ticker
alias valid on the publication date. `cluster_id` is the id of the first article of a story within
48 hours; `event_type` and `event_rule` come from keyword rules, not the LLM (invariant 8).

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE news_article (
            id               text        PRIMARY KEY,
            source           text        NOT NULL,
            published_at     timestamptz NOT NULL,
            title            text        NOT NULL,
            summary          text,
            publisher        text,
            url              text        NOT NULL,
            keywords         text[]      NOT NULL DEFAULT '{}',
            provider_tickers text[]      NOT NULL DEFAULT '{}',
            event_type       text,
            event_rule       text,
            cluster_id       text,
            doc_id           bigint      REFERENCES document (id),
            ingested_at      timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX news_article_published ON news_article (published_at);
        CREATE INDEX news_article_cluster ON news_article (cluster_id);

        CREATE TABLE news_entity (
            article_id text    NOT NULL REFERENCES news_article (id) ON DELETE CASCADE,
            entity_id  bigint  NOT NULL REFERENCES entity (id),
            ticker     text    NOT NULL,
            confidence numeric NOT NULL,
            method     text    NOT NULL,
            PRIMARY KEY (article_id, entity_id, ticker)
        );
        CREATE INDEX news_entity_entity ON news_entity (entity_id);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE news_entity; DROP TABLE news_article;")
