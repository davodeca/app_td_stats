"""Two readers: today's model calls per reader, and players' own encrypted keys.

Revision ID: 0005_readers
Revises: 0004_sign_in
Create Date: 2026-12-12
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_readers"
down_revision = "0004_sign_in"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every call counted so far was a Gemini call.
    op.add_column("api_usage", sa.Column("provider", sa.String(16), nullable=False, server_default="gemini"))
    op.drop_constraint("api_usage_pkey", "api_usage", type_="primary")
    op.create_primary_key("api_usage_pkey", "api_usage", ["day", "provider"])
    op.create_table(
        "player_keys",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("secret", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=False, server_default=""),
        sa.UniqueConstraint("player_id", "provider", name="uq_player_keys_player_provider"),
    )
    op.create_index("ix_player_keys_player_id", "player_keys", ["player_id"])


def downgrade() -> None:
    op.drop_table("player_keys")
    # Groq's counts have nowhere to go in the old table.
    op.execute("DELETE FROM api_usage WHERE provider <> 'gemini'")
    op.drop_constraint("api_usage_pkey", "api_usage", type_="primary")
    op.create_primary_key("api_usage_pkey", "api_usage", ["day"])
    op.drop_column("api_usage", "provider")
