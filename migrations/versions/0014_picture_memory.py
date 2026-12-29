"""every picture remembered, and every change to a saved order

Revision ID: 0014_picture_memory
Revises: 0013_challenges
"""
from collections import OrderedDict
from datetime import timezone

import sqlalchemy as sa
from alembic import op

revision = "0014_picture_memory"
down_revision = "0013_challenges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pictures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("frame_index", sa.Integer(), nullable=False, server_default="-1"),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey("pictures.id", ondelete="CASCADE"), nullable=True),
        sa.Column("stored_path", sa.String(400), nullable=False),
        sa.Column("thumb_path", sa.String(400), nullable=True),
        sa.Column("filename", sa.String(200), nullable=False, server_default=""),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("look", sa.String(256), nullable=True),
        sa.Column("day", sa.Date(), nullable=True),
        sa.Column("sent", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=True),
        sa.Column("events", sa.JSON(), nullable=True),
        sa.Column("readings", sa.JSON(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("words", sa.Text(), nullable=False, server_default=""),
        sa.UniqueConstraint("player_id", "sha256", "frame_index", name="uq_pictures_player_sha"),
    )
    for column in ("player_id", "sha256", "parent_id", "day", "last_at"):
        op.create_index(f"ix_pictures_{column}", "pictures", [column])
    op.create_table(
        "trade_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="CASCADE"), nullable=False),
        sa.Column("week_id", sa.Integer(), sa.ForeignKey("weeks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trade_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("label", sa.String(120), nullable=False, server_default=""),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("by_id", sa.Integer(), sa.ForeignKey("players.id", ondelete="SET NULL"), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for column in ("player_id", "week_id", "trade_id"):
        op.create_index(f"ix_trade_changes_{column}", "trade_changes", [column])
    with op.batch_alter_table("captures") as captures:
        captures.add_column(sa.Column("picture_id", sa.Integer(), nullable=True))
        captures.create_foreign_key("fk_captures_picture_id", "pictures", ["picture_id"], ["id"], ondelete="SET NULL")
        captures.create_index("ix_captures_picture_id", ["picture_id"])
    remember_what_is_there(op.get_bind())


def remember_what_is_there(bind) -> None:
    """One picture for every file already sent. What is on it is worked out later, from its readings."""
    meta = sa.MetaData()
    captures = sa.Table("captures", meta, autoload_with=bind)
    submissions = sa.Table("submissions", meta, autoload_with=bind)
    days = sa.Table("day_records", meta, autoload_with=bind)
    pictures = sa.Table("pictures", meta, autoload_with=bind)
    day_of = {(r.player_id, r.week_id, r.batch): r.day for r in bind.execute(
        sa.select(days.c.player_id, days.c.week_id, days.c.batch, days.c.day).where(days.c.batch.is_not(None)))}
    seen: "OrderedDict[tuple, dict]" = OrderedDict()
    recordings: dict[tuple, tuple] = {}
    rows = bind.execute(sa.select(
        captures, submissions.c.player_id, submissions.c.week_id, submissions.c.confirmed_batch,
    ).join(submissions, submissions.c.id == captures.c.submission_id).order_by(captures.c.id)).mappings().all()
    for row in rows:
        frame = -1 if row["frame_index"] is None else row["frame_index"]
        key = (row["player_id"], row["sha256"], frame)
        upload = (row["submission_id"], row["batch"])
        if row["kind"] == "video" and frame == -1:
            recordings[upload] = key
        when = row["uploaded_at"]
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        day = day_of.get((row["player_id"], row["week_id"], row["batch"])) or when.date()
        event = {"what": "sent", "at": when.isoformat(), "day": day.isoformat()}
        entry = seen.setdefault(key, {
            "player_id": row["player_id"], "sha256": row["sha256"], "kind": row["kind"], "frame_index": frame,
            "stored_path": row["stored_path"], "first_at": when, "sent": 0, "events": [], "captures": [],
            "upload": upload if frame >= 0 else None,
        })
        entry.update(last_at=when, day=day, sent=entry["sent"] + 1)
        entry["events"].append(event)
        entry["captures"].append(row["id"])
    ids: dict[tuple, int] = {}
    for key, entry in sorted(seen.items(), key=lambda item: item[0][2] >= 0):  # recordings before their frames
        parent = ids.get(recordings.get(entry["upload"])) if entry["upload"] else None
        ids[key] = bind.execute(pictures.insert().values(
            parent_id=parent, filename="", note="", words="",
            **{k: entry[k] for k in ("player_id", "sha256", "kind", "frame_index", "stored_path", "first_at",
                                     "last_at", "day", "sent", "events")},
        )).inserted_primary_key[0]
        bind.execute(captures.update().where(captures.c.id.in_(entry["captures"])).values(picture_id=ids[key]))


def downgrade() -> None:
    with op.batch_alter_table("captures") as captures:
        captures.drop_index("ix_captures_picture_id")
        captures.drop_constraint("fk_captures_picture_id", type_="foreignkey")
        captures.drop_column("picture_id")
    op.drop_table("trade_changes")
    op.drop_table("pictures")
