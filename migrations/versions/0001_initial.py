"""Initial schema: spec section 3 plus the three documented extension columns.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-16
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

MONEY = sa.Numeric(20, 4)
QTY = sa.Numeric(28, 10)


def upgrade() -> None:
    op.create_table(
        "players",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("accent_color", sa.String(16), nullable=False),
        sa.Column("start_equity", MONEY, nullable=False),
        sa.Column("auth_identity", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "battles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "rulesets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("instrument_universe", sa.Text, nullable=False),
        sa.Column("scoring_rule", sa.Text, nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
    )
    op.create_table(
        "seasons",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("battle_id", sa.Integer, sa.ForeignKey("battles.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("ruleset_id", sa.Integer, sa.ForeignKey("rulesets.id"), nullable=False),
        sa.Column("started_on", sa.Date, nullable=False),
        sa.Column("ended_on", sa.Date, nullable=True),
    )
    op.create_table(
        "participants",
        sa.Column("battle_id", sa.Integer, sa.ForeignKey("battles.id"), primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id"), primary_key=True),
    )
    op.create_table(
        "weeks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("season_id", sa.Integer, sa.ForeignKey("seasons.id"), nullable=False),
        sa.Column("week_start", sa.Date, nullable=False),
        sa.Column("week_end", sa.Date, nullable=False),
        sa.UniqueConstraint("season_id", "week_start"),
    )
    op.create_table(
        "submissions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id"), nullable=False),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("end_equity", MONEY, nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled", sa.Boolean, nullable=False),
        sa.Column("reconcile_gap", MONEY, nullable=True),
        sa.Column("checks", sa.JSON, nullable=True),
        sa.UniqueConstraint("player_id", "week_id"),
    )
    op.create_table(
        "captures",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("submission_id", sa.Integer, sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("stored_path", sa.String(400), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("frame_index", sa.Integer, nullable=True),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_captures_sha256", "captures", ["sha256"])
    op.create_table(
        "extractions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("capture_id", sa.Integer, sa.ForeignKey("captures.id"), nullable=False),
        sa.Column("pass_no", sa.Integer, nullable=False),
        sa.Column("raw_json", sa.JSON, nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("capture_id", "pass_no"),
    )
    op.create_table(
        "trades",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("submission_id", sa.Integer, sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id"), nullable=False),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("capture_id", sa.Integer, sa.ForeignKey("captures.id", ondelete="SET NULL"), nullable=True),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("order_type", sa.String(24), nullable=True),
        sa.Column("qty", QTY, nullable=False),
        sa.Column("entry_price", QTY, nullable=True),
        sa.Column("exit_price", QTY, nullable=True),
        sa.Column("fill_price", QTY, nullable=False),
        sa.Column("commission", QTY, nullable=True),
        sa.Column("pnl", QTY, nullable=True),
        sa.Column("closing_time", sa.DateTime(timezone=False), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=True),
        sa.Column("confidence", sa.Numeric(4, 3), nullable=True),
        sa.Column("needs_review", sa.Boolean, nullable=False),
        sa.Column("human_edited", sa.Boolean, nullable=False),
        sa.Column("field_sources", sa.JSON, nullable=True),
        sa.Column("flags", sa.JSON, nullable=True),
    )
    op.create_index("ix_trades_player_id", "trades", ["player_id"])
    op.create_index("ix_trades_week_id", "trades", ["week_id"])
    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reviews_week_id", "reviews", ["week_id"])
    op.create_table(
        "api_usage",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("calls", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    for table in (
        "api_usage", "reviews", "trades", "extractions", "captures", "submissions",
        "weeks", "participants", "seasons", "rulesets", "battles", "players",
    ):
        op.drop_table(table)
