"""Stop, take-profit and placing-time columns on trades; unfilled orders kept for the breakdown.

Revision ID: 0003_order_levels
Revises: 0002_insights
Create Date: 2026-11-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_order_levels"
down_revision = "0002_insights"
branch_labels = None
depends_on = None

QTY = sa.Numeric(28, 10)


def upgrade() -> None:
    for name in ("stop_price", "take_profit", "stop_loss"):
        op.add_column("trades", sa.Column(name, QTY, nullable=True))
    op.add_column("trades", sa.Column("placing_time", sa.DateTime(timezone=False), nullable=True))
    op.create_table(
        "unfilled_orders",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("submission_id", sa.Integer, sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("player_id", sa.Integer, sa.ForeignKey("players.id"), nullable=False),
        sa.Column("week_id", sa.Integer, sa.ForeignKey("weeks.id"), nullable=False),
        sa.Column("capture_id", sa.Integer, sa.ForeignKey("captures.id", ondelete="SET NULL"), nullable=True),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("order_type", sa.String(24), nullable=True),
        sa.Column("qty", QTY, nullable=True),
        sa.Column("limit_price", QTY, nullable=True),
        sa.Column("stop_price", QTY, nullable=True),
        sa.Column("take_profit", QTY, nullable=True),
        sa.Column("stop_loss", QTY, nullable=True),
        sa.Column("status", sa.String(24), nullable=True),
        sa.Column("placing_time", sa.DateTime(timezone=False), nullable=True),
        sa.Column("closing_time", sa.DateTime(timezone=False), nullable=True),
        sa.Column("order_id", sa.String(64), nullable=True),
    )
    op.create_index("ix_unfilled_orders_submission_id", "unfilled_orders", ["submission_id"])
    op.create_index("ix_unfilled_orders_player_id", "unfilled_orders", ["player_id"])
    op.create_index("ix_unfilled_orders_week_id", "unfilled_orders", ["week_id"])


def downgrade() -> None:
    op.drop_table("unfilled_orders")
    for name in ("placing_time", "stop_loss", "take_profit", "stop_price"):
        op.drop_column("trades", name)
