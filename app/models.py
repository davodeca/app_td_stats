"""Tables from spec section 3.

Three columns are added beyond the spec's listing because later sections
require the data to be stored and section 3 has nowhere to put it:
    submissions.checks     every cross-check result (section 4: "store every check result")
    trades.field_sources   per-field provenance, model vs human (section 4, confirmation step)
    trades.flags           which cross-checks flagged this row
Later additions for the trade breakdown, outside the spec:
    insights               stored AI deep breakdowns
    trades.stop_price / take_profit / stop_loss / placing_time
                           optional History columns, when a capture shows them
    unfilled_orders        cancelled or rejected orders (a cancelled stop shows
                           where the player meant to get out); never scored
Sign-in, added when the battle went online:
    players.passcode_hash / is_admin, sign_ins
                           a passcode per player, handed out by the admin
    participants.joined_on / left_on
                           a player who joins mid-season, or leaves, is only
                           expected in the weeks they take part in
Two readers, added with Groq:
    api_usage.provider     today's calls are counted per reader
    player_keys            a player's own key, for when the shared ones run out
Feedback:
    feedback               what a player told the admin, the AI's read, the email
Home-screen widget:
    widget_keys            a player's read-only key for GET /widget.json
View only:
    players.view_only      someone who signs in and watches, out of the battle
Day-by-day uploads:
    captures.batch         which upload of the week a capture came with (1, 2, ...)
    submissions.latest_batch / confirmed_batch
                           the newest upload, and the newest one confirmed
    submissions.end_equity may now be empty: equity comes with the last upload
                           of the week, and until then the week has no return
Daily records:
    day_records            which day of the week each upload covered, the player's note for
                           that day, or a day marked as having no trades. The week stays the
                           unit of the battle: trades still belong to the week's submission.
Nothing in section 3 is removed or renamed. trades.entry_price / exit_price
(both in the spec) are filled by FIFO pairing at confirmation time.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

MONEY = Numeric(20, 4)
QTY = Numeric(28, 10)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Player(Base):
    __tablename__ = "players"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    # A design-token key ("p1", "p2"), not a hex value: section 8 forbids
    # colours outside the token set and forbids inline styles.
    accent_color: Mapped[str] = mapped_column(String(16))
    start_equity: Mapped[Decimal] = mapped_column(MONEY)
    auth_identity: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # scrypt hash of the player's passcode (app/auth.py); NULL: cannot sign in yet.
    passcode_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # Signs in and sees every page, but takes no part: out of the battle, never uploads (app/auth.py).
    view_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # Push alerts this player turned off (app/push.py KINDS), comma-separated; empty means all on.
    alerts_off: Mapped[str] = mapped_column(String(80), default="", server_default="")
    # The zone of the times on their charts. Trades keep the time as printed; a firm's day has its own zone.
    chart_tz: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # What app/challenges.py worked out from their trades (challenges they meet, the best fits), with
    # the fingerprint of the trades it was worked out from, and the notices they put away.
    prop_notes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Battle(Base):
    __tablename__ = "battles"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    participants: Mapped[list["Participant"]] = relationship(back_populates="battle")


class Ruleset(Base):
    __tablename__ = "rulesets"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    instrument_universe: Mapped[str] = mapped_column(Text, default="")
    scoring_rule: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")


class Season(Base):
    __tablename__ = "seasons"
    id: Mapped[int] = mapped_column(primary_key=True)
    battle_id: Mapped[int] = mapped_column(ForeignKey("battles.id"))
    name: Mapped[str] = mapped_column(String(120))
    ruleset_id: Mapped[int] = mapped_column(ForeignKey("rulesets.id"))
    started_on: Mapped[date] = mapped_column(Date)
    ended_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    battle: Mapped[Battle] = relationship()
    ruleset: Mapped[Ruleset] = relationship()


class Participant(Base):
    """Join table. A battle has N participants; nothing assumes N == 2."""

    __tablename__ = "participants"
    battle_id: Mapped[int] = mapped_column(ForeignKey("battles.id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), primary_key=True)
    # The Monday of the first week the player takes part in; NULL: from the season's start.
    joined_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # The Monday of the first week the player no longer takes part in; NULL: still playing.
    left_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    battle: Mapped[Battle] = relationship(back_populates="participants")
    player: Mapped[Player] = relationship()

    def plays(self, week_start: date) -> bool:
        return (self.joined_on is None or self.joined_on <= week_start) and (
            self.left_on is None or week_start < self.left_on
        )


class SignIn(Base):
    """One signed-in device. The cookie holds a random token; only its SHA-256 is stored."""

    __tablename__ = "sign_ins"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    device: Mapped[str] = mapped_column(String(120), default="")
    player: Mapped[Player] = relationship()


class WidgetKey(Base):
    """The key a player's home-screen widget reads this week's scores with (app/widget.py).

    One per player: making a new one replaces the old. Like a sign-in, only the SHA-256
    of the key is stored. It opens GET /widget.json and nothing else.
    """

    __tablename__ = "widget_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), unique=True, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    player: Mapped[Player] = relationship()


class Week(Base):
    __tablename__ = "weeks"
    __table_args__ = (UniqueConstraint("season_id", "week_start"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"))
    week_start: Mapped[date] = mapped_column(Date)  # Monday
    week_end: Mapped[date] = mapped_column(Date)  # Sunday
    season: Mapped[Season] = relationship()


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (UniqueConstraint("player_id", "week_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"))
    # Empty until a day is saved with the account's equity (each later one replaces it): the trades of
    # earlier days are saved, but the week has no return until then.
    end_equity: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False)
    reconcile_gap: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    checks: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # Each upload is a batch: day one is 1, the next day's upload 2, and so on.
    # Batches above confirmed_batch are waiting for the player to confirm them.
    latest_batch: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    confirmed_batch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    player: Mapped[Player] = relationship()
    week: Mapped[Week] = relationship()
    captures: Mapped[list["Capture"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan", order_by="Capture.id"
    )
    trades: Mapped[list["Trade"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan", order_by="Trade.closing_time"
    )
    unfilled_orders: Mapped[list["UnfilledOrder"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan", order_by="UnfilledOrder.id"
    )

    @property
    def pending(self) -> bool:
        """An upload is waiting to be confirmed."""
        return (self.latest_batch or 1) > (self.confirmed_batch or 0)

    @property
    def saved(self) -> bool:
        """Some of the week's trades are confirmed (with or without the week's equity)."""
        return self.confirmed_at is not None

    @property
    def finished(self) -> bool:
        """Confirmed with an equity: the week has a return (so far, until it closes)."""
        return self.confirmed_at is not None and self.end_equity is not None

    @property
    def pending_captures(self) -> list["Capture"]:
        # Column defaults apply on insert; an object not yet flushed reads None.
        return [c for c in self.captures if (c.batch or 1) > (self.confirmed_batch or 0)]


class Capture(Base):
    __tablename__ = "captures"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id"))
    kind: Mapped[str] = mapped_column(String(8))  # "image" | "video"
    stored_path: Mapped[str] = mapped_column(String(400))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    # NULL for an uploaded image or the original video file; the sampled frame
    # number for a frame extracted from a video.
    frame_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    batch: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # The lasting record of this file (app/memory.py): it stays when the upload is set aside.
    picture_id: Mapped[Optional[int]] = mapped_column(ForeignKey("pictures.id", ondelete="SET NULL"), nullable=True, index=True)
    submission: Mapped[Submission] = relationship(back_populates="captures")
    picture: Mapped[Optional["StoredPicture"]] = relationship()
    extractions: Mapped[list["Extraction"]] = relationship(
        back_populates="capture", cascade="all, delete-orphan", order_by="Extraction.pass_no"
    )

    @property
    def is_extractable(self) -> bool:
        """True for a still the model reads: an uploaded image or a video frame."""
        return self.kind == "image" or self.frame_index is not None


class StoredPicture(Base):
    """One file a player ever sent, remembered for good (app/memory.py).

    A capture belongs to an upload and goes when the upload does; this row, and the file in
    storage, stay. The same file sent again is the same row, so it is recognised. `events` is
    its history (sent, saved, set aside), `facts` what the readers found on it, and `readings`
    the raw answers kept when its last capture went, so using it again costs no reading.
    """

    __tablename__ = "pictures"
    __table_args__ = (UniqueConstraint("player_id", "sha256", "frame_index", name="uq_pictures_player_sha"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # "image" | "video"
    # -1 for an uploaded picture or a whole recording; the frame's number for a still taken from one.
    frame_index: Mapped[int] = mapped_column(Integer, default=-1, server_default="-1")
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("pictures.id", ondelete="CASCADE"), nullable=True, index=True)
    stored_path: Mapped[str] = mapped_column(String(400))
    thumb_path: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    filename: Mapped[str] = mapped_column(String(200), default="", server_default="")
    size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    look: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)  # what it looks like, see memory.look_of
    day: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)  # the trading day it was last sent for
    sent: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # how many times it was sent
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    facts: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    events: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    readings: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    words: Mapped[str] = mapped_column(Text, default="", server_default="")  # lower case, what the search looks in
    player: Mapped[Player] = relationship()
    parent: Mapped[Optional["StoredPicture"]] = relationship(remote_side=[id])  # the recording a frame came from


class TradeChange(Base):
    """What happened to saved orders after they were saved: nothing is changed without a trace.

    `before` and `after` hold the values of the order (or, for a week started over, every order it
    dropped). trade_id is a plain number, since the order itself may be gone.
    """

    __tablename__ = "trade_changes"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id", ondelete="CASCADE"), index=True)
    trade_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(12))  # edited | added | removed | restarted | equity
    label: Mapped[str] = mapped_column(String(120), default="", server_default="")
    before: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    after: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"), nullable=True)
    undone_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Extraction(Base):
    __tablename__ = "extractions"
    __table_args__ = (UniqueConstraint("capture_id", "pass_no"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    capture_id: Mapped[int] = mapped_column(ForeignKey("captures.id"))
    pass_no: Mapped[int] = mapped_column(Integer)
    raw_json: Mapped[dict] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    capture: Mapped[Capture] = relationship(back_populates="extractions")


class Trade(Base):
    """One filled order. The scorer reads only this table."""

    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id"))
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), index=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"), index=True)
    capture_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("captures.id", ondelete="SET NULL"), nullable=True
    )
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(8))
    order_type: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    qty: Mapped[Decimal] = mapped_column(QTY)
    entry_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    exit_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    fill_price: Mapped[Decimal] = mapped_column(QTY)
    commission: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    pnl: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    closing_time: Mapped[datetime] = mapped_column(DateTime(timezone=False))
    order_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Optional History columns; they feed the breakdown's risk figures, never the score.
    stop_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    take_profit: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    stop_loss: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    placing_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(Numeric(4, 3), nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False)
    field_sources: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    flags: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    submission: Mapped[Submission] = relationship(back_populates="trades")


class UnfilledOrder(Base):
    """An order the History tab lists as not filled: cancelled, rejected, expired.

    Kept for the trade breakdown only. A cancelled stop or take-profit order shows
    where the player meant to get out of a position. The scorer never reads this
    table. Only values both readings agreed on are kept; anything doubtful is empty.
    """

    __tablename__ = "unfilled_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), index=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"), index=True)
    capture_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("captures.id", ondelete="SET NULL"), nullable=True
    )
    symbol: Mapped[str] = mapped_column(String(40))
    side: Mapped[str] = mapped_column(String(8))
    order_type: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    qty: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    limit_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    stop_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    take_profit: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    stop_loss: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    placing_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    closing_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=False), nullable=True)
    order_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    submission: Mapped[Submission] = relationship(back_populates="unfilled_orders")


class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Insight(Base):
    """The AI deep breakdown of one week (scope "week") or of the season up to it ("season")."""

    __tablename__ = "insights"
    id: Mapped[int] = mapped_column(primary_key=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    input_hash: Mapped[str] = mapped_column(String(64))  # of the figures the model was shown
    data: Mapped[dict] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiUsage(Base):
    """Model calls made today with the server's own keys, per reader ("gemini", "groq")."""

    __tablename__ = "api_usage"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), primary_key=True, default="gemini")
    calls: Mapped[int] = mapped_column(Integer, default=0)


class Feedback(Base):
    """What a player told whoever runs the battle, the AI's read of it, and whether it was emailed."""

    __tablename__ = "feedback"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # improve | bug | idea | other
    text: Mapped[str] = mapped_column(Text)
    page: Mapped[str] = mapped_column(String(120), default="")  # where they were, if they came from a page
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ai_state: Mapped[str] = mapped_column(String(16), default="pending")  # pending | done | failed
    ai_reply: Mapped[str] = mapped_column(Text, default="")  # to the player
    ai_understanding: Mapped[str] = mapped_column(Text, default="")
    ai_thinking: Mapped[str] = mapped_column(Text, default="")  # for the admin
    ai_area: Mapped[str] = mapped_column(String(120), default="")
    ai_priority: Mapped[str] = mapped_column(String(16), default="")
    ai_model: Mapped[str] = mapped_column(String(80), default="")
    ai_error: Mapped[str] = mapped_column(String(300), default="")
    emailed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    email_error: Mapped[str] = mapped_column(String(300), default="")
    handled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    player: Mapped["Player"] = relationship()


class PlayerKey(Base):
    """A player's own Gemini or Groq key, encrypted (app/keys.py). Used only for their uploads."""

    __tablename__ = "player_keys"
    __table_args__ = (UniqueConstraint("player_id", "provider", name="uq_player_keys_player_provider"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(16))
    secret: Mapped[str] = mapped_column(Text)  # the key, encrypted with KEY_ENCRYPTION_SECRET; never shown again
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(300), default="")


class PushSubscription(Base):
    """One device that takes push alerts for a player (app/push.py).

    The browser makes it after a tap on the Alerts page: the address of its push service
    (Google's for Chrome, Apple's for Safari) and the two keys the message is encrypted with.
    A device belongs to whoever subscribed it last.
    """

    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(800), unique=True)
    p256dh: Mapped[str] = mapped_column(String(120))
    auth: Mapped[str] = mapped_column(String(40))
    device: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    player: Mapped[Player] = relationship()


class PushSent(Base):
    """An alert the clock has sent ("closing:12", "results:12"), so a restart never sends it twice."""

    __tablename__ = "push_sent"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AppSecret(Base):
    """A value the server makes for itself once and keeps: the push key pair (app/push.py)."""

    __tablename__ = "app_secrets"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DayRecord(Base):
    """One player's trading day: the date it covers, an optional note, and the upload it came with.

    The week stays the unit of the battle. Trades belong to the player's submission for the week
    and are scored there; a day record says which upload (batch) of that week covered which day,
    so the app can show the week day by day. batch is None for a day marked "no trades", where
    nothing was uploaded. A day can have several records: an update is a further upload for it.
    Uploads made before day records existed have none; their day is read from when they arrived.
    """

    __tablename__ = "day_records"
    __table_args__ = (UniqueConstraint("player_id", "week_id", "batch"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    week_id: Mapped[int] = mapped_column(ForeignKey("weeks.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    batch: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    no_trades: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The account's equity saved with this day, when the player gave one: the week's return so far.
    equity: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    player: Mapped[Player] = relationship()


class Challenge(Base):
    """A prop firm challenge (or a casual one with the player's own rules) a player tracks.

    `rules` is a copy of the rules on the day it began: a firm changing its rules never rewrites
    what someone already did. Progress is worked out from `trades` whenever it is shown
    (app/challenge.py), so an edited trade counts at once. `status` and `result` hold the last
    answer, for lists. A challenge is "met" when its goals are reached and something is still
    left that only the player can answer.
    """

    __tablename__ = "challenges"
    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(String(8))  # casual | pro
    origin: Mapped[str] = mapped_column(String(8), default="chosen")  # chosen | found (in recorded trades) | next (stage)
    firm_id: Mapped[str] = mapped_column(String(40), default="")
    program_id: Mapped[str] = mapped_column(String(40), default="")
    stage_id: Mapped[str] = mapped_column(String(40), default="")
    firm_name: Mapped[str] = mapped_column(String(80))
    program_name: Mapped[str] = mapped_column(String(80), default="")
    stage_name: Mapped[str] = mapped_column(String(80), default="")
    size: Mapped[Decimal] = mapped_column(MONEY)
    scale: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=1)  # what each dollar traded counts as
    started_on: Mapped[date] = mapped_column(Date)  # the first of the firm's trading days that counts
    rules: Mapped[dict] = mapped_column(JSON)  # {"rules": [...], "clock": {...}, "markets": [...], "read": "2026-12-28"}
    said: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # rule kind -> the day they answered
    status: Mapped[str] = mapped_column(String(8), default="running")  # running | met | passed | failed | stopped
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    finished_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    on_profile: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    previous_id: Mapped[Optional[int]] = mapped_column(ForeignKey("challenges.id", ondelete="SET NULL"), nullable=True)
    # A picture of the firm's own result, and the other player who looked at it.
    proof_path: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    proof_note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    proof_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    proof_by: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"), nullable=True)
    proof_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)  # the result was opened
    player: Mapped[Player] = relationship(foreign_keys=[player_id])


class Setting(Base):
    """What the admin set from the app, one row per area (app/options.py): {"on": true, ...}.
    Only what differs from the defaults in the code is stored, so a missing row means the defaults."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdminLog(Base):
    """What the admin changed: what it was, what it became, and why. Rows are only ever added."""

    __tablename__ = "admin_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"), nullable=True)
    by_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    area: Mapped[str] = mapped_column(String(16), index=True)  # market | players | intro | app
    what: Mapped[str] = mapped_column(String(300))  # one sentence, as people read it
    before: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    after: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="", server_default="")


class MarketVote(Base):
    """One player's vote for the market of one week (app/voting.py). The week is named by its Monday:
    voting opens before the week has a row of its own. An empty market is "no preference"."""

    __tablename__ = "market_votes"
    __table_args__ = (UniqueConstraint("season_id", "week_start", "player_id", name="uq_market_votes_one_each"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    week_start: Mapped[date] = mapped_column(Date, index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    market: Mapped[str] = mapped_column(String(24), default="", server_default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)  # when they last changed it
    player: Mapped[Player] = relationship()


class MarketWeek(Base):
    """The official market of one week, once it is known. No row: everything traded that week counts.

    `how` is empty while the vote runs (the row then only holds times the admin set for this week),
    then vote | first (a tie, settled by whose votes were in first) | tied (waiting for the admin) |
    none (nobody chose, so every market counts) | admin. `votes` keeps the count as it was.
    """

    __tablename__ = "market_weeks"
    __table_args__ = (UniqueConstraint("season_id", "week_start", name="uq_market_weeks_week"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    week_start: Mapped[date] = mapped_column(Date, index=True)
    market: Mapped[str] = mapped_column(String(24), default="", server_default="")  # empty: every market counts
    how: Mapped[str] = mapped_column(String(8), default="", server_default="")
    votes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # market id -> number of votes
    opens_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closes_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="", server_default="")


class SymbolMarket(Base):
    """What someone said a symbol belongs to, when its name did not say (app/markets.py).

    It holds from `since` (a Monday) on: a later answer is a new row from its own week, so a
    correction never moves the results of weeks that are over unless the admin asks for that.
    """

    __tablename__ = "symbol_markets"
    __table_args__ = (UniqueConstraint("season_id", "symbol", "since", name="uq_symbol_markets_since"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(String(40), index=True)  # markets.key(symbol)
    market: Mapped[str] = mapped_column(String(24))
    since: Mapped[date] = mapped_column(Date)
    by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("players.id", ondelete="SET NULL"), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    by: Mapped[Optional[Player]] = relationship()


class Film(Base):
    """The introduction, or a short film about something new (app/films.py). Scenes are drawn by the
    app (static/film.js); `voice` says where the recording is and when each line starts, `video` is
    the admin's own MP4, which then plays instead of the scenes."""

    __tablename__ = "films"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[Optional[str]] = mapped_column(String(24), nullable=True, unique=True)  # one that came with the app
    kind: Mapped[str] = mapped_column(String(8))  # intro | update
    title: Mapped[str] = mapped_column(String(60))
    line: Mapped[str] = mapped_column(String(140), default="", server_default="")
    link: Mapped[str] = mapped_column(String(120), default="", server_default="")  # the page it is about
    scenes: Mapped[list] = mapped_column(JSON)
    voice: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # file, of (the words' fingerprint), cues, length
    video: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # key, size, seconds, name
    music: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    may_skip: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    state: Mapped[str] = mapped_column(String(8), default="draft", server_default="draft")  # draft | live | off
    audience: Mapped[str] = mapped_column(String(8), default="new", server_default="new")  # new (accounts made since) | all
    round: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # shown again: one more
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    live_since: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FilmView(Base):
    """What one player did with one film: started | skipped | completed, how often it opened, how far they got."""

    __tablename__ = "film_views"
    __table_args__ = (UniqueConstraint("film_id", "player_id", name="uq_film_views_one_each"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    film_id: Mapped[int] = mapped_column(ForeignKey("films.id", ondelete="CASCADE"))
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), index=True)
    state: Mapped[str] = mapped_column(String(12))
    round: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    opens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reached: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # percent of the film
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Board(Base):
    """One player's desk: its widgets in order, and the board before the last change (app/board.py)."""

    __tablename__ = "boards"
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    widgets: Mapped[list] = mapped_column(JSON, default=list)
    before: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
