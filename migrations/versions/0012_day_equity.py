"""A day's equity: the account's equity saved with each day.

Uploads now come every day and each save can carry the equity the account shows,
so the week's return follows the days. Nothing existing changes: older day records
have no equity, and their weeks keep the equity already on the submission.

Revision ID: 0012_day_equity
Revises: 0011_day_records
Create Date: 2026-12-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_day_equity"
down_revision = "0011_day_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("day_records", sa.Column("equity", sa.Numeric(20, 4), nullable=True))


def downgrade() -> None:
    op.drop_column("day_records", "equity")
