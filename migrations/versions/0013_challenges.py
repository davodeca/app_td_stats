"""Prop firm challenges: what a player tracks, and what came of it.

`challenges` keeps one row per challenge a player started or was recognised for, with the
firm's rules as they were that day. Progress is never stored as truth: it is worked out from
`trades` each time. `players` gains the time zone of the charts (trades carry the time as
printed) and a small notebook of what was found in their trades.
Nothing existing changes.

Revision ID: 0013_challenges
Revises: 0012_day_equity
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_challenges"
down_revision = "0012_day_equity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("players", sa.Column("chart_tz", sa.String(64), nullable=True))
    op.add_column("players", sa.Column("prop_notes", sa.JSON(), nullable=True))
    op.create_table(
        "challenges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("origin", sa.String(8), nullable=False),
        sa.Column("firm_id", sa.String(40), nullable=False, server_default=""),
        sa.Column("program_id", sa.String(40), nullable=False, server_default=""),
        sa.Column("stage_id", sa.String(40), nullable=False, server_default=""),
        sa.Column("firm_name", sa.String(80), nullable=False),
        sa.Column("program_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("stage_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("size", sa.Numeric(20, 4), nullable=False),
        sa.Column("scale", sa.Numeric(20, 8), nullable=False, server_default="1"),
        sa.Column("started_on", sa.Date(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("said", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(8), nullable=False, server_default="running"),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("finished_on", sa.Date(), nullable=True),
        sa.Column("on_profile", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("previous_id", sa.Integer(), sa.ForeignKey("challenges.id", ondelete="SET NULL"), nullable=True),
        sa.Column("proof_path", sa.String(400), nullable=True),
        sa.Column("proof_note", sa.String(300), nullable=False, server_default=""),
        sa.Column("proof_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("proof_by", sa.Integer(), sa.ForeignKey("players.id", ondelete="SET NULL"), nullable=True),
        sa.Column("proof_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_challenges_player_id", "challenges", ["player_id"])


def downgrade() -> None:
    op.drop_index("ix_challenges_player_id", table_name="challenges")
    op.drop_table("challenges")
    op.drop_column("players", "prop_notes")
    op.drop_column("players", "chart_tz")
