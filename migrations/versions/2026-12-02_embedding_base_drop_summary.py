"""Drop summary_embedding; resize study_chunks.embedding to vector(768).

Revision ID: 20261202_0001
Revises: 20261130_0002
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa

revision: str = "20261202_0001"
down_revision: str | None = "20261130_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ZERO_768 = "[" + ",".join(["0"] * 768) + "]"


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS study_versions_summary_embedding_idx")
    op.drop_column("study_versions", "summary_embedding")

    op.execute("DROP INDEX IF EXISTS study_chunks_embedding_idx")
    op.execute(
        f"ALTER TABLE study_chunks ALTER COLUMN embedding "
        f"TYPE vector(768) USING '{_ZERO_768}'::vector(768)"
    )
    op.execute(
        """
        CREATE INDEX study_chunks_embedding_idx
        ON study_chunks USING hnsw (embedding vector_cosine_ops)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS study_chunks_embedding_idx")
    op.execute(
        "ALTER TABLE study_chunks ALTER COLUMN embedding "
        "TYPE vector(384) USING "
        + "'["
        + ",".join(["0"] * 384)
        + "]'::vector(384)"
    )
    op.execute(
        """
        CREATE INDEX study_chunks_embedding_idx
        ON study_chunks USING hnsw (embedding vector_cosine_ops)
        """
    )

    op.add_column(
        "study_versions",
        sa.Column("summary_embedding", Vector(384), nullable=False, server_default="[" + ",".join(["0"] * 384) + "]"),
    )
    op.alter_column("study_versions", "summary_embedding", server_default=None)
    op.execute(
        """
        CREATE INDEX study_versions_summary_embedding_idx
        ON study_versions USING hnsw (summary_embedding vector_cosine_ops)
        WHERE is_current
        """
    )
