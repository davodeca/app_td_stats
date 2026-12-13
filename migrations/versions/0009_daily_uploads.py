"""Day-by-day uploads: a week's captures come in batches, equity with the last one.

Each upload of a week is a batch. Earlier batches stay confirmed when a new one
arrives; only the new one is put to the player. End equity may be empty until
the player's last upload of the week.

Revision ID: 0009_daily_uploads
Revises: 0008_view_only
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_daily_uploads"
down_revision = "0008_view_only"
branch_labels = None
depends_on = None

MONEY = sa.Numeric(20, 4)


def upgrade() -> None:
    op.add_column("captures", sa.Column("batch", sa.Integer, nullable=False, server_default="1"))
    op.add_column("submissions", sa.Column("latest_batch", sa.Integer, nullable=False, server_default="1"))
    op.add_column("submissions", sa.Column("confirmed_batch", sa.Integer, nullable=False, server_default="0"))
    # Every week confirmed before this change was one upload, confirmed.
    op.execute("UPDATE submissions SET confirmed_batch = 1 WHERE confirmed_at IS NOT NULL")
    with op.batch_alter_table("submissions") as batch:
        batch.alter_column("end_equity", existing_type=MONEY, nullable=True)


def downgrade() -> None:
    # A week saved without equity cannot go back to a column that requires it.
    waiting = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM submissions WHERE end_equity IS NULL")).scalar()
    if waiting:
        raise RuntimeError(
            f"{waiting} week(s) are saved without end equity. Finish or delete them before downgrading."
        )
    with op.batch_alter_table("submissions") as batch:
        batch.alter_column("end_equity", existing_type=MONEY, nullable=False)
    op.drop_column("submissions", "confirmed_batch")
    op.drop_column("submissions", "latest_batch")
    op.drop_column("captures", "batch")
