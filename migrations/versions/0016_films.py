"""the introduction and the short films about new features, and who has seen them

Revision ID: 0016_films
Revises: 0015_market_votes
"""
import sqlalchemy as sa
from alembic import op

revision = "0016_films"
down_revision = "0015_market_votes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "films",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(24), nullable=True, unique=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("title", sa.String(60), nullable=False),
        sa.Column("line", sa.String(140), nullable=False, server_default=""),
        sa.Column("link", sa.String(120), nullable=False, server_default=""),
        sa.Column("scenes", sa.JSON(), nullable=False),
        sa.Column("voice", sa.JSON(), nullable=True),
        sa.Column("video", sa.JSON(), nullable=True),
        sa.Column("music", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("may_skip", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("state", sa.String(8), nullable=False, server_default="draft"),
        sa.Column("audience", sa.String(8), nullable=False, server_default="new"),
        sa.Column("round", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("live_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "film_views",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("film_id", sa.Integer(), sa.ForeignKey("films.id", ondelete="CASCADE"), nullable=False),
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("opens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reached", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("film_id", "player_id", name="uq_film_views_one_each"),
    )
    op.create_index("ix_film_views_player_id", "film_views", ["player_id"])


def downgrade() -> None:
    op.drop_table("film_views")
    op.drop_table("films")
