"""Orchestration between the pure modules, the database and storage.

Routes in main.py call these functions and render what they return. Nothing
here imports FastAPI, so the same functions can be driven from a script.
"""
from __future__ import annotations

import hashlib
import io
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageOps
from sqlalchemy import delete as sa_delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import analysis, checks, extraction, insight, instruments, keys, quality, scoring, video
from .config import Settings, get_settings
from .extraction import AGREED, FieldResult, RowResult
from .gemini import GeminiClient, GeminiError
from .models import (
    ApiUsage, Battle, Capture, DayRecord, Extraction, Insight, Participant, Player, Review, Season,
    Submission, Trade, UnfilledOrder, Week, utcnow,
)
from .review import build_review_payload, generate_review
from .storage import Storage, StorageError

ZERO = Decimal(0)
# Gemini's daily quota resets at midnight Pacific time, so the counter does too.
QUOTA_TZ = ZoneInfo("America/Los_Angeles")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
EXT_BY_MIME = {"image/png": ".png", "image/jpeg": ".jpg", "video/mp4": ".mp4", "video/quicktime": ".mov"}
MIME_BY_EXT = {ext: mime for mime, ext in EXT_BY_MIME.items()}

# Columns of the confirmation table, in order. limit_price is read (it helps the
# model keep columns apart) but is not stored for fills, so it is not shown.
# The stop, take-profit and placing-time columns appear only when a capture shows them.
CONFIRM_FIELDS = (
    "symbol", "side", "order_type", "qty", "stop_price", "fill_price", "take_profit", "stop_loss",
    "commission", "pnl", "status", "placing_time", "closing_time", "order_id",
)
SHOWN_WHEN_READ = ("stop_price", "take_profit", "stop_loss", "placing_time")
FIELD_LABELS = {
    "symbol": "Symbol", "side": "Side", "order_type": "Type", "qty": "Qty",
    "stop_price": "Stop price", "fill_price": "Fill price", "take_profit": "Take profit",
    "stop_loss": "Stop loss", "commission": "Comm.", "pnl": "P&L",
    "status": "Status", "placing_time": "Placing time", "closing_time": "Closing time", "order_id": "Order ID",
}
REASON_TEXT = {
    "disagree": "The two readings differ",
    "low_confidence": "Read with low confidence",
    "unreadable": "Could not be read",
    "missing": "Required, but not found in the capture",
    "header_unverified": "Its column header was not visible",
    "unpaired_row": "Only one of the two readings saw this row",
    "duplicate_conflict": "Overlapping captures show different values",
    "out_of_bounds": "Fails a sanity check",
    "opening_time": "The Balance History does not say when the position was opened: this is when it closed. "
                    "Change it if you know",
}


class SubmissionError(Exception):
    """One or more user-facing problems with an upload. Nothing was saved.
    Each message says what to do next."""

    def __init__(self, messages: str | Sequence[str]):
        self.messages = [messages] if isinstance(messages, str) else list(messages)
        super().__init__(" ".join(self.messages))


# ---------------------------------------------------------------------------
# Calendar and season context
# ---------------------------------------------------------------------------

def app_tz() -> ZoneInfo:
    """The timezone the week runs in. A misspelt APP_TIMEZONE falls back to UTC
    (and is reported on the Status page) rather than breaking every page."""
    try:
        return ZoneInfo(get_settings().app_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def today() -> date:
    return datetime.now(app_tz()).date()


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


# The breakdown is a weekly read: it opens when the US stock market closes on Friday.
MARKET_TZ = ZoneInfo("America/New_York")
MARKET_CLOSE = time(16, 0)


def now() -> datetime:
    """The current instant. The breakdown's opening time reads the clock here, so checks can set it."""
    return datetime.now(timezone.utc)


def breakdown_opens(week: Week) -> datetime:
    """Friday 16:00 New York time in the given week."""
    return datetime.combine(week.week_start + timedelta(days=4), MARKET_CLOSE, tzinfo=MARKET_TZ)


def breakdown_open(week: Week) -> bool:
    return now() >= breakdown_opens(week)


def latest_open_week(ctx: "Context") -> Week:
    """The newest week whose breakdown is open; the current week when none is yet."""
    return next((w for w in reversed(ctx.weeks) if breakdown_open(w)), ctx.current)


def week_close(week: Week) -> datetime:
    """The instant the week closes: end of Sunday in the app's timezone."""
    return datetime.combine(week.week_end + timedelta(days=1), time.min, tzinfo=app_tz())


def week_number(season: Season, week: Week) -> int:
    return (week.week_start - monday_of(season.started_on)).days // 7 + 1


@dataclass
class Context:
    battle: Battle
    season: Season
    players: list[Player]  # everyone who has been in the battle, in the order they were added
    weeks: list[Week]  # every week of the season so far, oldest first
    current: Week
    spans: dict[int, Participant] = field(default_factory=dict)  # player id -> when they joined and left

    def plays(self, player_id: int, week: Week) -> bool:
        """Whether this player takes part in this week (joined by then, not left yet)."""
        span = self.spans.get(player_id)
        return span is None or span.plays(week.week_start)

    def roster(self, week: Week) -> list[Player]:
        """The players a week is between: those who take part in it."""
        return [p for p in self.players if self.plays(p.id, week)]

    def season_players(self) -> list[Player]:
        """Everyone who takes part in at least one week of the season so far."""
        return [p for p in self.players if any(self.plays(p.id, w) for w in self.weeks)]


def load_context(db: Session, on: Optional[date] = None) -> Optional[Context]:
    """The active season, its participants and its weeks. None before seeding."""
    season = db.scalar(select(Season).order_by(Season.ended_on.is_(None).desc(), Season.id.desc()))
    if season is None:
        return None
    rows = list(db.execute(
        select(Player, Participant).join(Participant, Participant.player_id == Player.id)
        .where(Participant.battle_id == season.battle_id).order_by(Player.id)
    ))
    players = [player for player, _ in rows]
    spans = {player.id: participant for player, participant in rows}
    day = on or today()
    if season.ended_on and day > season.ended_on:
        day = season.ended_on
    first = monday_of(season.started_on)
    last = max(monday_of(day), first)
    weeks = list(db.scalars(select(Week).where(Week.season_id == season.id).order_by(Week.week_start)))
    known = {w.week_start for w in weeks}
    missing = [first + timedelta(days=7 * i) for i in range((last - first).days // 7 + 1)]
    missing = [start for start in missing if start not in known]
    if missing:
        try:
            db.add_all(Week(season_id=season.id, week_start=s, week_end=s + timedelta(days=6)) for s in missing)
            db.commit()
        except IntegrityError:  # another request created them first
            db.rollback()
        weeks = list(db.scalars(select(Week).where(Week.season_id == season.id).order_by(Week.week_start)))
    current = next((w for w in weeks if w.week_start == last), weeks[-1])
    return Context(season.battle, season, players, weeks, current, spans)


# ---------------------------------------------------------------------------
# Season data and the week view
# ---------------------------------------------------------------------------

@dataclass
class SeasonData:
    ctx: Context
    confirmed: dict[tuple[int, int], Submission]  # (player_id, week_id) -> finished: confirmed with equity
    drafts: dict[tuple[int, int], int]  # an upload waiting to be confirmed -> submission id
    summary: scoring.SeasonSummary
    # Days confirmed but no end equity yet: trades count, the week has no return.
    partial: dict[tuple[int, int], Submission] = field(default_factory=dict)

    def saved(self, player_id: int, week_id: int) -> Optional[Submission]:
        """The week's confirmed submission, finished or still collecting days."""
        key = (player_id, week_id)
        return self.confirmed.get(key) or self.partial.get(key)


def load_season(db: Session, ctx: Context) -> SeasonData:
    week_ids = [w.id for w in ctx.weeks]
    confirmed: dict[tuple[int, int], Submission] = {}
    partial: dict[tuple[int, int], Submission] = {}
    drafts: dict[tuple[int, int], int] = {}
    for sub in db.scalars(select(Submission).where(Submission.week_id.in_(week_ids))):
        key = (sub.player_id, sub.week_id)
        if sub.finished:
            confirmed[key] = sub
        elif sub.saved:
            partial[key] = sub
        if sub.pending:
            drafts[key] = sub.id
    start = {p.id: Decimal(p.start_equity) for p in ctx.players}
    ends = {
        p.id: [
            Decimal(confirmed[(p.id, w.id)].end_equity) if (p.id, w.id) in confirmed else None
            for w in ctx.weeks
        ]
        for p in ctx.players
    }
    plays = {p.id: [ctx.plays(p.id, w) for w in ctx.weeks] for p in ctx.players}
    # Equity comes in every day now, so an open week has returns before Sunday: it has a leader,
    # but it is won (and counted in weeks won) only once it closes.
    now = datetime.now(app_tz())
    closed = [now >= week_close(w) for w in ctx.weeks]
    return SeasonData(ctx, confirmed, drafts, scoring.season_summary(start, ends, plays, closed), partial)


@dataclass
class TradeView:
    trade: Trade
    pnl: Optional[Decimal]
    capture_no: Optional[int]


@dataclass
class PlayerWeek:
    player: Player
    submission: Optional[Submission]  # finished: confirmed with an equity (the return so far)
    draft_id: Optional[int]  # an upload still waiting to be confirmed
    ret: scoring.WeekReturn
    stats: Optional[scoring.WeekStats]
    trades: list[TradeView]
    history: list[Optional[Decimal]]  # weekly return_pct up to and including this week
    outcomes: list[Optional[str]]  # one per earlier week: won | lost | draw | None
    is_winner: bool
    partial: Optional[Submission] = None  # days confirmed, none of them with an equity yet

    @property
    def saved(self) -> Optional[Submission]:
        return self.submission or self.partial

    @property
    def days(self) -> int:
        """How many uploads of the week are confirmed."""
        sub = self.saved
        if sub is None:
            return 0
        return len((sub.checks or {}).get("days", [])) or 1


@dataclass
class WeekDetail:
    week: Week
    number: int
    players: list[PlayerWeek]
    decided: bool
    winner: Optional[Player]
    margin: Optional[Decimal]  # winner's return minus the best of the rest
    is_current: bool
    is_closed: bool  # Sunday midnight has passed in the battle's timezone
    accepts_submissions: bool  # this week or last week: the submit form still offers it

    @property
    def missing(self) -> list[Player]:
        """Players with no confirmed submission for this week, in seed order."""
        return [pw.player for pw in self.players if pw.submission is None]


def player_fills(db: Session, player_id: int, week_ids: Sequence[int]) -> list[Trade]:
    """A player's confirmed fills in the given weeks, oldest first."""
    return list(db.scalars(
        select(Trade).where(Trade.player_id == player_id, Trade.week_id.in_(week_ids))
        .order_by(Trade.closing_time, Trade.id)
    ))


def player_orders(db: Session, player_id: int, week_ids: Sequence[int]) -> list[UnfilledOrder]:
    """A player's unfilled orders (cancelled stops and targets among them) in the given weeks."""
    return list(db.scalars(
        select(UnfilledOrder).where(UnfilledOrder.player_id == player_id, UnfilledOrder.week_id.in_(week_ids))
        .order_by(UnfilledOrder.closing_time, UnfilledOrder.id)
    ))


def week_detail(db: Session, data: SeasonData, week: Week) -> WeekDetail:
    ctx = data.ctx
    index = next(i for i, w in enumerate(ctx.weeks) if w.id == week.id)
    earlier_ids = [w.id for w in ctx.weeks[: index + 1]]
    winner_id = data.summary.winners[index]
    players: list[PlayerWeek] = []
    for player in ctx.roster(week):
        season = data.summary.players[player.id]
        sub = data.saved(player.id, week.id)
        stats, views = None, []
        if sub is not None:
            fills = player_fills(db, player.id, earlier_ids)
            stats = scoring.week_stats(fills, week.week_start, week.week_end, reconciled=sub.reconciled)
            capture_no = {c.id: n for n, c in enumerate([c for c in sub.captures if c.is_extractable], 1)}
            for position, trade in enumerate(fills):
                if trade.week_id == week.id:
                    views.append(TradeView(trade, stats.trade_pnl.get(position), capture_no.get(trade.capture_id)))
        players.append(PlayerWeek(
            player=player,
            submission=sub if sub is not None and sub.finished else None,
            partial=sub if sub is not None and not sub.finished else None,
            draft_id=data.drafts.get((player.id, week.id)),
            ret=season.chain[index],
            stats=stats,
            trades=views,
            history=[w.return_pct for w in season.chain[: index + 1]],
            outcomes=season.outcomes[:index],
            is_winner=winner_id == player.id,
        ))
    winner = next((p for p in ctx.players if p.id == winner_id), None)
    margin = None
    if winner is not None:
        returns = sorted((pw.ret.return_pct for pw in players), reverse=True)
        margin = returns[0] - returns[1]
    return WeekDetail(
        week=week,
        number=week_number(ctx.season, week),
        players=players,
        decided=data.summary.decided[index],
        winner=winner,
        margin=margin,
        is_current=week.id == ctx.current.id,
        is_closed=datetime.now(app_tz()) >= week_close(week),
        accepts_submissions=any(w.id == week.id for w in submittable_weeks(ctx)),
    )


# ---------------------------------------------------------------------------
# Trade breakdown
# ---------------------------------------------------------------------------

SCOPES = ("week", "season")


@dataclass
class PlayerBreakdown:
    player: Player
    breakdown: Optional[analysis.Breakdown]  # None: nothing confirmed in the period
    return_pct: Optional[Decimal]  # the period's return, from the equity chain
    weeks: int  # confirmed weeks in the period
    grades: dict[int, dict] = field(default_factory=dict)  # trip number -> the model's read


@dataclass
class BreakdownView:
    detail: WeekDetail
    scope: str  # week | season
    start: date
    end: date
    players: list[PlayerBreakdown]

    @property
    def label(self) -> str:
        if self.scope == "season":
            return f"Season to week {self.detail.number} ({self.start} to {self.end})"
        return f"Week {self.detail.number} ({self.start} to {self.end})"

    @property
    def has_trips(self) -> bool:
        return any(pb.breakdown and pb.breakdown.trips for pb in self.players)


def week_breakdown(db: Session, data: SeasonData, week: Week, scope: str = "week") -> BreakdownView:
    """Every participant's trips and risk figures for one week, or for the season up to it."""
    detail = week_detail(db, data, week)
    ctx = data.ctx
    index = next(i for i, w in enumerate(ctx.weeks) if w.id == week.id)
    upto = ctx.weeks[: index + 1]
    start = upto[0].week_start if scope == "season" else week.week_start
    players: list[PlayerBreakdown] = []
    for pw in detail.players:
        player = pw.player
        if scope == "season":
            subs = [sub for w in upto if (sub := data.saved(player.id, w.id)) is not None]
            base = Decimal(player.start_equity)
            ends = data.summary.players[player.id].chain[: index + 1]
            last = next((r.end_equity for r in reversed(ends) if r.end_equity is not None), None)
            ret = scoring.return_pct(base, last) if last is not None and base else None
            reconciled = all(s.reconciled for s in subs if s.finished) if any(s.finished for s in subs) else None
        else:
            subs = [pw.saved] if pw.saved else []
            base = pw.ret.start_equity
            ret = pw.ret.return_pct
            reconciled = pw.submission.reconciled if pw.submission else None
        breakdown = None
        if subs:
            week_ids = [w.id for w in upto]
            breakdown = analysis.analyse(
                player_fills(db, player.id, week_ids), start, week.week_end, base, reconciled=reconciled,
                orders=player_orders(db, player.id, week_ids),
            )
        players.append(PlayerBreakdown(player, breakdown, ret, len(subs)))
    return BreakdownView(detail, scope, start, week.week_end, players)


def insight_payload(view: BreakdownView) -> dict:
    players = [
        insight.player_payload(pb.player.name, pb.breakdown, pb.return_pct)
        for pb in view.players if pb.breakdown is not None
    ]
    return insight.build_payload(view.label, players)


def latest_insight(db: Session, week: Week, scope: str) -> Optional[Insight]:
    return db.scalar(
        select(Insight).where(Insight.week_id == week.id, Insight.scope == scope).order_by(Insight.id.desc())
    )


def attach_grades(view: BreakdownView, stored: Optional[Insight]) -> None:
    """Put the model's per-trip reads next to the trips they are about."""
    if stored is None:
        return
    by_name = {p["name"]: p for p in (stored.data or {}).get("players", [])}
    for pb in view.players:
        for read in by_name.get(pb.player.name, {}).get("trades", []):
            try:
                pb.grades[int(str(read["id"])[1:])] = read
            except (KeyError, ValueError):
                continue


def insight_blocked(db: Session, gemini: Optional[GeminiClient], view: BreakdownView) -> str:
    """Why a deep breakdown cannot be written right now, or an empty string."""
    if not breakdown_open(view.detail.week):
        return "The breakdown opens when the market closes on Friday."
    if not view.has_trips:
        return "There are no closed trips in this period yet."
    if gemini is None or not gemini.ready:
        return "The server's Gemini settings are incomplete. The Status page shows what is missing."
    if calls_remaining(db) < 1:
        return f"Today's model budget is used up. It resets at {quota_reset()}."
    return ""


def generate_insight(
    db: Session, gemini: Optional[GeminiClient], view: BreakdownView, patient: bool = True,
) -> tuple[Optional[Insight], str]:
    """Generate and store a deep breakdown. Returns (insight, problem); the page works either way."""
    problem = insight_blocked(db, gemini, view)
    if problem:
        return None, problem
    payload = insight_payload(view)
    try:
        record_call(db)
        data = insight.generate(gemini, payload, patient=patient)
    except GeminiError as exc:
        message = str(exc).replace("at midnight Pacific time", f"at {quota_reset()}")
        if exc.kind == "network":
            message += " Google's model may be busy; try again in a few minutes."
        return None, message
    except insight.BadInsight as exc:
        return None, f"{exc} Try again."
    stored = Insight(
        week_id=view.detail.week.id, scope=view.scope, input_hash=insight.payload_hash(payload),
        data=data, model=gemini.model,
    )
    db.add(stored)
    db.commit()
    return stored, ""


def submittable_weeks(ctx: Context, player: Optional[Player] = None) -> list[Week]:
    """The weeks the submit form offers: this week and, for a late submission, last week.
    For one player, only the weeks they take part in."""
    weeks = list(reversed(ctx.weeks[-2:]))
    return [w for w in weeks if player is None or ctx.plays(player.id, w)]


# ---------------------------------------------------------------------------
# API budget
# ---------------------------------------------------------------------------

def quota_day() -> date:
    return datetime.now(QUOTA_TZ).date()


def quota_reset(now: Optional[datetime] = None) -> str:
    """When the daily count next resets, on the battle's own clock:
    "10:00 EET (midnight Pacific time)". Pacific time alone means little to
    players in another timezone."""
    now = (now or datetime.now(QUOTA_TZ)).astimezone(QUOTA_TZ)
    reset = datetime.combine(now.date() + timedelta(days=1), time.min, QUOTA_TZ)
    local = reset.astimezone(app_tz())
    if local.utcoffset() == reset.utcoffset():
        return "midnight Pacific time"
    return f"{local:%H:%M} {local.tzname()} (midnight Pacific time)"


def daily_cap(provider: str, settings: Settings) -> int:
    return settings.gemini_daily_cap if provider == "gemini" else settings.groq_daily_cap


def calls_used(db: Session, provider: str = "gemini") -> int:
    row = db.get(ApiUsage, (quota_day(), provider))
    return row.calls if row else 0


def calls_remaining(db: Session, settings: Optional[Settings] = None, provider: str = "gemini") -> int:
    """Calls left today on the server's own key for this reader. Players' own keys are not counted."""
    settings = settings or get_settings()
    return max(0, daily_cap(provider, settings) - calls_used(db, provider))


def record_call(db: Session, provider: str = "gemini") -> None:
    """Count one model call, committed immediately so a later failure cannot lose it."""
    statement = pg_insert(ApiUsage).values(day=quota_day(), provider=provider, calls=1).on_conflict_do_update(
        index_elements=[ApiUsage.day, ApiUsage.provider], set_={"calls": ApiUsage.calls + 1}
    )
    db.execute(statement)
    db.commit()


# ---------------------------------------------------------------------------
# Readers: who reads each pass of a capture
# ---------------------------------------------------------------------------

READER_NAMES = {"gemini": "Gemini", "groq": "Groq"}
# How a player's own key becomes a client; tests replace it with a recorded one.
own_client = keys.client


@dataclass
class Reader:
    client: Any  # GeminiClient or GroqClient
    own_key_id: Optional[int] = None  # the player's own key (PlayerKey.id); None: the server's

    @property
    def provider(self) -> str:
        return self.client.provider

    @property
    def shared(self) -> bool:
        return self.own_key_id is None

    @property
    def name(self) -> str:
        return READER_NAMES[self.provider] + ("" if self.shared else " (own key)")


def readers_for(db: Session, player_id: int, gemini: Any, groq: Any, settings: Settings) -> list[Reader]:
    """Everyone who may read this player's captures: the server's readers, then the player's own keys."""
    readers = [Reader(c) for c in (gemini, groq) if c is not None and c.ready]
    for own in keys.usable(db, player_id, settings):
        readers.append(Reader(own_client(own.provider, own.key, settings), own.row_id))
    return readers


def reader_order(readers: Sequence[Reader], pass_no: int) -> list[Reader]:
    """Pass 1 prefers Gemini and pass 2 Groq, so the two readings come from different models
    when both are set up. A player's own key goes before the shared one of the same reader:
    it spares the budget everyone shares."""
    prefer = "gemini" if pass_no == 1 else "groq"
    return sorted(readers, key=lambda r: (r.provider != prefer, r.shared))


def shared_left(db: Session, settings: Settings, readers: Sequence[Reader]) -> int:
    return sum(calls_remaining(db, settings, r.provider) for r in readers if r.shared)


def shared_budget(db: Session, settings: Settings, providers: Sequence[str]) -> list[tuple[str, int, int]]:
    """(name, calls left today, daily cap) for each of the server's readers that is set up."""
    return [(READER_NAMES[p], calls_remaining(db, settings, p), daily_cap(p, settings)) for p in providers]


def out_of_readers(db: Session, settings: Settings, readers: Sequence[Reader], stopped: dict[int, GeminiError]) -> GeminiError:
    """The error to show when no reader is left for a pass."""
    errors = list(stopped.values())
    if errors and all(e.kind == "quota_exhausted" for e in errors):
        used = ", ".join(f"{READER_NAMES[r.provider]} {calls_used(db, r.provider)} of {daily_cap(r.provider, settings)}"
                         for r in readers if r.shared)
        own = [r for r in readers if not r.shared]
        message = f"Today's shared readings are used up ({used} calls)." if used else "Every reader is used up for today."
        if own:
            message += " Your own key is used up too."
        else:
            message += " Add your own free Gemini or Groq key on the Your keys page to read the rest now."
        message += f" The shared count resets at {quota_reset()}."
        return GeminiError("quota_exhausted", message)
    return errors[-1] if errors else GeminiError("not_configured", "No reader is set up on the server.")


# ---------------------------------------------------------------------------
# Upload preparation: quality gate, HEIC conversion, video frames
# ---------------------------------------------------------------------------

@dataclass
class Upload:
    filename: str
    data: bytes
    content_type: str = ""


@dataclass
class Prepared:
    kind: str  # "image" | "video"
    sha256: str  # of the uploaded file bytes (or of the frame PNG)
    data: bytes  # what gets stored
    mime_type: str
    frame_index: Optional[int]
    image: Optional[Image.Image]  # None for the original video file
    label: str
    capture: Optional[Capture] = None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prepare_video(upload: Upload, label: str, settings: Settings) -> tuple[list[Prepared], list[str]]:
    """Pick one sharp frame per screenful of the scrolled table (app/video.py) and
    take only those from the recording, at full resolution."""
    suffix = Path(upload.filename).suffix.lower()
    suffix = suffix if suffix in VIDEO_EXTS else ".mp4"
    fps = settings.video_fps
    with tempfile.TemporaryDirectory(prefix="tradebattle_") as scratch:
        source = Path(scratch) / f"input{suffix}"
        source.write_bytes(upload.data)
        sampled = video.sample_frames(source, Path(scratch) / "look", fps, settings.max_video_frames, settings.ffmpeg_bin)
        chosen = video.plan(sampled.frames)
        start, times, length = sampled.times[0], sampled.times, sampled.seconds
        del sampled
        if len(chosen.picks) > settings.max_images_per_submission:
            raise video.VideoError(
                f"It takes {len(chosen.picks)} screenfuls to show this recording, and the limit is "
                f"{settings.max_images_per_submission} images per submission. Upload a shorter recording "
                "(only the History tab and the Account Summary), or screenshots instead."
            )
        frames: list[Prepared] = []
        for shot in chosen.picks:
            path = video.frame_at(source, times[shot.index], Path(scratch) / f"frame_{shot.index:05d}.png",
                                  settings.ffmpeg_bin)
            with Image.open(path) as frame:
                image = frame.convert("RGB")
            if min(image.size) < quality.MIN_EDGE:
                raise quality.QualityRejected(
                    f"{label} is {image.width}x{image.height}px; the shortest edge must be at least {quality.MIN_EDGE}px.",
                    "Record at your phone's full resolution, or send screenshots instead.",
                )
            if not quality.looks_tabular(image):
                continue
            png = quality.to_png(image)
            # frame_index counts 1/VIDEO_FPS steps from the start, so the confirm page can say when.
            moment = times[shot.index] - start
            frames.append(Prepared("video", sha256_hex(png), png, "image/png", round(moment * fps), image,
                                   f"{label} at {clip_time(moment)}"))
    if not frames:
        raise quality.QualityRejected(
            f"{label} has no frame that shows a table.",
            "Record the trading panel with the History tab on screen.",
        )
    original = Prepared(
        "video", sha256_hex(upload.data), upload.data, MIME_BY_EXT.get(suffix, "video/mp4"), None, None, label
    )
    notes = [
        f"{label}: {clip_time(length)} looked at, {fmt_count(len(chosen.picks), 'screenful')} picked "
        f"to cover the scrolled pages, {len(frames)} showing a table."
    ]
    if chosen.fast_jumps:
        when = ", ".join(clip_time(times[index] - start) for index in chosen.fast_jumps)
        notes.append(
            f"{label}: the screen scrolled too fast to follow at {when}. If rows are missing on the confirm "
            "page, record that part again scrolling slower, or add a screenshot of those rows."
        )
    return [original] + frames, notes


def clip_time(seconds: float) -> str:
    """'0:07', '1:58': a moment in a recording."""
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes}:{rest:02d}"


def fmt_count(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def prepare_uploads(uploads: Sequence[Upload], settings: Settings) -> tuple[list[Prepared], list[str]]:
    """Run every file through the quality gate. Raises SubmissionError listing all problems."""
    if not uploads:
        raise SubmissionError("Choose at least one picture: the History tab.")
    prepared: list[Prepared] = []
    warnings: list[str] = []
    problems: list[str] = []
    limit = settings.max_upload_mb * 1024 * 1024
    for number, upload in enumerate(uploads, 1):
        label = f"File {number} ({upload.filename})"
        suffix = Path(upload.filename).suffix.lower()
        if not upload.data:
            problems.append(f"{label} is empty. Choose the file again.")
        elif len(upload.data) > limit:
            problems.append(f"{label} is larger than {settings.max_upload_mb} MB. Upload a shorter recording or screenshots.")
        elif suffix in VIDEO_EXTS or upload.content_type.startswith("video/"):
            try:
                frames, notes = _prepare_video(upload, label, settings)
                prepared.extend(frames)
                warnings.extend(notes)
            except (video.VideoError, quality.QualityRejected) as exc:
                problems.append(f"{label}: {exc}" if isinstance(exc, video.VideoError) else str(exc))
        elif suffix in IMAGE_EXTS or upload.content_type.startswith("image/") or not suffix:
            try:
                checked = quality.check_image(upload.data, label)
                warnings.extend(checked.warnings)
                prepared.append(Prepared(
                    "image", sha256_hex(upload.data), checked.data, checked.mime_type, None, checked.image, label
                ))
            except quality.QualityRejected as exc:
                problems.append(str(exc))
        else:
            problems.append(f"{label} is not a supported type. Upload PNG, JPEG or HEIC images, or an MP4/MOV recording.")
    if problems:
        raise SubmissionError(problems)

    unique: dict[tuple[str, Optional[int]], Prepared] = {}
    for item in prepared:
        unique.setdefault((item.sha256, item.frame_index), item)  # the same file chosen twice
    prepared = list(unique.values())
    readable = [p for p in prepared if p.image is not None]
    if len(readable) > settings.max_images_per_submission:
        raise SubmissionError(
            f"That is {len(readable)} images to read, and the limit is "
            f"{settings.max_images_per_submission} per submission. Upload fewer screenshots or a shorter recording."
        )
    return prepared, warnings


# ---------------------------------------------------------------------------
# Ingest: store captures, run (or reuse) the two extraction passes
# ---------------------------------------------------------------------------

def cached_extractions(db: Session, hashes: set[str]) -> dict[str, dict[int, tuple[dict, str]]]:
    """Earlier readings of the same file bytes, keyed by SHA-256 then pass number."""
    found: dict[str, dict[int, tuple[dict, str]]] = {}
    if not hashes:
        return found
    rows = db.execute(
        select(Capture.sha256, Extraction.pass_no, Extraction.raw_json, Extraction.model)
        .join(Extraction, Extraction.capture_id == Capture.id)
        .where(Capture.sha256.in_(hashes)).order_by(Extraction.id)
    )
    for sha, pass_no, raw, model in rows:
        found.setdefault(sha, {}).setdefault(pass_no, (raw, model))
    return found


def run_pass(gemini: Any, item: Prepared, pass_no: int) -> dict:
    """One extraction call. Pass 2 reads a resampled copy of the image (see quality.second_pass_png)."""
    schema = extraction.response_schema()
    if pass_no == 1:
        return gemini.extract(item.data, item.mime_type, extraction.EXTRACTION_INSTRUCTION, schema)
    return gemini.extract(
        quality.second_pass_png(item.image), "image/png",
        extraction.SECOND_READER_NOTE + extraction.EXTRACTION_INSTRUCTION, schema,
    )


def store_submission(
    db: Session, storage: Storage, gemini: Optional[GeminiClient], *,
    player: Player, week: Week, end_equity: Optional[Decimal], notes: str, uploads: Sequence[Upload],
    settings: Optional[Settings] = None, groq: Any = None, mode: str = "add",
    day: Optional[date] = None, day_note: str = "",
) -> Submission:
    """Gate and store a player's captures for a week. Returns the submission.

    This is the fast half of a submission and runs inside the upload request.
    The slow half, asking the model to read each capture, is read_captures(),
    which the web layer runs in the background so a phone never waits on one
    long request. Readings of identical files are copied from the cache here.

    Nothing is written to `trades`: that only happens in confirm_submission.

    mode "add" (day by day): the captures join the week as a new batch, or join
    the batch still waiting to be confirmed. Trades already confirmed stay.
    mode "replace": the week starts over; earlier captures, trades and the
    confirmation are dropped.

    end_equity may be None: it only starts the check page's equity field (see below). A
    value given here replaces the stored one; None keeps it.

    day, when given, is the trading day the upload covers: it gets a day record with
    day_note. An upload still waiting to be checked belongs to one day, so pictures for
    another day are refused until that one is confirmed or discarded.
    """
    settings = settings or get_settings()
    if day is not None and mode == "add":
        waiting = db.scalar(
            select(Submission).where(Submission.player_id == player.id, Submission.week_id == week.id)
        )
        if waiting is not None and waiting.pending:
            waiting_day = upload_day(db, waiting, waiting.latest_batch or 1)
            if waiting_day is not None and waiting_day != day:
                raise SubmissionError(
                    f"Your upload for {waiting_day:%A} {waiting_day.day} {waiting_day:%b} is still waiting for its rows "
                    f"to be checked. Finish it or discard it, then send {day:%A}'s pictures. Nothing was saved."
                )
    prepared, warnings = prepare_uploads(uploads, settings)
    readable = [p for p in prepared if p.image is not None]

    cache = cached_extractions(db, {p.sha256 for p in readable})
    needed = sum(2 - len(cache.get(sha, {})) for sha in {p.sha256 for p in readable})
    if needed:
        readers = readers_for(db, player.id, gemini, groq, settings)
        if not readers:
            raise SubmissionError(
                "The server's Gemini settings are incomplete (GEMINI_API_KEY and GEMINI_MODEL), "
                "so captures cannot be read. Nothing was saved. The Status page shows what is missing."
            )
        remaining = shared_left(db, settings, readers)
        if needed > remaining and all(r.shared for r in readers):
            raise SubmissionError(
                f"Reading these captures takes {needed} model calls and only {remaining} of today's shared "
                f"readings are left. Nothing was saved. Add your own free Gemini or Groq key on the Your keys "
                f"page to read them now, or try again after {quota_reset()}, or upload fewer images."
            )

    submission = db.scalar(
        select(Submission).where(Submission.player_id == player.id, Submission.week_id == week.id)
    )
    replaced: list[str] = []
    if submission is None:
        submission = Submission(
            player_id=player.id, week_id=week.id, end_equity=None, notes=notes,
            latest_batch=1, confirmed_batch=0,
        )
        db.add(submission)
    elif mode == "replace":
        replaced = [capture.stored_path for capture in submission.captures]
        db.execute(sa_delete(DayRecord).where(
            DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.batch.is_not(None),
        ))
        submission.trades.clear()
        submission.captures.clear()
        submission.unfilled_orders.clear()
        submission.end_equity, submission.notes = None, notes
        submission.submitted_at = utcnow()
        submission.confirmed_at = None
        submission.reconciled, submission.reconcile_gap = False, None
        submission.latest_batch, submission.confirmed_batch = 1, 0
    else:
        if not submission.pending:  # the earlier days are confirmed: this upload is a new day
            submission.latest_batch = submission.confirmed_batch + 1
        if notes:
            submission.notes = notes
        submission.submitted_at = utcnow()
    batch = submission.latest_batch
    db.flush()
    if day is not None:
        record = db.scalar(select(DayRecord).where(
            DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.batch == batch,
        ))
        if record is None:
            db.add(DayRecord(player_id=player.id, week_id=week.id, day=day, batch=batch, note=day_note))
        elif day_note:
            record.note = day_note
        # Pictures for a day marked "no trades" mean it had trades after all.
        db.execute(sa_delete(DayRecord).where(
            DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.day == day,
            DayRecord.no_trades.is_(True),
        ))

    try:
        for item in prepared:
            frame = "" if item.frame_index is None else f"_f{item.frame_index:04d}"
            key = f"sub{submission.id}/{item.sha256[:24]}{frame}{EXT_BY_MIME[item.mime_type]}"
            storage.put(key, item.data, item.mime_type)
            item.capture = Capture(
                kind=item.kind, stored_path=key, sha256=item.sha256, frame_index=item.frame_index, batch=batch,
            )
            submission.captures.append(item.capture)
    except StorageError as exc:
        db.rollback()  # the earlier submission, if any, stays exactly as it was
        raise SubmissionError(f"{exc} Nothing was saved.") from exc
    for item in readable:
        for pass_no, (raw, model) in sorted(cache.get(item.sha256, {}).items()):
            item.capture.extractions.append(Extraction(pass_no=pass_no, raw_json=raw, model=model))
    # Quality-gate warnings are kept with the draft so the confirmation page can show them.
    # Checks of the days already confirmed stay: the week page shows them.
    kept_checks = dict(submission.checks or {}) if submission.confirmed_at is not None else {}
    # An equity typed with the upload is only a starting value for the check page: the week's
    # equity changes when the player saves the day, never before, so an empty field there can
    # mean "keep the last saved day's".
    typed = str(end_equity) if end_equity is not None else (submission.checks or {}).get("upload_equity")
    submission.checks = {
        **kept_checks,
        "upload_warnings": warnings,
        "reading": _reading_state("running" if needed else "done"),
        **({"upload_equity": typed} if typed and submission.pending else {}),
    }
    db.commit()
    kept = {capture.stored_path for capture in submission.captures}
    for key in replaced:
        if key not in kept:
            try:
                storage.delete(key)
            except StorageError:
                pass  # an orphaned file is harmless; a failed resubmission is not
    return submission


def discard_pending(db: Session, storage: Storage, submission: Submission) -> bool:
    """Drop the upload waiting to be confirmed; earlier confirmed days stay.

    Returns True when the week still has a submission (earlier days), False when
    nothing was ever confirmed and the whole submission went with the upload.
    """
    db.execute(sa_delete(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id,
        DayRecord.batch > (submission.confirmed_batch or 0),
    ))
    if submission.confirmed_at is None:
        keys = {c.stored_path for c in submission.captures}
        db.delete(submission)
        kept: set[str] = set()
        still_there = False
    else:
        pending = submission.pending_captures
        keys = {c.stored_path for c in pending}
        for capture in pending:
            submission.captures.remove(capture)
        submission.latest_batch = submission.confirmed_batch
        checks = dict(submission.checks or {})
        checks.pop("reading", None)
        checks["upload_warnings"] = []
        submission.checks = checks
        kept = {c.stored_path for c in submission.captures}  # an identical file sent on an earlier day
        still_there = True
    db.commit()
    for key in keys - kept:
        try:
            storage.delete(key)
        except StorageError:
            pass  # an orphaned file is harmless
    return still_there


# ---------------------------------------------------------------------------
# Reading: the two model passes per capture, run in the background
# ---------------------------------------------------------------------------

READING_STALE_SECONDS = 240  # no sign of life for this long means the job died


def _reading_state(state: str, error: str = "", note: str = "") -> dict:
    return {"state": state, "error": error, "note": note, "updated_at": utcnow().isoformat()}


def set_reading(db: Session, submission: Submission, state: str, error: str = "", note: str = "") -> None:
    """Record how the reading job is doing. Also serves as its heartbeat."""
    checks = dict(submission.checks or {})
    checks["reading"] = _reading_state(state, error, note)
    submission.checks = checks
    db.commit()


@dataclass
class ReadingProgress:
    state: str  # "running" | "done" | "failed" | "stalled"
    done: int  # model passes stored
    total: int  # model passes needed: two per capture
    error: str = ""
    note: str = ""

    @property
    def finished(self) -> bool:
        return self.state == "done"


def reading_progress(submission: Submission, job_alive: Optional[bool] = None) -> ReadingProgress:
    """Where a submission's reading stands, judged from what is actually stored.

    `job_alive` is what the web process knows about its own background job. A
    job marked running that this process is not running (the server restarted)
    is reported as stalled, so the player is offered a retry instead of a page
    that waits forever.
    """
    captures = [c for c in submission.pending_captures if c.is_extractable]
    total = 2 * len(captures)
    done = sum(min(2, len(c.extractions)) for c in captures)
    recorded = (submission.checks or {}).get("reading") or {}
    state = recorded.get("state") or ("done" if done == total else "failed")
    if done == total and state != "running":
        state = "done"
    elif state == "done":
        state = "failed"  # marked done but passes are missing: never show a half-read table
    if state == "running":
        try:
            age = (utcnow() - datetime.fromisoformat(recorded.get("updated_at", ""))).total_seconds()
        except (TypeError, ValueError):
            age = READING_STALE_SECONDS + 1
        if age > READING_STALE_SECONDS or job_alive is False:
            state = "stalled"
    error = recorded.get("error", "")
    if state == "stalled":
        error = "Reading stopped before it finished (the server restarted or went to sleep)."
    elif state == "failed" and not error:
        error = "Some captures have not been read yet."
    return ReadingProgress(state, done, total, error, recorded.get("note", "") if state == "running" else "")


def load_capture(storage: Storage, capture: Capture) -> Prepared:
    """Fetch a stored capture back as something a model pass can read."""
    data = storage.get(capture.stored_path)
    mime = MIME_BY_EXT.get(Path(capture.stored_path).suffix, "image/png")
    with Image.open(io.BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    return Prepared(capture.kind, capture.sha256, data, mime, capture.frame_index, image, capture.stored_path, capture)


def read_captures(
    db: Session, storage: Storage, gemini: Optional[GeminiClient], submission_id: int,
    settings: Optional[Settings] = None, groq: Any = None,
) -> ReadingProgress:
    """Run every missing model pass for a stored submission.

    Safe to call again after a failure: passes already stored are skipped, so a
    retry only costs the calls that are still missing. Every pass is committed
    as soon as it arrives. Never raises for a model or storage problem; the
    outcome is recorded on the submission for the confirmation page to show.
    """
    settings = settings or get_settings()
    submission = db.get(Submission, submission_id)
    if submission is None:
        return ReadingProgress("failed", 0, 0, "That submission no longer exists.")
    captures = [c for c in submission.pending_captures if c.is_extractable]
    missing = [
        (capture, pass_no) for capture in captures for pass_no in (1, 2)
        if pass_no not in {e.pass_no for e in capture.extractions}
    ]
    if not missing:
        set_reading(db, submission, "done")
        return reading_progress(submission)
    readers = readers_for(db, submission.player_id, gemini, groq, settings)
    if not readers:
        set_reading(db, submission, "failed", "The server's Gemini settings are incomplete. See the Status page.")
        return reading_progress(submission)

    def waiting(seconds: float, reason: str) -> None:
        set_reading(db, submission, "running", note=f"Waiting about {round(seconds)} seconds for {reason}.")

    for reader in readers:
        reader.client.on_wait = waiting
    set_reading(db, submission, "running")
    loaded: dict[int, Prepared] = {}
    stopped: dict[int, GeminiError] = {}  # readers that failed in this run: id(reader) -> why
    try:
        for capture, pass_no in missing:
            hit = cached_extractions(db, {capture.sha256}).get(capture.sha256, {}).get(pass_no)
            for reader in ([] if hit else reader_order(readers, pass_no)):
                if id(reader) in stopped:
                    continue
                if reader.shared and calls_remaining(db, settings, reader.provider) < 1:
                    stopped[id(reader)] = GeminiError("quota_exhausted", f"Today's shared {reader.name} readings are used up.")
                    continue
                if capture.id not in loaded:
                    loaded[capture.id] = load_capture(storage, capture)
                if reader.shared:
                    record_call(db, reader.provider)
                try:
                    raw = run_pass(reader.client, loaded[capture.id], pass_no)
                except GeminiError as exc:  # this reader is done for this run; the next one takes over
                    stopped[id(reader)] = exc
                    if not reader.shared:
                        keys.note_use(db, reader.own_key_id, str(exc))
                    continue
                if not reader.shared:
                    keys.note_use(db, reader.own_key_id)
                hit = (raw, reader.client.model)
                break
            if hit is None:
                raise out_of_readers(db, settings, readers, stopped)
            capture.extractions.append(Extraction(pass_no=pass_no, raw_json=hit[0], model=hit[1]))
            set_reading(db, submission, "running")  # commits the pass and refreshes the heartbeat
    except (GeminiError, StorageError) as exc:
        db.rollback()
        advice = {
            "rate_limited": "Wait a minute, then press the button to read the rest.",
            "network": "Wait a minute, then press the button to read the rest.",
            "quota_exhausted": "Then press the button to read the rest.",
            "model_not_found": "Fix GEMINI_MODEL on the server (the Status page lists valid names), then try again.",
            "not_configured": "Finish the server's Gemini settings, then try again.",
        }.get(getattr(exc, "kind", ""), "Press the button to try again.")
        message = str(exc).replace("at midnight Pacific time", f"at {quota_reset()}")
        set_reading(db, submission, "failed", f"{message} {advice} What was already read is kept.")
    except Exception as exc:  # never leave the page saying "reading" after a crash
        db.rollback()
        set_reading(db, submission, "failed", f"Reading stopped unexpectedly ({type(exc).__name__}). Press the button to try again.")
        raise
    else:
        set_reading(db, submission, "done")
    return reading_progress(submission)


# ---------------------------------------------------------------------------
# Draft: what the two passes produced, merged and de-duplicated
# ---------------------------------------------------------------------------

@dataclass
class Draft:
    rows: list[RowResult]  # filled (or status-uncertain) orders, one per order
    excluded: list[RowResult]  # orders both passes read as not filled
    duplicates_merged: int
    equity: Optional[FieldResult]  # equity as read from the Account Summary capture
    notes: list[str]
    captures: list[Capture]  # the stills that were read, in upload order
    unread: int  # stills still missing a pass
    show_pnl: bool
    show_status: bool
    shown_when_read: frozenset = frozenset()  # optional columns some row has a reading for
    already_saved: int = 0  # rows left out because an earlier day of the week already confirmed them
    earlier_days: int = 0  # confirmed uploads of this week before this one
    plans: list["ChartPlan"] = field(default_factory=list)  # positions read from chart pictures
    closes_matched: int = 0  # closing orders whose P&L came from the Balance History

    @property
    def fields(self) -> list[str]:
        hidden = {name for name in SHOWN_WHEN_READ if name not in self.shown_when_read}
        if not self.show_pnl:
            hidden.add("pnl")
        if not self.show_status:
            hidden.add("status")
        return [name for name in CONFIRM_FIELDS if name not in hidden]


def build_draft(submission: Submission, week: Week) -> Draft:
    """Deterministic: recomputed from the stored extractions on every request.

    Only the upload waiting to be confirmed is read here. Orders an earlier day
    of the week already confirmed are left out: a later History tab still lists
    them, and they are saved already.
    """
    captures = [c for c in submission.pending_captures if c.is_extractable]
    rows: list[RowResult] = []
    notes: list[str] = []
    equity: Optional[FieldResult] = None
    histories: list[tuple[int, int, extraction.ImageResult]] = []
    plans: list[ChartPlan] = []
    closes: list[tuple[int, int, instruments.ClosedPosition]] = []  # (capture number, capture id, position)
    unread = history_seen = 0
    for number, capture in enumerate(captures, 1):
        passes = {e.pass_no: e.raw_json for e in capture.extractions}
        if 1 not in passes or 2 not in passes:
            unread += 1
            continue
        result = extraction.compare_passes(passes[1], passes[2])
        notes.extend(f"Capture {number}: {note}" for note in result.notes)
        # Equity is read wherever it is printed: the phone shows it above every tab of the panel.
        reading = result.account.get("equity")
        if reading is not None and (reading.value is not None or reading.flagged) and (
            equity is None or (equity.flagged and not reading.flagged)
        ):
            equity = reading
        if result.screen_type == "balance_history":
            found, doubtful = closed_positions(result.balance_rows)
            closes.extend((number, capture.id, position) for position in found)
            if doubtful:
                notes.append(
                    f"Capture {number} (Balance History): {fmt_count(doubtful, 'closed position')} could not be "
                    f"read the same way twice and {'was' if doubtful == 1 else 'were'} left out. Add the History "
                    "tab for those orders."
                )
            elif not found:
                notes.append(f"Capture {number} is the Balance History tab, but no closed position shows in it.")
            continue
        if result.screen_type == "chart":
            found, dropped = chart_plans(capture.id, result.chart) if result.chart is not None else ([], 0)
            plans.extend(found)
            if dropped:
                notes.append(
                    f"Capture {number} is a chart, but its position could not be read so that its figures add up "
                    "(entry, stop, target and the amounts on their lines), so it was left out rather than "
                    "guessed. The day saves without it."
                )
            elif not found:
                notes.append(f"Capture {number} is a chart with no position drawn on it, so nothing was taken from it.")
            continue
        if result.screen_type == "other":
            notes.append(
                f"Capture {number} does not look like the History tab, the Account Summary, the Balance "
                "History or a chart. Nothing was read from it."
            )
        if result.rows:
            history_seen += 1
            commission_printed = "commission" in extraction.fields_backed_by_headers(result.headers_seen)
            for row in result.rows:
                row.capture_ids = [capture.id]
                commission = row.fields["commission"]
                if commission_printed and not commission.flagged and commission.value is None:
                    # An empty cell under a printed Commission header means none was charged.
                    row.fields["commission"] = FieldResult(ZERO, AGREED, None, [], commission.confidence)
            rows.extend(result.rows)
            histories.append((number, capture.id, result))

    # A table cut off at an edge only matters when no other capture continues it:
    # overlapping scroll screenshots are cut off by design.
    for number, capture_id, result in histories:
        others = [row for row in rows if row.capture_ids != [capture_id]]
        uncovered = [
            edge for edge, is_cut, row in (
                ("top", result.cut_off_top, result.rows[0]), ("bottom", result.cut_off_bottom, result.rows[-1]),
            ) if is_cut and not any(checks.same_order(row, other) for other in others)
        ]
        if uncovered:
            # A phone list ends at the screen's edge too, so this is a question, not an alarm: the
            # day's equity check says whether anything is really missing.
            notes.append(
                f"Capture {number} reaches the {' and '.join(uncovered)} edge of the screen with no other picture "
                "past it. If the list goes on there with orders from this day, add a screenshot that overlaps."
            )

    rows, merged = checks.dedupe_rows(rows)
    saved_trades = list(submission.trades)
    saved_orders = list(submission.unfilled_orders)
    fresh = [row for row in rows if not any(checks.matches_saved(row, t) for t in saved_trades)]
    already_saved = len(rows) - len(fresh)
    rows = [row for row in fresh if not any(checks.matches_saved(row, o) for o in saved_orders)]
    included, excluded = [], []
    for row in rows:
        status = row.fields["status"]
        if not status.flagged and status.value not in (None, "filled"):
            excluded.append(row)
        else:
            included.append(row)

    # The Balance History: each closed position's realised P&L goes onto its closing order, and a
    # position whose orders are not in these pictures becomes its two orders, to be checked.
    closes_matched = 0
    for number, capture_id, position in closes:
        closing = next((row for row in included if closes_position(row, position)), None)
        if closing is not None:
            pnl, commission = closing.fields["pnl"], closing.fields["commission"]
            if pnl.value is None and not pnl.flagged and not commission.flagged:
                closing.fields["pnl"] = FieldResult(position.realized - (commission.value or ZERO), AGREED, None, [], 1.0)
                closes_matched += 1
            continue
        if any(closes_position(row, position, loose=True) for row in included):
            continue  # its order is here with a doubtful cell: the player settles that cell
        if any(saved_close(trade, position) for trade in saved_trades):
            continue
        included.extend(rows_from_close(capture_id, position))
        notes.append(
            f"Capture {number} (Balance History) shows a closed position whose orders are not in these pictures "
            f"({position.symbol}, {format_value(position.qty)} at {format_value(position.exit_price)}). Its two "
            "orders were added from it: check when the position was opened."
        )

    # Check 3 on values both passes agreed on: flag the cell before the player submits.
    # Cells that are already flagged get a harmless stand-in so only agreed values are judged.
    for row in included:
        def agreed(name: str, stand_in: Any, row: RowResult = row) -> Any:
            return stand_in if row.fields[name].flagged else row.fields[name].value

        closing = agreed("closing_time", None)
        problems = checks.sanity_violations(
            side=agreed("side", "buy"),
            qty=agreed("qty", Decimal(1)),
            prices={"fill_price": agreed("fill_price", Decimal(1))},
            closing_time=datetime.fromisoformat(closing) if closing else None,
            week_start=week.week_start, week_end=week.week_end,
        )
        for name in problems:
            if not row.fields[name].flagged:
                row.fields[name].flag("out_of_bounds")

    if unread:
        notes.append(
            f"{unread} capture(s) have not been read yet. Upload the same files again to finish; "
            "captures already read are cached."
        )
    elif captures and not history_seen and not closes and not plans:
        notes.append(
            "None of the pictures was recognised as the History tab or the Balance History, so there are no "
            "orders to confirm. A day with no trades can be saved like this."
        )
    if already_saved:
        notes.append(
            f"{fmt_count(already_saved, 'order')} in these captures {'was' if already_saved == 1 else 'were'} "
            "already saved on an earlier day of this week, so "
            f"{'it is' if already_saved == 1 else 'they are'} not shown again."
        )
    return Draft(
        rows=included,
        excluded=excluded,
        duplicates_merged=merged,
        equity=equity,
        notes=notes,
        captures=captures,
        unread=unread,
        show_pnl=any(r.fields["pnl"].flagged or r.fields["pnl"].value is not None for r in included),
        show_status=any(r.fields["status"].flagged for r in included),
        shown_when_read=frozenset(
            name for name in SHOWN_WHEN_READ
            if any(r.fields[name].flagged or r.fields[name].value is not None for r in included)
        ),
        already_saved=already_saved,
        earlier_days=submission.confirmed_batch if submission.confirmed_at is not None else 0,
        plans=plans,
        closes_matched=closes_matched,
    )


# ---------------------------------------------------------------------------
# The Balance History and charts
# ---------------------------------------------------------------------------

def closed_positions(entries: Sequence[dict[str, FieldResult]]) -> tuple[list[instruments.ClosedPosition], int]:
    """Closed positions in Balance History entries both readers agree on; and how many were doubtful.

    The Action text is long, so the two readers may wrap or punctuate it differently: what has to
    agree is what Python reads out of each (symbol, side, size, prices), plus the time and the P&L.
    Entries that are not a closed position (a commission, a deposit) are skipped.
    """
    found: list[instruments.ClosedPosition] = []
    doubtful = 0
    for entry in entries:
        action = entry["action"]
        texts = [action.value] if not action.flagged else list(action.candidates)
        texts = [text for text in texts if text]
        if not texts or all(instruments.closed_position(text, ZERO, datetime.min) is None for text in texts):
            continue  # not a closed position
        when, realized = entry["time"], entry["realized_pnl"]
        if when.flagged or realized.flagged or when.value is None or realized.value is None:
            doubtful += 1
            continue
        closed_at = datetime.fromisoformat(when.value)
        positions = [instruments.closed_position(text, realized.value, closed_at) for text in texts]
        shapes = {
            None if p is None else (p.symbol, p.direction, p.qty, p.exit_price, p.entry_price, p.point_value)
            for p in positions
        }
        if len(shapes) != 1 or None in shapes:
            doubtful += 1
            continue
        found.append(positions[0])
    return found, doubtful


def _near(a: Optional[datetime], b: Optional[datetime]) -> bool:
    return a is not None and b is not None and abs((a - b).total_seconds()) <= checks.DUPLICATE_WINDOW_SECONDS


def closes_position(row: RowResult, position: instruments.ClosedPosition, loose: bool = False) -> bool:
    """Is this order the one that closed the position? On agreed values; with `loose`, a doubtful
    cell may match on either reading (the order is the same one, its P&L is not taken from it)."""
    def readings(name: str) -> list[Any]:
        result = row.fields[name]
        if not result.flagged:
            return [result.value]
        return [result.value, *result.candidates] if loose else []
    closings = [datetime.fromisoformat(v) for v in readings("closing_time") if v]
    return (
        any(instruments.same_instrument(v or "", position.symbol) for v in readings("symbol"))
        and position.closing_side in readings("side") and position.qty in readings("qty")
        and position.exit_price in readings("fill_price")
        and any(_near(closing, position.closed_at) for closing in closings)
    )


def saved_close(trade: Any, position: instruments.ClosedPosition) -> bool:
    """A trade saved on an earlier day that closed this position: the Balance History lists it again."""
    return (
        instruments.same_instrument(trade.symbol, position.symbol) and trade.side == position.closing_side
        and Decimal(trade.qty) == position.qty and Decimal(trade.fill_price) == position.exit_price
        and _near(trade.closing_time, position.closed_at)
    )


def rows_from_close(capture_id: int, position: instruments.ClosedPosition) -> list[RowResult]:
    """The opening and closing orders of a position the Balance History shows and no History picture does.

    The close is printed in full. The opening price is the position's average; when it opened is not
    printed, so the close's time is proposed and flagged for the player to check.
    """
    def row(values: dict[str, Any], flags: dict[str, str]) -> RowResult:
        fields = {}
        for name in extraction.FIELDS:
            value = values.get(name)
            if name in flags:
                fields[name] = FieldResult(value, extraction.NEEDS_REVIEW, flags[name], [] if value is None else [value], 0.0)
            else:
                fields[name] = FieldResult(value, AGREED, None, [], 1.0)
        return RowResult(fields, [capture_id])

    closed_at = position.closed_at.isoformat(timespec="seconds")
    common = {"symbol": position.symbol, "qty": position.qty, "status": "filled"}
    opening = row(
        {**common, "side": position.opening_side, "fill_price": position.entry_price, "closing_time": closed_at},
        {"closing_time": "opening_time", **({"fill_price": "missing"} if position.entry_price is None else {})},
    )
    closing = row(
        {**common, "side": position.closing_side, "fill_price": position.exit_price, "closing_time": closed_at,
         "pnl": position.realized},
        {},
    )
    return [opening, closing]


@dataclass
class ChartPlan:
    """A position drawn on a chart picture, with its stop-loss and take-profit lines."""
    capture_id: int
    symbol: str
    timeframe: Optional[str]
    direction: int  # +1 long, -1 short
    qty: Decimal
    entry: Optional[Decimal]
    stop: Optional[Decimal]
    stop_money: Optional[Decimal]  # what the stop line's label says hitting it would cost
    target: Optional[Decimal]
    target_money: Optional[Decimal]
    open_pnl: Optional[Decimal]

    @property
    def side(self) -> str:
        return "long" if self.direction > 0 else "short"

    @property
    def closing_side(self) -> str:
        return "sell" if self.direction > 0 else "buy"

    @property
    def risk(self) -> Optional[Decimal]:
        """Money lost if the stop is hit: the label's amount, else entry to stop times size."""
        if self.stop is None:
            return None
        if self.stop_money is not None:
            return abs(self.stop_money)
        if self.entry is None:
            return None
        return abs(self.entry - self.stop) * self.qty * instruments.point_value(self.symbol)

    @property
    def reward(self) -> Optional[Decimal]:
        if self.target is None:
            return None
        if self.target_money is not None:
            return abs(self.target_money)
        if self.entry is None:
            return None
        return abs(self.target - self.entry) * self.qty * instruments.point_value(self.symbol)

    @property
    def reward_risk(self) -> Optional[Decimal]:
        if self.risk and self.reward is not None:
            return self.reward / self.risk
        return None


MAX_BALANCE = Decimal(10) ** 15  # the money columns hold 16 digits before the point
MAX_RISK_PCT = Decimal(2)  # the breakdown's own line: a loss above 2% of the account is called out
HUNDRED_PCT = Decimal(100)


PLAN_MONEY_TOLERANCE = Decimal("0.02")  # a line's printed amount against its arithmetic


def _plan_adds_up(plan: "ChartPlan") -> bool:
    """A chart is read from labels and price tags that sit close together, and both readers can
    make the same mistake (seen 2026-12-21: a short read as a long, its entry as the stop). The
    chart itself says what is right: the stop below a long's entry and above a short's, the target
    the other way, and the amount on each line equal to the distance times size times point value."""
    if plan.entry is None:
        return plan.stop is None and plan.target is None
    for level, sign in ((plan.stop, -1), (plan.target, 1)):
        if level is not None and (level - plan.entry) * plan.direction * sign <= 0:
            return False
    per_point = instruments.point_value(plan.symbol)
    for level, printed in ((plan.stop, plan.stop_money), (plan.target, plan.target_money)):
        if level is None or printed is None:
            continue
        expected = abs(level - plan.entry) * plan.qty * per_point
        if abs(abs(printed) - expected) > max(abs(printed), expected) * PLAN_MONEY_TOLERANCE:
            return False
    return True


def chart_plans(capture_id: int, chart: extraction.ChartResult) -> tuple[list[ChartPlan], int]:
    """Positions on a chart, from values both readers agreed on, kept only when the chart's own
    figures add up (see _plan_adds_up). Returns the plans and how many positions were left out."""
    symbol = chart.symbol.value if not chart.symbol.flagged else None
    if not symbol:
        return [], len(chart.positions)
    timeframe = chart.timeframe.value if not chart.timeframe.flagged else None
    plans, dropped = [], 0
    for position in chart.positions:
        def agreed(name: str, position: dict = position) -> Optional[Decimal]:
            result = position[name]
            return None if result.flagged else result.value
        qty = agreed("qty")
        if qty is None or qty == 0:
            dropped += 1
            continue
        entry, stop, target = agreed("entry_price"), agreed("stop_price"), agreed("target_price")
        open_pnl, stop_money, target_money = agreed("open_pnl"), agreed("stop_pnl"), agreed("target_pnl")
        # As read; then with the position line and the stop line the other way round, which the
        # phone app invites (both labels show the same size and an amount). The swap is taken only
        # when the stop's printed amount proves it.
        readings = [(entry, stop, stop_money, open_pnl, False), (stop, entry, open_pnl, stop_money, True)]
        found = None
        for at, stop_at, stop_amount, open_amount, swapped in readings:
            if swapped and (at is None or stop_at is None or stop_amount is None):
                continue
            plan = ChartPlan(
                capture_id, symbol, timeframe, _direction(at, stop_at, target, qty), abs(qty), at,
                stop_at, stop_amount, target, target_money, open_amount,
            )
            if _plan_adds_up(plan):
                found = plan
                break
        if found is None:
            dropped += 1
        else:
            plans.append(found)
    return plans, dropped


def _direction(entry: Optional[Decimal], stop: Optional[Decimal], target: Optional[Decimal], qty: Decimal) -> int:
    """Long or short from where the lines sit (a target above the entry, or a stop below it, is a
    long); the size's sign only when the chart has no line to tell. Readers drop that minus sign."""
    if entry is not None:
        if target is not None and target != entry:
            return 1 if target > entry else -1
        if stop is not None and stop != entry:
            return 1 if stop < entry else -1
    return 1 if qty > 0 else -1


def plan_checks(plan: ChartPlan, equity: Optional[Decimal]) -> list[tuple[str, str]]:
    """Plain statements about a plan on a chart: (level, text), level good | warn | info."""
    out: list[tuple[str, str]] = []
    if plan.stop is None:
        out.append(("warn", "No stop-loss line on the chart."))
    elif plan.risk is not None:
        if equity:
            share = plan.risk / equity * HUNDRED_PCT
            level = "warn" if share > MAX_RISK_PCT else "good"
            out.append((level, f"Risks {money_text(plan.risk)} if the stop is hit: {share.quantize(Decimal('0.1'))}% of the account."))
        else:
            out.append(("info", f"Risks {money_text(plan.risk)} if the stop is hit."))
    if plan.target is None:
        out.append(("info", "No take-profit line on the chart."))
    rr = plan.reward_risk
    if rr is not None:
        out.append(("good" if rr >= 1 else "warn", f"Reward to risk {rr.quantize(Decimal('0.01'))}."))
    return out


def chart_orders(submission: Submission, plans: Sequence[ChartPlan], day: date) -> list[UnfilledOrder]:
    """A chart's stop and target lines, kept like cancelled bracket orders: the breakdown reads them for
    the planned risk of a trip open that day. Status "chart" says where they came from; never scored."""
    start, end = datetime.combine(day, time.min), datetime.combine(day, time(23, 59, 59))
    kept: list[UnfilledOrder] = []
    for plan in plans:
        for kind, level in (("stop", plan.stop), ("limit", plan.target)):
            if level is None:
                continue
            if any(
                o.status == "chart" and o.symbol == plan.symbol and o.order_type == kind and o.placing_time == start
                and Decimal(o.stop_price if kind == "stop" else o.limit_price) == level
                for o in list(submission.unfilled_orders) + kept
            ):
                continue
            kept.append(UnfilledOrder(
                player_id=submission.player_id, week_id=submission.week_id, capture_id=plan.capture_id,
                symbol=plan.symbol, side=plan.closing_side, order_type=kind, qty=plan.qty,
                limit_price=level if kind == "limit" else None, stop_price=level if kind == "stop" else None,
                status="chart", placing_time=start, closing_time=end,
            ))
    return kept


def equity_status(draft: Draft, entered: Optional[Decimal]) -> tuple[str, str]:
    """How the equity typed for this day compares with the pictures.

    Every day's save can carry the account's equity; the week's return so far follows it.
    Returns (status, message). status: verified | differs | unreadable | unverified
    | pending (nothing entered: the week keeps the equity of its last saved day).
    """
    reading = draft.equity
    if entered is None:
        if reading is not None and not reading.flagged and reading.value is not None:
            return "pending", (
                f"Your picture shows {money_text(reading.value)}. Left empty, the week keeps the equity "
                "of its last saved day."
            )
        return "pending", (
            "The Equity your account shows now (at the top of the Account panel). Left empty, the week "
            "keeps the equity of its last saved day."
        )
    if reading is None:
        return "unverified", "No picture shows your equity, so this is not backed by one."
    if reading.flagged:
        seen = " / ".join(money_text(c) for c in reading.candidates) or "nothing readable"
        return "unreadable", f"The equity in your pictures could not be read reliably (readings: {seen})."
    if reading.value == entered:
        return "verified", f"Matches your picture ({money_text(reading.value)})."
    return "differs", f"Your picture shows {money_text(reading.value)}, but {money_text(entered)} was entered."


# ---------------------------------------------------------------------------
# Confirmation form: view model, parsing, evaluation, saving
# ---------------------------------------------------------------------------

def format_value(value: Any) -> str:
    """Text for an input box. Decimals are written out in full, never in exponent form."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    return str(value).replace("T", " ") if isinstance(value, str) and _looks_iso(value) else str(value)


def format_money(value: Decimal) -> str:
    """Two decimals when that loses nothing (100244.0000 -> 100244.00), else the full value."""
    cents = value.quantize(Decimal("0.01"))
    return format(cents if cents == value else value.normalize(), "f")


def money_text(value: Decimal) -> str:
    """format_money for reading rather than typing: 100,244.00."""
    exact = format_money(value)
    whole, _, fraction = exact.partition(".")
    sign = "-" if whole.startswith("-") else ""
    return f"{sign}{int(whole.lstrip('-')):,}" + (f".{fraction}" if fraction else "")


TITLE_FIELDS = ("side", "order_type", "status")  # stored lowercase, shown as TradingView prints them


def cell_text(name: str, value: Any) -> str:
    """Text for one confirmation cell. normalise() lowercases these again on the way back in."""
    text = format_value(value)
    return text.title() if name in TITLE_FIELDS else text


def _looks_iso(text: str) -> bool:
    return len(text) == 19 and text[4] == "-" and text[10] == "T"


@dataclass
class Cell:
    name: str  # form field name, e.g. "r3.qty"
    field: str
    value: str
    flagged: bool = False
    ok: bool = False
    reason: str = ""
    candidates: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def numeric(self) -> bool:
        return self.field in extraction.NUMERIC_FIELDS


@dataclass
class ConfirmRow:
    key: str
    cells: list[Cell]
    capture_no: Optional[int] = None
    capture_id: Optional[int] = None
    deleted: bool = False
    is_new: bool = False


@dataclass
class ConfirmView:
    fields: list[str]
    rows: list[ConfirmRow]
    equity: Cell
    equity_status: str
    flagged_total: int
    next_new_index: int

    def _flagged_cells(self) -> list[Cell]:
        cells = [cell for row in self.rows if not row.deleted for cell in row.cells if cell.flagged]
        return cells + ([self.equity] if self.equity.flagged else [])

    @property
    def to_check(self) -> list[dict[str, str]]:
        """The flagged cells not yet confirmed, in page order, each with a link to its cell. On a
        phone the table runs off the screen, so the page lists them under its title."""
        out = []
        for number, row in enumerate(self.rows, 1):
            if row.deleted:
                continue
            for cell in row.cells:
                if cell.flagged and not cell.ok:
                    out.append({"anchor": "cell-" + cell.name.replace(".", "-"),
                                "where": f"Order {number}, {FIELD_LABELS.get(cell.field, cell.field).lower()}",
                                "reason": cell.reason})
        if self.equity.flagged and not self.equity.ok:
            out.append({"anchor": "cell-end_equity", "where": "Equity now", "reason": self.equity.reason})
        return out

    @property
    def flag_summary(self) -> str:
        """The page's count of cells still to confirm. static/app.js writes the same sentence."""
        cells = self._flagged_cells()
        left = sum(1 for cell in cells if not cell.ok)
        if not cells:
            return "every cell read cleanly"
        if left:
            return f"{left} of {len(cells)} flagged {'cell' if len(cells) == 1 else 'cells'} to confirm"
        return f"all {len(cells)} flagged {'cell' if len(cells) == 1 else 'cells'} confirmed"


def _new_row_keys(form: Mapping[str, str]) -> list[str]:
    keys = {name.split(".", 1)[0] for name in form if name[:1] == "n" and "." in name}
    return sorted((k for k in keys if k[1:].isdigit()), key=lambda k: int(k[1:]))


def build_confirm_view(
    draft: Draft, submission: Submission, form: Optional[Mapping[str, str]] = None,
    errors: Optional[Mapping[str, str]] = None,
) -> ConfirmView:
    """Cells for the confirmation table. With `form`, the player's entries are kept."""
    errors = errors or {}
    capture_no = {c.id: n for n, c in enumerate(draft.captures, 1)}
    rows: list[ConfirmRow] = []
    flagged_total = 0
    for index, row in enumerate(draft.rows):
        key = f"r{index}"
        cells = []
        for name in draft.fields:
            result = row.fields[name]
            cell_name = f"{key}.{name}"
            reason = REASON_TEXT.get(result.reason or "", "")
            if result.reason == "disagree" and result.candidates:
                reason += ": " + " / ".join(cell_text(name, c) for c in result.candidates)
            cells.append(Cell(
                name=cell_name, field=name,
                value=form.get(cell_name, "") if form is not None else cell_text(name, result.value),
                flagged=result.flagged,
                ok=bool(form is not None and form.get(cell_name + ".ok")),
                reason=reason,
                # Offer readings to pick from only when there is a real choice to make.
                candidates=[cell_text(name, c) for c in result.candidates]
                if result.flagged and (result.value is None or len(result.candidates) > 1) else [],
                error=errors.get(cell_name, ""),
            ))
            flagged_total += result.flagged
        first = row.capture_ids[0] if row.capture_ids else None
        rows.append(ConfirmRow(
            key, cells, capture_no.get(first), first,
            deleted=bool(form is not None and form.get(f"{key}.delete")),
        ))
    new_keys = _new_row_keys(form) if form is not None else []
    for key in new_keys:
        cells = [
            Cell(f"{key}.{name}", name, form.get(f"{key}.{name}", ""), error=errors.get(f"{key}.{name}", ""))
            for name in draft.fields
        ]
        rows.append(ConfirmRow(key, cells, is_new=True, deleted=bool(form.get(f"{key}.delete"))))

    read = draft.equity.value if draft.equity is not None and not draft.equity.flagged else None
    typed = (submission.checks or {}).get("upload_equity") if submission.pending else None
    entered = Decimal(typed) if typed else read
    if form is not None:
        try:
            entered = extraction.parse_number(form.get("end_equity", ""))
        except extraction.Unparseable:
            pass
    status, message = equity_status(draft, entered)
    equity_flagged = status in ("differs", "unreadable")
    equity = Cell(
        name="end_equity", field="end_equity",
        value=form.get("end_equity", "") if form is not None else ("" if entered is None else format_money(entered)),
        flagged=equity_flagged,
        ok=bool(form is not None and form.get("end_equity.ok")),
        reason=message,
        candidates=[format_value(c) for c in draft.equity.candidates] if draft.equity and equity_flagged else [],
        error=errors.get("end_equity", ""),
    )
    flagged_total += equity_flagged
    next_new = max((int(k[1:]) for k in new_keys), default=-1) + 1
    return ConfirmView(draft.fields, rows, equity, status, flagged_total, next_new)


@dataclass
class FinalRow:
    key: str
    values: dict[str, Any]
    sources: dict[str, str]  # field -> "model" | "confirmed" | "human"
    capture_id: Optional[int]
    confidence: Optional[float]


@dataclass
class ParsedConfirmation:
    rows: list[FinalRow]
    end_equity: Optional[Decimal]
    errors: dict[str, str]  # cell name -> message
    not_filled: list[int] = field(default_factory=list)  # draft rows the player marked as not filled
    start_equity: Optional[Decimal] = None  # the starting balance, when the page offered it


def parse_confirmation(draft: Draft, form: Mapping[str, str], week: Week) -> ParsedConfirmation:
    """Turn the posted form into final rows, enforcing the confirmation rules server-side.

    A flagged cell must arrive with its ".ok" marker (the player confirmed or
    corrected it); the disabled submit button is a convenience, this is the rule.
    """
    errors: dict[str, str] = {}
    rows: list[FinalRow] = []
    not_filled: list[int] = []
    stored = [n for n in CONFIRM_FIELDS if n != "status"]

    def read(cell: str, name: str) -> Any:
        try:
            return extraction.normalise(name, form.get(cell, ""))
        except extraction.Unparseable:
            kind = "a number like 1234.50" if name in extraction.NUMERIC_FIELDS else "a date and time like 2026-01-31 14:05:00"
            errors[cell] = f"Enter {kind}."
            return None

    def finish(key: str, values: dict, sources: dict, capture_id: Optional[int], confidence: Optional[float]) -> None:
        for name in extraction.REQUIRED_FIELDS:
            if values.get(name) is None:
                errors.setdefault(f"{key}.{name}", "Required.")
        closing = values.get("closing_time")
        closing = datetime.fromisoformat(closing) if isinstance(closing, str) else None
        if not any(c.startswith(key + ".") for c in errors):
            problems = checks.sanity_violations(
                side=values["side"], qty=values["qty"], prices={"fill_price": values["fill_price"]},
                closing_time=closing, week_start=week.week_start, week_end=week.week_end,
            )
            for name, message in problems.items():
                errors.setdefault(f"{key}.{name}", message)
        values["closing_time"] = closing
        placed = values.get("placing_time")
        values["placing_time"] = datetime.fromisoformat(placed) if isinstance(placed, str) else None
        rows.append(FinalRow(key, values, sources, capture_id, confidence))

    for index, row in enumerate(draft.rows):
        key = f"r{index}"
        if form.get(f"{key}.delete"):
            continue
        if draft.show_status and row.fields["status"].flagged:
            cell = f"{key}.status"
            if not form.get(cell + ".ok"):
                errors[cell] = "Confirm or correct this cell."
            if (form.get(cell, "").strip().lower() or None) != "filled":
                if not form.get(cell, "").strip():
                    errors.setdefault(cell, "Type filled if the order was filled, or delete the row.")
                else:
                    not_filled.append(index)
                continue  # the player says this order was not filled
        values: dict[str, Any] = {}
        sources: dict[str, str] = {}
        for name in stored:
            result = row.fields[name]
            cell = f"{key}.{name}"
            if name not in draft.fields:  # hidden column: keep what the passes agreed on
                values[name], sources[name] = (None if result.flagged else result.value), "model"
                continue
            value = read(cell, name)
            values[name] = value
            if result.flagged:
                if not form.get(cell + ".ok"):
                    errors.setdefault(cell, "Confirm or correct this cell.")
                sources[name] = "confirmed" if result.value is not None and value == result.value else "human"
            else:
                sources[name] = "model" if value == result.value else "human"
        model_conf = [row.fields[n].confidence for n in stored if sources[n] != "human"]
        finish(key, values, sources, row.capture_ids[0] if row.capture_ids else None,
               min(model_conf) if model_conf else None)

    for key in _new_row_keys(form):
        if form.get(f"{key}.delete"):
            continue
        visible = [n for n in stored if n in draft.fields]
        if not any(form.get(f"{key}.{n}", "").strip() for n in visible):
            continue  # an untouched blank row
        values = {name: (read(f"{key}.{name}", name) if name in visible else None) for name in stored}
        finish(key, values, {name: "human" for name in stored}, None, None)

    # Empty is allowed: the week keeps the equity of its last day saved with one.
    end_equity = None
    typed = form.get("end_equity", "").strip()
    if typed:
        try:
            end_equity = extraction.parse_number(typed)
        except extraction.Unparseable:
            pass
        if end_equity is None or not ZERO < end_equity < MAX_BALANCE:
            errors["end_equity"] = "Enter your equity as a number greater than 0, or leave it empty."
            end_equity = None
        elif equity_status(draft, end_equity)[0] in ("differs", "unreadable") and not form.get("end_equity.ok"):
            errors["end_equity"] = "Confirm or correct your equity."
    start_equity = None
    if "start_equity" in form:
        try:
            start_equity = extraction.parse_number(form.get("start_equity", ""))
        except extraction.Unparseable:
            start_equity = None
        if start_equity is None or not ZERO < start_equity < MAX_BALANCE:
            errors["start_equity"] = "Enter your starting balance as a number greater than 0."
            start_equity = None
    return ParsedConfirmation(rows, end_equity, errors, not_filled, start_equity)


@dataclass
class Fill:
    """The minimal shape scoring needs; ORM Trade rows have the same attributes."""
    symbol: str
    side: str
    qty: Decimal
    fill_price: Decimal
    commission: Optional[Decimal]
    pnl: Optional[Decimal]
    closing_time: datetime
    flags: list = field(default_factory=list)


@dataclass
class Evaluation:
    start_equity: Decimal
    reconciliation: Optional[checks.Reconciliation]  # None until the week's equity is in
    closures: dict[str, scoring.Closure]  # row key -> what it closed
    pnl_checks: dict[str, checks.PnlCheck]  # row key -> check 1 result, where a P&L column exists
    open_positions: dict[str, Decimal]

    @property
    def mismatches(self) -> list[str]:
        return [key for key, check in self.pnl_checks.items() if not check.ok]

    @property
    def clean(self) -> bool:
        return (self.reconciliation is None or self.reconciliation.ok) and not self.mismatches


def needs_start_balance(db: Session, submission: Submission) -> bool:
    """Ask for the starting balance until the player has saved an equity: their return is measured
    from it, and accounts differ (one player's starts at 50,000, another's at 100,000). Once an
    equity is saved the start is fixed, so it cannot be moved to rewrite a return afterwards."""
    if submission.confirmed_at is not None and submission.end_equity is not None:
        return False
    other = db.scalar(
        select(Submission.id).join(Week, Week.id == Submission.week_id).where(
            Submission.player_id == submission.player_id, Submission.id != submission.id,
            Submission.confirmed_at.is_not(None), Submission.end_equity.is_not(None),
            Week.season_id == submission.week.season_id,
        ).limit(1)
    )
    return other is None


def worked_out_start(evaluation: "Evaluation", end_equity: Optional[Decimal]) -> Optional[Decimal]:
    """The starting balance that makes this day's trades add up to the equity now: equity less the
    closed P&L. None while a position is open (its open P&L moves the equity too)."""
    rec = evaluation.reconciliation
    if end_equity is None or rec is None or evaluation.open_positions:
        return None
    start = end_equity - rec.expected_change
    return start if start > 0 else None


def start_of_week_equity(db: Session, player: Player, week: Week) -> Decimal:
    """Previous confirmed end_equity in this season, else the player's start_equity."""
    previous = db.scalar(
        select(Submission).join(Week, Week.id == Submission.week_id)
        .where(
            Submission.player_id == player.id, Submission.confirmed_at.is_not(None),
            Submission.end_equity.is_not(None),
            Week.season_id == week.season_id, Week.week_start < week.week_start,
        ).order_by(Week.week_start.desc())
    )
    return Decimal(previous.end_equity) if previous else Decimal(player.start_equity)


def evaluate(
    db: Session, player: Player, week: Week, rows: Sequence[FinalRow], end_equity: Optional[Decimal],
    start_equity: Optional[Decimal] = None,
) -> Evaluation:
    """Run cross-checks 1 and 2 on the final rows (check 3 ran while parsing).

    Trades saved on earlier days of this week count as earlier fills, so a
    position opened on Monday is closed by Tuesday's sell. Without end equity
    there is nothing to reconcile yet.
    """
    earlier = list(db.scalars(
        select(Trade).join(Week, Week.id == Trade.week_id)
        .where(Trade.player_id == player.id, Week.season_id == week.season_id, Week.week_start <= week.week_start)
        .order_by(Trade.closing_time, Trade.id)
    ))
    fills: list[Any] = list(earlier)
    offset = len(fills)
    for row in rows:
        v = row.values
        fills.append(Fill(v["symbol"], v["side"], v["qty"], v["fill_price"], v["commission"], v["pnl"], v["closing_time"]))

    closures_by_position = scoring.pair_fifo(fills)
    closures: dict[str, scoring.Closure] = {}
    pnl_checks: dict[str, checks.PnlCheck] = {}
    for position, row in enumerate(rows, offset):
        closure = closures_by_position.get(position)
        if closure is None:
            continue
        closures[row.key] = closure
        if row.values["pnl"] is not None:
            check = checks.check_trade_pnl(
                closure.entry_price, row.values["fill_price"], closure.closed_qty,
                closure.direction, row.values["commission"], row.values["pnl"],
                instruments.point_value(row.values["symbol"]),
            )
            pnl_checks[row.key] = check
            if not check.ok:
                fills[position].flags.append("pnl_mismatch")

    stats = scoring.week_stats(fills, week.week_start, week.week_end)
    start = start_equity if start_equity is not None else start_of_week_equity(db, player, week)
    reconciliation = None
    if end_equity is not None:
        reconciliation = checks.reconcile(stats.closed_pnl, start, end_equity, stats.opening_commission)
    return Evaluation(start, reconciliation, closures, pnl_checks, scoring.open_positions(fills))


def _stamp(value: Any) -> Optional[datetime]:
    return datetime.fromisoformat(value) if isinstance(value, str) else None


def unfilled_orders(submission: Submission, draft: Draft, parsed: ParsedConfirmation) -> list[UnfilledOrder]:
    """Orders that were not filled, kept for the breakdown's stop and target levels.

    Only values both readings agreed on are kept: these rows are not put to the
    player for confirmation, so nothing doubtful is stored. A row without an
    agreed symbol and side cannot be matched to a position and is dropped.
    """
    kept: list[UnfilledOrder] = []
    for row in draft.excluded + [draft.rows[i] for i in parsed.not_filled]:
        value = row.accepted
        if not value("symbol") or value("side") not in ("buy", "sell"):
            continue
        if any(checks.matches_saved(row, saved) for saved in list(submission.unfilled_orders) + kept):
            continue
        kept.append(UnfilledOrder(
            player_id=submission.player_id, week_id=submission.week_id,
            capture_id=row.capture_ids[0] if row.capture_ids else None,
            symbol=value("symbol"), side=value("side"), order_type=value("order_type"), qty=value("qty"),
            limit_price=value("limit_price"), stop_price=value("stop_price"),
            take_profit=value("take_profit"), stop_loss=value("stop_loss"), status=value("status"),
            placing_time=_stamp(value("placing_time")), closing_time=_stamp(value("closing_time")),
            order_id=value("order_id"),
        ))
    return kept


def confirm_submission(
    db: Session, submission: Submission, draft: Draft, parsed: ParsedConfirmation, evaluation: Evaluation,
) -> None:
    """Add the confirmed rows to `trades` and record every check result.

    Trades confirmed on earlier days of the week stay; this upload's rows join
    them. An equity with this day's save becomes the week's equity so far (and the
    day's); left empty, the week keeps the equity of its last saved day.
    """
    previous = dict(submission.checks or {}) if submission.confirmed_at is not None else {}
    for row in parsed.rows:
        v = row.values
        closure = evaluation.closures.get(row.key)
        flags = ["pnl_mismatch"] if row.key in evaluation.mismatches else []
        submission.trades.append(Trade(
            player_id=submission.player_id, week_id=submission.week_id, capture_id=row.capture_id,
            symbol=v["symbol"], side=v["side"], order_type=v["order_type"], qty=v["qty"],
            entry_price=closure.entry_price if closure else None,
            exit_price=v["fill_price"] if closure else None,
            fill_price=v["fill_price"], commission=v["commission"], pnl=v["pnl"],
            closing_time=v["closing_time"], order_id=v["order_id"],
            stop_price=v.get("stop_price"), take_profit=v.get("take_profit"), stop_loss=v.get("stop_loss"),
            placing_time=v.get("placing_time"),
            confidence=row.confidence, needs_review=bool(flags),
            human_edited=any(source == "human" for source in row.sources.values()),
            field_sources=row.sources, flags=flags,
        ))
    submission.unfilled_orders.extend(unfilled_orders(submission, draft, parsed))
    status, message = equity_status(draft, parsed.end_equity)
    if parsed.start_equity is not None:
        submission.player.start_equity = parsed.start_equity
    if parsed.end_equity is not None:
        submission.end_equity = parsed.end_equity
    submission.confirmed_at = utcnow()
    submission.confirmed_batch = submission.latest_batch or 1
    records = list(db.scalars(select(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id,
        DayRecord.batch == submission.confirmed_batch,
    )))
    for record in records:
        record.confirmed_at = submission.confirmed_at
        if parsed.end_equity is not None:
            record.equity = parsed.end_equity
    if draft.plans:
        day = records[0].day if records else today()
        submission.unfilled_orders.extend(chart_orders(submission, draft.plans, day))
    rec = evaluation.reconciliation
    if rec is not None:
        submission.reconciled, submission.reconcile_gap = rec.ok, rec.gap
    elif submission.end_equity is None:
        submission.reconciled, submission.reconcile_gap = False, None
    # else: no equity with this day, so the week keeps the equity, and the check, of its last day with one
    days = list(previous.get("days", []))
    if not days and previous:  # a week confirmed before uploads came day by day
        days.append({"batch": 1, "at": None, "added": None})
    days.append({"batch": submission.confirmed_batch, "at": submission.confirmed_at.isoformat(), "added": len(parsed.rows)})
    checks_now = {
        "start_of_week_equity": str(evaluation.start_equity),
        "pnl_checks": {
            **previous.get("pnl_checks", {}),
            **{
                f"b{submission.confirmed_batch}.{key}": {"expected": str(c.expected), "shown": str(c.shown), "ok": c.ok}
                for key, c in evaluation.pnl_checks.items()
            },
        },
        "duplicates_merged": previous.get("duplicates_merged", 0) + draft.duplicates_merged + draft.already_saved,
        "orders_not_filled": previous.get("orders_not_filled", 0) + len(draft.excluded),
        "open_positions": {symbol: str(qty) for symbol, qty in evaluation.open_positions.items()},
        "equity": {"status": status, "message": message},
        "notes": draft.notes,
        "upload_warnings": (submission.checks or {}).get("upload_warnings", []),
        "days": days,
    }
    if rec is not None:
        checks_now["reconciliation"] = rec.as_dict()
    elif submission.end_equity is not None and "reconciliation" in previous:
        checks_now["reconciliation"] = previous["reconciliation"]
    submission.checks = checks_now
    db.commit()


# ---------------------------------------------------------------------------
# AI weekly review
# ---------------------------------------------------------------------------

def _round(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else str(value.quantize(Decimal("0.01")))


def review_payload(detail: WeekDetail) -> dict:
    players = []
    for pw in detail.players:
        stats = pw.stats
        players.append({
            "name": pw.player.name,
            "return_pct": _round(pw.ret.return_pct),
            "reconciled": bool(pw.submission and pw.submission.reconciled),
            "stats": {
                "trade_count": stats.trade_count,
                "closed_trades": stats.closed_count,
                "win_rate_pct": _round(stats.win_rate),
                "avg_win": _round(stats.avg_win),
                "avg_loss": _round(stats.avg_loss),
                "biggest_win": _round(stats.biggest_win),
                "biggest_loss": _round(stats.biggest_loss),
                "total_commission": _round(stats.total_commission),
                "most_traded_symbol": stats.most_traded_symbol,
            } if stats else None,
            "partial": sorted(stats.partial) if stats else [],
            "previous_return_pct": [_round(v) for v in pw.history[:-1] if v is not None][-3:],
        })
    return build_review_payload(f"Week {detail.number} ({detail.week.week_start} to {detail.week.week_end})", players)


def latest_review(db: Session, week: Week) -> Optional[Review]:
    return db.scalar(select(Review).where(Review.week_id == week.id).order_by(Review.id.desc()))


def review_blocked(db: Session, gemini: Optional[GeminiClient], detail: WeekDetail) -> str:
    """Why a review cannot be written right now, or an empty string."""
    if not detail.decided:
        return "Every player has to confirm this week first."
    if gemini is None or not gemini.ready:
        return "The server's Gemini settings are incomplete. The Status page shows what is missing."
    if calls_remaining(db) < 1:
        return f"Today's model budget is used up. It resets at {quota_reset()}."
    return ""


def generate_week_review(
    db: Session, gemini: Optional[GeminiClient], detail: WeekDetail, patient: bool = True,
) -> tuple[Optional[Review], str]:
    """Generate and store a review. Returns (review, problem); the page works either way."""
    problem = review_blocked(db, gemini, detail)
    if problem:
        return None, problem
    try:
        record_call(db)
        text = generate_review(gemini, review_payload(detail), patient=patient)
    except GeminiError as exc:
        message = str(exc).replace("at midnight Pacific time", f"at {quota_reset()}")
        if exc.kind == "network":
            message += " Google's model may be busy; try again in a few minutes."
        return None, message
    review = Review(week_id=detail.week.id, text=text, model=gemini.model)
    db.add(review)
    db.commit()
    return review, ""


# ---------------------------------------------------------------------------
# Days: the week, shown day by day
# ---------------------------------------------------------------------------
#
# The battle is weekly: a week's trades and equity make its return. Players send
# their pictures at the end of each trading day, and each upload is a batch of the
# week's submission. A day record names the day a batch covered (and the player's
# note), or marks a day with no trades. Monday to Friday are the days a player is
# expected to send something; Saturday and Sunday are shown, but never missing.

EXPECTED_WEEKDAYS = range(5)

DAY_STATE_LABELS = {
    "submitted": "Submitted",
    "updated": "Updated",
    "no_trades": "No trades",
    "reading": "Reading the pictures",
    "check": "Waiting for your check",
    "failed": "Reading failed",
    "open": "Not sent yet",
    "missing": "Missing",
    "missed": "Missed, closed",
    "upcoming": "Upcoming",
    "rest": "Weekend",
}
DAY_DONE = {"submitted", "updated", "no_trades"}
DAY_BUSY = {"reading", "check", "failed"}


@dataclass
class DayUpload:
    batch: int
    at: Optional[datetime]  # when the pictures arrived
    confirmed_at: Optional[datetime]
    captures: list[Capture]
    trades: int  # rows confirmed from this upload
    note: str
    inferred: bool  # an upload from before day records: its day is the day it arrived
    equity: Optional[Decimal] = None  # the equity saved with it, when there was one


@dataclass
class DayStatus:
    day: date
    state: str
    uploads: list[DayUpload]
    note: str  # the day's notes, newest last
    no_trades: Optional[DayRecord]
    pending_id: Optional[int]  # the submission whose upload for this day waits to be checked
    equity: Optional[Decimal] = None  # the last equity saved with this day
    change: Optional[Decimal] = None  # against the equity before it: the day before, or the week's start

    @property
    def label(self) -> str:
        return DAY_STATE_LABELS[self.state]

    @property
    def done(self) -> bool:
        return self.state in DAY_DONE

    @property
    def busy(self) -> bool:
        return self.state in DAY_BUSY

    @property
    def expected(self) -> bool:
        return self.day.weekday() in EXPECTED_WEEKDAYS

    @property
    def captures(self) -> list[Capture]:
        return [c for upload in self.uploads for c in upload.captures]

    @property
    def trades(self) -> int:
        return sum(upload.trades for upload in self.uploads)

    @property
    def last_at(self) -> Optional[datetime]:
        stamps = [u.confirmed_at or u.at for u in self.uploads if (u.confirmed_at or u.at) is not None]
        return max(stamps) if stamps else (self.no_trades.created_at if self.no_trades else None)


def week_days(week: Week) -> list[date]:
    return [week.week_start + timedelta(days=n) for n in range(7)]


def week_of_day(ctx: "Context", day: date) -> Optional[Week]:
    return next((w for w in ctx.weeks if w.week_start <= day <= w.week_end), None)


def _local_day(stamp: Optional[datetime]) -> Optional[date]:
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(app_tz()).date()


def upload_day(db: Session, submission: Submission, batch: int) -> Optional[date]:
    """The day an upload covers: its day record, or the day its pictures arrived."""
    record = db.scalar(select(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id,
        DayRecord.batch == batch,
    ))
    if record is not None:
        return record.day
    stamps = [c.uploaded_at for c in submission.captures if (c.batch or 1) == batch]
    return _local_day(min(stamps)) if stamps else None


def player_days(
    db: Session, player: Player, week: Week, submission: Optional[Submission], *,
    open_for_late: bool, now: Optional[datetime] = None,
) -> list[DayStatus]:
    """Each day of a week for one player, from what is stored.

    open_for_late: the week still takes uploads (this week, or last week while late
    uploads are open), so a past weekday with nothing is "missing", not "missed".
    """
    today_here = now.astimezone(app_tz()).date() if now is not None else today()
    records = list(db.scalars(select(DayRecord).where(
        DayRecord.player_id == player.id, DayRecord.week_id == week.id,
    ).order_by(DayRecord.created_at, DayRecord.id)))
    by_batch = {r.batch: r for r in records if r.batch is not None}
    uploads_by_day: dict[date, list[DayUpload]] = {}
    pending_day: Optional[date] = None
    if submission is not None:
        batches = sorted({c.batch or 1 for c in submission.captures})
        trades_by_capture: dict[int, int] = {}
        for trade in submission.trades:
            if trade.capture_id is not None:
                trades_by_capture[trade.capture_id] = trades_by_capture.get(trade.capture_id, 0) + 1
        for batch in batches:
            captures = [c for c in submission.captures if (c.batch or 1) == batch]
            record = by_batch.get(batch)
            arrived = min((c.uploaded_at for c in captures), default=None)
            day = record.day if record is not None else _local_day(arrived)
            if day is None:
                continue
            confirmed = batch <= (submission.confirmed_batch or 0)
            if not confirmed:
                pending_day = day
            uploads_by_day.setdefault(day, []).append(DayUpload(
                batch=batch, at=arrived,
                confirmed_at=(record.confirmed_at if record and record.confirmed_at else submission.confirmed_at)
                if confirmed else None,
                captures=[c for c in captures if c.kind == "image" or c.frame_index is None],
                trades=sum(trades_by_capture.get(c.id, 0) for c in captures) if confirmed else 0,
                note=record.note if record is not None else "",
                inferred=record is None,
                equity=Decimal(record.equity) if confirmed and record is not None and record.equity is not None else None,
            ))
    no_trades = {r.day: r for r in records if r.no_trades}
    reading = reading_progress(submission) if submission is not None and submission.pending else None
    days: list[DayStatus] = []
    for day in week_days(week):
        uploads = uploads_by_day.get(day, [])
        confirmed = [u for u in uploads if u.confirmed_at is not None]
        if day == pending_day and reading is not None:
            state = "failed" if reading.state in ("failed", "stalled") else "reading" if not reading.finished else "check"
        elif confirmed:
            state = "updated" if len(confirmed) > 1 else "submitted"
        elif day in no_trades:
            state = "no_trades"
        elif day > today_here:
            state = "upcoming"
        elif day == today_here:
            state = "open"
        elif day.weekday() not in EXPECTED_WEEKDAYS:
            state = "rest"
        else:
            state = "missing" if open_for_late else "missed"
        notes = [u.note for u in uploads if u.note]
        if day in no_trades and no_trades[day].note:
            notes.append(no_trades[day].note)
        days.append(DayStatus(
            day=day, state=state, uploads=uploads, note="\n".join(notes), no_trades=no_trades.get(day),
            pending_id=submission.id if submission is not None and day == pending_day and submission.pending else None,
            equity=next((u.equity for u in reversed(confirmed) if u.equity is not None), None),
        ))
    if any(d.equity is not None for d in days):
        before = start_of_week_equity(db, player, week)
        for status in days:
            if status.equity is not None:
                status.change = status.equity - before
                before = status.equity
    return days


def mark_no_trades(db: Session, player: Player, week: Week, day: date, note: str = "") -> DayRecord:
    """Record that a player had no trades on a day. Nothing is uploaded or scored."""
    submission = db.scalar(select(Submission).where(Submission.player_id == player.id, Submission.week_id == week.id))
    if submission is not None and any(upload_day(db, submission, b) == day
                                      for b in {c.batch or 1 for c in submission.captures}):
        raise SubmissionError(
            f"{day:%A} already has pictures, so it cannot be marked as a day without trades. Nothing was changed."
        )
    record = db.scalar(select(DayRecord).where(
        DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.day == day,
        DayRecord.no_trades.is_(True),
    ))
    if record is None:
        record = DayRecord(player_id=player.id, week_id=week.id, day=day, batch=None, note=note,
                           no_trades=True, confirmed_at=utcnow())
        db.add(record)
    else:
        record.note = note or record.note
    db.commit()
    return record


def clear_no_trades(db: Session, player: Player, week: Week, day: date) -> bool:
    removed = db.execute(sa_delete(DayRecord).where(
        DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.day == day,
        DayRecord.no_trades.is_(True),
    )).rowcount
    db.commit()
    return bool(removed)
