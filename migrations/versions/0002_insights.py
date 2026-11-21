"""Stored AI deep breakdowns, one row per generation.

Revision ID: 0002_insights
Revises: 0001_initial
Create Date: 2026-11-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_insights"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "insights",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_insights_week_id", "insights", ["week_id"])


def downgrade() -> None:
    op.drop_table("insights")
