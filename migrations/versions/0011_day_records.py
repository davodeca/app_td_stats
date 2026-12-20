"""Daily records: which day each upload covered, a note per day, days with no trades.

Nothing existing is changed or rewritten. Uploads made before this have no day record;
the app reads their day from when they arrived (services.player_days), so old weeks,
their trades and their scores stay exactly as they were.

Revision ID: 0011_day_records
Revises: 0010_push_alerts
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_day_records"
down_revision = "0010_push_alerts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "day_records",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("batch", sa.Integer, nullable=True),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("no_trades", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("player_id", "week_id", "batch", name="uq_day_records_player_week_batch"),
    )
    op.create_index("ix_day_records_player_id", "day_records", ["player_id"])
    op.create_index("ix_day_records_week_id", "day_records", ["week_id"])
    op.create_index("ix_day_records_day", "day_records", ["day"])


def downgrade() -> None:
    op.drop_index("ix_day_records_day", table_name="day_records")
    op.drop_index("ix_day_records_week_id", table_name="day_records")
    op.drop_index("ix_day_records_player_id", table_name="day_records")
    op.drop_table("day_records")
