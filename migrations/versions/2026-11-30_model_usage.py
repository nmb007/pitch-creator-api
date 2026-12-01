"""Create model_usage for per-call token and CPU cost tracking.

Revision ID: 20261130_0001
Revises: 20261127_0001
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261130_0001"
down_revision: str | None = "20261127_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("feature", sa.String(length=64), nullable=False),
        sa.Column("call_name", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("cost_basis", sa.String(length=16), nullable=False),
        sa.Column("pitch_id", sa.Uuid(), nullable=True),
        sa.Column("deck_id", sa.Uuid(), nullable=True),
        sa.Column("scenario_id", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("model_usage_feature_idx", "model_usage", ["feature"], unique=False)
    op.create_index("model_usage_pitch_id_idx", "model_usage", ["pitch_id"], unique=False)
    op.create_index("model_usage_deck_id_idx", "model_usage", ["deck_id"], unique=False)
    op.create_index("model_usage_scenario_id_idx", "model_usage", ["scenario_id"], unique=False)


def downgrade() -> None:
    op.drop_index("model_usage_scenario_id_idx", table_name="model_usage")
    op.drop_index("model_usage_deck_id_idx", table_name="model_usage")
    op.drop_index("model_usage_pitch_id_idx", table_name="model_usage")
    op.drop_index("model_usage_feature_idx", table_name="model_usage")
    op.drop_table("model_usage")
