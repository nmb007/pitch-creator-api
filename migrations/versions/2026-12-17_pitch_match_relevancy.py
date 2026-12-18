"""Add relevancy column to pitch_matches.

Revision ID: 20261217_0001
Revises: 20261214_0001
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261217_0001"
down_revision: str | None = "20261214_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pitch_matches",
        sa.Column("relevancy", sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("pitch_matches", "relevancy")
