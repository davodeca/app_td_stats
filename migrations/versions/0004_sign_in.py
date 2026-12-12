"""Sign-in: a passcode per player, one admin, sign-in sessions; when each player joined or left.

Revision ID: 0004_sign_in
Revises: 0003_order_levels
Create Date: 2026-12-12
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_sign_in"
down_revision = "0003_order_levels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("players", sa.Column("passcode_hash", sa.String(255), nullable=True))
    op.add_column("players", sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()))
    # The first player is the one who runs the battle.
    op.execute("UPDATE players SET is_admin = true WHERE id = (SELECT min(id) FROM players)")
    # NULL joined_on: in the battle from the season's first week. left_on: the first week they are out.
    op.add_column("participants", sa.Column("joined_on", sa.Date, nullable=True))
    op.add_column("participants", sa.Column("left_on", sa.Date, nullable=True))
    op.create_table(
        "sign_ins",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("device", sa.String(120), nullable=False, server_default=""),
    )
    op.create_index("ix_sign_ins_token_hash", "sign_ins", ["token_hash"], unique=True)
    op.create_index("ix_sign_ins_player_id", "sign_ins", ["player_id"])


def downgrade() -> None:
    op.drop_table("sign_ins")
    op.drop_column("participants", "left_on")
    op.drop_column("participants", "joined_on")
    op.drop_column("players", "is_admin")
    op.drop_column("players", "passcode_hash")
