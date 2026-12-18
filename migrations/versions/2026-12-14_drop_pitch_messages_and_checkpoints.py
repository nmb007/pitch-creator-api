"""Drop pitch_messages and product-DB LangGraph checkpoint tables.

Revision ID: 20261214_0001
Revises: 20261202_0001
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "20261214_0001"
down_revision: str | None = "20261202_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("pitch_messages")
    # Created by AsyncPostgresSaver.setup(), not by earlier Alembic revisions.
    op.execute("DROP TABLE IF EXISTS checkpoint_writes CASCADE")
    op.execute("DROP TABLE IF EXISTS checkpoint_blobs CASCADE")
    op.execute("DROP TABLE IF EXISTS checkpoints CASCADE")
    op.execute("DROP TABLE IF EXISTS checkpoint_migrations CASCADE")


def downgrade() -> None:
    op.create_table(
        "pitch_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pitch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["pitch_id"], ["pitches.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pitch_messages_pitch_id", "pitch_messages", ["pitch_id"])
