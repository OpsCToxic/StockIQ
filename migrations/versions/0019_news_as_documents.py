"""News as documents, matched to companies by our resolver (ADR 0015, option C).

Replaces 0018's `news_article` and `news_entity`, which were empty and built for per-ticker queries
that trusted the vendor's tags. Now each article is a `document` row (headline, short summary,
publisher, link; never the body), `document_entity` holds the companies the resolver found with a
confidence, and `news_meta` holds what is specific to news: when it became known, the vendor's own
tags (a hint only), and the story cluster and event type.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DROP TABLE news_entity;
        DROP TABLE news_article;

        ALTER TABLE document
            ADD COLUMN title text,
            ADD COLUMN summary text,
            ADD COLUMN publisher text;

        CREATE TABLE document_entity (
            doc_id     bigint  NOT NULL REFERENCES document (id) ON DELETE CASCADE,
            entity_id  bigint  NOT NULL REFERENCES entity (id),
            confidence numeric NOT NULL,
            relevance  numeric NOT NULL,
            sentiment  numeric,
            method     text    NOT NULL,
            surface    text    NOT NULL,
            vendor_agrees boolean,
            PRIMARY KEY (doc_id, entity_id)
        );
        CREATE INDEX document_entity_entity ON document_entity (entity_id);

        CREATE TABLE news_meta (
            doc_id         bigint      PRIMARY KEY REFERENCES document (id) ON DELETE CASCADE,
            known_at       timestamptz NOT NULL,
            backfilled     boolean     NOT NULL,
            vendor_tickers text[]      NOT NULL DEFAULT '{}',
            keywords       text[]      NOT NULL DEFAULT '{}',
            tagged_at      timestamptz,
            cluster_id     bigint,
            event_type     text,
            event_rule     text
        );
        CREATE INDEX news_meta_known ON news_meta (known_at);
        CREATE INDEX news_meta_cluster ON news_meta (cluster_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE news_meta;
        DROP TABLE document_entity;
        ALTER TABLE document DROP COLUMN title, DROP COLUMN summary, DROP COLUMN publisher;
        CREATE TABLE news_article (
            id text PRIMARY KEY, source text NOT NULL, published_at timestamptz NOT NULL,
            title text NOT NULL, summary text, publisher text, url text NOT NULL,
            keywords text[] NOT NULL DEFAULT '{}', provider_tickers text[] NOT NULL DEFAULT '{}',
            event_type text, event_rule text, cluster_id text,
            doc_id bigint REFERENCES document (id), ingested_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE news_entity (
            article_id text NOT NULL REFERENCES news_article (id) ON DELETE CASCADE,
            entity_id bigint NOT NULL REFERENCES entity (id), ticker text NOT NULL,
            confidence numeric NOT NULL, method text NOT NULL,
            PRIMARY KEY (article_id, entity_id, ticker)
        );
        """
    )
