"""Cache of LLM answers, so a document set is never paid for twice (invariant 8).

The key is the sha256 of the exact prompt text, together with the prompt version and the model.
Bump PROMPT_VERSION in code on any change to the prompt, the output schema, the model or the filter.
`response` holds the validated answer; token counts record what the one paid call cost.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE llm_cache (
            cache_key      text        NOT NULL,
            prompt_version text        NOT NULL,
            model          text        NOT NULL,
            response       jsonb       NOT NULL,
            input_tokens   integer     NOT NULL,
            output_tokens  integer     NOT NULL,
            cache_read_tokens integer  NOT NULL DEFAULT 0,
            created_at     timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (cache_key, prompt_version, model)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE llm_cache")
