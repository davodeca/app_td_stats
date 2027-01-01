"""The films' pages: watching one, what a player did with it, and the admin's desk for all of them.

Which film is shown to whom is decided in films.py; these routes check who is asking, read the
form, keep the files and send the browser back with one sentence. main.py includes this router at
its end.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import activity, films, narrator, options, present, services, soundtrack, voting
from . import main as web
from .config import get_settings
from .films import FilmError
from .market_pages import ASKED_ON
from .models import Film, Player
from .narrator import NarratorError
from .soundtrack import SoundError
from .storage import Storage, StorageError

router = APIRouter()
MAX_VIDEO = 80 * 1024 * 1024
MAX_SONG = 25 * 1024 * 1024
MAX_VIDEO_SECONDS = 300
PIECE = 2 * 1024 * 1024  # a video goes out in pieces of this size, so the server never holds all of it
FAR = 365  # days


# ---------------------------------------------------------------------------
# On every page
# ---------------------------------------------------------------------------

def pack(film: Film) -> dict:
    """What static/film.js needs to play it."""
    scenes = [] if film.video else [{part: kept for part, kept in scene.items() if part != "say"} for scene in films.timeline(film)]
    voice = None
    if scenes and films.voice_state(film) == "ready":
        name = film.voice.get("file")
        voice = f"/static/films/{name}?v={film.voice['of']}" if name else f"/films/{film.id}/voice?v={film.voice['of']}"
    sound = films.sound_of(film) if scenes else {"kind": "none"}
    track = films.track_of(film, scenes[-1]["to"]) if scenes else None
    if track:
        mix = sound["mix"] if sound["kind"] == "own" else None
        track["url"] = f"/films/{film.id}/music?v={mix['key'][-12:-4]}" if mix else f"/static/films/{films.TWO['file']}?v={web.ASSET_VERSION}"
    return {
        "id": film.id, "kind": film.kind, "scenes": scenes, "voice": voice, "skip": film.may_skip, "track": track,
        "music": {name: f"/static/films/{name}.mp3?v={web.ASSET_VERSION}" for name in films.MUSIC} if sound["kind"] == "moods" else None,
        "art": f"/static/films/art.svg?v={web.ASSET_VERSION}", "video": f"/films/{film.id}/video?v={film.video['key'][-12:]}" if film.video else None,
        "ends": films.ends(film), "seen": f"/films/{film.id}/seen",
    }


def due_film(request: Request, shell: Optional[dict], me) -> Optional[Film]:
    """The film to open over this page, if this player owes one."""
    if shell is None or me is None or me.is_admin or web.as_player(request) or request.url.path not in ASKED_ON:
        return None
    player = shell["db"].get(Player, me.id)
    return films.due(shell["db"], player, services.now()) if player is not None else None


web.templates.env.globals.update(due_film=due_film, film_pack=pack, film_seconds=films.seconds)


def film_for(request: Request, db: Session, film_id: int) -> Film:
    """A film this person may open: one that is or was up. The admin opens every one."""
    film = db.get(Film, film_id)
    if film is None or not (web.viewer_of(request).is_admin or films.status(film, services.now()) in ("live", "ended")):
        raise HTTPException(404, "That film does not exist.")
    return film


@router.get("/films", response_class=HTMLResponse)
def shelf_page(request: Request, db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    return web.render(request, "films.html", {"shell": base, "title": "Films", "films": films.shelf(db, services.now())})


@router.get("/films/{film_id:int}", response_class=HTMLResponse)
def film_page(request: Request, film_id: int, db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    film = film_for(request, db, film_id)
    return web.render(request, "film.html", {"shell": base, "title": film.title, "film": film,
                                             "up": films.status(film, services.now()) in ("live", "ended")})


@router.post("/films/{film_id:int}/seen")
def film_seen(request: Request, film_id: int, do: str = Form("skipped"), at: int = Form(0), back: str = Form(""),
              db: Session = Depends(web.get_db)):
    film, player = film_for(request, db, film_id), db.get(Player, web.viewer_of(request).id)
    try:
        view = films.note_view(db, film, player, do, at, services.now())
    except FilmError as exc:
        raise HTTPException(400, str(exc)) from exc
    if view is not None and do != "started":
        activity.record("film", request, player=player.id, name=player.name, film=film.title, did=do)
    return RedirectResponse(web.auth.safe_next(back), status_code=303) if back else Response(status_code=204)


@router.get("/films/{film_id:int}/voice")
def film_voice(request: Request, film_id: int, db: Session = Depends(web.get_db), storage: Storage = Depends(web.storage_dependency)):
    film = film_for(request, db, film_id)
    if not film.voice or not film.voice.get("key"):
        raise HTTPException(404, "This film has no recording.")
    try:
        data = storage.get(film.voice["key"])
    except StorageError as exc:
        raise HTTPException(404, "The recording is no longer in storage.") from exc
    return Response(data, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/films/{film_id:int}/music")
def film_music(request: Request, film_id: int, db: Session = Depends(web.get_db), storage: Storage = Depends(web.storage_dependency)):
    """The soundtrack mixed from the admin's two songs. The songs themselves are never handed out."""
    mix = films.sound_of(film_for(request, db, film_id))["mix"]
    if not mix:
        raise HTTPException(404, "This film has no music of its own.")
    try:
        data = storage.get(mix["key"])
    except StorageError as exc:
        raise HTTPException(404, "The music is no longer in storage.") from exc
    return Response(data, media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


def piece_of(header: str, size: int) -> tuple[int, int]:
    """The bytes to answer a Range with. An iPhone plays nothing from a server that ignores it."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match or not any(match.groups()):
        raise ValueError
    first, last = match.groups()
    if not first:  # the last so many bytes
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError
    return start, min(end, start + PIECE - 1)


@router.get("/films/{film_id:int}/video")
def film_video(request: Request, film_id: int, db: Session = Depends(web.get_db), storage: Storage = Depends(web.storage_dependency)):
    film = film_for(request, db, film_id)
    if not film.video:
        raise HTTPException(404, "This film has no video.")
    size = film.video["size"]
    try:
        start, end = piece_of(request.headers.get("range") or "bytes=0-", size)
    except ValueError:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    try:
        data = storage.part(film.video["key"], start, end)
    except StorageError as exc:
        raise HTTPException(404, "The video is no longer in storage.") from exc
    return Response(data, status_code=206, media_type="video/mp4", headers={
        "Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{start + len(data) - 1}/{size}",
        "Cache-Control": "private, max-age=31536000, immutable"})


# ---------------------------------------------------------------------------
# The admin's desk
# ---------------------------------------------------------------------------

def _admin(request: Request, db: Session) -> tuple[Player, dict]:
    viewer = web.require_admin(request)
    base = web.shell(db)
    if base is None:
        raise HTTPException(404, "The battle is not set up yet.")
    return db.get(Player, viewer.id), base


def _film(db: Session, film_id: int) -> Film:
    film = db.get(Film, film_id)
    if film is None:
        raise HTTPException(404, "That film does not exist.")
    return film


def _back(request: Request, film: Optional[Film], done: str = "", error: str = "", at: str = "", came: str = "") -> RedirectResponse:
    to = "/admin" if came == "admin" else (f"/admin/intro/{film.id}" if film is not None else "/admin/intro") + at
    return web.admin_note(request, to=to, **({"error": error} if error else {"done": done}))


def _moment(day: str, at: str) -> Optional[datetime]:
    if not day:
        return None
    try:
        moment = datetime.combine(date.fromisoformat(day), voting.clock(at or "00:00"), tzinfo=services.app_tz())
    except (ValueError, voting.VoteError) as exc:
        raise FilmError("Pick a day and a time like 18:00.") from exc
    if moment > services.now() + timedelta(days=FAR):
        raise FilmError("That is more than a year away.")
    return moment


def card(db: Session, base: dict, film: Film) -> dict:
    now = services.now()
    people = films.audience(db, film, base["ctx"].players, now)
    count = lambda *states: sum(1 for p in people if p.view is not None and p.view.round >= film.round and p.view.state in states)
    return {"film": film, "status": films.status(film, now), "people": people, "completed": count("completed"),
            "skipped": count("skipped"), "waiting": sum(p.word == "Not yet" for p in people)}


@router.get("/admin/intro", response_class=HTMLResponse)
def desk_page(request: Request, db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    cards = [card(db, base, film) for film in db.scalars(select(Film).order_by(Film.id))]
    return web.render(request, "admin_intro.html", {
        "shell": base, "title": "Films", "note": web.take_admin_note(request), "kinds": films.KINDS,
        "intros": [c for c in cards if c["film"].kind == "intro"], "updates": [c for c in cards if c["film"].kind == "update"][::-1],
        "record": options.history(db, "intro", 30),
    })


@router.post("/admin/intro")
def new_film(request: Request, kind: str = Form("update"), title: str = Form(""), line: str = Form(""), db: Session = Depends(web.get_db)):
    person, _ = _admin(request, db)
    try:
        film = films.create(db, person, kind, title, line, services.now())
    except FilmError as exc:
        return _back(request, None, error=str(exc))
    activity.record("admin-film-new", request, by=person.name, film=film.title)
    return _back(request, film, "A draft with one scene. Nobody sees it until you put it up.")


@router.get("/admin/intro/{film_id:int}", response_class=HTMLResponse)
def edit_page(request: Request, film_id: int, db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    film = _film(db, film_id)
    settings = get_settings()
    return web.render(request, "admin_film.html", {
        "shell": base, "title": film.title, "note": web.take_admin_note(request), **card(db, base, film), "kinds": films.KINDS,
        "audiences": films.AUDIENCES, "arts": films.ARTS, "tones": films.TONES, "moods": films.MOODS, "voice": films.voice_state(film),
        "said": sum(map(narrator.words, films.lines(film.scenes))), "may_speak": bool(settings.gemini_api_key),
        "comes_with": films.built_in(film.key) is not None, "today": services.today(), "last_day": services.today() + timedelta(days=FAR),
        "max_video": MAX_VIDEO // 1024 // 1024, "max_song": MAX_SONG // 1024 // 1024, "sound": films.sound_of(film), "sounds": films.SOUNDS,
        "clock": soundtrack.clock, "max_show": films.MAX_SHOW, "max_say": films.MAX_SAY,
    })


def _scenes(form) -> list[dict]:
    """The scenes in the order the page shows them."""
    count = min(int(str(form.get("count", "0")) or 0) if str(form.get("count", "0")).isdigit() else 0, films.MAX_SCENES + 1)
    return [{part: str(form.get(f"{part}-{n}", "")) for part in ("show", "say", "art", "tone", "mood", "secs")} for n in range(count)]


@router.post("/admin/intro/{film_id:int}")
async def save_film(request: Request, film_id: int, db: Session = Depends(web.get_db), storage: Storage = Depends(web.storage_dependency)):
    """Save, and with it add, move or take away a scene: every button on the page keeps what was typed."""
    form = await request.form()
    person, _ = _admin(request, db)
    film = _film(db, film_id)
    scenes, at = _scenes(form), ""
    what, _, number = str(form.get("do", "save")).partition("-")
    n = int(number) if number.isdigit() else -1
    if what == "add" and -1 <= n < len(scenes):
        near = scenes[n] if n >= 0 else {"tone": "dark", "mood": "2"}
        scenes.insert(n + 1, {"show": "New scene", "say": "", "art": "", "tone": "red" if near["tone"] == "dark" else "dark", "mood": near["mood"], "secs": "0"})
        at = f"#s-{n + 1}"
    elif what in ("up", "down") and 0 <= n < len(scenes):
        to = n - 1 if what == "up" else n + 1
        if 0 <= to < len(scenes):
            scenes[n], scenes[to] = scenes[to], scenes[n]
            at = f"#s-{to}"
    elif what == "drop" and 0 <= n < len(scenes):
        scenes.pop(n)
        at = f"#s-{max(0, n - 1)}"
    try:
        changed = films.save(db, person, film, str(form.get("title", "")), str(form.get("line", "")), str(form.get("link", "")), scenes,
                             film.music, form.get("may_skip") == "1", services.now())
    except FilmError as exc:
        return _back(request, film, error=str(exc))
    if changed:
        activity.record("admin-film-save", request, by=person.name, film=film.title)
    done = "Saved." if changed else "Nothing changed."
    if changed and films.voice_state(film) == "old":
        done += " The narrator's words changed: record them again, or it plays without the narrator."
    if changed:
        done += _mix_again(db, person, film, storage)
    return _back(request, film, done, at=at)


@router.post("/admin/intro/{film_id:int}/publish")
def publish_film(request: Request, film_id: int, who: str = Form(""), day: str = Form(""), at: str = Form(""), end_day: str = Form(""),
                 end_at: str = Form(""), came: str = Form("", alias="from"), db: Session = Depends(web.get_db)):
    person, _ = _admin(request, db)
    film = _film(db, film_id)
    try:
        now = films.publish(db, person, film, who or film.audience, _moment(day, at), _moment(end_day, end_at or "23:59"), services.now())
    except FilmError as exc:
        return _back(request, film, error=str(exc), came=came)
    activity.record("admin-film-up", request, by=person.name, film=film.title, state=now)
    return _back(request, film, f"{film.title} is up. Each player sees it once, the next time they open the app. You never do." if now == "live"
                 else f"{film.title} starts {present.weekday_time(film.starts_at, services.app_tz(), services.now())}.", came=came)


@router.post("/admin/intro/{film_id:int}/{action}")
def film_action(request: Request, film_id: int, action: str, player_id: int = Form(0), came: str = Form("", alias="from"), db: Session = Depends(web.get_db),
                storage: Storage = Depends(web.storage_dependency)):
    person, base = _admin(request, db)
    film, now = _film(db, film_id), services.now()
    title, gone, to = film.title, [], film
    try:
        if action == "stop":
            films.stop(db, person, film, now)
            done = "Stopped. Nobody is shown it any more; what they did with it is kept."
        elif action == "again":
            films.again(db, person, film, now)
            done = "Everyone sees it once more."
        elif action == "again-for":
            player = web.admin_player(db, base["ctx"], player_id)
            films.again_for(db, person, film, player)
            done = f"{player.name} sees it once more."
        elif action == "copy":
            to = films.copy(db, person, film, now)
            done = "This is the copy, as a draft."
        elif action == "restore":
            gone = [film.voice["key"]] if film.voice and film.voice.get("key") else []
            films.restore(db, person, film, now)
            done = "Back as it came."
        elif action == "delete":
            gone, to = films.remove(db, person, film), None
            done = f"{title} is deleted."
        elif action == "voice":
            data, about = narrator.record(films.lines(film.scenes), get_settings().gemini_api_key, get_settings().ffmpeg_bin)
            key = f"films/{film.id}/voice-{uuid4().hex}.mp3"
            storage.put(key, data, "audio/mpeg")
            gone = [films.set_voice(db, person, film, {"key": key, **about}, now)]
            done = "The narrator has read it. Preview it before you put it up." + _mix_again(db, person, film, storage)
        elif action == "voice-off":
            gone = [films.set_voice(db, person, film, None, now)]
            done = "It plays without the narrator." + _mix_again(db, person, film, storage)
        elif action == "songs-off":
            gone = films.drop_songs(db, person, film, now)
            done = "Your songs are gone. It plays what it came with."
        elif action == "video-off":
            gone = [films.set_video(db, person, film, None, now)]
            done = "The video is gone. The scenes play again."
        else:
            raise HTTPException(404, "There is no such action.")
    except (FilmError, NarratorError, SoundError, StorageError) as exc:
        return _back(request, film, error=str(exc), came=came)
    for key in filter(None, gone):
        _forget(storage, key)
    activity.record(f"admin-film-{action}", request, by=person.name, film=title)
    return _back(request, to, done, came=came)


@router.post("/admin/intro/{film_id:int}/files/music")
def film_songs(request: Request, film_id: int, kind: str = Form("own"), song_0: Optional[UploadFile] = File(None), song_1: Optional[UploadFile] = File(None),
               from_0: str = Form(""), from_1: str = Form(""), db: Session = Depends(web.get_db), storage: Storage = Depends(web.storage_dependency)):
    """What plays under the film. With two songs of the admin's own, the soundtrack is mixed here and now."""
    person, _ = _admin(request, db)
    film, sent = _film(db, film_id), (song_0, song_1)
    try:
        if kind != "own":
            changed = films.set_sound(db, person, film, kind, services.now())
            return _back(request, film, "Saved. " + films.SOUNDS[kind] + "." if changed else "Nothing changed.", at="#sound")
        starts = [soundtrack.moment(text) for text in (from_0, from_1)]
        have = films.sound_of(film)["songs"]
        with tempfile.TemporaryDirectory() as folder:
            paths, songs = [Path(folder) / f"song-{n}" for n in (0, 1)], []
            for n, (upload, path) in enumerate(zip(sent, paths)):
                if upload is not None and upload.filename:
                    _take(upload, path)
                    songs.append({"key": "", "name": Path(upload.filename).stem[:60] or f"Song {n + 1}"})
                elif len(have) == 2:
                    path.write_bytes(storage.get(have[n]["key"]))
                    songs.append({"key": have[n]["key"], "name": have[n]["name"]})
                else:
                    raise SoundError("Pick both songs.")
            mix = _mix(film, paths, songs, starts, storage)
            for n, song in enumerate(songs):
                if not song["key"]:
                    song["key"] = f"films/{film.id}/song-{uuid4().hex}"
                    storage.put(song["key"], paths[n].read_bytes(), "application/octet-stream")
        gone = films.set_songs(db, person, film, songs, mix, services.now())
    except (FilmError, SoundError, StorageError) as exc:
        return _back(request, film, error=str(exc), at="#sound")
    for key in gone:
        _forget(storage, key)
    activity.record("admin-film-music", request, by=person.name, film=film.title)
    return _back(request, film, f"Mixed. {songs[0]['name']} plays from {soundtrack.clock(songs[0]['at'])}, and {songs[1]['name']} takes over from "
                 f"{soundtrack.clock(songs[1]['at'])}. Preview it, and write another moment if a part is not the one you want.", at="#sound")


def _take(upload: UploadFile, path: Path) -> None:
    size = 0
    with path.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_SONG:
                raise SoundError(f"A song can be {MAX_SONG // 1024 // 1024} MB at most.")
            out.write(chunk)
    if not size:
        raise SoundError("That file is empty.")


def _mix(film: Film, paths: list[Path], songs: list[dict], starts: list[Optional[float]], storage: Storage) -> dict:
    """Listen to both, cut them for this film and keep the result. Writes where each one starts into `songs`."""
    ffmpeg_bin, scenes = get_settings().ffmpeg_bin, films.timeline(film, "own")
    ends = scenes[-1]["to"] if scenes else 30.0
    how = soundtrack.plan(*(soundtrack.listen(path, ffmpeg_bin) for path in paths), ends, [s["from"] for s in scenes[1:]], (starts[0], starts[1]), films.turn_of(film, scenes))
    for song, said, part in zip(songs, starts, (how.first, how.second)):
        song.update({"said": said, "at": round(part[0], 2)})
    key = f"films/{film.id}/mix-{uuid4().hex}.mp3"
    storage.put(key, soundtrack.make(*paths, how, ffmpeg_bin), "audio/mpeg")
    return {"key": key, "length": how.length, "change": how.change, "for": round(ends, 3)}


def _mix_again(db: Session, person: Player, film: Film, storage: Storage) -> str:
    """After a change to the film's length, its own songs are cut again. Returns what to tell the admin."""
    sound, scenes = films.sound_of(film), films.timeline(film)
    if not sound["mix"] or not scenes or abs(scenes[-1]["to"] - sound["mix"]["for"]) < 0.3:
        return ""
    try:
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / f"song-{n}" for n in (0, 1)]
            for path, song in zip(paths, sound["songs"]):
                path.write_bytes(storage.get(song["key"]))
            songs = [dict(song) for song in sound["songs"]]
            mix = _mix(film, paths, songs, [song.get("said") for song in songs], storage)
            gone = films.set_songs(db, person, film, songs, mix, services.now())
    except (SoundError, StorageError) as exc:
        return f" Your songs could not be cut to the new length: {exc}"
    for key in gone:
        _forget(storage, key)
    return " Your songs are cut to the new length."


def _forget(storage: Storage, key: str) -> None:
    try:
        storage.delete(key)
    except StorageError:
        pass  # an orphan file in private storage harms nobody


def look_at(path: Path) -> float:
    """How long the video is. Only what every phone plays: MP4 with H.264 pictures."""
    with path.open("rb") as file:
        head = file.read(12)
    if head[4:8] != b"ftyp":
        raise FilmError("That is not an MP4 video.")
    try:
        said = subprocess.run([get_settings().ffmpeg_bin, "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True, timeout=30).stderr.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as exc:
        raise FilmError("The video could not be checked. Try again.") from exc
    length = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", said)
    if not length or "Video: h264" not in said:
        raise FilmError("Save the video as MP4 with H.264, so every phone can play it.")
    seconds = int(length[1]) * 3600 + int(length[2]) * 60 + float(length[3])
    if not 0 < seconds <= MAX_VIDEO_SECONDS:
        raise FilmError(f"A film can last {MAX_VIDEO_SECONDS // 60} minutes at most.")
    return seconds


@router.post("/admin/intro/{film_id:int}/files/video")
def film_upload(request: Request, film_id: int, video: UploadFile = File(...), came: str = Form("", alias="from"), db: Session = Depends(web.get_db),
                storage: Storage = Depends(web.storage_dependency)):
    person, _ = _admin(request, db)
    film = _film(db, film_id)
    try:
        with tempfile.TemporaryDirectory() as folder:
            path, size = Path(folder) / "film.mp4", 0
            with path.open("wb") as out:
                while chunk := video.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_VIDEO:
                        raise FilmError(f"The video is larger than {MAX_VIDEO // 1024 // 1024} MB.")
                    out.write(chunk)
            if not size:
                raise FilmError("Pick a video first.")
            seconds = look_at(path)
            key = f"films/{film.id}/video-{uuid4().hex}.mp4"
            storage.put(key, path.read_bytes(), "video/mp4")
        old = films.set_video(db, person, film, {"key": key, "size": size, "seconds": round(seconds, 1),
                                                "name": Path(video.filename or "").name[:80]}, services.now())
    except (FilmError, StorageError) as exc:
        return _back(request, film, error=str(exc), came=came)
    if old:
        _forget(storage, old)
    activity.record("admin-film-video", request, by=person.name, film=film.title, bytes=size)
    return _back(request, film, "Your video plays instead of the scenes.", came=came)


@router.get("/admin/intro/{film_id:int}/{action}")
@router.get("/admin/intro/{film_id:int}/files/{action}")
def film_get(film_id: int, action: str = ""):
    return RedirectResponse(f"/admin/intro/{film_id}", status_code=303)
