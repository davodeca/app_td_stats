"""The introduction and the short films about new features: which one a player still owes, and what
the admin does with them.

Two kinds, kept apart. One introduction is live at a time and is for accounts made since it went
live, unless the admin shows it to everyone. A short film is for people who were here before the
change, comes only after the introduction is out of the way, and never again once it was watched,
skipped or closed. The admin is never shown either; they preview. No web here.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Mapping, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from . import film_scripts, narrator, options
from .models import Film, FilmView, Player
from .voting import aware

KINDS = {"intro": "Introduction", "update": "New feature"}
AUDIENCES = {"new": "New accounts only", "all": "Everyone, once"}
ARTS = {"": "Words only", "figure": "Figure", "door": "Doorway", "table": "Table", "target": "Target", "clock": "Clock",
        "phone": "Phone", "scan": "Paper being read", "stamp": "Stamp", "scales": "Scales", "ballot": "Ballot box",
        "app": "The app", "tap-week": "Tap Week", "tap-submit": "Tap Submit", "tap-challenge": "Tap Challenge",
        "tap-breakdown": "Tap Breakdown", "tap-you": "Tap You", "days": "Pick a day", "pictures": "Send pictures", "check": "Check a line",
        "save": "Save", "rest": "No trades", "second": "Three rising bars", "cup": "Cup", "candles": "Candles", "folder": "File", "lock": "Lock", "line": "Rising line", "mark": "The app's mark"}
TONES = {"red": "Red", "dark": "Dark"}
MOODS = {1: "Still", 2: "A pulse", 3: "Driving", 4: "The drop"}
DONE = ("skipped", "completed")
OPENS = 3  # opened this often without an end counts as seen: nobody is asked for ever
REST = timedelta(hours=12)  # between the introduction and the first short film
MAX_SCENES, MAX_SHOW, MAX_SAY = 40, 90, 260
BEAT = 60 / 128  # the music's beat (scripts/make_film_music.py); every cut lands on one
BAR = 4 * BEAT
LEAD, BREATH = 0.22, 0.3  # quiet before and after a spoken line, in seconds
STATIC = Path(__file__).resolve().parent.parent / "static" / "films"
MUSIC = ("still", "pulse", "drive", "drop", "rise", "hit")
SOUNDS = {"two": "Two sides: one piece in two parts", "moods": "Follows each scene", "own": "Your own two songs", "none": "No music"}
# The piece in two parts (scripts/make_film_track.py), in seconds: when it changes, when the second side's
# best part is over, when it ends, and how long the file is with its echo.
TWO = {"file": "two-sides.mp3", "beat": 60 / 144, "change": 28 * 240 / 144, "whole": 36 * 240 / 144, "end": 43 * 240 / 144, "length": 43 * 240 / 144 + 5}


class FilmError(ValueError):
    """Something the admin can put right. The message is safe to show."""


# ---------------------------------------------------------------------------
# The films that come with the app
# ---------------------------------------------------------------------------

def _made() -> dict:
    """The recordings that come with the app: which words each one says, and when."""
    path = STATIC / "voices.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def built_in(key: Optional[str]) -> Optional[dict]:
    return next((film for film in film_scripts.BUILT_IN if film["key"] == key), None)


def version(scenes: Sequence[Mapping]) -> str:
    """Changes with any word, drawing or time of a script."""
    return hashlib.sha256(json.dumps(list(scenes), sort_keys=True).encode("utf-8")).hexdigest()[:16]


def renew(db: Session, now: datetime) -> list[str]:
    """Where a film still stands as an earlier version of the app brought it, the new version takes its place.
    One the admin wrote in, or gave a video of its own, stays as it is. One that `waits` comes off the
    screen and is for every player once the admin starts it, whatever they saw before."""
    done = []
    for script in film_scripts.BUILT_IN:
        film = db.scalar(select(Film).where(Film.key == script["key"])) if script.get("was") else None
        if film is None or film.video or version(film.scenes) not in script["was"]:
            continue
        options.log(db, None, "intro", f"{film.title} became {script['title']}", {"title": film.title}, {"title": script["title"]})
        _as_it_comes(film, script, now)
        if script.get("waits"):
            _wait(film)
        done.append(script["title"])
    return done


def _wait(film: Film) -> None:
    film.state, film.audience, film.round = "draft", "all", film.round + 1
    film.live_since = film.starts_at = film.ends_at = None


def bring(db: Session, now: datetime) -> str:
    """For a launch: the introduction is the one the app comes with, waiting for the admin, even where the old
    one was rewritten, replaced by a video or deleted. What the admin made stays, as a draft of its own.
    The caller commits. Returns its title, or nothing where it waits already."""
    script = film_scripts.MAIN
    film = db.scalar(select(Film).where(Film.key == script["key"]))
    if film is None:
        gone = [key for key in options.read(db, "intro")["gone"] if key != script["key"]]
        options.write(db, "intro", {"gone": gone})
        film = Film(key=script["key"], kind=script["kind"], scenes=[], title="", line="", link="", round=0, created_at=now, changed_at=now)
        db.add(film)
    elif film.video or version(film.scenes) != version(script["scenes"]):
        own = Film(kind=film.kind, title=film.title, line=film.line, link=film.link, scenes=film.scenes, voice=film.voice, video=film.video,
                   music=film.music, may_skip=film.may_skip, state="draft", audience=film.audience, created_at=now, changed_at=now)
        db.add(own)
        db.flush()
        sound = options.read(db, "intro")["sound"].get(str(film.id))
        if sound:
            keep_sound(db, film, None)
            keep_sound(db, own, sound)
        film.video = None
    elif film.state == "draft":
        return ""
    _as_it_comes(film, script, now)
    _wait(film)
    return film.title


def _as_it_comes(film: Film, script: Mapping, now: datetime) -> None:
    film.title, film.line, film.link = script["title"], script["line"], script.get("link", "")
    film.scenes, film.voice, film.changed_at = script["scenes"], _made().get(script["key"]), now


def install(db: Session, now: datetime) -> list[str]:
    """Add the films the app comes with, once. Runs at every start; one the admin removed stays away.


    The introduction is live from this moment for accounts made after it; the short films wait
    as drafts until the admin puts them up."""
    have, gone = set(db.scalars(select(Film.key))), options.read(db, "intro")["gone"]
    added = renew(db, now)
    for script in film_scripts.BUILT_IN:
        if script["key"] in have or script["key"] in gone:
            continue
        intro = script["kind"] == "intro"
        db.add(Film(key=script["key"], kind=script["kind"], title=script["title"], line=script["line"], link=script.get("link", ""),
                    scenes=script["scenes"], voice=_made().get(script["key"]), state="live" if intro else "draft",
                    audience="new" if intro else "all", live_since=now if intro else None, created_at=now, changed_at=now))
        added.append(script["title"])
    db.commit()
    return added


# ---------------------------------------------------------------------------
# Who is shown what
# ---------------------------------------------------------------------------

def status(film: Film, now: datetime) -> str:
    """draft | scheduled | live | ended | off"""
    if film.state != "live":
        return film.state
    if film.starts_at is not None and aware(film.starts_at) > now:
        return "scheduled"
    return "ended" if film.ends_at is not None and aware(film.ends_at) <= now else "live"


def headline(db: Session, now: datetime) -> Optional[Film]:
    """The film the Admin page is about: one that is up or has a start, else the one the app was launched with, else the newest."""
    every = list(db.scalars(select(Film).order_by(Film.id)))
    order = {"live": 0, "scheduled": 1}
    rank = lambda f: (order.get(status(f, now), 2), f.kind != "intro", f.key != film_scripts.MAIN["key"], -f.id)
    return min(every, key=rank) if every else None


def _went_live(film: Film) -> Optional[datetime]:
    moments = [aware(m) for m in (film.live_since, film.starts_at) if m is not None]
    return max(moments) if moments else None


def is_for(film: Film, player: Player) -> bool:
    """Whether a live film is meant for this person at all."""
    since, joined = _went_live(film), aware(player.created_at)
    if since is None:
        return False
    if film.kind == "intro":
        return film.audience == "all" or joined >= since
    return joined < since  # the app has always been like this for whoever came later


def seen(film: Film, view: Optional[FilmView]) -> bool:
    return view is not None and view.round >= film.round and (view.state in DONE or view.opens >= OPENS)


def due(db: Session, player: Player, now: datetime) -> Optional[Film]:
    """The film to show this player now. The introduction first; the oldest short film after it."""
    if player.is_admin:
        return None
    live = [f for f in db.scalars(select(Film).where(Film.state == "live").order_by(Film.id)) if status(f, now) == "live"]
    if not live:
        return None
    views = {v.film_id: v for v in db.scalars(select(FilmView).where(FilmView.player_id == player.id))}
    intro = next((f for f in live if f.kind == "intro"), None)
    if intro is not None and is_for(intro, player):
        view = views.get(intro.id)
        if not seen(intro, view):
            return intro
        if view is not None and now - aware(view.last_at) < REST:
            return None  # one film a day is enough
    waiting = [f for f in live if f.kind == "update" and is_for(f, player) and not seen(f, views.get(f.id))]
    return min(waiting, key=lambda f: (_went_live(f), f.id)) if waiting else None


def shelf(db: Session, now: datetime) -> list[Film]:
    """What anyone may watch again: the introduction, then the short films, newest first."""
    live = [f for f in db.scalars(select(Film)) if status(f, now) in ("live", "ended")]
    return sorted(live, key=lambda f: (f.kind != "intro", -(_went_live(f) or now).timestamp()))


def note_view(db: Session, film: Film, player: Player, what: str, reached: int, now: datetime) -> Optional[FilmView]:
    """Remember what happened. A later skip never takes back that it was watched to the end."""
    if player.is_admin or status(film, now) not in ("live", "ended"):
        return None  # a preview leaves no trace
    if what not in ("started", *DONE):
        raise FilmError("The app does not know that.")
    view = db.scalar(select(FilmView).where(FilmView.film_id == film.id, FilmView.player_id == player.id))
    if view is None:
        view = FilmView(film_id=film.id, player_id=player.id, state=what, round=film.round, opens=0, reached=0, first_at=now, last_at=now)
        db.add(view)
    elif view.round < film.round:  # shown again by the admin: it starts over
        view.state, view.round, view.opens, view.reached = what, film.round, 0, 0
    order = ("started", *DONE)
    view.state = max(view.state, what, key=order.index)
    view.opens += what == "started"
    view.reached = 100 if what == "completed" else max(view.reached, min(100, max(0, reached)))
    view.last_at = now
    db.commit()
    return view


@dataclass(frozen=True)
class Audience:
    """One player beside one film, for the admin."""

    player: Player
    word: str
    view: Optional[FilmView]


def audience(db: Session, film: Film, players: Sequence[Player], now: datetime) -> list[Audience]:
    views = {v.player_id: v for v in db.scalars(select(FilmView).where(FilmView.film_id == film.id))}
    out = []
    for player in players:
        view = views.get(player.id)
        current = view is not None and view.round >= film.round
        if player.is_admin:
            word = "You: preview only"
        elif current:
            word = {"completed": "Watched it all", "skipped": f"Skipped at {view.reached}%"}.get(view.state, f"Started, {view.reached}%")
        elif status(film, now) not in ("live", "scheduled"):
            word = "Not shown"
        else:
            word = "Not yet" if is_for(film, player) else "Not for them"
        out.append(Audience(player, word, view))
    return out


# ---------------------------------------------------------------------------
# The film as the player (static/film.js) gets it
# ---------------------------------------------------------------------------

def lines(scenes: Sequence[Mapping]) -> list[str]:
    return [" ".join(s["say"].split()) for s in scenes if s.get("say", "").strip()]


def voice_state(film: Film) -> str:
    """none | ready | old (the words changed after it was recorded)"""
    if not film.voice:
        return "none"
    return "ready" if film.voice.get("of") == narrator.fingerprint(lines(film.scenes)) else "old"


def _up(moment: float, step: float) -> float:
    return math.ceil(moment / step - 1e-6) * step


# ---------------------------------------------------------------------------
# The music
# ---------------------------------------------------------------------------

def sound_of(film: Film) -> dict:
    """What plays under the film: {"kind": one of SOUNDS, and for the admin's own songs "songs" and "mix"}.

    Kept in the settings beside the films that were deleted, one entry per film that differs from how it came."""
    db = object_session(film)
    kept = options.read(db, "intro")["sound"].get(str(film.id), {}) if db is not None and film.id else {}
    kind = kept.get("kind") or (built_in(film.key) or {}).get("sound", "moods")
    return {"songs": [], "mix": None, **kept, "kind": "none" if not film.music else kind}


def keep_sound(db: Session, film: Film, sound: Optional[dict]) -> None:
    """Remember a film's music, or forget it. The caller commits."""
    every = dict(options.read(db, "intro")["sound"])
    every.pop(str(film.id), None)
    if sound is not None:
        every[str(film.id)] = sound
    options.write(db, "intro", {"sound": every})


def set_sound(db: Session, by: Player, film: Film, kind: str, now: datetime) -> bool:
    if kind not in SOUNDS:
        raise FilmError("Pick what plays.")
    sound = sound_of(film)
    if kind == "own" and not sound["mix"]:
        raise FilmError("Add your two songs first.")
    if kind == sound["kind"]:
        return False
    film.music, film.changed_at = kind != "none", now
    if kind != "none":
        keep_sound(db, film, {**{k: sound[k] for k in ("songs", "mix") if sound[k]}, "kind": kind})
    options.log(db, by, "intro", f"Music of {film.title}: {options.lower_first(SOUNDS[kind])}", {"music": SOUNDS[sound["kind"]]}, {"music": SOUNDS[kind]})
    db.commit()
    return True


def set_songs(db: Session, by: Player, film: Film, songs: list[dict], mix: dict, now: datetime) -> list[str]:
    """The admin's two songs and the soundtrack made of them. Returns the files they replace."""
    old = sound_of(film)
    keep_sound(db, film, {"kind": "own", "songs": songs, "mix": mix})
    film.music, film.changed_at = True, now
    options.log(db, by, "intro", f"Mixed {songs[0]['name']} and {songs[1]['name']} for {film.title}")
    db.commit()
    kept = {song["key"] for song in songs}
    return [part["key"] for part in (*old["songs"], old["mix"]) if part and part["key"] not in kept]


def drop_songs(db: Session, by: Player, film: Film, now: datetime) -> list[str]:
    sound = sound_of(film)
    files = [part["key"] for part in (*sound["songs"], sound["mix"]) if part]
    keep_sound(db, film, None)
    film.changed_at = now
    options.log(db, by, "intro", f"Took the own songs out of {film.title}")
    db.commit()
    return files


def track_of(film: Film, ends: float) -> Optional[dict]:
    """The one continuous piece under a film that ends at `ends`, for the player: how long it may play on
    after the last picture (`until`), and which stretch goes round when the film is longer."""
    sound = sound_of(film)
    if sound["kind"] == "own" and sound["mix"]:
        return {"until": sound["mix"]["length"]}
    if sound["kind"] != "two":
        return None
    if TWO["end"] - 0.6 < ends < TWO["length"]:  # the last picture stands on the last hit, or comes out of it
        return {"until": TWO["length"]}
    if ends > TWO["end"]:
        return {"until": ends, "round": [round(TWO["change"], 4), round(TWO["end"], 4)]}
    return {"until": round(max(ends, TWO["whole"]) if ends > TWO["change"] else ends, 4)}  # never in the middle of its best part


def turn_of(film: Film, scenes: Sequence[Mapping]) -> Optional[float]:
    """When two songs of the admin's own should change, for a film that came with such a moment and still has it."""
    script = built_in(film.key) or {}
    n = script.get("turn", -1)
    return scenes[n]["from"] if 0 <= n < len(scenes) and film.scenes[n]["show"] == script["scenes"][n]["show"] else None


def timeline(film: Film, kind: str = "") -> list[dict]:
    """Every scene with when it starts and ends. Cuts land on the beat; the drop on a bar.

    `kind` is the music it is cut for, when that is not what plays yet. A film made for the two-sided track
    keeps its cuts under the admin's own songs."""
    kind = kind or sound_of(film)["kind"]
    beat = TWO["beat"] if kind == "two" or kind == "own" and (built_in(film.key) or {}).get("sound") == "two" else BEAT
    cues = list(film.voice["cues"]) if voice_state(film) == "ready" else []
    out, at, spoken, dropped = [], 0.0, 0, False
    for scene in film.scenes:
        if scene["mood"] == 4 and not dropped:
            start, dropped = _up(at, 4 * beat), True
            if out:
                out[-1]["to"] = round(start, 4)
            at = start
        cue = None
        if scene.get("say", "").strip():
            if spoken < len(cues):
                cue = cues[spoken]
            spoken += 1
            talk = cue[1] - cue[0] if cue else 0.9 + 0.34 * narrator.words(scene["say"])
            need = max(LEAD + talk + BREATH, scene["secs"])
        else:
            need = scene["secs"] or 1.2 + 0.4 * narrator.words(scene["show"])
        end = _up(at + max(need, beat), beat)
        out.append({"from": round(at, 4), "to": round(end, 4), "show": [w for w in scene["show"].split("\n") if w.strip()],
                    "say": " ".join(scene.get("say", "").split()), "art": scene["art"], "tone": scene["tone"], "mood": scene["mood"],
                    "cue": [cue[0], round(cue[1] - cue[0], 3)] if cue else None})
        at = end
    return out


# The mission film lost its last part after it may already have gone up. Those files stay as they are, and
# the player stops on "I will leave you to prepare". A file is known by its size in bytes.
ENDS = {17_127_722: 111.2, 14_293_336: 111.2}


def ends(film: Film) -> Optional[float]:
    """Where the player stops a video before its own end."""
    return ENDS.get((film.video or {}).get("size"))


def seconds(film: Film) -> int:
    if film.video:
        return round(ends(film) or film.video.get("seconds") or 0)
    scenes = timeline(film)
    return round(scenes[-1]["to"]) if scenes else 0


# ---------------------------------------------------------------------------
# What the admin does
# ---------------------------------------------------------------------------

def _text(value: str, most: int, name: str, need: bool = False) -> str:
    value = " ".join(value.split())
    if need and not value:
        raise FilmError(f"Write {name}.")
    if len(value) > most:
        raise FilmError(f"{name[:1].upper() + name[1:]} takes {most} characters at most.")
    return value


def clean_scene(scene: Mapping, number: int) -> dict:
    show = "\n".join(line for line in (" ".join(l.split()) for l in str(scene.get("show", "")).splitlines()) if line)
    say = " ".join(str(scene.get("say", "")).split())
    if len(show) > MAX_SHOW or len(say) > MAX_SAY:
        raise FilmError(f"Scene {number}: at most {MAX_SHOW} characters on the screen and {MAX_SAY} to say.")
    try:
        mood, secs = int(scene.get("mood") or 1), round(float(str(scene.get("secs") or 0).replace(",", ".")), 4)
    except ValueError as exc:
        raise FilmError(f"Scene {number}: type the seconds as a number.") from exc
    if scene.get("art", "") not in ARTS or scene.get("tone") not in TONES or mood not in MOODS or not 0 <= secs <= 30:
        raise FilmError(f"Scene {number}: pick a drawing, a ground and a mood, and at most 30 seconds.")
    return {"show": show, "say": say, "art": scene.get("art", ""), "tone": scene["tone"], "mood": mood, "secs": secs}


def clean_link(link: str) -> str:
    link = link.strip()
    if link and (not link.startswith("/") or link.startswith("//") or "\\" in link or len(link) > 120 or any(c.isspace() for c in link)):
        raise FilmError("The page it leads to starts with one slash, like /market.")
    return link


def create(db: Session, by: Player, kind: str, title: str, line: str, now: datetime) -> Film:
    if kind not in KINDS:
        raise FilmError("Pick what kind of film it is.")
    title = _text(title, 60, "a title", True)
    line = _text(line, 140, "the line under the title")
    first = {"show": title[:MAX_SHOW], "say": line, "art": "folder", "tone": "dark", "mood": 2, "secs": 0}
    film = Film(kind=kind, title=title, line=line, scenes=[first], state="draft", audience="new" if kind == "intro" else "all",
                created_at=now, changed_at=now)
    db.add(film)
    options.log(db, by, "intro", f"Started the film {title}")
    db.commit()
    return film


def save(db: Session, by: Player, film: Film, title: str, line: str, link: str, scenes: Sequence[Mapping], music: bool,
         may_skip: bool, now: datetime) -> bool:
    title, line, link = _text(title, 60, "a title", True), _text(line, 140, "the line under the title"), clean_link(link)
    if len(scenes) > MAX_SCENES:
        raise FilmError(f"A film has {MAX_SCENES} scenes at most.")
    clean = [clean_scene(scene, n) for n, scene in enumerate(scenes, 1)]
    clean = [scene for scene in clean if scene["show"] or scene["say"] or scene["art"]]
    if not clean and not film.video:
        raise FilmError("A film needs at least one scene.")
    before = {"title": film.title, "line": film.line, "link": film.link, "music": film.music, "may_skip": film.may_skip, "scenes": film.scenes}
    after = {"title": title, "line": line, "link": link, "music": music, "may_skip": may_skip, "scenes": clean}
    changed = {key for key in after if after[key] != before[key]}
    if not changed:
        return False
    for key in changed:
        setattr(film, key, after[key])
    film.changed_at = now
    options.log(db, by, "intro", f"Changed the film {title}", {k: before[k] for k in changed if k != "scenes"} or None,
                {k: after[k] for k in changed if k != "scenes"} or None)
    db.commit()
    return True


def playable(film: Film) -> bool:
    return bool(film.video or film.scenes)


def publish(db: Session, by: Player, film: Film, who: str, starts: Optional[datetime], ends: Optional[datetime], now: datetime) -> str:
    if who not in AUDIENCES:
        raise FilmError("Pick who sees it.")
    if not playable(film):
        raise FilmError("There is nothing in this film yet.")
    if starts is not None and starts <= now:
        starts = None
    if ends is not None and ends <= (starts or now):
        raise FilmError("It has to end after it starts.")
    before = status(film, now)
    if film.kind == "intro":  # one introduction at a time
        for other in db.scalars(select(Film).where(Film.kind == "intro", Film.state == "live", Film.id != film.id)):
            other.state = "off"
            options.log(db, by, "intro", f"Stopped {other.title}: {film.title} took its place")
    film.audience = who if film.kind == "intro" else "all"
    film.starts_at, film.ends_at = starts, ends
    if film.state != "live" or film.live_since is None:
        film.live_since = now
    film.state, film.changed_at = "live", now
    options.log(db, by, "intro", f"{'Scheduled' if starts else 'Put up'} {film.title}", {"state": before}, {
        "state": status(film, now), "for": film.audience, "from": starts.isoformat() if starts else None, "to": ends.isoformat() if ends else None})
    db.commit()
    return status(film, now)


def stop(db: Session, by: Player, film: Film, now: datetime) -> None:
    if film.state != "live":
        raise FilmError("It is not up.")
    options.log(db, by, "intro", f"Stopped {film.title}", {"state": status(film, now)}, {"state": "off"})
    film.state, film.changed_at = "off", now
    db.commit()


def again(db: Session, by: Player, film: Film, now: datetime) -> None:
    """Everyone it is for sees it once more, whatever they did the last time."""
    if status(film, now) not in ("live", "scheduled"):
        raise FilmError("Put it up first.")
    film.round += 1
    film.changed_at = now
    if film.kind == "intro":
        film.audience = "all"
    options.log(db, by, "intro", f"Shows {film.title} to everyone again")
    db.commit()


def again_for(db: Session, by: Player, film: Film, player: Player) -> None:
    view = db.scalar(select(FilmView).where(FilmView.film_id == film.id, FilmView.player_id == player.id))
    if view is None:
        raise FilmError(f"{player.name} has not opened it yet.")
    db.delete(view)
    options.log(db, by, "intro", f"Shows {film.title} to {player.name} again")
    db.commit()


def copy(db: Session, by: Player, film: Film, now: datetime) -> Film:
    twin = Film(kind=film.kind, title=f"{film.title[:53]} (copy)", line=film.line, link=film.link, scenes=film.scenes,
                voice=film.voice if film.voice and film.voice.get("file") else None, music=film.music, may_skip=film.may_skip,
                state="draft", audience=film.audience, created_at=now, changed_at=now)
    db.add(twin)
    db.flush()
    if (kind := sound_of(film)["kind"]) in ("two", "moods"):
        keep_sound(db, twin, {"kind": kind})
    options.log(db, by, "intro", f"Copied {film.title}")
    db.commit()
    return twin


def restore(db: Session, by: Player, film: Film, now: datetime) -> None:
    script = built_in(film.key)
    if script is None:
        raise FilmError("This film did not come with the app.")
    _as_it_comes(film, script, now)
    film.music = True
    if sound_of(film)["kind"] != "own":
        keep_sound(db, film, None)
    options.log(db, by, "intro", f"Put {film.title} back as it came")
    db.commit()


def remove(db: Session, by: Player, film: Film) -> list[str]:
    """Take a film away for good. Returns the files of its own that can go too."""
    if film.state == "live":
        raise FilmError("Stop it first.")
    if film.key:
        options.write(db, "intro", {"gone": sorted({*options.read(db, "intro")["gone"], film.key})})
    files = own_files(film)
    keep_sound(db, film, None)
    options.log(db, by, "intro", f"Deleted the film {film.title}")
    db.query(FilmView).filter(FilmView.film_id == film.id).delete()
    db.delete(film)
    db.commit()
    return files


def own_files(film: Film) -> list[str]:
    sound = sound_of(film)
    return [part["key"] for part in (film.voice, film.video, *sound["songs"], sound["mix"]) if part and part.get("key")]


def set_voice(db: Session, by: Player, film: Film, voice: Optional[dict], now: datetime) -> Optional[str]:
    """The new recording, or none. Returns the file it replaces."""
    old = (film.voice or {}).get("key")
    film.voice, film.changed_at = voice, now
    options.log(db, by, "intro", f"{'Recorded the narrator for' if voice else 'Took the narrator off'} {film.title}")
    db.commit()
    return old


def set_video(db: Session, by: Player, film: Film, video: Optional[dict], now: datetime) -> Optional[str]:
    old = (film.video or {}).get("key")
    film.video, film.changed_at = video, now
    options.log(db, by, "intro", f"{'Added a video to' if video else 'Took the video off'} {film.title}")
    db.commit()
    return old
