"""Index news documents by URL (ADR 0018, Alpaca as a second news source).

Alpaca resells Benzinga, and Massive carried Benzinga articles until 2026-06-18, so the same
article can arrive from both. The Alpaca connector skips an article whose URL another source has
already stored; this index makes that lookup cheap. Partial on `kind = 'news'`: filings and raw
pages are never looked up by URL.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE INDEX document_news_url ON document (url) WHERE kind = 'news'")


def downgrade() -> None:
    op.execute("DROP INDEX document_news_url")
