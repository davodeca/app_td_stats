"""the weekly market vote, what the admin set from the app, and a record of every change

Revision ID: 0015_market_votes
Revises: 0014_picture_memory
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_market_votes"
down_revision = "0014_picture_memory"
branch_labels = None
depends_on = None


def _player(name: str, gone: str = "SET NULL") -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey("players.id", ondelete=gone), nullable=gone == "SET NULL")


def _season() -> sa.Column:
    return sa.Column("season_id", sa.Integer(), sa.ForeignKey("seasons.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "settings",
        sa.Column("key", sa.String(40), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "admin_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        _player("by_id"),
        sa.Column("by_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("area", sa.String(16), nullable=False),
        sa.Column("what", sa.String(300), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
    )
    op.create_index("ix_admin_log_at", "admin_log", ["at"])
    op.create_index("ix_admin_log_area", "admin_log", ["area"])
    op.create_table(
        "market_votes",
        sa.Column("id", sa.Integer(), primary_key=True),
        _season(),
        sa.Column("week_start", sa.Date(), nullable=False),
        _player("player_id", "CASCADE"),
        sa.Column("market", sa.String(24), nullable=False, server_default=""),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("season_id", "week_start", "player_id", name="uq_market_votes_one_each"),
    )
    op.create_index("ix_market_votes_week_start", "market_votes", ["week_start"])
    op.create_index("ix_market_votes_player_id", "market_votes", ["player_id"])
    op.create_table(
        "market_weeks",
        sa.Column("id", sa.Integer(), primary_key=True),
        _season(),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("market", sa.String(24), nullable=False, server_default=""),
        sa.Column("how", sa.String(8), nullable=False, server_default=""),
        sa.Column("votes", sa.JSON(), nullable=True),
        sa.Column("opens_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        _player("by_id"),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
        sa.UniqueConstraint("season_id", "week_start", name="uq_market_weeks_week"),
    )
    op.create_index("ix_market_weeks_week_start", "market_weeks", ["week_start"])
    op.create_table(
        "symbol_markets",
        sa.Column("id", sa.Integer(), primary_key=True),
        _season(),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("market", sa.String(24), nullable=False),
        sa.Column("since", sa.Date(), nullable=False),
        _player("by_id"),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("season_id", "symbol", "since", name="uq_symbol_markets_since"),
    )
    op.create_index("ix_symbol_markets_symbol", "symbol_markets", ["symbol"])


def downgrade() -> None:
    for table in ("symbol_markets", "market_weeks", "market_votes", "admin_log", "settings"):
        op.drop_table(table)
