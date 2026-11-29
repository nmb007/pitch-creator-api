"""Create slack_threads for Slack conversation mapping.

Revision ID: 20261127_0001
Revises: 20261125_0001
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261127_0001"
down_revision: str | None = "20261125_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "slack_threads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("channel_id", sa.String(length=64), nullable=False),
        sa.Column("thread_ts", sa.String(length=64), nullable=False),
        sa.Column("pitch_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["pitch_id"], ["pitches.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("channel_id", "thread_ts", name="slack_threads_channel_thread_key"),
    )
    op.create_index(
        "slack_threads_channel_id_idx",
        "slack_threads",
        ["channel_id"],
        unique=False,
    )
    op.create_index(
        "slack_threads_pitch_id_idx",
        "slack_threads",
        ["pitch_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("slack_threads_pitch_id_idx", table_name="slack_threads")
    op.drop_index("slack_threads_channel_id_idx", table_name="slack_threads")
    op.drop_table("slack_threads")
