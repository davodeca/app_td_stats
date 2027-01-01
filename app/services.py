"""Orchestration between the pure modules, the database and storage.

Routes in main.py call these functions and render what they return. Nothing
here imports FastAPI, so the same functions can be driven from a script.
"""
from __future__ import annotations

import hashlib
import io
import re
import tempfile
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageOps
from sqlalchemy import delete as sa_delete, inspect as sa_inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from . import analysis, changes, checks, control, extraction, insight, instruments, keys, markets, memory, quality, scoring, trades, video, voting
from .config import Settings, get_settings
from .extraction import AGREED, FieldResult, RowResult
from .gemini import GeminiClient, GeminiError
from .models import (
    ApiUsage, Battle, Capture, DayRecord, Extraction, Insight, Participant, Player, Review, Season,
    StoredPicture, Submission, Trade, UnfilledOrder, Week, utcnow,
)
from .review import build_review_payload, generate_review
from .storage import Storage, StorageError

ZERO = Decimal(0)
# Gemini's daily quota resets at midnight Pacific time, so the counter does too.
QUOTA_TZ = ZoneInfo("America/Los_Angeles")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".webp", ".avif", ".gif", ".bmp", ".tif", ".tiff"}
UNNAMED_TYPES = ("", "application/octet-stream")  # a phone may send a picture without saying what it is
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
    "missing": "Required, but not found in the picture",
    "header_unverified": "Its column header was not visible",
    "unpaired_row": "Only one of the two readings saw this row",
    "duplicate_conflict": "Overlapping pictures show different values",
    "out_of_bounds": "Fails a sanity check",
    "size_hidden": "Not in the picture: swipe the Trade history table sideways and add that picture, or type it",
}
# Said beside a cell that needs no answer.
HINT_TEXT = {"opening_time": "Opening time not in the picture, so the time of the close stands here"}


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


def breakdown_open(week: Week, ctx: Optional["Context"] = None) -> bool:
    return now() >= breakdown_opens(week) or (ctx is not None and ctx.rules.app["breakdown"] == "always")


def latest_open_week(ctx: "Context") -> Week:
    """The newest week whose breakdown is open; the current week when none is yet."""
    return next((w for w in reversed(ctx.weeks) if breakdown_open(w, ctx)), ctx.current)


def week_close(week: Week) -> datetime:
    """The instant the week closes: end of Sunday in the app's timezone."""
    return datetime.combine(week.week_end + timedelta(days=1), time.min, tzinfo=app_tz())


@dataclass
class Context:
    battle: Battle
    season: Season
    players: list[Player]  # everyone who has been in the battle, in the order they were added
    weeks: list[Week]  # every week of the season the app shows, oldest first
    current: Week
    spans: dict[int, Participant] = field(default_factory=dict)  # player id -> when they joined and left
    rules: control.Rules = field(default_factory=control.Rules)  # what the admin decided about the app
    earlier: list[Week] = field(default_factory=list)  # weeks the admin put away: kept, on no page, still paired with
    starts: dict[int, Decimal] = field(default_factory=dict)  # player id -> the balance the shown weeks begin with

    @property
    def every(self) -> list[Week]:
        """The weeks put away too. For pairing positions and for deleting, never for showing."""
        return [*self.earlier, *self.weeks]

    @property
    def first(self) -> date:
        return self.weeks[0].week_start

    def number_on(self, day: date) -> int:
        return (day - self.first).days // 7 + 1

    def number(self, week: Week) -> int:
        """Week 1 is the first one the app shows."""
        return self.number_on(week.week_start)

    def start_of(self, player: Player) -> Decimal:
        return self.starts.get(player.id, Decimal(player.start_equity))

    def plays(self, player_id: int, week: Week) -> bool:
        """Whether this player takes part in this week (joined by then, not left yet)."""
        return self.plays_on(player_id, week.week_start)

    def plays_on(self, player_id: int, week_start: date) -> bool:
        """The same for a week that may not have begun yet: in the battle then, and not sitting it out."""
        span = self.spans.get(player_id)
        return (span is None or span.plays(week_start)) and not self.rules.sits_out(player_id, week_start)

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
    rules = control.rules(db)
    earlier = [w for w in weeks if not rules.shown(w.week_start) and w.week_start < current.week_start]
    return Context(season.battle, season, players, weeks[len(earlier):], current, spans, rules, earlier, _starts(db, rules, earlier, players))


def _starts(db: Session, rules: control.Rules, earlier: Sequence[Week], players: Sequence[Player]) -> dict[int, Decimal]:
    """What each player's account stood at when the weeks put away ended; the admin's own word comes first."""
    if not earlier:
        return {}
    last = {player_id: Decimal(equity) for player_id, equity in db.execute(
        select(Submission.player_id, Submission.end_equity).join(Week, Week.id == Submission.week_id)
        .where(Submission.week_id.in_([w.id for w in earlier]), Submission.confirmed_at.is_not(None), Submission.end_equity.is_not(None))
        .order_by(Week.week_start))}
    return last | {p.id: said for p in players if (said := rules.start(p.id)) is not None}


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
    book: Optional[voting.Book] = None  # which market counts in which week
    aside: dict[tuple[int, int], voting.Aside] = field(default_factory=dict)  # what is kept but not scored
    lacking: dict[tuple[int, int], str] = field(default_factory=dict)  # what a player still lacks to win a week

    def saved(self, player_id: int, week_id: int) -> Optional[Submission]:
        """The week's confirmed submission, finished or still collecting days."""
        key = (player_id, week_id)
        return self.confirmed.get(key) or self.partial.get(key)


def load_season(db: Session, ctx: Context, book: Optional[voting.Book] = None) -> SeasonData:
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
    start = {p.id: ctx.start_of(p) for p in ctx.players}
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
    book = book or voting.load(db, ctx.season)
    aside = set_aside(db, ctx, book)
    asides = {p.id: [aside[p.id, w.id].pnl if (p.id, w.id) in aside else scoring.ZERO for w in ctx.weeks] for p in ctx.players}
    void = [bool(ctx.rules.void(w.week_start)) for w in ctx.weeks]
    lacking = what_wins_lack(db, ctx, book)
    summary = scoring.season_summary(start, ends, plays, closed, asides, void, scoring.Decisions(
        named={i: named["player"] or None for i, w in enumerate(ctx.weeks) if (named := ctx.rules.winner(w.week_start)) is not None},
        points={p.id: [ctx.rules.points(w.week_start, p.id)[0] for w in ctx.weeks] for p in ctx.players} if ctx.rules.weeks["points"] else {},
        short=frozenset((pid, i) for i, w in enumerate(ctx.weeks) for pid in start if (pid, w.id) in lacking),
        without=frozenset(i for i, w in enumerate(ctx.weeks) if ctx.rules.needs(w.week_start)["missing"] == "rest" and not takes_days(ctx, w)),
        by_wins=ctx.rules.app["rank"] == "wins",
    ))
    return SeasonData(ctx, confirmed, drafts, summary, partial, book, aside, lacking)


def takes_days(ctx: Context, week: Week) -> bool:
    return any(w.id == week.id for w in submittable_weeks(ctx))


def what_wins_lack(db: Session, ctx: Context, book: voting.Book) -> dict[tuple[int, int], str]:
    """Who has not done what winning a week takes (the admin's rule), in words: "3 of 5 trades". (player_id, week_id)."""
    asked = {w.id: (w, need) for w in ctx.weeks if (need := ctx.rules.needs(w.week_start))["trades"] or need["days"]}
    if not asked:
        return {}
    done: dict[tuple[int, int], list[date]] = {}
    for trade in db.scalars(select(Trade).where(Trade.week_id.in_(asked))):
        counts = counter(book, asked[trade.week_id][0])
        if counts is None or counts(trade):
            done.setdefault((trade.player_id, trade.week_id), []).append(trade.closing_time.date())
    out: dict[tuple[int, int], str] = {}
    for week_id, (week, need) in asked.items():
        for player in ctx.roster(week):
            days = done.get((player.id, week_id), [])
            left = [f"{have} of {fmt_count(need[key], key[:-1])}" for key, have in (("trades", len(days)), ("days", len(set(days)))) if have < need[key]]
            if left:
                out[player.id, week_id] = " and ".join(left)
    return out


def set_aside(db: Session, ctx: Context, book: voting.Book) -> dict[tuple[int, int], voting.Aside]:
    """What each player traded outside the official market, for the weeks that have one."""
    weeks = [w for w in ctx.weeks if book.official(w.week_start) is not None]
    if not weeks:
        return {}
    fills: dict[int, list[Trade]] = {}
    for trade in db.scalars(select(Trade).where(Trade.week_id.in_([w.id for w in ctx.every if w.week_start <= weeks[-1].week_start]))
                            .order_by(Trade.closing_time, Trade.id)):
        fills.setdefault(trade.player_id, []).append(trade)
    out: dict[tuple[int, int], voting.Aside] = {}
    for player_id, rows in fills.items():
        for week in weeks:
            mine = [t for t in rows if t.week_id == week.id]
            if not any(book.standing(t.symbol, week.week_start) for t in mine):
                continue
            stats = scoring.week_stats(rows, week.week_start, week.week_end, counts=counter(book, week))
            out[player_id, week.id] = voting.Aside(stats.aside_pnl, stats.aside_count, voting.unsorted(book, mine, week.week_start))
    return out


def counter(book: Optional[voting.Book], week: Week) -> Optional[Callable[[Any], bool]]:
    """Whether a trade counts in this week, or None when every trade does."""
    if book is None or book.official(week.week_start) is None:
        return None
    return lambda fill: not book.standing(fill.symbol, week.week_start)


@dataclass
class TradeView:
    trade: Trade
    pnl: Optional[Decimal]
    capture_no: Optional[int]
    aside: str = ""  # why it does not count: voting.OUT | voting.UNSURE; empty when it does
    market: str = ""  # the market it is in, by name, when it does not count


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
    aside: Optional[voting.Aside] = None  # traded outside the week's market: kept, not scored
    lacks: str = ""  # what winning the week still takes of this player, as the admin set it: "3 of 5 trades"
    points_why: str = ""  # why the admin added points to the return, or took some (ret.points)

    @property
    def saved(self) -> Optional[Submission]:
        return self.submission or self.partial

    @property
    def counted(self) -> list[TradeView]:
        return [t for t in self.trades if not t.aside]

    @property
    def left_out(self) -> list[TradeView]:
        return [t for t in self.trades if t.aside]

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
    market: Optional[markets.Market] = None  # the one that counts this week; None: every market does
    void: str = ""  # why the admin said this week does not count
    named: str = ""  # why the admin said who won it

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
    earlier_ids = [w.id for w in (*ctx.earlier, *ctx.weeks[: index + 1])]
    winner_id = data.summary.winners[index]
    players: list[PlayerWeek] = []
    for player in ctx.roster(week):
        season = data.summary.players[player.id]
        sub = data.saved(player.id, week.id)
        stats, views = None, []
        if sub is not None:
            fills = player_fills(db, player.id, earlier_ids)
            stats = scoring.week_stats(fills, week.week_start, week.week_end, reconciled=sub.reconciled,
                                       counts=counter(data.book, week))
            capture_no = {c.id: n for n, c in enumerate([c for c in sub.captures if c.is_extractable], 1)}
            for position, trade in enumerate(fills):
                if trade.week_id == week.id:
                    aside = data.book.standing(trade.symbol, week.week_start) if data.book else ""
                    placed = data.book.get(data.book.place(trade.symbol, week.week_start).market) if aside else None
                    views.append(TradeView(trade, stats.trade_pnl.get(position), capture_no.get(trade.capture_id),
                                           aside, placed.name if placed else ""))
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
            aside=data.aside.get((player.id, week.id)),
            lacks=data.lacking.get((player.id, week.id), "") if not ctx.rules.void(week.week_start) else "",
            points_why=ctx.rules.points(week.week_start, player.id)[1],
        ))
    winner = next((p for p in ctx.players if p.id == winner_id), None)
    named = ctx.rules.winner(week.week_start) if not ctx.rules.void(week.week_start) else None
    margin = None
    if winner is not None and named is None:  # over the best of the others; with nobody else in, there is none
        others = [pw.ret.return_pct for pw in players if pw.player.id != winner.id and pw.ret.return_pct is not None]
        own = next((pw.ret.return_pct for pw in players if pw.player.id == winner.id), None)
        margin = own - max(others) if others and own is not None and own >= max(others) else None
    return WeekDetail(
        week=week,
        number=ctx.number(week),
        players=players,
        decided=data.summary.decided[index],
        winner=winner,
        margin=margin,
        is_current=week.id == ctx.current.id,
        is_closed=datetime.now(app_tz()) >= week_close(week),
        accepts_submissions=any(w.id == week.id for w in submittable_weeks(ctx)),
        market=data.book.official(week.week_start) if data.book else None,
        void=ctx.rules.void(week.week_start),
        named=named["reason"] if named else "",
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
        only = f", {self.detail.market.name} only" if self.detail.market else ""
        return f"Week {self.detail.number} ({self.start} to {self.end}{only})"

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
            base = ctx.start_of(player)
            ret = scoring.compounded(data.summary.players[player.id].chain[: index + 1]) if base else None
            reconciled = all(s.reconciled for s in subs if s.finished) if any(s.finished for s in subs) else None
        else:
            subs = [pw.saved] if pw.saved else []
            base = pw.ret.start_equity
            ret = pw.ret.return_pct
            reconciled = pw.submission.reconciled if pw.submission else None
        breakdown = None
        if subs:
            week_ids = [w.id for w in (*ctx.earlier, *upto)]
            breakdown = analysis.analyse(
                player_fills(db, player.id, week_ids), start, week.week_end, base, reconciled=reconciled,
                orders=player_orders(db, player.id, week_ids),
                counts=data.book.counts if data.book else None,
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
    if not breakdown_open(view.detail.week) and control.rules(db).app["breakdown"] != "always":
        return "The breakdown opens when the market closes on Friday."
    if not view.has_trips:
        return "There are no closed trips in this period yet."
    if gemini is None or not gemini.ready:
        return "The server's Gemini settings are incomplete. The Status page shows what is missing."
    if "gemini" in control.rules(db).app["readers_off"]:
        return GEMINI_OFF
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
    """The weeks the submit form offers, newest first: this week and, for late days, the ones before
    for as long as the admin allows (a week, unless changed; control.Rules.late).
    For one player, only the weeks they take part in."""
    at, last = now(), ctx.weeks[-2:-1]
    weeks = [w for w in reversed(ctx.weeks)
             if w.id == ctx.current.id or ctx.rules.late(w.week_start, week_close(w), at, w in last)]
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


def server_cap(provider: str, settings: Settings) -> int:
    return settings.gemini_daily_cap if provider == "gemini" else settings.groq_daily_cap


def daily_cap(db: Session, provider: str, settings: Settings) -> int:
    """Shared readings a day: the admin's number from the app, or the server's own setting; 0 while the reader is off."""
    app = control.rules(db).app
    return 0 if provider in app["readers_off"] else int(app["readings"].get(provider, server_cap(provider, settings)))


def calls_used(db: Session, provider: str = "gemini") -> int:
    row = db.get(ApiUsage, (quota_day(), provider))
    return row.calls if row else 0


def calls_remaining(db: Session, settings: Optional[Settings] = None, provider: str = "gemini") -> int:
    """Calls left today on the server's own key for this reader. Players' own keys are not counted."""
    settings = settings or get_settings()
    return max(0, daily_cap(db, provider, settings) - calls_used(db, provider))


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

READER_NAMES = control.READERS
GEMINI_OFF = "The admin has turned Gemini off for now."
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
    off = control.rules(db).app["readers_off"]
    readers = [Reader(c) for c in (gemini, groq) if c is not None and c.ready and c.provider not in off]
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
    """(name, calls left today, daily cap) for each of the server's readers that is set up and on."""
    off = control.rules(db).app["readers_off"]
    return [(READER_NAMES[p], calls_remaining(db, settings, p), daily_cap(db, p, settings)) for p in providers if p not in off]


def out_of_readers(db: Session, settings: Settings, readers: Sequence[Reader], stopped: dict[int, GeminiError]) -> GeminiError:
    """The error to show when no reader is left for a pass."""
    errors = list(stopped.values())
    if errors and all(e.kind == "quota_exhausted" for e in errors):
        used = ", ".join(f"{READER_NAMES[r.provider]} {calls_used(db, r.provider)} of {daily_cap(db, r.provider, settings)}"
                         for r in readers if r.shared)
        own = [r for r in readers if not r.shared]
        message = f"Today's shared readings are used up ({used} calls)." if used else "Every reader is used up for today."
        if own:
            message += " Your own key is used up too."
        else:
            message += " Add your own free Gemini or Groq key under Your keys to go on now."
        message += f" More at {quota_reset()}."
        return GeminiError("quota_exhausted", message)
    return errors[-1] if errors else GeminiError("not_configured", "No shared reader is on. Add your own free key under Your keys, or ask the admin.")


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
    filename: str = ""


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
            if quality.too_small(image.size):
                raise quality.QualityRejected(
                    f"{label} is only {image.width}x{image.height}px, too small for its figures to be read.",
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
        "video", sha256_hex(upload.data), upload.data, MIME_BY_EXT.get(suffix, "video/mp4"), None, None, label,
        filename=upload.filename,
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


def upload_settings(settings: Settings, rules: control.Rules) -> Settings:
    """The server's limits with the admin's own number of pictures in them, when there is one."""
    most = rules.app["pictures_max"]
    return replace(settings, max_images_per_submission=most) if most else settings


def is_recording(upload: Upload) -> bool:
    return Path(upload.filename).suffix.lower() in VIDEO_EXTS or upload.content_type.startswith("video/")


def prepare_uploads(uploads: Sequence[Upload], settings: Settings) -> tuple[list[Prepared], list[str]]:
    """Run every file through the quality gate.

    A file that cannot be used is left out and named in the warnings, which the check page shows; the
    others go ahead. Raises SubmissionError, listing every problem, only when nothing is left.
    """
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
        elif is_recording(upload):
            try:
                frames, notes = _prepare_video(upload, label, settings)
                prepared.extend(frames)
                warnings.extend(notes)
            except (video.VideoError, quality.QualityRejected) as exc:
                problems.append(f"{label}: {exc}" if isinstance(exc, video.VideoError) else str(exc))
        elif suffix in IMAGE_EXTS or upload.content_type.startswith("image/") or upload.content_type in UNNAMED_TYPES:
            try:
                checked = quality.check_image(upload.data, label)
                warnings.extend(checked.warnings)
                prepared.append(Prepared(
                    "image", sha256_hex(upload.data), checked.data, checked.mime_type, None, checked.image, label,
                    filename=upload.filename,
                ))
            except quality.QualityRejected as exc:
                problems.append(str(exc))
        else:
            problems.append(f"{label} is not a picture or a screen recording.")
    if not prepared:
        raise SubmissionError(problems)
    warnings = [f"Left out: {problem}" for problem in problems] + warnings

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
    """Earlier readings of the same file bytes, keyed by SHA-256 then pass number. Only those made
    with today's instruction: a picture an older one read badly is read again when it is sent again."""
    found: dict[str, dict[int, tuple[dict, str]]] = {}
    if not hashes:
        return found
    rows = db.execute(
        select(Capture.sha256, Extraction.pass_no, Extraction.raw_json, Extraction.model)
        .join(Extraction, Extraction.capture_id == Capture.id)
        .where(Capture.sha256.in_(hashes)).order_by(Extraction.id)
    )
    for sha, pass_no, raw, model in rows:
        if is_current(raw):
            found.setdefault(sha, {}).setdefault(pass_no, (raw, model))
    for sha, kept in memory.kept_readings(db, hashes).items():  # of pictures no upload holds any more
        for pass_no, (raw, model) in kept.items():
            if is_current(raw):
                found.setdefault(sha, {}).setdefault(pass_no, (raw, model))
    return found


def is_current(raw: Any) -> bool:
    return (isinstance(raw, dict) and raw.get(extraction.VERSION_KEY) == extraction.READER_VERSION
            and extraction.FAILED_KEY not in raw)


def outdated_captures(submission: Submission) -> list[Capture]:
    """Pictures waiting to be checked whose readings are from an older instruction, or failed: they
    are worth reading again. Offered as a button, since it uses the day's readings."""
    return [c for c in submission.pending_captures
            if c.is_extractable and c.extractions and not all(is_current(e.raw_json) for e in c.extractions)]


def forget_readings(db: Session, submission: Submission) -> int:
    """Drop the outdated readings of the upload waiting to be checked, so they are made again."""
    outdated = outdated_captures(submission)
    for capture in outdated:
        capture.extractions.clear()
    db.commit()
    return len(outdated)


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
    day: Optional[date] = None, day_note: str = "", by: Optional[Player] = None,
    guess_day: bool = False, save_when_clean: bool = False,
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
    confirmation are dropped. The pictures stay in the player's memory and the dropped
    trades in the change log (app/memory.py, app/changes.py).

    guess_day: the player left the day as it was offered, so the pictures may correct it.
    save_when_clean: save by itself once every figure was read twice the same and adds up.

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
    warnings += seen_before(db, storage, player, prepared)

    cache = cached_extractions(db, {p.sha256 for p in readable})
    needed = sum(2 - len(cache.get(sha, {})) for sha in {p.sha256 for p in readable})
    if needed:
        readers = readers_for(db, player.id, gemini, groq, settings)
        if not readers:
            raise SubmissionError(
                "The server's Gemini settings are incomplete (GEMINI_API_KEY and GEMINI_MODEL), "
                "so pictures cannot be read. Nothing was saved. The Status page shows what is missing."
            )
        remaining = shared_left(db, settings, readers)
        if needed > remaining and all(r.shared for r in readers):
            raise SubmissionError(
                f"Reading these pictures takes {needed} model calls and only {remaining} of today's shared "
                f"readings are left. Nothing was saved. Add your own free Gemini or Groq key on the Your keys "
                f"page to read them now, or try again after {quota_reset()}, or upload fewer images."
            )

    submission = db.scalar(
        select(Submission).where(Submission.player_id == player.id, Submission.week_id == week.id)
    )
    if submission is None:
        submission = Submission(
            player_id=player.id, week_id=week.id, end_equity=None, notes=notes,
            latest_batch=1, confirmed_batch=0,
        )
        db.add(submission)
    elif mode == "replace":
        changes.note_restart(db, submission, by)
        for capture in submission.captures:
            memory.set_aside(capture.picture, capture)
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
    # A picture already in the upload that is still waiting (the player pressed Send again, or added
    # to it) stays there once; with outdated readings, the new copy takes its place.
    waiting_too = {(c.sha256, c.frame_index): c for c in submission.captures if (c.batch or 1) == batch}
    outdated = {id(c) for c in outdated_captures(submission)}
    for item in list(prepared):
        held = waiting_too.get((item.sha256, item.frame_index))
        if held is not None and id(held) not in outdated:
            prepared.remove(item)
        elif held is not None:
            submission.captures.remove(held)
    readable = [p for p in prepared if p.image is not None]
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

    recording: Optional[StoredPicture] = None
    try:
        for item in prepared:
            frame = "" if item.frame_index is None else f"_f{item.frame_index:04d}"
            key = f"sub{submission.id}/{item.sha256[:24]}{frame}{EXT_BY_MIME[item.mime_type]}"
            storage.put(key, item.data, item.mime_type)
            item.capture = Capture(
                kind=item.kind, stored_path=key, sha256=item.sha256, frame_index=item.frame_index, batch=batch,
            )
            picture = memory.remember(db, player.id, item, key, day, recording if item.frame_index is not None else None)
            if item.kind == "video" and item.frame_index is None:
                recording = picture
            item.capture.picture = picture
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
    typed = str(end_equity) if end_equity is not None else (
        (submission.checks or {}).get("upload_equity") if mode == "add" else None)
    submission.checks = {
        **kept_checks,
        "upload_warnings": warnings,
        "reading": _reading_state("running" if needed else "done"),
        **({"upload_equity": typed} if typed and submission.pending else {}),
        **({"guess_day": True} if guess_day and day is not None else {}),
        **({"save_when_clean": True} if save_when_clean else {}),
    }
    db.commit()
    memory.learn(db, submission)
    return submission


def seen_before(db: Session, storage: Storage, player: Player, prepared: Sequence[Prepared]) -> list[str]:
    """What to say about files this player sent before: the same bytes, or the same screenshot re-saved."""
    notes: list[str] = []
    whole = [p for p in prepared if p.frame_index is None]
    known = memory.find(db, player.id, [p.sha256 for p in whole])
    for item in whole:
        picture, how = known.get(item.sha256), "was sent before"
        if picture is None and item.kind == "image":
            picture, how = memory.look_alike(db, storage, player.id, item.image, item.sha256), "looks like a picture sent before"
        if picture is None:
            continue
        found = memory.items(db, [picture])[0]
        if found.state == "saved":
            notes.append(f"{item.label} {how}. {memory.said_about(found, today())}")
    return notes


def clear_week(db: Session, submission: Submission, by: Optional[Player]) -> int:
    """Take one player's week out, as if nothing had been sent. Every saved order is written to the
    log first and the pictures go back to the player's library with their readings. How many orders went."""
    changes.note_restart(db, submission, by)
    count = len(submission.trades)
    for capture in submission.captures:
        memory.set_aside(capture.picture, capture)
    db.execute(sa_delete(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id))
    db.delete(submission)
    db.commit()
    return count


def clear_day(db: Session, player: Player, week: Week, day: date, by: Player) -> int:
    """Take one saved day out of a week, as if it had not been sent. Each of its orders is written to the
    log first, and its pictures go back to the player's library. How many orders went."""
    from . import edits  # here, not on top: it imports this module

    submission = db.scalar(select(Submission).where(Submission.player_id == player.id, Submission.week_id == week.id))
    status = next((d for d in player_days(db, player, week, submission, open_for_late=True) if d.day == day), None)
    gone = {u.batch for u in status.uploads if u.confirmed_at is not None} if status is not None else set()
    if status is not None and not gone and status.no_trades is not None:
        clear_no_trades(db, player, week, day)
        return 0
    if submission is None or not gone:
        raise SubmissionError("There is nothing saved on that day.")
    if submission.pending:
        raise SubmissionError("An upload of theirs waits to be checked. Save or discard it first.")
    left = [c for c in submission.captures if (c.batch or 1) not in gone]
    if not left and not any(t.capture_id is None and t.closing_time.date() != day for t in submission.trades):
        return clear_week(db, submission, by)
    dropped = {c.id for c in submission.captures if (c.batch or 1) in gone}
    orders = [t for t in submission.trades if t.capture_id in dropped or t.capture_id is None and t.closing_time.date() == day]
    for trade in orders:
        before = changes.values_of(trade) | {"capture_id": None}  # its picture leaves the week with it
        changes.note(db, player_id=player.id, week_id=week.id, trade_id=trade.id, kind="removed", by=by,
                     label=changes.label_of(before), before=before)
        submission.trades.remove(trade)
    for capture in [c for c in submission.captures if c.id in dropped]:
        memory.set_aside(capture.picture, capture)
        submission.captures.remove(capture)
    db.execute(sa_delete(DayRecord).where(DayRecord.player_id == player.id, DayRecord.week_id == week.id, DayRecord.batch.in_(gone)))
    db.flush()
    last = edits._last_equity_day(db, submission)
    submission.end_equity = last.equity if last is not None else None
    edits.recheck(db, player.id, week)
    db.commit()
    return len(orders)


def discard_pending(db: Session, storage: Storage, submission: Submission) -> bool:
    """Take the upload waiting to be confirmed out of the week; earlier confirmed days stay.

    Its pictures are set aside, not deleted: they stay in the player's memory with their readings.
    Returns True when the week still has a submission (earlier days), False when
    nothing was ever confirmed and the whole submission went with the upload.
    """
    db.execute(sa_delete(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id,
        DayRecord.batch > (submission.confirmed_batch or 0),
    ))
    for capture in submission.pending_captures:
        memory.set_aside(capture.picture, capture)
    if submission.confirmed_at is None:
        db.delete(submission)
        still_there = False
    else:
        for capture in submission.pending_captures:
            submission.captures.remove(capture)
        submission.latest_batch = submission.confirmed_batch
        checks = dict(submission.checks or {})
        checks.pop("reading", None)
        for name in ("upload_equity", "guess_day", "save_when_clean"):
            checks.pop(name, None)
        checks["upload_warnings"] = []
        submission.checks = checks
        still_there = True
    db.commit()
    return still_there


# ---------------------------------------------------------------------------
# Reading: the two model passes per capture, run in the background
# ---------------------------------------------------------------------------

READING_STALE_SECONDS = 240  # no sign of life for this long means the job died


def _reading_state(state: str, error: str = "", note: str = "") -> dict:
    return {"state": state, "error": error, "note": note, "updated_at": utcnow().isoformat()}


def set_reading(db: Session, submission: Submission, state: str, error: str = "", note: str = "") -> None:
    """Record how the reading job is doing. Also serves as its heartbeat."""
    if sa_inspect(submission).persistent:
        db.flush()
        db.refresh(submission, ["checks"])  # an upload may have added its own notes since the job started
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
        error = "Some pictures have not been read yet."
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

    A picture that every reader answers with nonsense is marked as not read and the
    others go on: one odd picture must not keep a whole day from being saved.
    """
    settings = settings or get_settings()
    submission = db.get(Submission, submission_id)
    if submission is None:
        return ReadingProgress("failed", 0, 0, "That submission no longer exists.")
    def still_missing() -> list[tuple[Capture, int]]:
        return [
            (capture, pass_no) for capture in submission.pending_captures if capture.is_extractable
            for pass_no in (1, 2) if pass_no not in {e.pass_no for e in capture.extractions}
        ]

    missing = still_missing()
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
        while missing:
            capture, pass_no = missing.pop(0)
            nonsense = ""  # what the last reader that did answer said, when it was not usable
            hit = cached_extractions(db, {capture.sha256}).get(capture.sha256, {}).get(pass_no)
            queue = [] if hit else reader_order(readers, pass_no)
            asked_again: set[int] = set()
            while queue:
                reader = queue.pop(0)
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
                except GeminiError as exc:  # the next reader takes over
                    if exc.kind == "bad_response":
                        nonsense = str(exc)  # about this picture, so the reader still reads the others
                        if id(reader) not in asked_again:
                            asked_again.add(id(reader))
                            queue.append(reader)
                    else:
                        stopped[id(reader)] = exc
                    if not reader.shared:
                        keys.note_use(db, reader.own_key_id, str(exc))
                    continue
                if not reader.shared:
                    keys.note_use(db, reader.own_key_id)
                hit = (extraction.stamped(raw), reader.client.model)
                break
            if hit is None and nonsense:
                hit = (extraction.failed_reading(nonsense), "none")
            if hit is None:
                raise out_of_readers(db, settings, readers, stopped)
            capture.extractions.append(Extraction(pass_no=pass_no, raw_json=hit[0], model=hit[1]))
            set_reading(db, submission, "running")  # commits the pass and refreshes the heartbeat
            if not missing:  # pictures added to the upload while this ran are read too
                db.refresh(submission, ["captures", "latest_batch", "confirmed_batch"])
                missing = still_missing()
    except (GeminiError, StorageError) as exc:
        db.rollback()
        advice = {
            "rate_limited": "Wait a minute, then press the button to read the rest.",
            "network": "Wait a minute, then press the button to read the rest.",
            "quota_exhausted": "The button reads the rest.",
            "model_not_found": "Fix GEMINI_MODEL on the server (the Status page lists valid names), then try again.",
            "not_configured": "Finish the server's Gemini settings, then try again.",
        }.get(getattr(exc, "kind", ""), "Press the button to try again.")
        message = str(exc).replace("at midnight Pacific time", f"at {quota_reset()}")
        set_reading(db, submission, "failed", f"{message} {advice} What was read is kept.")
    except Exception as exc:  # never leave the page saying "reading" after a crash
        db.rollback()
        set_reading(db, submission, "failed", f"Reading stopped unexpectedly ({type(exc).__name__}). Press the button to try again.")
        raise
    else:
        set_reading(db, submission, "done")
    memory.learn(db, submission)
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
    asks: list[str] = field(default_factory=list)  # the notes that want something from the player
    account: Optional[str] = None  # the paper account the orders and the equity come from
    accounts: list[str] = field(default_factory=list)  # every account seen, when there is more than one
    account_fixed: bool = False  # a saved day already says which account plays

    @property
    def about(self) -> list[str]:
        """The other notes: what was read from each picture and what was left out."""
        return [note for note in self.notes if note not in self.asks]

    @property
    def fields(self) -> list[str]:
        hidden = {name for name in SHOWN_WHEN_READ if name not in self.shown_when_read}
        if not self.show_pnl:
            hidden.add("pnl")
        if not self.show_status:
            hidden.add("status")
        return [name for name in CONFIRM_FIELDS if name not in hidden]


@dataclass
class Picture:
    """One capture as both readers saw it."""
    number: int  # as the page counts them
    capture: Capture
    result: extraction.ImageResult
    once: bool = False  # only one reader could answer for it
    account: Optional[str] = None  # key of the paper account it shows, see account_key()


def account_key(name: Optional[str]) -> Optional[str]:
    return "".join((name or "").casefold().split()) or None


def known_account(submission: Submission, week: Week) -> Optional[str]:
    """The paper account this player's saved days of the season came from. The return is measured on
    one account: a second one with a better week cannot take its place."""
    if submission.confirmed_at is not None and (submission.checks or {}).get("account"):
        return submission.checks["account"]
    db = object_session(submission)
    if db is None:
        return None
    for saved in db.scalars(
        select(Submission.checks).join(Week, Week.id == Submission.week_id).where(
            Submission.player_id == submission.player_id, Submission.id != submission.id,
            Submission.confirmed_at.is_not(None), Week.season_id == week.season_id,
        ).order_by(Week.week_start.desc())
    ):
        if (saved or {}).get("account"):
            return saved["account"]
    return None


def _in_week(when: Any, week: Week) -> bool:
    when = datetime.fromisoformat(when) if isinstance(when, str) else when
    return when is not None and week.week_start <= when.date() <= week.week_end


def _pieces(pictures: Sequence[Picture]) -> list[trades.ClosedTrade]:
    return [piece for p in pictures for piece in trades.pieces_of(p.number, p.capture.id, p.result.trade_rows)]


def _order_rows(result: extraction.ImageResult) -> list[RowResult]:
    """The orders of a History picture. A trade of the Trade history is not an order, wherever a
    reader put it."""
    if result.screen_type in ("balance_history", "chart", "trade_history"):
        return []
    if not result.trade_rows:
        return result.rows
    return [r for r in result.rows if r.value("side") not in ("long", "short")]


def _dated_twice(pictures: Sequence[Picture]) -> dict[str, tuple[datetime, datetime]]:
    """Orders the pictures date twice. An order is filled once, so one of the pictures is not what
    the account shows, and nothing says which."""
    dated = trades.leg_times(_pieces(pictures))
    for picture in pictures:
        for row in _order_rows(picture.result):
            order_id, closing = row.accepted("order_id"), row.accepted("closing_time")
            if order_id and closing:
                dated.append((order_id, datetime.fromisoformat(closing)))
    return trades.clashing_orders(dated)


def _activity(pictures: Sequence[Picture], week: Week, clashes: Mapping[str, Any]) -> int:
    """How many orders and closed positions of this week these pictures show."""
    count = 0
    for picture in pictures:
        count += sum(
            _in_week(row.accepted("closing_time"), week) and row.accepted("status") in (None, "filled")
            and row.accepted("order_id") not in clashes
            for row in _order_rows(picture.result)
        )
        count += sum(_in_week(c.closed_at, week) for c in closed_positions(picture.result.balance_rows)[0])
    found, _ = trades.combine(_pieces(pictures))
    return count + sum(_in_week(t.time("exit_time"), week) and not _clashes(t, clashes) for t in found)


def _clashes(trade: trades.ClosedTrade, clashes: Mapping[str, Any]) -> bool:
    return any(trade.value(f"{leg}_order_id") in clashes for leg in trades.LEGS)


def choose_account(
    pictures: Sequence[Picture], week: Week, clashes: Mapping[str, Any], known: Optional[str], asked: Optional[str],
) -> tuple[Optional[str], dict[str, str]]:
    """Which paper account counts, when the pictures show more than one: the one the saved days came
    from, else the one the player picked, else the one that traded this week. Returns its key and
    every account seen (key -> name as printed)."""
    names: dict[str, str] = {}
    equity_of: dict[Any, set[str]] = {}
    for picture in pictures:
        picture.account = account_key(picture.result.account_name)
        if picture.account:
            names.setdefault(picture.account, picture.result.account_name)
            equity = picture.result.account.get("equity")
            if equity is not None and not equity.flagged and equity.value is not None:
                equity_of.setdefault(equity.value, set()).add(picture.account)
    for picture in pictures:  # a picture without a readable name, but with the same equity
        equity = picture.result.account.get("equity")
        owners = equity_of.get(equity.value, set()) if equity is not None and not equity.flagged else set()
        if picture.account is None and len(owners) == 1:
            picture.account = next(iter(owners))
    if len(names) < 2:
        return next(iter(names), None), names
    for wanted in (account_key(known), account_key(asked)):
        if wanted in names:
            return wanted, names
    active = {key: _activity([p for p in pictures if p.account == key], week, clashes) for key in names}
    return max(names, key=lambda key: active[key]), names  # the first one seen when none traded this week


def build_draft(submission: Submission, week: Week, account: Optional[str] = None) -> Draft:
    """Deterministic: recomputed from the stored extractions on every request.

    Only the upload waiting to be confirmed is read here. Orders an earlier day
    of the week already confirmed are left out: a later History tab still lists
    them, and they are saved already. `account` is the paper account the player
    picked, when the pictures show several and no saved day settles it.
    """
    captures = [c for c in submission.pending_captures if c.is_extractable]
    rows: list[RowResult] = []
    notes: list[str] = []
    asks: list[str] = []
    histories: list[tuple[int, int, extraction.ImageResult, list[RowResult]]] = []
    plans: list[ChartPlan] = []
    closes: list[tuple[int, int, instruments.ClosedPosition]] = []  # (capture number, capture id, position)
    equities: list[FieldResult] = []
    balances: list[tuple[datetime, Decimal]] = []  # (when, the balance after it), from the Balance History
    foreign: list[int] = []  # pictures with nothing of TradingView's on them
    unread = history_seen = balance_seen = 0

    def ask(note: str) -> None:
        notes.append(note)
        asks.append(note)

    pictures: list[Picture] = []
    for number, capture in enumerate(captures, 1):
        passes = {e.pass_no: e.raw_json if isinstance(e.raw_json, dict) else {} for e in capture.extractions}
        if 1 not in passes or 2 not in passes:
            unread += 1
            continue
        failed = [p for p in (1, 2) if extraction.FAILED_KEY in passes[p]]
        if len(failed) == 2:
            ask(
                f"Picture {number} could not be read, so nothing was taken from it. Add its orders by hand "
                "below, or send a new screenshot of it."
            )
            continue
        if failed:  # read once: nothing to compare with, so every value goes to the player
            whole = passes[3 - failed[0]]
            passes[failed[0]] = {"screen_type": whole.get("screen_type"), "headers_seen": whole.get("headers_seen")}
            ask(f"Picture {number} could only be read once, so check every cell from it.")
        result = extraction.compare_passes(passes[1], passes[2])
        if failed:
            result.notes.clear()
        pictures.append(Picture(number, capture, result, bool(failed)))

    clashes = _dated_twice(pictures)
    known = known_account(submission, week)
    used, names = choose_account(pictures, week, clashes, known, account)
    fixed = bool(known) and account_key(known) in names
    if known and names and not fixed:
        ask(
            f"Your saved days come from the account {known}, and these pictures show {' and '.join(names.values())}. "
            "Your return is measured on one account: check that these are the right pictures."
        )
    if len(names) > 1:
        pictures = [p for p in pictures if p.account in (None, used)]
        if fixed:
            left = [name for key, name in names.items() if key != used]
            notes.append(f"The pictures of {' and '.join(left)} were left out: your saved days come from {names[used]}.")
        clashes = _dated_twice(pictures)
    if clashes:
        order_id, (one, two) = next(iter(clashes.items()))
        more = f", and {fmt_count(len(clashes) - 1, 'other order')} the same way" if len(clashes) > 1 else ""
        ask(
            f"Order {order_id} is dated {one:%d %b %H:%M} in one place and {two:%d %b %H:%M} in another{more}. An order "
            f"is filled once, so one of these pictures is not what the account shows. "
            f"{'It was' if len(clashes) == 1 else 'They were'} left out: send the original screenshots."
        )

    saved_trades = list(submission.trades)
    read_closes = {p.number: closed_positions(p.result.balance_rows) for p in pictures}
    whole = [position for found, _ in read_closes.values() for position in found]
    fees = [fee for p in pictures for fee in commission_fees(p.result.balance_rows)]
    for picture in pictures:
        number, capture, result = picture.number, picture.capture, picture.result
        notes.extend(f"Picture {number}: {note}" for note in result.notes)
        # Equity is read wherever it is printed: the phone shows it above every tab of the panel.
        reading = result.account.get("equity")
        if reading is not None and (reading.value is not None or reading.candidates):
            equities.append(reading)
        if result.balance_rows or result.screen_type == "balance_history":
            found, unsure = read_closes[number]
            open_ends = [entry for entry in unsure if _still_missing(entry, whole, saved_trades, week)]
            cut_off = sum(_cut_close(entry) for entry in open_ends)
            doubtful = len(open_ends) - cut_off
            balances.extend(balances_after(result.balance_rows))
            balance_seen += 1
            here = [p for p in found if week.week_start <= p.closed_at.date() <= week.week_end]
            for position in here:
                fee = next((f for f in fees if f.is_for_close(position)), None)
                closes.append((number, capture.id, replace(position, commission=fee.amount) if fee else position))
            if cut_off:
                ask(
                    f"Picture {number} (Balance History) cuts a closed position off at the edge. Add a picture that "
                    "shows the whole of it."
                )
            if doubtful:
                ask(
                    f"Picture {number} (Balance History): {fmt_count(doubtful, 'closed position')} could not be "
                    f"read the same way twice and {'was' if doubtful == 1 else 'were'} left out. Add the History "
                    "tab for those orders."
                )
            if not here and not unsure:
                notes.append(
                    f"Picture {number} is the Balance History tab, but no closed position "
                    f"{'of this week ' if found else ''}shows in it."
                )
        if result.chart is not None or result.screen_type == "chart":
            found, dropped = chart_plans(capture.id, result.chart) if result.chart is not None else ([], 0)
            plans.extend(found)
            if dropped:
                notes.append(
                    f"Picture {number} is a chart, but its position could not be read so that its figures add up "
                    "(entry, stop, target and the amounts on their lines), so it was left out rather than "
                    "guessed. The day saves without it."
                )
            elif not found and result.screen_type == "chart":
                notes.append(f"Picture {number} is a chart with no open position on it. It is kept with the day.")
        orders = _order_rows(result)
        if result.screen_type == "other" and not orders and not result.trade_rows:
            if reading is not None and reading.value is not None:
                notes.append(f"Only your equity was taken from picture {number}: it shows none of the history tabs.")
            else:
                foreign.append(number)
        if result.trade_rows or result.screen_type == "trade_history":
            history_seen += 1
        if orders:
            history_seen += 1
            commission_printed = "commission" in extraction.fields_backed_by_headers(result.headers_seen)
            for row in orders:
                row.capture_ids = [capture.id]
                commission = row.fields["commission"]
                if commission_printed and not commission.flagged and commission.value is None:
                    # An empty cell under a printed Commission header means none was charged.
                    row.fields["commission"] = FieldResult(ZERO, AGREED, None, [], commission.confidence)
            rows.extend(orders)
            histories.append((number, capture.id, result, orders))
    if foreign:
        notes.append(
            f"Nothing was read from picture{'' if len(foreign) == 1 else 's'} {_and(foreign)}: "
            f"{'it does' if len(foreign) == 1 else 'they do'} not look like TradingView's history tabs, its "
            "Account Summary or a chart."
        )

    # A table cut off at an edge only matters when no other capture continues it:
    # overlapping scroll screenshots are cut off by design.
    for number, capture_id, result, orders in histories:
        others = [row for row in rows if row.capture_ids != [capture_id]]
        uncovered = [
            edge for edge, is_cut, row in (
                ("top", result.cut_off_top, orders[0]), ("bottom", result.cut_off_bottom, orders[-1]),
            ) if is_cut and not any(checks.same_order(row, other) for other in others)
        ]
        if uncovered:
            # A phone list ends at the screen's edge too, so this is a question, not an alarm: the
            # day's equity check says whether anything is really missing.
            notes.append(
                f"Picture {number} reaches the {' and '.join(uncovered)} edge of the screen with no other picture "
                "past it. If the list goes on there with orders from this day, add a screenshot that overlaps."
            )

    rows, merged = checks.dedupe_rows([row for row in rows if row.accepted("order_id") not in clashes])
    earlier = _earlier_trades(submission, week) if closes or history_seen else []

    # The Trade history: every closed trade is an opening and a closing order. What another picture
    # already gave as an order is that order; the rest is added.
    found, sizes = trades.combine(_pieces(pictures))
    trades_elsewhere = 0
    cut: list[trades.ClosedTrade] = []
    orders_of_trades: list[RowResult] = []
    for trade in found:
        if _clashes(trade, clashes):
            continue
        closed = trade.readings("exit_time")
        if closed and not any(_in_week(when, week) for when in closed):
            trades_elsewhere += 1
            continue
        for _, _, position in closes:
            if trades.fill_from_close(trade, position):
                break
        if not closed or not trade.readings("entry_price") or not trade.readings("exit_price") or not trade.readings("symbol"):
            cut.append(trade)
            continue
        for row in rows_from_trade(trade, week, [*earlier, *saved_trades], [*rows, *orders_of_trades]):
            _add_up(orders_of_trades, row)
    merged += _absorb(rows, orders_of_trades)
    seen_ids = {row.value("order_id") for row in rows} | {t.order_id for t in saved_trades}
    cut = [t for t in cut if not {t.value("entry_order_id"), t.value("exit_order_id")} & (seen_ids - {None})]
    if cut:
        numbers = sorted({n for t in cut for n in t.numbers})
        say = ask if any(_in_week(when, week) for t in cut for when in t.readings("exit_time")) else notes.append
        say(
            f"Picture{'' if len(numbers) == 1 else 's'} {_and(numbers)} (Trade history) "
            f"{'cuts' if len(numbers) == 1 else 'cut'} a trade off at the edge. If it closed this week, add a picture "
            "showing all of it."
        )
    lost = sorted({n for size in sizes if size.readings("net_pnl") for n in size.numbers}) if not found else []
    if lost:
        ask(
            f"Picture{'' if len(lost) == 1 else 's'} {_and(lost)} (Trade history) "
            f"{'shows' if len(lost) == 1 else 'show'} sizes and P&L without the times and prices. Add the picture "
            "of the same trades from before you swiped the table sideways."
        )
    # The History tab lists every order the account ever had. Those of other weeks cannot be saved
    # here, so they are left out instead of being put to the player to delete one by one.
    this_week = [row for row in rows if not _closed_elsewhere(row, week)]
    elsewhere = len(rows) - len(this_week)
    rows = this_week
    # A chart's stop and target are kept as orders too, but no order in the History tab is them.
    saved_orders = [o for o in submission.unfilled_orders if o.status != "chart"]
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
    added: list[instruments.ClosedPosition] = []
    taken: dict[int, list[instruments.ClosedPosition]] = {}  # id(row) -> the entries that are this order's
    saved_taken: dict[int, Decimal] = {}  # the same for trades already saved, by quantity
    seen: set[tuple] = set()
    for number, capture_id, position in sorted(closes, key=lambda item: item[2].closed_at):
        entry = (number, position.symbol, position.direction, position.qty, position.exit_price, position.closed_at)
        if any((other, *entry[1:]) in seen for other in range(1, number)):
            continue  # two pictures of the Balance History that overlap
        seen.add(entry)

        for row in included:
            if row.flagged and closes_position(row, position, loose=True):
                settle_from_close(row, position)  # the same order in another picture, read alike twice there

        def room(row: RowResult, position: instruments.ClosedPosition = position) -> bool:
            size = row.accepted("qty")
            return size is None or size - sum((p.qty for p in taken.get(id(row), [])), ZERO) >= position.qty

        closing = [row for row in included if closes_position(row, position) and room(row)]
        if closing:
            exact = [row for row in closing if row.accepted("fill_price") == position.exit_price]
            taken.setdefault(id((exact or closing)[0]), []).append(position)
            continue
        if any(closes_position(row, position, loose=True) and row.flagged for row in included):
            continue  # its order is here with a doubtful cell: the player settles that cell
        saved = next((t for t in saved_trades if saved_close(t, position)
                      and Decimal(t.qty) - saved_taken.get(id(t), ZERO) >= position.qty), None)
        if saved is not None:
            saved_taken[id(saved)] = saved_taken.get(id(saved), ZERO) + position.qty
            continue
        # How much of it was already open: a position held from an earlier day has its opening order saved.
        known = _open_quantity([*earlier, *saved_trades], included, position)
        fresh_rows = rows_from_close(capture_id, position, max(ZERO, position.qty - known))
        for row in fresh_rows:
            taken[id(row)] = [position]
        if len(fresh_rows) == 2:
            fee = next((f for f in fees if f.is_for_entry(position, fresh_rows[0].value("qty")) and _in_week(f.at, week)), None)
            if fee is not None:  # charged when the position was opened, so that is when it was
                fresh_rows[0].fields["commission"] = FieldResult(fee.amount, AGREED, None, [], 1.0)
                fresh_rows[0].fields["closing_time"] = FieldResult(fee.at.isoformat(timespec="seconds"), AGREED, None, [], 1.0)
                fresh_rows[0].marks.remove(scoring.TIME_UNKNOWN)
        included.extend(fresh_rows)
        added.append(position)
    if added:
        what = ", ".join(f"{format_value(p.qty)} {instruments.bare(p.symbol)} at {format_value(p.exit_price)}" for p in added)
        notes.append(
            f"The orders of {fmt_count(len(added), 'closed position')} ({what}) come from the Balance History, as no "
            "picture shows the orders. When a position was opened is not known, and not needed."
        )
    for row in included:
        if scoring.TIME_UNKNOWN in row.marks:
            continue  # the order that opened the position: the P&L belongs to the one that closed it
        entries = [p for p in taken.get(id(row), []) if p.closing_side == row.accepted("side")]
        pnl, commission = row.fields["pnl"], row.fields["commission"]
        if not entries or pnl.value is not None or pnl.flagged or commission.flagged:
            continue
        if sum((p.qty for p in entries), ZERO) == row.accepted("qty"):  # every part of the order is accounted for
            realized = sum((p.realized for p in entries), ZERO)
            if commission.value is None and all(p.commission is not None for p in entries):
                commission = row.fields["commission"] = FieldResult(sum((p.commission for p in entries), ZERO))
            row.fields["pnl"] = FieldResult(realized - (commission.value or ZERO), AGREED, None, [], 1.0)
            closes_matched += 1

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
        ask(
            f"{unread} picture(s) have not been read yet. Upload the same files again to finish; "
            "pictures already read are cached."
        )
    elif captures and not history_seen and not balance_seen:
        ask(
            "No picture shows the History tab, so there are no orders to check. Traded this day? Add that "
            "screenshot, or the orders by hand. A day with no trades can be saved like this."
        )
    if elsewhere:
        notes.append(
            f"{fmt_count(elsewhere, 'order')} from other weeks {'was' if elsewhere == 1 else 'were'} left out: only "
            f"orders from {week.week_start:%d %b} to {week.week_end:%d %b} count here."
        )
    if trades_elsewhere:
        notes.append(
            f"{fmt_count(trades_elsewhere, 'trade')} closed in other weeks {'was' if trades_elsewhere == 1 else 'were'} "
            f"left out: only trades closed from {week.week_start:%d %b} to {week.week_end:%d %b} count here."
        )
    if (elsewhere or trades_elsewhere) and not included and not already_saved and not unread:
        ask("No trade of this week is in these pictures. A day with no trades can be saved like this.")
    if already_saved:
        notes.append(
            f"{fmt_count(already_saved, 'order')} in these pictures {'was' if already_saved == 1 else 'were'} "
            "already saved on an earlier day of this week, so "
            f"{'it is' if already_saved == 1 else 'they are'} not shown again."
        )
    return Draft(
        rows=included,
        excluded=excluded,
        duplicates_merged=merged,
        equity=_one_equity(equities, max(balances)[1] if balances else None),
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
        asks=asks,
        account=names.get(used) if used else None,
        accounts=list(names.values()) if len(names) > 1 else [],
        account_fixed=fixed,
    )


def _and(numbers: Sequence[int]) -> str:
    """[2, 3, 5] -> '2, 3 and 5'."""
    texts = [str(n) for n in numbers]
    return texts[0] if len(texts) == 1 else f"{', '.join(texts[:-1])} and {texts[-1]}"


# ---------------------------------------------------------------------------
# The Trade history
# ---------------------------------------------------------------------------

_SIDES = {"long": ("buy", "sell"), "buy": ("buy", "sell"), "short": ("sell", "buy"), "sell": ("sell", "buy")}


def rows_from_trade(
    trade: trades.ClosedTrade, week: Week, saved: Sequence[Any], rows: Sequence[RowResult],
) -> list[RowResult]:
    """The opening and the closing order of a closed trade. A cell the readers disagree on, or a size
    no picture shows, is put to the player; an opening time no picture shows is not."""
    def given(name: str, missing: str = "missing") -> FieldResult:
        cell = trade.cells[name]
        if cell.value is None and not cell.candidates:
            return FieldResult(None, extraction.NEEDS_REVIEW, missing, [], 0.0)
        return FieldResult(cell.value, cell.status, cell.reason, list(cell.candidates), cell.confidence)

    def side(leg: int) -> FieldResult:
        cell = given("side")
        swap = lambda value: _SIDES[value][leg] if value in _SIDES else None  # noqa: E731
        cell.value, cell.candidates = swap(cell.value), [c for c in map(swap, cell.candidates) if c]
        if cell.value is None:
            cell.flag("missing")
        return cell

    def row(leg: int, **cells: FieldResult) -> RowResult:
        fields = {name: FieldResult() for name in extraction.FIELDS}
        fields.update(symbol=given("symbol"), side=side(leg), qty=given("qty", "size_hidden"),
                      status=FieldResult("filled"), **cells)
        return RowResult(fields, list(trade.capture_ids))

    fee, net = trade.cells["commission"], trade.cells["net_pnl"]
    known = lambda cell: cell if cell.flagged or cell.value is not None else FieldResult()  # noqa: E731
    commission = known(fee)
    if not commission.flagged and commission.value is not None:
        commission = FieldResult(abs(commission.value), AGREED, None, [], commission.confidence)
    opened, closed = trade.time("entry_time"), trade.time("exit_time")
    opening = row(0, fill_price=given("entry_price"), closing_time=given("entry_time"), order_id=known(trade.cells["entry_order_id"]))
    # The tab prints one commission for the whole trade, and a net P&L that is after it: both go with
    # the close, so the opening order is known to have none of its own to take off again.
    closing = row(1, fill_price=given("exit_price"), closing_time=given("exit_time"), order_id=known(trade.cells["exit_order_id"]),
                  commission=commission, pnl=known(net))
    if not commission.flagged and commission.value is not None:
        opening.fields["commission"] = FieldResult(ZERO)
    if not trade.readings("entry_time") and closed is not None:
        opening.fields["closing_time"] = FieldResult(closed.isoformat(timespec="seconds"), AGREED, "opening_time")
        opening.marks.append(scoring.TIME_UNKNOWN)
    this_week = opened is None or _in_week(opened, week)
    if this_week and not any(checks.matches_saved(opening, order) for order in saved):
        return [opening, closing]
    # Its opening order is saved already, or is from an earlier week and may never have been captured.
    # With less of the position known to be open than this trade closed, the close opens nothing new.
    symbol, qty = trade.value("symbol"), trade.value("qty")
    known_open = ZERO
    if symbol and qty and closed and trade.direction:
        known_open = _open_quantity(saved, rows, instruments.ClosedPosition(
            symbol, trade.direction, qty, ZERO, None, None, ZERO, closed))
    if not qty or known_open < qty:
        closing.marks.append(scoring.OPENED_EARLIER)
    return [opening, closing] if this_week else [closing]


def _add_up(rows: list[RowResult], new: RowResult) -> None:
    """The tab lists a position closed in two parts as two trades with the same opening order, and one
    order that closes two entries the other way round: such parts are one order, so they are added."""
    order_id, side = new.accepted("order_id"), new.accepted("side")
    home = next((r for r in rows if order_id and r.accepted("order_id") == order_id and r.accepted("side") == side), None)
    if home is None:
        rows.append(new)
        return
    for name in ("qty", "pnl", "commission"):
        a, b = home.fields[name], new.fields[name]
        if a.flagged or b.flagged:
            home.fields[name] = FieldResult(None, extraction.NEEDS_REVIEW, "size_hidden" if name == "qty" else "missing", [], 0.0)
        elif a.value is not None and b.value is not None:
            home.fields[name] = FieldResult(a.value + b.value, AGREED, None, [], min(a.confidence, b.confidence))
        elif name == "pnl":
            home.fields[name] = b if a.value is None else a
    home.capture_ids += [c for c in new.capture_ids if c not in home.capture_ids]
    home.marks += [m for m in new.marks if m not in home.marks]


def _absorb(rows: list[RowResult], extra: Sequence[RowResult]) -> int:
    """Add orders read from the Trade history. One that a History picture already gave stays that row
    and only gets what is missing there; its own commission is kept, and its P&L worked out from it."""
    merged = 0
    for new in extra:
        home = next((row for row in rows if checks.same_order(row, new)), None)
        if home is None:
            rows.append(new)
            continue
        merged += 1
        home.capture_ids += [c for c in new.capture_ids if c not in home.capture_ids]
        for name, cell in new.fields.items():
            old = home.fields[name]
            if name in ("pnl", "commission") or cell.flagged or cell.value is None:
                continue
            if (old.flagged and (not old.candidates or cell.value in old.candidates)) or (not old.flagged and old.value is None):
                home.fields[name] = cell
    return merged


# ---------------------------------------------------------------------------
# The Balance History and charts
# ---------------------------------------------------------------------------

def closed_positions(
    entries: Sequence[dict[str, FieldResult]],
) -> tuple[list[instruments.ClosedPosition], list[dict[str, FieldResult]]]:
    """Closed positions in Balance History entries both readers agree on; and the entries in doubt.

    The Action text is long, so the two readers may wrap or punctuate it differently: what has to
    agree is what Python reads out of each (symbol, side, size, prices), plus the time and the P&L.
    Where they differ, the entry's own arithmetic decides, if exactly one reading of it fits: price
    move x size x point value is the P&L, and the P&L is the change of the balance. Entries that are
    not a closed position (a commission, a deposit) are skipped.
    """
    found: list[instruments.ClosedPosition] = []
    doubtful: list[dict[str, FieldResult]] = []
    for entry in entries:
        texts = [text for text in _said(entry["action"]) if text]
        if not texts or all(instruments.closed_position(text, ZERO, datetime.min) is None for text in texts):
            if _cut_close(entry):
                doubtful.append(entry)
            continue  # not a closed position, or one cut by the edge of the screen
        when = entry["time"]
        if when.value is None or not _said(entry["realized_pnl"]):
            doubtful.append(entry)
            continue
        closed_at = datetime.fromisoformat(when.value)
        readings: list[instruments.ClosedPosition] = []
        for text in texts:
            for realized in _said(entry["realized_pnl"]):
                position = instruments.closed_position(text, realized, closed_at)
                if position is not None and position not in readings:
                    readings.append(position)
        sure = not entry["realized_pnl"].flagged and all(
            instruments.closed_position(text, ZERO, datetime.min) is not None for text in texts)
        if len(readings) != 1 or not sure:
            readings = [p for p in readings if _entry_adds_up(p, entry)]
        if len(readings) != 1:
            doubtful.append(entry)
            continue
        found.append(readings[0])
    return found, doubtful


def commission_fees(entries: Sequence[dict[str, FieldResult]]) -> list[instruments.Fee]:
    """What the Balance History says was charged for each order, on values both readers agree on."""
    fees = []
    for entry in entries:
        when, amount, action = entry["time"], entry["realized_pnl"], entry["action"]
        if when.flagged or amount.flagged or not when.value or amount.value is None:
            continue
        seen = {instruments.commission_fee(text, amount.value, datetime.fromisoformat(when.value)) for text in _said(action)}
        if len(seen) == 1:
            fees.extend(fee for fee in seen if fee is not None)
    return fees


def _cut_close(entry: Mapping[str, FieldResult]) -> bool:
    """A closed position whose text the edge of the screen cuts off: "Close short position for sym"."""
    texts = [text for text in _said(entry["action"]) if text]
    return bool(texts) and all(
        re.match(r"close (long|short)\b", text.strip().lower())
        and instruments.closed_position(text, ZERO, datetime.min) is None for text in texts
    )


def _still_missing(
    entry: Mapping[str, FieldResult], whole: Sequence[instruments.ClosedPosition], saved: Sequence[Any], week: Week,
) -> bool:
    """Is a doubtful entry one the day really lacks? Not when another picture has it in full, when its
    close is saved already, or when it belongs to another week."""
    times = [datetime.fromisoformat(when) for when in _said(entry["time"])]
    amounts = _said(entry["realized_pnl"])
    if times and not any(_in_week(when, week) for when in times):
        return False
    if any(p.closed_at in times and (not amounts or p.realized in amounts) for p in whole):
        return False
    return not any(_near(when, trade.closing_time) for when in times for trade in saved)


def _said(cell: FieldResult) -> list[Any]:
    """What the readers say is in a cell: its value, or each reading of a doubtful one."""
    if not cell.flagged:
        return [] if cell.value is None else [cell.value]
    return list(cell.candidates)


def _entry_adds_up(position: instruments.ClosedPosition, entry: Mapping[str, FieldResult]) -> bool:
    if position.entry_price is None:
        return False
    worth = position.point_value or instruments.point_value(position.symbol)
    move = (position.exit_price - position.entry_price) * position.qty * position.direction * worth
    if abs(move - position.realized) > Decimal("0.05"):
        return False
    before, after = entry["balance_before"], entry["balance_after"]
    if before.flagged or after.flagged or before.value is None or after.value is None:
        return True
    return abs(after.value - before.value - position.realized) <= Decimal("0.02")


def balances_after(entries: Sequence[dict[str, FieldResult]]) -> list[tuple[datetime, Decimal]]:
    """The balance after each entry, on values both readers agree on."""
    return [
        (datetime.fromisoformat(entry["time"].value), entry["balance_after"].value) for entry in entries
        if not entry["time"].flagged and entry["time"].value
        and not entry["balance_after"].flagged and entry["balance_after"].value is not None
    ]


def settle_from_close(row: RowResult, position: instruments.ClosedPosition) -> None:
    """A doubtful cell of an order whose close another picture prints in full: the reading the two
    pictures share is the right one. A size smaller than the other reading may be a part of the
    order, so that one is left to the player."""
    def settle(name: str, value: Any) -> None:
        row.fields[name] = FieldResult(value, AGREED, None, [value], 1.0)

    cells = row.fields
    if cells["symbol"].flagged:
        for reading in cells["symbol"].candidates:
            if instruments.same_instrument(reading, position.symbol):
                settle("symbol", reading)
                break
    for name, value in (("side", position.closing_side), ("fill_price", position.exit_price)):
        if cells[name].flagged and value in cells[name].candidates:
            settle(name, value)
    if cells["qty"].flagged and cells["qty"].candidates and position.qty == max(cells["qty"].candidates):
        settle("qty", position.qty)
    if cells["closing_time"].flagged:
        near = [c for c in cells["closing_time"].candidates if _near(datetime.fromisoformat(c), position.closed_at)]
        if len(near) == 1:
            settle("closing_time", near[0])


def _closed_elsewhere(row: RowResult, week: Week) -> bool:
    """Both readers agree on when the order closed, and it was not in this week."""
    closing = row.accepted("closing_time")
    return bool(closing) and not (week.week_start <= datetime.fromisoformat(closing).date() <= week.week_end)


def _one_equity(readings: Sequence[FieldResult], last_balance: Optional[Decimal] = None) -> Optional[FieldResult]:
    """The equity the pictures show. Each prints the figure of its own moment, and with a position open
    they differ: the one the Balance History ends at is the latest, otherwise the player picks."""
    clean = [r for r in readings if not r.flagged]
    if not clean:
        return readings[0] if readings else None
    values: list[Any] = []
    for reading in clean:
        if reading.value not in values:
            values.append(reading.value)
    if len(values) == 1:
        return clean[0]
    latest = next((r for r in clean if r.value == last_balance), None)
    if latest is not None:
        return latest
    return FieldResult(None, extraction.NEEDS_REVIEW, "several", values, min(r.confidence for r in clean))


def _earlier_trades(submission: Submission, week: Week) -> list[Trade]:
    """The player's trades saved in earlier weeks of the season: a position may be open from one."""
    db = object_session(submission)
    if db is None:
        return []
    return list(db.scalars(
        select(Trade).join(Week, Week.id == Trade.week_id).where(
            Trade.player_id == submission.player_id, Week.season_id == week.season_id,
            Week.week_start < week.week_start,
        )
    ))


def _open_quantity(saved: Sequence[Any], rows: Sequence[RowResult], position: instruments.ClosedPosition) -> Decimal:
    """How much of this position was open just before it was closed, from the orders that are known."""
    net = ZERO
    for trade in saved:
        if instruments.same_instrument(trade.symbol, position.symbol) and trade.closing_time <= position.closed_at:
            net += Decimal(trade.qty) * (1 if trade.side == "buy" else -1)
    for row in rows:
        side, qty, closing = row.value("side"), row.value("qty"), row.value("closing_time")
        if qty is None and row.fields["qty"].candidates:  # in doubt: it is this order whatever its size
            qty = max(row.fields["qty"].candidates)
        if side is None or qty is None or closing is None:
            continue
        if (instruments.same_instrument(row.accepted("symbol") or "", position.symbol)
                and datetime.fromisoformat(closing) <= position.closed_at):
            net += qty * (1 if side == "buy" else -1)
    return max(ZERO, net * position.direction)


def _near(a: Optional[datetime], b: Optional[datetime]) -> bool:
    return a is not None and b is not None and abs((a - b).total_seconds()) <= checks.DUPLICATE_WINDOW_SECONDS


CLOSE_PRICE_TOLERANCE = Decimal("0.002")


def _same_price(a: Optional[Decimal], b: Decimal) -> bool:
    return a is not None and abs(Decimal(a) - b) <= b * CLOSE_PRICE_TOLERANCE


def closes_position(row: RowResult, position: instruments.ClosedPosition, loose: bool = False) -> bool:
    """Is this order one that closed the position? On agreed values; with `loose`, a doubtful
    cell may match on either reading (the order is the same one, its P&L is not taken from it).

    The order may be larger than the entry: filled in parts, each part has an entry of its own (and
    a price of its own, near the order's average), and an order that turns a position round closes
    it with a part of its size.
    """
    def readings(name: str) -> list[Any]:
        result = row.fields[name]
        if not result.flagged:
            return [result.value]
        return [result.value, *result.candidates] if loose else []
    closings = [datetime.fromisoformat(v) for v in readings("closing_time") if v]
    return (
        any(instruments.same_instrument(v or "", position.symbol) for v in readings("symbol"))
        and position.closing_side in readings("side")
        and any(qty is not None and qty >= position.qty for qty in readings("qty"))
        and any(_same_price(price, position.exit_price) for price in readings("fill_price"))
        and any(_near(closing, position.closed_at) for closing in closings)
    )


def saved_close(trade: Any, position: instruments.ClosedPosition) -> bool:
    """A trade saved on an earlier day that closed this position: the Balance History lists it again."""
    return (
        instruments.same_instrument(trade.symbol, position.symbol) and trade.side == position.closing_side
        and Decimal(trade.qty) >= position.qty and _same_price(trade.fill_price, position.exit_price)
        and _near(trade.closing_time, position.closed_at)
    )


def rows_from_close(
    capture_id: int, position: instruments.ClosedPosition, opened: Optional[Decimal] = None,
) -> list[RowResult]:
    """The opening and closing orders of a position the Balance History shows and no History picture does.

    The close is printed in full. The opening price is the position's average; when it opened is not
    printed, so it stands at the time of the close and is marked so: no holding time is worked out
    from it, and the player may type it but is not asked. `opened` is the size
    whose opening order is not known yet: 0 when the position was opened by orders already here or
    saved on an earlier day, so that it is not opened twice.
    """
    opened = position.qty if opened is None else opened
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
        {**common, "qty": opened, "side": position.opening_side, "fill_price": position.entry_price, "closing_time": closed_at},
        {"fill_price": "missing"} if position.entry_price is None else {},
    )
    opening.fields["closing_time"].reason = "opening_time"
    opening.marks.append(scoring.TIME_UNKNOWN)
    closing = row(
        {**common, "side": position.closing_side, "fill_price": position.exit_price, "closing_time": closed_at,
         "commission": position.commission, "pnl": position.realized - (position.commission or ZERO)},
        {},
    )
    return [opening, closing] if opened > 0 else [closing]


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
    def locked(self) -> bool:
        """The stop has been moved to the entry or past it: hitting it loses nothing."""
        return self.stop is not None and self.entry is not None and (self.stop - self.entry) * self.direction >= 0

    @property
    def stop_result(self) -> Optional[Decimal]:
        """What hitting the stop does to the account, with its sign."""
        if self.stop is None:
            return None
        if self.locked:
            if self.stop_money is not None:
                return abs(self.stop_money)
            return abs(self.stop - self.entry) * self.qty * instruments.point_value(self.symbol)
        return None if self.risk is None else -self.risk

    @property
    def risk(self) -> Optional[Decimal]:
        """Money lost if the stop is hit: the label's amount, else entry to stop times size."""
        if self.stop is None:
            return None
        if self.locked:
            return ZERO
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


MAX_RISK_PCT = Decimal(2)  # the breakdown's own line: a loss above 2% of the account is called out
HUNDRED_PCT = Decimal(100)


PLAN_MONEY_TOLERANCE = Decimal("0.02")  # a line's printed amount against its arithmetic
PLAN_MONEY_ROUNDING = Decimal("0.02")  # and what rounding to cents can do to a very small one


def _plan_adds_up(plan: "ChartPlan", proof: bool = False) -> bool:
    """A chart is read from labels and price tags that sit close together, and both readers can
    make the same mistake (seen 2026-12-21: a short read as a long, its entry as the stop). The
    chart itself says what is right: the stop below a long's entry and above a short's, the target
    the other way, and the amount on each line equal to the distance times size times point value.

    A stop at the entry or past it (moved there to protect a gain) is right only when its label prints
    a gain. An instrument that settles in another currency, or whose point value is not known here,
    prints amounts that are off by one factor: two lines off by the same factor prove each other.
    `proof` asks for at least one line whose amount bears it out, for readings that were not sure."""
    if plan.entry is None or not _possible(plan):
        return False
    if (plan.stop is None and plan.stop_money is not None) or (plan.target is None and plan.target_money is not None):
        return False  # the line is on the chart but its price is not known: never "no stop"
    per_point = instruments.point_value(plan.symbol)
    factors: list[Decimal] = []
    exact = True
    for level, printed in ((plan.stop, plan.stop_money), (plan.target, plan.target_money)):
        if level is None or printed is None:
            continue
        expected = abs(level - plan.entry) * plan.qty * per_point
        off = abs(abs(printed) - expected)
        if off > max(max(abs(printed), expected) * PLAN_MONEY_TOLERANCE, PLAN_MONEY_ROUNDING):
            exact = False
        if expected > 0 and printed != 0:
            factors.append(abs(printed) / expected)
    if exact:
        return bool(factors) or not proof
    return len(factors) == 2 and abs(factors[0] - factors[1]) <= max(factors) * PLAN_MONEY_TOLERANCE


LINE_TOLERANCE = Decimal("0.001")  # an amount against the price tag it proves: the average entry is printed rounded
LINE_ROUNDING = Decimal("0.05")


def _solve_lines(
    symbol: str, qty: Decimal, open_pnl: Optional[Decimal], stop_money: Optional[Decimal],
    target_money: Optional[Decimal], prices: Sequence[Decimal],
) -> Optional[tuple]:
    """Which price tag belongs to which line, worked out from the amounts instead of taken from the
    readers. The tags of the lines, of the indicators and of the last price stand on the axis within
    a hair of each other, and readers mix them up; but the amount on a line is its distance from the
    entry times the size times the point value, to the cent, and only the right tags give that.

    Returns (entry, stop, stop amount, target, target amount, open P&L), or None when no set of tags
    explains at least two amounts, or two different sets do equally well.
    """
    per_point = abs(qty) * instruments.point_value(symbol)

    def at(entry: Decimal, amount: Optional[Decimal]) -> list[Decimal]:
        if amount is None or amount == 0:
            return []
        slack = max(abs(amount) * LINE_TOLERANCE, LINE_ROUNDING)
        return [p for p in prices if p != entry and abs(abs(p - entry) * per_point - abs(amount)) <= slack]

    best: dict[tuple, tuple[int, int]] = {}
    # The stop's label and the position's own look alike on the phone (a size and an amount each),
    # so both ways round are tried.
    for stop_amount, open_amount in ((stop_money, open_pnl), (open_pnl, stop_money)):
        for entry in prices:
            for stop in at(entry, stop_amount) or [None]:
                for target in at(entry, target_money) or [None]:
                    if stop is None and target is None or stop is not None and stop == target:
                        continue
                    if (stop is None) != (stop_amount is None) or (target is None) != (target_money is None):
                        continue  # a line with an amount that no tag explains
                    direction = _direction(entry, stop, target, qty, stop_amount)
                    plan = ChartPlan(0, symbol, None, direction, abs(qty), entry, stop, stop_amount, target, target_money,
                                     open_amount)
                    if not _possible(plan):
                        continue
                    proved = (stop is not None) + (target is not None) + bool(at(entry, open_amount))
                    if proved >= 2:
                        found = (entry, stop, stop_amount, target, target_money, open_amount)
                        best[found] = ((stop is not None) + (target is not None), proved)
    if not best:
        return None
    top = max(best.values())
    winners = [found for found, score in best.items() if score == top]
    return winners[0] if len(winners) == 1 else None


def _possible(plan: "ChartPlan") -> bool:
    """Whether the lines can stand like this while the position is open: the target on the winning
    side, a stop past the entry only with a gain on it, and the open P&L between the two (beyond
    either, the position would have been closed)."""
    if plan.entry is None:
        return True
    if plan.target is not None and (plan.target - plan.entry) * plan.direction <= 0:
        return False
    if plan.locked and (plan.stop_money is None or plan.stop_money < 0):
        return False
    if plan.open_pnl is not None:
        if plan.stop_result is not None and plan.open_pnl < plan.stop_result:
            return False
        if plan.target_money is not None and plan.target is not None and plan.open_pnl > abs(plan.target_money):
            return False
    return True


def chart_plans(capture_id: int, chart: extraction.ChartResult) -> tuple[list[ChartPlan], int]:
    """Positions on a chart, from values both readers agreed on, kept only when the chart's own
    figures add up (see _plan_adds_up). Returns the plans and how many positions were left out."""
    symbol, unsure_symbol = chart.symbol.value, chart.symbol.flagged
    if not symbol:  # one reader names the exchange and the other does not: the same ticker
        named = [str(c) for c in chart.symbol.candidates]
        if named and all(instruments.same_instrument(named[0], other) for other in named):
            symbol = min(named, key=len)
    if not symbol:
        return [], len(chart.positions)
    timeframe = chart.timeframe.value if not chart.timeframe.flagged else None
    plans, dropped = [], 0
    for position in chart.positions:
        unsure = [unsure_symbol]

        def agreed(name: str, position: dict = position, unsure: list = unsure) -> Optional[Decimal]:
            result = position[name]
            if result.reason == "low_confidence" and result.value is not None:
                unsure.append(True)  # the same twice, but not sure: the amounts have to prove it
                return result.value
            return None if result.flagged else result.value
        qty = agreed("qty")
        if qty is None or qty == 0:
            dropped += 1
            continue
        open_pnl, stop_money, target_money = agreed("open_pnl"), agreed("stop_pnl"), agreed("target_pnl")
        prices = list(chart.tags)
        for name in ("entry_price", "stop_price", "target_price"):
            prices += [c for c in position[name].candidates if c > 0 and c not in prices]
        solved = _solve_lines(symbol, qty, open_pnl, stop_money, target_money, prices)
        if solved is not None:
            entry, stop, stop_money, target, target_money, open_pnl = solved
            plans.append(ChartPlan(
                capture_id, symbol, timeframe, _direction(entry, stop, target, qty, stop_money), abs(qty), entry,
                stop, stop_money, target, target_money, open_pnl,
            ))
            continue
        entry, stop, target = agreed("entry_price"), agreed("stop_price"), agreed("target_price")
        # As read; then with the position line and the stop line the other way round, which the
        # phone app invites (both labels show the same size and an amount). The swap is taken only
        # when the stop's printed amount proves it.
        readings = [(entry, stop, stop_money, open_pnl, False), (stop, entry, open_pnl, stop_money, True)]
        found = None
        for at, stop_at, stop_amount, open_amount, swapped in readings:
            if swapped and (at is None or stop_at is None or stop_amount is None):
                continue
            plan = ChartPlan(
                capture_id, symbol, timeframe, _direction(at, stop_at, target, qty, stop_amount), abs(qty), at,
                stop_at, stop_amount, target, target_money, open_amount,
            )
            if _plan_adds_up(plan, proof=any(unsure)):
                found = plan
                break
        if found is None:
            dropped += 1
        else:
            plans.append(found)
    return plans, dropped


def _direction(
    entry: Optional[Decimal], stop: Optional[Decimal], target: Optional[Decimal], qty: Decimal,
    stop_money: Optional[Decimal] = None,
) -> int:
    """Long or short from where the lines sit (a target above the entry, or a stop below it, is a
    long); the size's sign only when the chart has no line to tell. Readers drop that minus sign.
    A lone stop that prints a gain was moved past the entry, so there the sign tells."""
    by_size = 1 if qty > 0 else -1
    if entry is not None:
        if target is not None and target != entry:
            return 1 if target > entry else -1
        if stop is not None and stop != entry:
            by_stop = 1 if stop < entry else -1
            return by_size if stop_money is not None and stop_money > 0 else by_stop
    return by_size


def plan_checks(plan: ChartPlan, equity: Optional[Decimal]) -> list[tuple[str, str]]:
    """Plain statements about a plan on a chart: (level, text), level good | warn | info."""
    out: list[tuple[str, str]] = []
    if plan.stop is None:
        out.append(("warn", "No stop-loss line on the chart."))
    elif plan.locked:
        out.append(("good", f"The stop is past the entry: hitting it keeps {money_text(plan.stop_result)}." if plan.stop_result
                    else "The stop is at the entry: nothing is at risk."))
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
                symbol=plan.symbol[:40], side=plan.closing_side, order_type=kind, qty=plan.qty,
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
        if reading is not None and reading.flagged and reading.candidates:
            return "pending", (
                f"Your pictures show {' and '.join(money_text(c) for c in reading.candidates)}. Pick the latest one."
                if reading.reason == "several" else
                f"Your picture shows it, but not clearly (read as {' and '.join(money_text(c) for c in reading.candidates)}). "
                "Pick or type the right one."
            ) + " Left empty, the week keeps the equity of its last saved day."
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
    if reading.reason == "several":
        if entered in reading.candidates:
            return "verified", f"One of your pictures shows it ({money_text(entered)})."
        shown = " and ".join(money_text(c) for c in reading.candidates)
        return "differs", f"Your pictures show {shown}, but {money_text(entered)} was entered."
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
    hint: str = ""  # said beside the cell; nothing to answer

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

    @property
    def settled(self) -> bool:
        """Nothing in it asks for the player, so a phone shows it as one line."""
        return not self.is_new and not any(cell.flagged or cell.error for cell in self.cells)

    def text(self, name: str) -> str:
        return next((cell.value for cell in self.cells if cell.field == name), "")

    @property
    def symbol(self) -> str:
        return self.text("symbol").rpartition(":")[2]

    @property
    def time_unknown(self) -> bool:
        return any(cell.field == "closing_time" and cell.hint for cell in self.cells)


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
                hint="" if result.flagged else HINT_TEXT.get(result.reason or "", ""),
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
    if not typed and read is None and submission.pending and submission.confirmed_at is None and submission.end_equity:
        typed = submission.end_equity  # typed with an upload from before the days were saved one by one
    entered = Decimal(typed) if typed else read
    if form is not None:
        try:
            entered = extraction.parse_typed_number(form.get("end_equity", ""))
        except extraction.Unparseable:
            pass
    status, message = equity_status(draft, entered)
    in_doubt = draft.equity is not None and draft.equity.flagged and bool(draft.equity.candidates)
    # The score follows the equity, so a doubtful one is put to the player like any other cell.
    equity_flagged = status in ("differs", "unreadable") or (entered is None and in_doubt)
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
    marks: list[str] = field(default_factory=list)


@dataclass
class ParsedConfirmation:
    rows: list[FinalRow]
    end_equity: Optional[Decimal]
    errors: dict[str, str]  # cell name -> message
    not_filled: list[int] = field(default_factory=list)  # draft rows the player marked as not filled
    start_equity: Optional[Decimal] = None  # the starting balance, when the page offered it


TEXT_LIMITS = {"symbol": 40, "side": 8, "order_type": 24, "order_id": 64}  # the columns' own lengths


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
        typed = form.get(cell, "")
        try:
            if name in extraction.NUMERIC_FIELDS:
                return extraction.parse_typed_number(typed)
            value = extraction.normalise(name, typed)
            if isinstance(value, str) and len(value) > TEXT_LIMITS.get(name, 24):
                errors[cell] = f"Keep this under {TEXT_LIMITS.get(name, 24)} characters."
                return None
            return value
        except extraction.Unparseable:
            kind = "a number like 1234.50" if name in extraction.NUMERIC_FIELDS else "a date and time like 2026-01-31 14:05:00"
            errors[cell] = f"Enter {kind}."
            return None

    def finish(
        key: str, values: dict, sources: dict, capture_id: Optional[int], confidence: Optional[float],
        marks: Sequence[str] = (),
    ) -> None:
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
        kept = [m for m in marks if not (m == scoring.TIME_UNKNOWN and sources["closing_time"] == "human")]
        rows.append(FinalRow(key, values, sources, capture_id, confidence, kept))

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
               min(model_conf) if model_conf else None, row.marks)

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
            end_equity = extraction.parse_typed_number(typed)
        except extraction.Unparseable:
            pass
        if end_equity is None or end_equity <= 0:
            errors["end_equity"] = "Enter your equity as a number greater than 0, or leave it empty."
            end_equity = None
        elif equity_status(draft, end_equity)[0] in ("differs", "unreadable") and not form.get("end_equity.ok"):
            errors["end_equity"] = "Confirm or correct your equity."
    start_equity = None
    if "start_equity" in form:
        try:
            start_equity = extraction.parse_typed_number(form.get("start_equity", ""))
        except extraction.Unparseable:
            start_equity = None
        if start_equity is None or start_equity <= 0:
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
    def adds_up(self) -> bool:
        """The closed trades explain the equity. With a position still open they cannot: its open P&L
        is in the equity and in no closed trade, so a difference then says nothing is wrong."""
        return self.reconciliation is None or self.reconciliation.ok or bool(self.open_positions)

    @property
    def clean(self) -> bool:
        return self.adds_up and not self.mismatches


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


START_STEP = Decimal(100)


def worked_out_start(evaluation: "Evaluation", end_equity: Optional[Decimal]) -> Optional[Decimal]:
    """The starting balance that makes this day's trades add up to the equity now: equity less the
    closed P&L. None while a position is open (its open P&L moves the equity too), when nothing was
    closed, and when it is not a round figure: accounts start at one, so an odd figure says that a
    trade is missing here, and offering it would hide that."""
    rec = evaluation.reconciliation
    if end_equity is None or rec is None or evaluation.open_positions or not evaluation.closures:
        return None
    start = end_equity - rec.expected_change
    return start if start > 0 and start % START_STEP == 0 else None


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
    rules = control.rules(db)
    said = rules.start(player.id)  # the admin's word stands from the first shown week until the next saved equity
    if said is not None and rules.shown(week.week_start) and not (previous and rules.shown(previous.week.week_start)):
        return said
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
        fills.append(Fill(v["symbol"], v["side"], v["qty"], v["fill_price"], v["commission"], v["pnl"], v["closing_time"], list(row.marks)))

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
            symbol=value("symbol")[:40], side=value("side"), order_type=(value("order_type") or "")[:24] or None,
            qty=value("qty"), limit_price=value("limit_price"), stop_price=value("stop_price"),
            take_profit=value("take_profit"), stop_loss=value("stop_loss"), status=(value("status") or "")[:24] or None,
            placing_time=_stamp(value("placing_time")), closing_time=_stamp(value("closing_time")),
            order_id=(value("order_id") or "")[:64] or None,
        ))
    return kept


def confirm_submission(
    db: Session, submission: Submission, draft: Draft, parsed: ParsedConfirmation, evaluation: Evaluation,
    by_itself: bool = False,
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
        mismatch = row.key in evaluation.mismatches
        flags = [*row.marks, *(["pnl_mismatch"] if mismatch else [])]
        submission.trades.append(Trade(
            player_id=submission.player_id, week_id=submission.week_id, capture_id=row.capture_id,
            symbol=v["symbol"], side=v["side"], order_type=v["order_type"], qty=v["qty"],
            entry_price=closure.entry_price if closure else None,
            exit_price=v["fill_price"] if closure else None,
            fill_price=v["fill_price"], commission=v["commission"], pnl=v["pnl"],
            closing_time=v["closing_time"], order_id=v["order_id"],
            stop_price=v.get("stop_price"), take_profit=v.get("take_profit"), stop_loss=v.get("stop_loss"),
            placing_time=v.get("placing_time"),
            confidence=row.confidence, needs_review=mismatch,
            human_edited=any(source == "human" for source in row.sources.values()),
            field_sources=row.sources, flags=flags,
        ))
    submission.unfilled_orders.extend(unfilled_orders(submission, draft, parsed))
    for capture in submission.pending_captures:
        if capture.picture is not None and capture.frame_index is None:
            memory.add_event(capture.picture, "saved", capture.picture.day)
    status, message = equity_status(draft, parsed.end_equity)
    if parsed.start_equity is not None:
        submission.player.start_equity = parsed.start_equity
    if parsed.end_equity is not None:
        submission.end_equity = parsed.end_equity
    elif submission.confirmed_at is None:
        submission.end_equity = None  # typed with an older upload, and emptied on the check page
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
        submission.reconciled, submission.reconcile_gap = evaluation.adds_up, rec.gap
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
        "account": previous.get("account") or draft.account,
        **({"by_itself": True} if by_itself else {}),
    }
    if rec is not None:
        checks_now["reconciliation"] = rec.as_dict()
    elif submission.end_equity is not None and "reconciliation" in previous:
        checks_now["reconciliation"] = previous["reconciliation"]
    submission.checks = checks_now
    db.commit()


# ---------------------------------------------------------------------------
# Fewer steps: the day the pictures say, and saving what needs no checking
# ---------------------------------------------------------------------------

def day_in_pictures(draft: Draft, submission: Submission) -> Optional[date]:
    """The one day all of an upload's orders fall on, when it is not the day it was sent for."""
    db = object_session(submission)
    stamps = [extraction.parse_time(row.value("closing_time")) for row in draft.rows
              if scoring.TIME_UNKNOWN not in row.marks and row.value("closing_time")]
    found = {s.date() for s in stamps if s is not None}
    if len(found) != 1 or not stamps:
        return None
    day = found.pop()
    if not submission.week.week_start <= day <= min(submission.week.week_end, today()):
        return None
    return day if day != upload_day(db, submission, submission.latest_batch or 1) else None


def move_upload(db: Session, submission: Submission, day: date) -> bool:
    """Put the upload waiting to be checked on another day of the same week."""
    if not submission.pending or not submission.week.week_start <= day <= min(submission.week.week_end, today()):
        return False
    batch = submission.latest_batch or 1
    record = db.scalar(select(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id, DayRecord.batch == batch))
    if record is None:
        record = DayRecord(player_id=submission.player_id, week_id=submission.week_id, batch=batch, note="", day=day)
        db.add(record)
    record.day = day
    db.execute(sa_delete(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id, DayRecord.day == day,
        DayRecord.no_trades.is_(True)))
    for capture in submission.pending_captures:
        if capture.picture is not None:
            capture.picture.day = day
            memory.describe(capture.picture)
    db.commit()
    return True


def untouched_form(view: ConfirmView) -> dict[str, str]:
    """What the check page would send if the player only pressed Save."""
    form = {cell.name: cell.value for row in view.rows for cell in row.cells}
    form["end_equity"] = view.equity.value
    return form


def save_by_itself(db: Session, submission: Submission) -> bool:
    """Save the upload without a visit to the check page, when that visit would only be a press of
    Save: every cell read the same twice, nothing to ask, and the closed trades explain the change
    of the equity to the cent the check allows. Anything less waits for the player."""
    if not submission.pending or not reading_progress(submission, job_alive=False).finished:
        return False
    draft = build_draft(submission, submission.week)
    view = build_confirm_view(draft, submission)
    if (not view.rows or view.flagged_total or draft.unread or draft.asks or draft.plans or outdated_captures(submission)
            or needs_start_balance(db, submission)):
        return False
    parsed = parse_confirmation(draft, untouched_form(view), submission.week)
    if parsed.errors or parsed.end_equity is None:
        return False
    evaluation = evaluate(db, submission.player, submission.week, parsed.rows, parsed.end_equity)
    if evaluation.mismatches or evaluation.reconciliation is None or not evaluation.reconciliation.ok:
        return False
    confirm_submission(db, submission, draft, parsed, evaluation, by_itself=True)
    return True


def after_reading(db: Session, submission: Submission) -> bool:
    """What the player asked for when they sent the pictures. True when the day was saved."""
    noted = submission.checks or {}
    if not submission.pending or not reading_progress(submission, job_alive=False).finished:
        return False
    if noted.get("guess_day"):
        day = day_in_pictures(build_draft(submission, submission.week), submission)
        if day is not None:
            move_upload(db, submission, day)
    return bool(noted.get("save_when_clean")) and save_by_itself(db, submission)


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
    only = f", only {detail.market.name} trades count" if detail.market else ""
    return build_review_payload(f"Week {detail.number} ({detail.week.week_start} to {detail.week.week_end}{only})", players)


def latest_review(db: Session, week: Week) -> Optional[Review]:
    return db.scalar(select(Review).where(Review.week_id == week.id).order_by(Review.id.desc()))


def review_blocked(db: Session, gemini: Optional[GeminiClient], detail: WeekDetail) -> str:
    """Why a review cannot be written right now, or an empty string."""
    if detail.void:
        return "This week does not count, so there is nothing to review."
    if not detail.decided:
        return "Every player has to confirm this week first."
    if gemini is None or not gemini.ready:
        return "The server's Gemini settings are incomplete. The Status page shows what is missing."
    if "gemini" in control.rules(db).app["readers_off"]:
        return GEMINI_OFF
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
    record: Optional[DayRecord] = None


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
                record=record if confirmed else None,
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
