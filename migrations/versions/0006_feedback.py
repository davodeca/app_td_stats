"""Feedback from players, with the AI's read and the email state.

Revision ID: 0006_feedback
Revises: 0005_readers
Create Date: 2026-12-12
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_feedback"
down_revision = "0005_readers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("page", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ai_state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("ai_reply", sa.Text, nullable=False, server_default=""),
        sa.Column("ai_understanding", sa.Text, nullable=False, server_default=""),
        sa.Column("ai_thinking", sa.Text, nullable=False, server_default=""),
        sa.Column("ai_area", sa.String(120), nullable=False, server_default=""),
        sa.Column("ai_priority", sa.String(16), nullable=False, server_default=""),
        sa.Column("ai_model", sa.String(80), nullable=False, server_default=""),
        sa.Column("ai_error", sa.String(300), nullable=False, server_default=""),
        sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_error", sa.String(300), nullable=False, server_default=""),
        sa.Column("handled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_feedback_player_id", "feedback", ["player_id"])


def downgrade() -> None:
    op.drop_table("feedback")
