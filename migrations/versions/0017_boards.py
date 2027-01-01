"""a desk each player puts together from widgets

Revision ID: 0017_boards
Revises: 0016_films
"""
import sqlalchemy as sa
from alembic import op

revision = "0017_boards"
down_revision = "0016_films"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "boards",
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="CASCADE"), primary_key=True, autoincrement=False),
        sa.Column("widgets", sa.JSON(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("boards")
