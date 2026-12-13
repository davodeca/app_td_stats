"""Widget keys: the read-only key a player's Android home-screen widget uses.

Revision ID: 0007_widget_keys
Revises: 0006_feedback
Create Date: 2026-12-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_widget_keys"
down_revision = "0006_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "widget_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_widget_keys_player_id", "widget_keys", ["player_id"], unique=True)
    op.create_index("ix_widget_keys_token_hash", "widget_keys", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_table("widget_keys")
