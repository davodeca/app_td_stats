"""View only: a person who signs in and sees the battle but takes no part in it.

Revision ID: 0008_view_only
Revises: 0007_widget_keys
Create Date: 2026-12-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_view_only"
down_revision = "0007_widget_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("players", sa.Column("view_only", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("players", "view_only")
