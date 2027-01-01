"""Every picture a player ever sent, remembered: what is on it, which day, which orders, and where it went.

An upload (app/services.py) is a step in saving a week: its captures can be discarded or replaced.
The picture itself is kept here, once per file and player, with its history. So a picture sent
again is recognised (by its bytes, or by its look when a chat app re-saved it), a discarded one can
be used again without uploading or reading it a second time, and any saved order leads back to the
picture it came from.

Nothing here decides a figure. Orders are read, checked and counted in services.py; this module
only remembers.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageOps
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import extraction, present
from .config import get_settings
from .models import Capture, Player, StoredPicture, Submission, Trade, UnfilledOrder, Week, utcnow
from .storage import Storage, StorageError

log = logging.getLogger("tradebattle.memory")

SCREENS = {
    "order_history": "Orders", "trade_history": "Trade history", "balance_history": "Balance History",
    "account_summary": "Account", "chart": "Chart", "recording": "Recording", "other": "Other",
}
STATES = {"saved": "Saved", "waiting": "Waiting to be checked", "aside": "Set aside"}
SESSIONS = ("Asia", "London", "New York")
THUMB = (360, 480)
MAX_NOTE = 500


# ---------------------------------------------------------------------------
# What a picture looks like
# ---------------------------------------------------------------------------

LOOK_COLUMNS, LOOK_ROWS = 33, 32  # 32 x 32 comparisons of neighbours: 1,024 bits
LOOK_NEAR = 60  # bits that may differ before two pictures are not worth comparing closely
BLOCK_NOISE = 5.0  # mean difference (0-255) of a block that saving a picture again always leaves
BLOCK_LIMIT = 32.0  # and the most that shrinking it leaves


def look_of(image: Image.Image) -> str:
    """A small print of the picture that survives re-saving and shrinking, for finding candidates."""
    grey = np.asarray(image.convert("L").resize((LOOK_COLUMNS, LOOK_ROWS), Image.Resampling.BOX), dtype=np.int16)
    return np.packbits(grey[:, 1:] > grey[:, :-1] + 1).tobytes().hex()


def look_distance(one: str, two: str) -> int:
    if len(one) != len(two):
        return 10_000
    return (int(one, 16) ^ int(two, 16)).bit_count()


def same_picture(one: Image.Image, two: Image.Image) -> bool:
    """The same screenshot, re-saved or shrunk. Two order lists look alike from afar and differ in a
    few digits, so every small block is compared, not the picture as a whole. Saving again blurs all
    the text a little; another figure changes a few blocks and leaves the rest untouched."""
    if abs(one.width / one.height - two.width / two.height) > 0.02:
        return False
    width = min(one.width, two.width, 540)
    size = (width, max(8, round(width * one.height / one.width)))
    a, b = (np.asarray(i.convert("L").resize(size, Image.Resampling.BOX), dtype=np.float32) for i in (one, two))
    rows, columns = size[1] // 8 * 8, size[0] // 8 * 8
    blocks = np.abs(a - b)[:rows, :columns].reshape(rows // 8, 8, columns // 8, 8).mean(axis=(1, 3))
    worst = np.sort(blocks, axis=None)[::-1]
    if worst[0] <= BLOCK_NOISE:
        return True
    return bool(worst[0] <= BLOCK_LIMIT and worst.size > 40 and worst[15] >= 0.6 * worst[0])


def open_picture(storage: Storage, picture: StoredPicture) -> Image.Image:
    with Image.open(io.BytesIO(storage.get(picture.stored_path))) as opened:
        return ImageOps.exif_transpose(opened).convert("RGB")


# ---------------------------------------------------------------------------
# Remembering
# ---------------------------------------------------------------------------

def _event(what: str, day: Optional[date] = None, **more: Any) -> dict:
    return {"what": what, "at": utcnow().isoformat(), **({"day": day.isoformat()} if day else {}), **more}


def add_event(picture: StoredPicture, what: str, day: Optional[date] = None, **more: Any) -> None:
    picture.events = [*(picture.events or []), _event(what, day, **more)]  # a new list: JSON columns compare by identity


def find(db: Session, player_id: int, hashes: Iterable[str]) -> dict[str, StoredPicture]:
    """The player's pictures with these bytes, whole files only."""
    wanted = [h for h in hashes if h]
    if not wanted:
        return {}
    return {p.sha256: p for p in db.scalars(select(StoredPicture).where(
        StoredPicture.player_id == player_id, StoredPicture.sha256.in_(wanted), StoredPicture.frame_index == -1))}


def look_alike(db: Session, storage: Storage, player_id: int, image: Image.Image, sha: str) -> Optional[StoredPicture]:
    """An earlier picture that is this one in another file, or None. Checked against the file itself."""
    look = look_of(image)
    near = sorted(
        ((look_distance(look, p.look), p) for p in db.scalars(select(StoredPicture).where(
            StoredPicture.player_id == player_id, StoredPicture.look.is_not(None), StoredPicture.sha256 != sha,
            StoredPicture.frame_index == -1, StoredPicture.kind == "image",
        ).order_by(StoredPicture.last_at.desc()).limit(300))), key=lambda pair: pair[0],
    )
    for distance, picture in near[:3]:
        if distance > LOOK_NEAR:
            break
        try:
            if same_picture(image, open_picture(storage, picture)):
                return picture
        except (StorageError, OSError):
            continue
    return None


def remember(db: Session, player_id: int, item: Any, stored_path: str, day: Optional[date],
             parent: Optional[StoredPicture] = None) -> StoredPicture:
    """The lasting record of a file an upload just stored (services.Prepared): new, or sent again."""
    frame = -1 if item.frame_index is None else item.frame_index
    picture = db.scalar(select(StoredPicture).where(
        StoredPicture.player_id == player_id, StoredPicture.sha256 == item.sha256, StoredPicture.frame_index == frame))
    now = utcnow()
    if picture is None:
        picture = StoredPicture(player_id=player_id, sha256=item.sha256, kind=item.kind, frame_index=frame,
                                first_at=now, sent=0, events=[])
        db.add(picture)
    picture.stored_path = stored_path
    picture.last_at = now
    picture.sent = (picture.sent or 0) + 1
    picture.day = day or picture.day or now.date()
    if parent is not None:
        picture.parent = parent
    if not picture.filename and getattr(item, "filename", ""):
        picture.filename = item.filename[:200]
    picture.size = len(item.data)
    if item.image is not None:
        picture.width, picture.height = item.image.size
        if frame == -1 and picture.look is None:
            picture.look = look_of(item.image)
    add_event(picture, "sent", day)
    describe(picture)
    db.flush()
    return picture


def set_aside(picture: Optional[StoredPicture], capture: Capture, what: str = "aside") -> None:
    """A capture is about to go: keep its readings, so using the picture again costs nothing."""
    if picture is None:
        return
    if capture.extractions:
        picture.readings = [{"pass": e.pass_no, "model": e.model, "raw": e.raw_json} for e in capture.extractions]
    add_event(picture, what)


def kept_readings(db: Session, hashes: set[str]) -> dict[str, dict[int, tuple[dict, str]]]:
    """Readings of pictures that no upload holds any more."""
    found: dict[str, dict[int, tuple[dict, str]]] = {}
    if not hashes:
        return found
    for sha, readings in db.execute(select(StoredPicture.sha256, StoredPicture.readings).where(
        StoredPicture.sha256.in_(hashes), StoredPicture.readings.is_not(None))):
        for entry in readings or []:
            found.setdefault(sha, {}).setdefault(entry["pass"], (entry["raw"], entry["model"]))
    return found


# ---------------------------------------------------------------------------
# What is on it
# ---------------------------------------------------------------------------

def session_of(when: datetime, zone: str) -> str:
    """Asia, London or New York, by the clock in New York (futures reopen there at 18:00)."""
    local = when.replace(tzinfo=ZoneInfo(zone)).astimezone(ZoneInfo("America/New_York")).time()
    if (8, 0) <= (local.hour, local.minute) < (17, 0):
        return "New York"
    return "London" if (3, 0) <= (local.hour, local.minute) < (8, 0) else "Asia"


def facts_of(passes: dict[int, dict], zone: str) -> dict:
    """What both readers agree is on the picture. Only for finding it: nothing is scored from this."""
    if 1 not in passes or 2 not in passes:
        return {}
    failed = [p for p in (1, 2) if extraction.FAILED_KEY in passes[p]]
    if len(failed) == 2:
        return {"screen": "other", "unread": True}
    one, two = (passes[3 - failed[0]],) * 2 if failed else (passes[1], passes[2])
    result = extraction.compare_passes(one, two)
    symbols: list[str] = []
    orders: list[str] = []
    times: list[datetime] = []

    def add(values: Sequence[Any], stamps: Sequence[Any], order: Any = None) -> None:
        for value in values:
            if value and value not in symbols:
                symbols.append(str(value)[:40])
        for stamp in stamps:
            when = extraction.parse_time(stamp) if isinstance(stamp, str) else stamp
            if isinstance(when, datetime):
                times.append(when)
        if order and order not in orders:
            orders.append(str(order)[:64])

    filled = 0
    for row in result.rows:
        add([row.accepted("symbol")], [row.accepted("closing_time")], row.accepted("order_id"))
        filled += row.accepted("status") in (None, "filled")
    for entry in [*result.balance_rows, *result.trade_rows]:
        get = lambda name: entry[name].value if name in entry and not entry[name].flagged else None  # noqa: E731
        add([get("symbol")], [get(n) for n in ("time", "entry_time", "exit_time")], get("entry_order_id"))
        add([], [], get("exit_order_id"))
    if result.chart is not None and result.chart.symbol.value:
        add([result.chart.symbol.value], [])
    equity = result.account.get("equity")
    days = sorted({t.date() for t in times})
    return {
        "screen": result.screen_type if result.screen_type in SCREENS else "other",
        "symbols": symbols, "orders": orders[:60], "filled": filled,
        "days": [d.isoformat() for d in days],
        "first": min(times).isoformat() if times else None, "last": max(times).isoformat() if times else None,
        "sessions": [s for s in SESSIONS if s in {session_of(t, zone) for t in times}],
        "equity": str(equity.value) if equity is not None and isinstance(equity.value, Decimal) and not equity.flagged else None,
        "account": result.account_name,
        "reader": extraction.READER_VERSION,
    }


def describe(picture: StoredPicture) -> None:
    """Refresh the line the search looks in."""
    facts = picture.facts or {}
    parts = [picture.filename, picture.note, SCREENS.get(facts.get("screen", ""), ""), facts.get("account") or "",
             *facts.get("symbols", []), *facts.get("orders", []), *facts.get("sessions", []), *facts.get("days", [])]
    if picture.kind == "video":
        parts.append("recording")
    if picture.day:
        parts += [picture.day.isoformat(), f"{picture.day:%A} {picture.day.day} {picture.day:%B}"]
    picture.words = " ".join(p for p in parts if p).casefold()[:8000]


def zone_of(player: Player) -> str:
    return player.chart_tz or get_settings().app_timezone


def learn(db: Session, submission: Submission) -> None:
    """After a reading: write down what each picture of the upload shows. Never raises."""
    try:
        zone = zone_of(submission.player)
        for capture in submission.captures:
            picture = db.get(StoredPicture, capture.picture_id) if capture.picture_id else None
            if picture is None or not capture.extractions or (picture.facts or {}).get("reader") == extraction.READER_VERSION:
                continue
            picture.facts = facts_of({e.pass_no: e.raw_json for e in capture.extractions}, zone)
            describe(picture)
        db.flush()
        for recording in {p for c in submission.captures if c.picture_id and (p := db.get(StoredPicture, c.picture_id))
                          and p.kind == "video" and p.frame_index == -1}:
            gather(db, recording)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("writing down what the pictures of upload %s show", submission.id)


def gather(db: Session, recording: StoredPicture) -> None:
    """A recording shows what its frames show."""
    frames = [f.facts or {} for f in db.scalars(select(StoredPicture).where(StoredPicture.parent_id == recording.id)
                                                .order_by(StoredPicture.frame_index))]
    if not any(frames):
        return
    joined = {name: list(dict.fromkeys(v for f in frames for v in f.get(name, []))) for name in ("symbols", "orders", "days", "sessions")}
    recording.facts = {
        "screen": "recording", **joined, "days": sorted(joined["days"]),
        "sessions": [s for s in SESSIONS if s in joined["sessions"]], "filled": len(joined["orders"]),
        "first": min((f["first"] for f in frames if f.get("first")), default=None),
        "last": max((f["last"] for f in frames if f.get("last")), default=None),
        "equity": next((f["equity"] for f in reversed(frames) if f.get("equity")), None),
        "account": next((f["account"] for f in frames if f.get("account")), None),
        "reader": extraction.READER_VERSION,
    }
    describe(recording)


def catch_up(db: Session, storage: Optional[Storage], player_id: int, most: int = 12) -> int:
    """Fill in what older pictures lack (they were sent before this memory existed). A few at a
    time, in the background after a visit to the page. Returns how many were worked on."""
    player = db.get(Player, player_id)
    done = 0
    rows = db.scalars(select(StoredPicture).where(
        StoredPicture.player_id == player_id, StoredPicture.facts.is_(None)).limit(most * 4)).all()
    for picture in rows:
        capture = db.scalar(select(Capture).where(Capture.picture_id == picture.id).order_by(Capture.id.desc()).limit(1))
        if capture is not None and len(capture.extractions) >= 2:
            picture.facts = facts_of({e.pass_no: e.raw_json for e in capture.extractions}, zone_of(player))
            describe(picture)
            done += 1
    db.flush()
    for picture in rows:
        if picture.kind == "video" and picture.frame_index == -1:
            gather(db, picture)
    db.commit()
    if storage is not None:
        for picture in db.scalars(select(StoredPicture).where(
            StoredPicture.player_id == player_id, StoredPicture.width.is_(None), StoredPicture.kind == "image",
        ).order_by(StoredPicture.last_at.desc()).limit(most)).all():
            try:
                image = open_picture(storage, picture)
            except (StorageError, OSError):
                picture.width = picture.height = 0  # the file is gone: do not ask for it again
                continue
            picture.width, picture.height = image.size
            picture.look = look_of(image)
            done += 1
        db.commit()
    return done


# ---------------------------------------------------------------------------
# Small copies, for lists
# ---------------------------------------------------------------------------

def thumbnail(db: Session, storage: Storage, picture: StoredPicture) -> tuple[bytes, str]:
    """A small copy of the picture, made the first time it is asked for."""
    if picture.thumb_path:
        try:
            return storage.get(picture.thumb_path), "image/webp"
        except StorageError:
            picture.thumb_path = None
    image = open_picture(storage, picture)
    image.thumbnail(THUMB, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "WEBP", quality=72, method=3)
    key = f"small{picture.player_id}/{picture.sha256[:24]}{'' if picture.frame_index < 0 else f'_f{picture.frame_index:04d}'}.webp"
    try:
        storage.put(key, out.getvalue(), "image/webp")
        picture.thumb_path = key
        db.commit()
    except StorageError:
        db.rollback()  # it is made again next time
    return out.getvalue(), "image/webp"


# ---------------------------------------------------------------------------
# Finding
# ---------------------------------------------------------------------------

@dataclass
class Item:
    picture: StoredPicture
    state: str  # a key of STATES
    orders: int = 0  # saved orders read from it
    week: Optional[Week] = None  # of the upload that holds it
    submission_id: Optional[int] = None
    capture_id: Optional[int] = None

    @property
    def facts(self) -> dict:
        return self.picture.facts or {}

    @property
    def screen(self) -> str:
        name = "recording" if self.picture.kind == "video" and self.picture.frame_index < 0 else self.facts.get("screen", "")
        return SCREENS.get(name, "Picture")

    @property
    def symbols(self) -> list[str]:
        return self.facts.get("symbols", [])

    @property
    def title(self) -> str:
        """'Orders, MNQH2027 and ES1!': what a person would call it."""
        names = self.symbols
        shown = " and ".join(names[:2]) if len(names) < 3 else f"{names[0]}, {names[1]} and {len(names) - 2} more"
        return f"{self.screen}, {shown}" if shown else self.screen


def items(db: Session, pictures: Sequence[StoredPicture]) -> list[Item]:
    """Each picture with where it stands now: in a saved upload, one waiting, or none."""
    ids = [p.id for p in pictures]
    if not ids:
        return []
    frames: dict[int, list[int]] = {}
    for frame_id, parent_id in db.execute(select(StoredPicture.id, StoredPicture.parent_id).where(StoredPicture.parent_id.in_(ids))):
        frames.setdefault(parent_id, []).append(frame_id)
    everything = ids + [f for group in frames.values() for f in group]
    held: dict[int, list[tuple[Capture, Submission, Week]]] = {}
    for capture, submission, week in db.execute(
        select(Capture, Submission, Week).join(Submission, Submission.id == Capture.submission_id)
        .join(Week, Week.id == Submission.week_id).where(Capture.picture_id.in_(everything)).order_by(Capture.id)
    ):
        held.setdefault(capture.picture_id, []).append((capture, submission, week))
    counts = dict(db.execute(select(Capture.picture_id, func.count(Trade.id)).join(Trade, Trade.capture_id == Capture.id)
                             .where(Capture.picture_id.in_(everything)).group_by(Capture.picture_id)).all())
    found = []
    for picture in pictures:
        uploads = held.get(picture.id, [])
        saved = [u for u in uploads if (u[0].batch or 1) <= (u[1].confirmed_batch or 0)]
        waiting = [u for u in uploads if u not in saved]
        last = (waiting or saved or [None])[-1]
        found.append(Item(
            picture, "waiting" if waiting else "saved" if saved else "aside",
            counts.get(picture.id, 0) + sum(counts.get(f, 0) for f in frames.get(picture.id, [])),
            last[2] if last else None, last[1].id if last else None, last[0].id if last else None,
        ))
    return found


@dataclass
class Search:
    q: str = ""
    screen: str = ""
    symbol: str = ""
    state: str = ""
    session: str = ""
    since: Optional[date] = None
    until: Optional[date] = None

    @property
    def narrowed(self) -> bool:
        return any((self.q, self.screen, self.symbol, self.state, self.session, self.since, self.until))


@dataclass
class Page:
    items: list[Item]
    total: int  # what matches
    all: int  # everything this player has
    symbols: list[str] = field(default_factory=list)
    more: bool = False


PAGE = 48


def in_view(item: Item, first: Optional[date]) -> bool:
    """Whether the app shows a picture: not one of a week before `first`, the first week it shows."""
    day = item.week.week_start if item.week else item.picture.day or (item.picture.last_at.date() if item.picture.last_at else None)
    return first is None or day is None or day >= first


def search(db: Session, player_id: int, want: Search, *, private: bool, page: int = 1, first: Optional[date] = None) -> Page:
    """A player's pictures, newest first. `private`: also what is not saved (only its owner sees those).
    `first`: the first week the app shows, when earlier ones are put away."""
    whole = select(StoredPicture).where(StoredPicture.player_id == player_id, StoredPicture.frame_index == -1)
    rows = whole
    for word in want.q.casefold().split()[:8]:
        rows = rows.where(StoredPicture.words.contains(word, autoescape=True))
    if want.since:
        rows = rows.where(StoredPicture.day >= want.since)
    if want.until:
        rows = rows.where(StoredPicture.day <= want.until)
    everything = items(db, list(db.scalars(whole.order_by(StoredPicture.day.desc(), StoredPicture.last_at.desc(), StoredPicture.id.desc()))))
    everything = [i for i in everything if in_view(i, first) and (private or i.state == "saved")]
    if want.q or want.since or want.until:
        ids = set(db.scalars(rows.with_only_columns(StoredPicture.id)))
        matching = [i for i in everything if i.picture.id in ids]
    else:
        matching = everything
    if want.screen:
        matching = [i for i in matching if i.screen == SCREENS.get(want.screen)]
    if want.symbol:
        matching = [i for i in matching if want.symbol in i.symbols]
    if want.state:
        matching = [i for i in matching if i.state == want.state]
    if want.session:
        matching = [i for i in matching if want.session in i.facts.get("sessions", [])]
    symbols = sorted({s for i in everything for s in i.symbols})
    shown = matching[: PAGE * max(1, page)]
    return Page(shown, len(matching), len(everything), symbols, len(matching) > len(shown))


def said_about(item: Item, first: Optional[date] = None) -> str:
    """'Already saved with Tuesday 23 Dec: 4 orders. Nothing is counted twice.' for the Submit page."""
    day = item.picture.day
    if not in_view(item, first):
        return "Already sent in an earlier week. Nothing is counted twice."
    when = f"{day:%A} {day.day} {day:%b}" if day else "an earlier day"
    if item.state == "saved":
        orders = f": {present.plural(item.orders, 'order')}" if item.orders else ""
        return f"Already saved with {when}{orders}. Its orders are counted once."
    if item.state == "waiting":
        return f"Already in the upload for {when} that waits to be checked."
    return f"Sent before, for {when}, and set aside. It is read already."


def orders_on(db: Session, picture: StoredPicture) -> list[Trade]:
    """The saved orders this picture backs up: read from it, or listed on it by their order ID."""
    ids = [picture.id, *db.scalars(select(StoredPicture.id).where(StoredPicture.parent_id == picture.id))]
    listed = (picture.facts or {}).get("orders", [])
    return list(db.scalars(select(Trade).outerjoin(Capture, Capture.id == Trade.capture_id).where(
        Trade.player_id == picture.player_id,
        or_(Capture.picture_id.in_(ids), Trade.order_id.in_(listed) if listed else Trade.id == -1),
    ).order_by(Trade.closing_time, Trade.id)))


def pictures_of(db: Session, trade: Trade) -> list[StoredPicture]:
    """Every picture that shows this order: the one it was read from first, then any that lists its ID."""
    first = db.get(Capture, trade.capture_id) if trade.capture_id else None
    found = [db.get(StoredPicture, first.picture_id)] if first is not None and first.picture_id else []
    if trade.order_id:
        found += db.scalars(select(StoredPicture).where(
            StoredPicture.player_id == trade.player_id, StoredPicture.words.contains(trade.order_id.casefold(), autoescape=True),
        ).order_by(StoredPicture.frame_index, StoredPicture.last_at))
    unique = {p.id: p for p in found if p is not None}
    return list(unique.values())[:12]


# ---------------------------------------------------------------------------
# Removing one for good, which only its owner can ask for
# ---------------------------------------------------------------------------

def delete_for_good(db: Session, storage: Storage, picture: StoredPicture) -> None:
    """Only for a picture no upload holds. Its file, small copy and record go."""
    group = [picture, *db.scalars(select(StoredPicture).where(StoredPicture.parent_id == picture.id))]
    paths = {p for one in group for p in (one.stored_path, one.thumb_path) if p}
    for one in reversed(group):
        db.delete(one)
    db.commit()
    kept = still_needed(db, paths)
    for path in paths - kept:
        try:
            storage.delete(path)
        except StorageError:
            pass  # an orphaned file is harmless


def still_needed(db: Session, paths: Iterable[str]) -> set[str]:
    """Files another capture or picture also points at."""
    paths = list(paths)
    if not paths:
        return set()
    return (set(db.scalars(select(Capture.stored_path).where(Capture.stored_path.in_(paths))))
            | set(db.scalars(select(StoredPicture.stored_path).where(StoredPicture.stored_path.in_(paths))))
            | set(db.scalars(select(StoredPicture.thumb_path).where(StoredPicture.thumb_path.in_(paths)))))
