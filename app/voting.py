"""The weekly market vote: which market counts for the score, and who decided it.

Everyone who plays a week votes for one market (or says they do not mind) while voting is open,
Saturday to Monday 09:00 unless the admin set other times. When it closes the market with the most
votes is official for that week: only trades in it count for the score, the ranking and the
statistics. The rest are kept and shown apart, with the reason.

What never happens by itself: a week that is decided does not change, and neither do the weeks from
before voting began (they have no row, so everything counts). Only the admin can change a decided
week; that takes a reason and is written down for everyone to read (options.log).

Every time is compared with the server's clock, passed in as `now`. No web here.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import markets, options
from .markets import Market, Placed
from .models import MarketVote, MarketWeek, Player, Season, SymbolMarket

OUT, UNSURE = "out", "unsure"  # why a trade is not counted
WEEK = timedelta(days=7)
DAYS = {-3: "Friday before", -2: "Saturday before", -1: "Sunday before", 0: "Monday", 1: "Tuesday", 2: "Wednesday"}
ASKS = {"must": "Everyone answers before going on", "may": "Asked, but can be put off", "quiet": "A line on the page only"}
TIES = {"first": "The market whose votes were in first", "admin": "I decide each time"}
SENDERS = {"clock": "By itself, at these times", "admin": "Only when I send it"}
HOW = {"few": "too few votes, so every market counts", "vote": "voted", "first": "a tie, settled by whose votes were in first", "tied": "a tie, waiting for the admin",
       "none": "nobody chose one", "admin": "set by the admin"}
MIN_BALLOT, MAX_OWN = 2, 12
MAX_LEAST, MAX_NOTE, MAX_IDEAS = 10, 140, 12


class VoteError(ValueError):
    """Something the reader can put right: the message says how."""


def aware(when: Optional[datetime]) -> Optional[datetime]:
    """SQLite hands times back without a zone; they were stored in UTC."""
    return when.replace(tzinfo=timezone.utc) if when is not None and when.tzinfo is None else when


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


# ---------------------------------------------------------------------------
# What is official in which week
# ---------------------------------------------------------------------------

@dataclass
class Book:
    """The season's market weeks and the answers about symbols: enough to say if a trade counts."""
    season: Season
    options: dict
    weeks: dict[date, MarketWeek] = field(default_factory=dict)
    answers: dict[str, list[SymbolMarket]] = field(default_factory=dict)  # oldest first

    @property
    def catalogue(self) -> dict[str, Market]:
        own = {key: Market(key, value.get("name", key), value.get("about", "")) for key, value in self.options["own"].items()}
        return {**markets.MARKETS, **own}

    @property
    def ballot(self) -> list[Market]:
        known = self.catalogue
        return [known[key] for key in self.options["ballot"] if key in known]

    def get(self, market: str) -> Optional[Market]:
        return self.catalogue.get(market) if market else None

    def official(self, week_start: date) -> Optional[Market]:
        """The one market that counts in this week. None: every market does (so far)."""
        row = self.weeks.get(week_start)
        return self.get(row.market) if row is not None and row.how else None

    def answer(self, key: str, week_start: date) -> Optional[SymbolMarket]:
        """What someone said about a symbol, as it stood in this week. The first answer also covers the weeks before it."""
        rows = self.answers.get(key, [])
        return next((row for row in reversed(rows) if row.since <= week_start), rows[0] if rows else None)

    def place(self, symbol: str, week_start: date) -> Placed:
        key = markets.key(symbol)
        said = self.answer(key, week_start)
        return markets.place(symbol, {key: said.market} if said is not None else None)

    def standing(self, symbol: str, week_start: date) -> str:
        """Empty when a trade in this symbol counts that week, else OUT or UNSURE."""
        official = self.official(week_start)
        if official is None:
            return ""
        placed = self.place(symbol, week_start)
        if not placed.sure:
            return UNSURE
        return "" if placed.market == official.id else OUT

    def counts(self, symbol: str, day: date) -> bool:
        return not self.standing(symbol, monday(day))


def load(db: Session, season: Season) -> Book:
    book = Book(season, options.read(db, "market"))
    for row in db.scalars(select(MarketWeek).where(MarketWeek.season_id == season.id)):
        book.weeks[row.week_start] = row
    for row in db.scalars(select(SymbolMarket).where(SymbolMarket.season_id == season.id).order_by(SymbolMarket.since)):
        book.answers.setdefault(row.symbol, []).append(row)
    return book


# ---------------------------------------------------------------------------
# One week's vote
# ---------------------------------------------------------------------------

@dataclass
class Choice:
    market: Market
    players: list[Player]  # who voted for it

    @property
    def count(self) -> int:
        return len(self.players)


@dataclass
class Vote:
    week_start: date
    number: int  # the week's number in the season
    opens: datetime
    closes: datetime
    state: str  # soon | open | closed
    row: Optional[MarketWeek]
    voters: list[Player]
    votes: dict[int, MarketVote]  # player id -> their vote
    choices: list[Choice]
    market: Optional[Market]  # official, once decided
    held: bool = False  # the admin has not sent it yet, so `opens` says nothing
    rested: Optional[Market] = None  # last week's market, off the list for this week
    hidden: bool = False  # only who voted is shown, not for what
    note: str = ""

    @property
    def week_end(self) -> date:
        return self.week_start + timedelta(days=6)

    @property
    def decided(self) -> bool:
        return self.row is not None and self.row.how not in ("", "tied")

    @property
    def waiting(self) -> list[Player]:
        return [p for p in self.voters if p.id not in self.votes]

    @property
    def indifferent(self) -> list[Player]:
        return [p for p in self.voters if p.id in self.votes and not self.votes[p.id].market]

    @property
    def leaders(self) -> list[Choice]:
        top = max((c.count for c in self.choices), default=0)
        return [c for c in self.choices if c.count == top] if top else []

    def may_vote(self, player_id: Optional[int]) -> bool:
        return self.state == "open" and any(p.id == player_id for p in self.voters)

    def owes(self, player_id: Optional[int]) -> bool:
        return self.may_vote(player_id) and player_id not in self.votes


def clock(text: str) -> time:
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (text or "").strip())
    if match is None:
        raise VoteError("Write a time like 09:00.")
    return time(int(match[1]), int(match[2]))


def times(book: Book, week_start: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """When voting for a week opens and closes: the admin's times for that week, else the usual ones."""
    row, usual = book.weeks.get(week_start), book.options
    opens = datetime.combine(week_start + timedelta(days=usual["opens"]), clock(usual["opens_at"]), tzinfo=zone)
    closes = datetime.combine(week_start + timedelta(days=usual["closes"]), clock(usual["closes_at"]), tzinfo=zone)
    if row is not None:
        opens, closes = aware(row.opens_at) or opens, aware(row.closes_at) or closes
    return opens.astimezone(zone), closes.astimezone(zone)


def voters(ctx: Any, week_start: date) -> list[Player]:
    """Everyone who plays that week, is not view only and has a say (the admin can take one player's away)."""
    return [p for p in ctx.players if not p.view_only and ctx.rules.has("vote", p.id) and ctx.plays_on(p.id, week_start)]


def vote_of(db: Session, ctx: Any, book: Book, week_start: date, now: datetime, zone: ZoneInfo) -> Vote:
    row = book.weeks.get(week_start)
    opens, closes = times(book, week_start, zone)
    held = book.options["by"] == "admin" and (row is None or row.opens_at is None)
    state = "closed" if (row is not None and row.how) or now >= closes else "open" if now >= opens and not held else "soon"
    people = voters(ctx, week_start)
    votes = {v.player_id: v for v in db.scalars(select(MarketVote).where(
        MarketVote.season_id == book.season.id, MarketVote.week_start == week_start))
        if any(v.player_id == p.id for p in people)}  # one cast before the player left, or lost their say, is set aside
    shown = {m.id: m for m in book.ballot}
    rested = book.official(week_start - WEEK) if book.options["rest"] and state != "closed" else None
    if rested is not None and rested.id in shown and len(shown) > MIN_BALLOT:
        del shown[rested.id]
    else:
        rested = None
    if row is not None:  # a week decided with other markets on the ballot shows those too
        shown.update({key: known for key in (row.votes or {}) if (known := book.get(key))})
    choices = [Choice(m, [p for p in people if p.id in votes and votes[p.id].market == m.id]) for m in shown.values()]
    return Vote(week_start, ctx.number_on(week_start), opens, closes, state, row,
                people, votes, choices, book.official(week_start), held and state == "soon", rested,
                book.options["secret"] and state == "open", book.options["note"] if state != "closed" else "")


def since(book: Book) -> Optional[date]:
    text = book.options.get("since")
    return date.fromisoformat(text) if text else None


def first_week(book: Book, now: datetime, zone: ZoneInfo) -> date:
    """The first week there is still time to vote for."""
    week = monday(now.astimezone(zone).date())
    return week if now < times(book, week, zone)[1] else week + WEEK


def current(db: Session, ctx: Any, book: Book, now: datetime, zone: ZoneInfo) -> Optional[Vote]:
    """The vote people should see: the one that is open, else the next to open. None while voting is off."""
    begun = since(book)
    if not book.options["on"] or begun is None:
        return None
    return vote_of(db, ctx, book, max(first_week(book, now, zone), begun), now, zone)


# ---------------------------------------------------------------------------
# Voting, and deciding
# ---------------------------------------------------------------------------

def cast(db: Session, book: Book, vote: Vote, player: Player, market: str, now: datetime) -> MarketVote:
    """Give or change a vote. An empty market means "no preference"."""
    if vote.state == "soon":
        raise VoteError("Voting has not opened yet.")
    if vote.state != "open":
        raise VoteError("Voting for this week is over.")
    if not vote.may_vote(player.id):
        raise VoteError("Only those who play this week vote.")
    if market and market not in {c.market.id for c in vote.choices}:
        raise VoteError("Pick one of the markets on the list.")
    row = vote.votes.get(player.id)
    if row is None:
        row = MarketVote(season_id=book.season.id, week_start=vote.week_start, player_id=player.id)
        db.add(row)
    elif row.market == market:
        return row  # the same answer again keeps its time: ties go by who was first
    row.market, row.at = market, now
    try:
        db.commit()
    except IntegrityError:  # a double tap: the other request saved it
        db.rollback()
        return cast_again(db, book, vote, player, market, now)
    return row


def cast_again(db: Session, book: Book, vote: Vote, player: Player, market: str, now: datetime) -> MarketVote:
    row = db.scalar(select(MarketVote).where(
        MarketVote.season_id == book.season.id, MarketVote.week_start == vote.week_start, MarketVote.player_id == player.id))
    row.market, row.at = market, now
    db.commit()
    return row


def outcome(vote: Vote, tie: str, least: int = 0) -> tuple[str, str, dict[str, int]]:
    """(market, how, the count). Ties go to the market whose votes were all in first, or wait for the admin.
    Fewer than `least` votes decide nothing."""
    count = Counter(v.market for p in vote.voters if (v := vote.votes.get(p.id)) is not None and v.market)
    if not count:
        return "", "none", {}
    if sum(count.values()) < least:
        return "", "few", dict(count)
    top = max(count.values())
    level = [market for market, n in count.items() if n == top]
    if len(level) == 1:
        return level[0], "vote", dict(count)
    if tie == "admin":
        return "", "tied", dict(count)
    full = {market: max(aware(v.at) for v in vote.votes.values() if v.market == market) for market in level}
    return min(level, key=lambda market: (full[market], market)), "first", dict(count)


def settle(db: Session, ctx: Any, book: Book, now: datetime, zone: ZoneInfo) -> list[MarketWeek]:
    """Decide every week whose voting has closed. Safe to call on any page: a decided week is left alone.
    The first call after voting is turned on sets the week it starts with."""
    if not book.options["on"]:
        return []
    begun = since(book)
    if begun is None:
        begun = first_week(book, now, zone)
        book.options = options.write(db, "market", {"since": begun.isoformat()})
        db.commit()
    decided: list[MarketWeek] = []
    week, last = max(begun, monday(book.season.started_on)), monday(now.astimezone(zone).date()) + WEEK
    while week <= last:
        row = book.weeks.get(week)
        if (row is None or not row.how) and now >= times(book, week, zone)[1]:
            vote = vote_of(db, ctx, book, week, now, zone)
            market, how, count = outcome(vote, book.options["tie"], book.options["least"])
            if row is None:
                row = MarketWeek(season_id=book.season.id, week_start=week)
                db.add(row)
            row.market, row.how, row.votes, row.decided_at = market, how, count, now
            try:
                db.commit()
            except IntegrityError:  # another request decided it at the same moment
                db.rollback()
                book.weeks = load(db, book.season).weeks
            else:
                book.weeks[week] = row
                decided.append(row)
        week += WEEK
    return decided


# ---------------------------------------------------------------------------
# Which market is this symbol in?
# ---------------------------------------------------------------------------

def say(db: Session, book: Book, symbol: str, market: str, player: Player, week_start: date, now: datetime,
        everywhere: bool = False) -> str:
    """Someone says which market a symbol is in. Players may answer what is still open; the admin may
    correct an answer, from `week_start` on or, with `everywhere`, for the weeks that are over too."""
    key = markets.key(symbol)
    if not key:
        raise VoteError("Type a symbol.")
    known = book.get(market)
    if known is None:
        raise VoteError("Pick a market.")
    before = book.answer(key, week_start)
    if not player.is_admin:
        if before is not None:
            raise VoteError(f"{key} is already sorted. Ask the admin if it is wrong.")
        if markets.place(symbol).sure:
            raise VoteError(f"{key} is known: {book.get(markets.place(symbol).market).name}.")
    rows = book.answers.setdefault(key, [])
    if everywhere:
        for row in rows:
            row.market, row.by_id, row.at = market, player.id, now
    same = next((row for row in rows if row.since == week_start), None)
    if same is not None:
        same.market, same.by_id, same.at = market, player.id, now
    elif not (everywhere and rows):
        row = SymbolMarket(season_id=book.season.id, symbol=key, market=market, since=week_start, by_id=player.id, at=now)
        db.add(row)
        rows.append(row)
        rows.sort(key=lambda r: r.since)
    was = book.get(before.market).name if before is not None and book.get(before.market) else ""
    options.log(db, player, "market", f"{key} is {known.name}" + (f", not {was}" if was and was != known.name else "")
                + (", also in past weeks" if everywhere else ""),
                {"market": before.market} if before is not None else None, {"market": market})
    db.commit()
    return key


def unsorted(book: Book, fills: Sequence[Any], week_start: date) -> list[str]:
    """The symbols among these trades that nobody has placed yet, in the order they were traded."""
    return list(dict.fromkeys(markets.key(f.symbol) for f in fills if book.standing(f.symbol, week_start) == UNSURE))


# ---------------------------------------------------------------------------
# What the admin can do
# ---------------------------------------------------------------------------

def _label(vote: Vote) -> str:
    return f"week {vote.number}"


def set_market(db: Session, book: Book, vote: Vote, market: str, admin: Player, reason: str, now: datetime) -> MarketWeek:
    """Name a week's market by hand (empty: every market counts). It ends that week's vote.
    Changing a week that is already decided moves results, so it needs a reason."""
    if market and book.get(market) is None:
        raise VoteError("Pick a market.")
    row, was = vote.row, vote.market
    if vote.decided and not reason.strip():
        raise VoteError(f"Week {vote.number} is already decided. Say why it changes: everyone can read it.")
    before = {"market": row.market, "how": row.how} if row is not None and row.how else None
    if row is None:
        row = MarketWeek(season_id=book.season.id, week_start=vote.week_start)
        db.add(row)
    row.market, row.how, row.by_id, row.decided_at = market, "admin", admin.id, now
    row.reason = " ".join(reason.split())[:300]
    row.votes = row.votes or {c.market.id: c.count for c in vote.choices if c.count}
    name = book.get(market).name if market else "every market"
    said = f"{_label(vote).capitalize()} counts {name}"
    if vote.decided:
        said += f", not {was.name if was else 'every market'}"
    options.log(db, admin, "market", said, before, {"market": market, "how": "admin"}, reason)
    db.commit()
    book.weeks[vote.week_start] = row
    return row


def reopen(db: Session, book: Book, vote: Vote, closes: datetime, admin: Player, reason: str, now: datetime,
           opens: Optional[datetime] = None) -> MarketWeek:
    """Give a week its own closing time: longer, shorter, or voting again after it was decided."""
    if closes <= now:
        raise VoteError("Pick a closing time that is still to come.")
    if closes > datetime.combine(vote.week_end + timedelta(days=1), time.min, tzinfo=closes.tzinfo):
        raise VoteError("Voting has to close before the week does.")
    if vote.decided and not reason.strip():
        raise VoteError(f"Week {vote.number} is already decided. Say why it is voted on again: everyone can read it.")
    row = vote.row
    before = {"market": row.market, "how": row.how} if row is not None and row.how else None
    if row is None:
        row = MarketWeek(season_id=book.season.id, week_start=vote.week_start)
        db.add(row)
    row.market = row.how = ""
    row.decided_at = row.votes = None
    row.by_id, row.reason, row.closes_at = admin.id, " ".join(reason.split())[:300], closes
    row.opens_at = opens or min(vote.opens, now)
    options.log(db, admin, "market", f"Voting for {_label(vote)} {'is open again' if before else 'closes'} "
                f"{'until ' if before else ''}{closes:%A %d %B, %H:%M}", before, {"closes": closes.isoformat()}, reason)
    db.commit()
    book.weeks[vote.week_start] = row
    return row


def _own_row(db: Session, book: Book, vote: Vote) -> MarketWeek:
    if vote.row is not None:
        return vote.row
    row = MarketWeek(season_id=book.season.id, week_start=vote.week_start)
    db.add(row)
    book.weeks[vote.week_start] = row
    return row


def _at(moment: datetime) -> str:
    return f"{moment:%A} {moment.day} {moment:%B}, {moment:%H:%M}"


def send(db: Session, book: Book, vote: Vote, opens: Optional[datetime], closes: datetime, admin: Player, now: datetime) -> MarketWeek:
    """Open a week's vote now, or at a time of the admin's (`opens`), until `closes`."""
    if vote.state == "open":
        raise VoteError("The vote is out already.")
    if vote.state == "closed":
        raise VoteError(f"Voting for week {vote.number} is over. Vote on it again from its own row.")
    if opens is not None and opens <= now:
        raise VoteError("Pick a time that is still to come, or send it now.")
    if closes <= (opens or now):
        raise VoteError("Voting has to close after it opens.")
    if closes > datetime.combine(vote.week_end + timedelta(days=1), time.min, tzinfo=closes.tzinfo):
        raise VoteError("Voting has to close before the week does.")
    row = _own_row(db, book, vote)
    row.opens_at, row.closes_at, row.by_id = opens or now, closes, admin.id
    options.log(db, admin, "market", f"The vote for {_label(vote)} {f'opens {_at(opens)}' if opens else 'is out'}, until {_at(closes)}",
                None, {"opens": row.opens_at.isoformat(), "closes": closes.isoformat()})
    db.commit()
    return row


def close(db: Session, book: Book, vote: Vote, admin: Player, now: datetime) -> MarketWeek:
    """End an open vote now. What was voted until here decides (settle does it on the next look)."""
    if vote.state != "open":
        raise VoteError("There is no open vote to close.")
    row = _own_row(db, book, vote)
    row.opens_at, row.closes_at, row.by_id = aware(row.opens_at) or min(vote.opens, now), now, admin.id
    options.log(db, admin, "market", f"Voting for {_label(vote)} closed early, with {len(vote.votes)} of {len(vote.voters)} votes")
    db.commit()
    return row


def enter(db: Session, book: Book, vote: Vote, player: Player, market: Optional[str], admin: Player, now: datetime) -> None:
    """The admin gives, changes or takes back (None) someone's vote while it is open. The record says so."""
    if market is None:
        row = vote.votes.get(player.id)
        if vote.state != "open" or row is None:
            raise VoteError(f"{player.name} has no vote to take back.")
        db.delete(row)
        what = f"{player.name}'s vote for {_label(vote)} is taken back"
    else:
        cast(db, book, vote, player, market, now)
        name = "" if vote.hidden else f": {book.get(market).name if market else 'no preference'}"
        what = f"{player.name}'s vote for {_label(vote)} is entered{name}"
    options.log(db, admin, "market", what, None, {"player": player.id})
    db.commit()


def suggest(db: Session, book: Book, player: Player, name: str) -> str:
    """A player asks for a market that is not on the list. The admin adds it, or not."""
    name = " ".join(name.replace("\0", "").split())
    if not 2 <= len(name) <= 24:
        raise VoteError("Write a name of 2 to 24 letters.")
    ideas = list(book.options["ideas"])
    if name.casefold() in {m.name.casefold() for m in book.ballot}:
        raise VoteError(f"{name} is on the list already.")
    if name.casefold() in {idea["name"].casefold() for idea in ideas}:
        raise VoteError(f"{name} is suggested already.")
    if len(ideas) >= MAX_IDEAS or sum(idea["by"] == player.id for idea in ideas) >= 3:
        raise VoteError("The admin has enough to look at for now.")
    book.options = options.write(db, "market", {"ideas": [*ideas, {"name": name, "by": player.id}]})
    db.commit()
    return name


def answer_idea(db: Session, book: Book, name: str, add: bool, admin: Player) -> bool:
    """Take a suggestion off the list of suggestions. With `add`, a market the app knows goes on the ballot.
    False: the app does not know it, so it needs its symbols first (add_market), and it stays."""
    ideas = book.options["ideas"]
    if name not in {idea["name"] for idea in ideas}:
        raise VoteError("That suggestion is gone.")
    values = {"ideas": [idea for idea in ideas if idea["name"] != name]}
    if add:
        known = next((m for m in book.catalogue.values() if m.name.casefold() == name.casefold()), None)
        if known is None:
            return False
        values["ballot"] = [key for key in book.catalogue if key in {*book.options["ballot"], known.id}]
        options.log(db, admin, "market", f"{known.name} is on the list")
    book.options = options.write(db, "market", values)
    db.commit()
    return True


def set_options(db: Session, book: Book, values: dict, admin: Player, now: datetime, zone: ZoneInfo) -> dict:
    """Change how voting works from here on. Weeks already decided keep their market."""
    old = book.options
    new = {**old, **values}
    known = book.catalogue
    new["ballot"] = [key for key in known if key in set(new["ballot"])]
    if len(new["ballot"]) < MIN_BALLOT:
        raise VoteError("Keep at least two markets on the list.")
    new["note"] = " ".join(new["note"].replace("\0", "").split())[:MAX_NOTE]
    if not 0 <= new["least"] <= MAX_LEAST:
        raise VoteError(f"The least number of votes goes from 0 to {MAX_LEAST}.")
    if new["ask"] not in ASKS or new["tie"] not in TIES or new["by"] not in SENDERS or new["opens"] not in DAYS or new["closes"] not in DAYS:
        raise VoteError("That choice is not on the list.")
    new["opens_at"], new["closes_at"] = (f"{clock(new[k]):%H:%M}" for k in ("opens_at", "closes_at"))
    if (new["closes"], new["closes_at"]) <= (new["opens"], new["opens_at"]):
        raise VoteError("Voting has to open before it closes.")
    if new["on"] and not old["on"]:
        new["since"] = None  # weeks played while it was off stay as they were
    changed = {key: new[key] for key in ("on", "ballot", "by", "opens", "opens_at", "closes", "closes_at", "ask", "tie", "secret", "rest",
                                         "least", "note") if new[key] != old[key]}
    if not changed:
        return old
    book.options = options.write(db, "market", {**changed, "since": new["since"]})
    options.log(db, admin, "market", _said(changed, known), {key: old[key] for key in changed}, changed)
    db.commit()
    return book.options


def _said(changed: dict, known: dict[str, Market]) -> str:
    out = []
    if "on" in changed:
        out.append("Voting is on" if changed["on"] else "Voting is off")
    if "ballot" in changed:
        out.append("The list is " + ", ".join(known[key].name for key in changed["ballot"]))
    if "by" in changed:
        out.append("The admin sends the vote" if changed["by"] == "admin" else "The vote opens by itself")
    if "secret" in changed:
        out.append("Votes are secret until it closes" if changed["secret"] else "Votes are open")
    if "rest" in changed:
        out.append("Last week's market rests" if changed["rest"] else "Last week's market can win again")
    if "least" in changed:
        out.append(f"It takes {changed['least']} votes to decide" if changed["least"] else "Any number of votes decides")
    if "note" in changed:
        out.append(f"A note with the vote: {changed['note']}" if changed["note"] else "No note with the vote")
    if {"opens", "opens_at", "closes", "closes_at"} & set(changed):
        out.append("New voting times")
    if "ask" in changed:
        out.append(ASKS[changed["ask"]])
    if "tie" in changed:
        out.append(f"Ties: {options.lower_first(TIES[changed['tie']])}")
    return ". ".join(out)


def add_market(db: Session, book: Book, name: str, symbols: str, admin: Player, week_start: date, now: datetime) -> str:
    """A market of the admin's own, with the symbols that belong to it."""
    name = " ".join(name.split())
    if not 2 <= len(name) <= 24:
        raise VoteError("Give the market a name of 2 to 24 letters.")
    if name.casefold() in {m.name.casefold() for m in book.catalogue.values()}:
        raise VoteError(f"There is already a market called {name}.")
    own = dict(book.options["own"])
    if len(own) >= MAX_OWN:
        raise VoteError(f"There can be {MAX_OWN} markets of your own.")
    listed = list(dict.fromkeys(key for part in re.split(r"[\s,;]+", symbols) if (key := markets.key(part))))[:40]
    if not listed:
        raise VoteError("Add at least one symbol that belongs to it.")
    base = "own-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:16] or "market")
    key = next(k for k in [base, *(f"{base}{n}" for n in range(2, 40))] if k not in own)
    own[key] = {"name": name, "about": ", ".join(listed[:4]) + (" and more" if len(listed) > 4 else "")}
    book.options = options.write(db, "market", {"own": own, "ballot": [*book.options["ballot"], key], "ideas": [
        idea for idea in book.options["ideas"] if idea["name"].casefold() != name.casefold()]})
    options.log(db, admin, "market", f"New market on the list: {name} ({', '.join(listed)})", None, {"market": key})
    db.flush()
    for symbol in listed:
        say(db, book, symbol, key, admin, week_start, now)
    db.commit()
    return key


def drop_market(db: Session, book: Book, key: str, admin: Player) -> None:
    """Take a market of the admin's own off the list. It goes only while no week was played with it."""
    own = dict(book.options["own"])
    if key not in own:
        raise VoteError("That market is not one of yours.")
    if any(row.market == key for row in book.weeks.values()):
        raise VoteError("A week was played with this market, so it stays. Take it off the list instead.")
    name = own.pop(key)["name"]
    for symbol, rows in list(book.answers.items()):
        for row in [r for r in rows if r.market == key]:
            rows.remove(row)
            db.delete(row)
    book.options = options.write(db, "market", {"own": own, "ballot": [k for k in book.options["ballot"] if k != key]})
    options.log(db, admin, "market", f"{name} is no longer a market")
    db.commit()


# ---------------------------------------------------------------------------
# What it does to a week's result
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Aside:
    """The part of a player's week that is kept but not scored."""
    pnl: Decimal  # realised, less the commission on orders that opened something
    trades: int
    unsure: list[str]  # symbols nobody has placed yet
