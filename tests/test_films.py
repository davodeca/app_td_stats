"""The introduction and the short films (app/films.py, app/film_pages.py, app/narrator.py).

The battle and its clock are the ones of tests/test_voting.py: Ann runs it, Sam and Eve play, Lou
only looks; it is Saturday 14 November 2026. Every account there is older than the films, unless a
test makes a new one. No recording is ever asked for: the voice service is a stand-in.
"""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import wave
from datetime import timedelta, timezone
from html import unescape
from pathlib import Path

import httpx
import numpy as np
import pytest
from sqlalchemy import select

from app import main  # first: the page modules join it at its end
from app import film_pages, film_scripts, films, narrator, options, services
from app.films import FilmError
from app.models import AdminLog, Film, FilmView, Participant, Player
from app.storage import LocalStorage
from tests.test_voting import ANN, EVE, LOOKER, SAM, SATURDAY, by_name, clock, db, look, made, site  # noqa: F401
from app.auth import Viewer

ROOT = Path(__file__).resolve().parent.parent
NEW = Viewer(5, "Nia", False, "p5")
DAY = timedelta(days=1)
SATURDAY = SATURDAY.astimezone(timezone.utc)  # as the app keeps time; SQLite drops the zone


@pytest.fixture(autouse=True)
def no_vote(made):
    """The market vote has its own tests; two of these turn it on again."""
    with made() as db:
        options.write(db, "market", {"on": False})
        for person in db.scalars(select(Player)):
            person.created_at = SATURDAY - 30 * DAY
        db.commit()


@pytest.fixture()
def enter(site):
    """The same browser, signed in as somebody else."""
    client, who = site
    client.follow_redirects = True

    def as_(viewer):
        who["is"] = viewer
        return client
    return as_


@pytest.fixture()
def storage(tmp_path):
    main.app.dependency_overrides[main.storage_dependency] = lambda: LocalStorage(tmp_path)
    yield LocalStorage(tmp_path)
    main.app.dependency_overrides.pop(main.storage_dependency, None)


def installed(made, now=SATURDAY):
    with made() as db:
        films.install(db, now)


def newcomer(made, now=SATURDAY + timedelta(hours=1)):
    with made() as db:
        first = db.scalars(select(Participant)).first()
        db.add(Player(id=5, name="Nia", accent_color="p5", start_equity=100000, created_at=now))
        db.flush()
        db.add(Participant(battle_id=first.battle_id, player_id=5))
        db.commit()


def the(db, key):
    return db.scalar(select(Film).where(Film.key == key))


def owed(db, name, now):
    film = films.due(db, by_name(db, name), now)
    return film.key or film.title if film else None


# ---------------------------------------------------------------------------
# Who is shown what
# ---------------------------------------------------------------------------

def test_the_films_come_with_the_app_once_and_only_the_introduction_is_up(db, clock):
    assert films.install(db, clock.now) == ["Your briefing", "The market vote", "Find a prop firm"]
    assert films.install(db, clock.now + DAY) == []
    assert {f.key: f.state for f in db.scalars(select(Film))} == {"main": "live", "market-vote": "draft", "firm-search": "draft"}


def test_only_new_accounts_owe_the_introduction_and_never_the_admin(made, clock):
    installed(made)
    newcomer(made)
    with made() as db:
        now = SATURDAY + 2 * DAY
        assert [owed(db, n, now) for n in ("Ann", "Sam", "Eve", "Lou", "Nia")] == [None, None, None, None, "main"]
        db.scalar(select(Player).where(Player.name == "Ann")).created_at = now  # even a new account, if it runs the battle
        db.commit()
        assert owed(db, "Ann", now) is None


@pytest.mark.parametrize("what", ["skipped", "completed"])
def test_a_film_that_was_dealt_with_does_not_come_back(made, what):
    installed(made)
    newcomer(made)
    with made() as db:
        nia, main_film = by_name(db, "Nia"), the(db, "main")
        films.note_view(db, main_film, nia, "started", 0, SATURDAY + DAY)
        assert owed(db, "Nia", SATURDAY + DAY) == "main"  # opened and left: offered again
        films.note_view(db, main_film, nia, what, 40, SATURDAY + DAY)
        assert owed(db, "Nia", SATURDAY + 300 * DAY) is None
        view = db.scalar(select(FilmView))
        assert (view.state, view.opens, view.reached) == (what, 1, 100 if what == "completed" else 40)
        films.note_view(db, main_film, nia, "completed", 0, SATURDAY + DAY)
        films.note_view(db, main_film, nia, "skipped", 5, SATURDAY + 2 * DAY)  # watched again from the shelf, and left
        assert db.scalar(select(FilmView)).state == "completed" and db.scalar(select(FilmView)).reached == 100


def test_a_film_opened_again_and_again_without_an_end_stops_asking(made):
    installed(made)
    newcomer(made)
    with made() as db:
        for n in range(films.OPENS):
            assert owed(db, "Nia", SATURDAY + DAY) == "main"
            films.note_view(db, the(db, "main"), by_name(db, "Nia"), "started", 3, SATURDAY + DAY)
        assert owed(db, "Nia", SATURDAY + DAY) is None


def test_a_short_film_never_meets_the_introduction(made):
    """Put up after Nia came: she sees the introduction, then nothing for half a day, then the short film."""
    installed(made)
    newcomer(made)
    with made() as db:
        ann, later = by_name(db, "Ann"), SATURDAY + 2 * DAY
        films.publish(db, ann, the(db, "market-vote"), "all", None, None, later)
        assert owed(db, "Nia", later) == "main" and owed(db, "Sam", later) == "market-vote"
        films.note_view(db, the(db, "main"), by_name(db, "Nia"), "completed", 100, later)
        assert owed(db, "Nia", later + timedelta(hours=1)) is None
        assert owed(db, "Nia", later + films.REST) == "market-vote"
        films.stop(db, ann, the(db, "main"), later)  # and stopping one leaves the other alone
        assert owed(db, "Sam", later) == "market-vote"


def test_whoever_comes_after_a_change_is_not_told_about_it(made):
    installed(made)
    with made() as db:
        films.publish(db, by_name(db, "Ann"), the(db, "market-vote"), "all", None, None, SATURDAY)
    newcomer(made, SATURDAY + DAY)
    with made() as db:
        films.note_view(db, the(db, "main"), by_name(db, "Nia"), "completed", 100, SATURDAY + DAY)
        assert owed(db, "Nia", SATURDAY + 5 * DAY) is None and owed(db, "Sam", SATURDAY + 5 * DAY) == "market-vote"


def test_short_films_come_one_at_a_time_the_oldest_first(made):
    installed(made)
    with made() as db:
        ann = by_name(db, "Ann")
        films.publish(db, ann, the(db, "firm-search"), "all", None, None, SATURDAY)
        films.publish(db, ann, the(db, "market-vote"), "all", None, None, SATURDAY + DAY)
        assert owed(db, "Sam", SATURDAY + 2 * DAY) == "firm-search"
        films.note_view(db, the(db, "firm-search"), by_name(db, "Sam"), "skipped", 0, SATURDAY + 2 * DAY)
        assert owed(db, "Sam", SATURDAY + 2 * DAY) == "market-vote"


def test_a_schedule_starts_and_ends_a_film(made):
    installed(made)
    with made() as db:
        ann, film = by_name(db, "Ann"), the(db, "market-vote")
        assert films.publish(db, ann, film, "all", SATURDAY + DAY, SATURDAY + 3 * DAY, SATURDAY) == "scheduled"
        assert [owed(db, "Sam", SATURDAY + n * DAY) for n in (0, 1, 2, 3)] == [None, "market-vote", "market-vote", None]
        assert films.status(film, SATURDAY + 4 * DAY) == "ended" and film in films.shelf(db, SATURDAY + 4 * DAY)
        with pytest.raises(FilmError, match="end after it starts"):
            films.publish(db, ann, film, "all", SATURDAY + 2 * DAY, SATURDAY + DAY, SATURDAY)


def test_the_admin_can_show_a_film_again_to_all_or_to_one(made):
    installed(made)
    newcomer(made)
    with made() as db:
        ann, film = by_name(db, "Ann"), the(db, "main")
        films.note_view(db, film, by_name(db, "Nia"), "completed", 100, SATURDAY + DAY)
        films.again_for(db, ann, film, by_name(db, "Nia"))
        assert owed(db, "Nia", SATURDAY + DAY) == "main" and owed(db, "Sam", SATURDAY + DAY) is None
        films.again(db, ann, film, SATURDAY + DAY)  # to everyone, and so to those who were here before it
        assert [owed(db, n, SATURDAY + DAY) for n in ("Ann", "Sam", "Lou", "Nia")] == [None, "main", "main", "main"]
        films.note_view(db, film, by_name(db, "Sam"), "skipped", 9, SATURDAY + DAY)
        assert owed(db, "Sam", SATURDAY + 9 * DAY) is None


def test_one_introduction_is_up_at_a_time(made):
    installed(made)
    with made() as db:
        ann = by_name(db, "Ann")
        other = films.create(db, ann, "intro", "Another start", "", SATURDAY)
        films.publish(db, ann, other, "all", None, None, SATURDAY + DAY)
        assert the(db, "main").state == "off" and owed(db, "Sam", SATURDAY + DAY) == "Another start"


def test_a_deleted_film_stays_away_after_a_restart(made):
    installed(made)
    with made() as db:
        ann = by_name(db, "Ann")
        with pytest.raises(FilmError, match="Stop it first"):
            films.remove(db, ann, the(db, "main"))
        films.stop(db, ann, the(db, "main"), SATURDAY)
        films.remove(db, ann, the(db, "main"))
        assert films.install(db, SATURDAY + DAY) == [] and the(db, "main") is None


# ---------------------------------------------------------------------------
# The film itself
# ---------------------------------------------------------------------------

def test_the_films_that_ship_are_whole():
    made = json.loads((films.STATIC / "voices.json").read_text(encoding="utf-8"))
    art = (films.STATIC / "art.svg").read_text(encoding="utf-8")
    assert {a for a in films.ARTS if a} == set(re.findall(r'<g id="([a-z]+)">', art))
    assert all((films.STATIC / f"{name}.mp3").stat().st_size > 5000 for name in films.MUSIC)
    for script in film_scripts.BUILT_IN:
        voice, said = made[script["key"]], films.lines(script["scenes"])
        assert voice["of"] == narrator.fingerprint(said) and len(voice["cues"]) == len(said)  # recorded from these very words
        assert (films.STATIC / voice["file"]).stat().st_size > 50_000
        assert all(a < b for a, b in voice["cues"]) and all(x[1] <= y[0] + 0.2 for x, y in zip(voice["cues"], voice["cues"][1:]))
        assert not re.search(r"tradebattle", " ".join(said), re.I)  # the words sent to the voice name nobody
        assert [films.clean_scene(s, 1) for s in script["scenes"]] == script["scenes"]
        length = films.seconds(Film(kind=script["kind"], scenes=script["scenes"], voice=voice))
        assert length < 120 if script["kind"] == "intro" else length < 30


def test_every_cut_lands_on_the_beat_and_the_drop_on_a_bar():
    script = film_scripts.MAIN
    made = json.loads((films.STATIC / "voices.json").read_text(encoding="utf-8"))["main"]
    scenes = films.timeline(Film(scenes=script["scenes"], voice=made))
    for before, after in zip(scenes, scenes[1:]):
        assert before["to"] == after["from"]
        assert abs(after["from"] / films.BEAT - round(after["from"] / films.BEAT)) < 1e-3
        if before["cue"]:
            assert before["to"] - before["from"] >= films.LEAD + before["cue"][1] + 0.3  # nobody is cut off
    drop = next(s for s in scenes if s["mood"] == 4)
    assert abs(drop["from"] / films.BAR - round(drop["from"] / films.BAR)) < 1e-3


def test_without_a_recording_a_scene_lasts_as_long_as_it_takes_to_read():
    scenes = [{"show": "One", "say": "A short line.", "art": "", "tone": "red", "mood": 1, "secs": 0},
              {"show": "Two", "say": "A much longer line that somebody needs some time to read to the end.", "art": "", "tone": "dark", "mood": 1, "secs": 0}]
    first, second = films.timeline(Film(scenes=scenes, voice=None))
    assert first["cue"] is None and second["to"] - second["from"] > 2 * (first["to"] - first["from"])


def test_words_that_changed_silence_the_old_recording(made):
    installed(made)
    with made() as db:
        ann, film = by_name(db, "Ann"), the(db, "market-vote")
        assert films.voice_state(film) == "ready" and film_pages.pack(film)["voice"].startswith("/static/films/voice-market-vote.mp3")
        scenes = [dict(s) for s in film.scenes]
        scenes[0]["say"] = "Something else."
        assert films.save(db, ann, film, film.title, film.line, film.link, scenes, True, True, SATURDAY)
        assert films.voice_state(film) == "old" and film_pages.pack(film)["voice"] is None
        assert all(s["cue"] is None for s in films.timeline(film))
        films.restore(db, ann, film, SATURDAY)
        assert films.voice_state(film) == "ready"


@pytest.mark.parametrize("wrong", [{"tone": "blue"}, {"art": "hitman"}, {"mood": 9}, {"secs": "soon"}, {"secs": 99}, {"say": "x" * 300}])
def test_a_scene_is_checked(wrong):
    with pytest.raises(FilmError, match="Scene 3"):
        films.clean_scene({"show": "A", "say": "B", "art": "", "tone": "red", "mood": 1, "secs": 0, **wrong}, 3)


@pytest.mark.parametrize("link", ["//evil.example", "https://evil.example", "market", "/a b", "/\\evil"])
def test_a_film_only_leads_to_a_page_of_the_app(link):
    with pytest.raises(FilmError):
        films.clean_link(link)


# ---------------------------------------------------------------------------
# The narrator
# ---------------------------------------------------------------------------

def spoken(*parts, rate=24000, gap=0.8):
    """A stand-in recording: a tone for each (seconds, pauses inside), silence between them."""
    out = []
    for n, part in enumerate(parts):
        pieces = part if isinstance(part, (list, tuple)) else [part]
        for m, seconds in enumerate(pieces):
            t = np.arange(int(seconds * rate)) / rate
            out += [0.4 * np.sin(2 * np.pi * 220 * t)] + ([np.zeros(int(0.4 * rate))] if m + 1 < len(pieces) else [])
        out += [np.zeros(int(gap * rate))] if n + 1 < len(parts) else []
    file = io.BytesIO()
    with wave.open(file, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes((np.concatenate(out) * 32767).astype("<i2").tobytes())
    return file.getvalue()


def test_the_pauses_between_lines_are_told_from_the_ones_inside_a_line():
    said = ["One two three.", "Four five, six seven. Eight nine ten eleven.", "Twelve."]
    sound, rate = narrator.samples_of(spoken(1.0, [1.2, 1.6], 0.5))
    found = narrator.cues(said, sound, rate)
    assert [round(a, 1) for a, _ in found] == [0.0, 1.8, 5.8] and round(found[1][1], 1) == 5.1
    with pytest.raises(narrator.NarratorError, match="ran two lines together"):
        narrator.cues(said, *narrator.samples_of(spoken(3.0)))


def test_one_request_reads_all_lines_and_sends_nothing_else():
    asked = []

    def answer(request):
        asked.append((request.url, dict(request.headers), json.loads(request.content)))
        return httpx.Response(200, json={"output": [{"type": "audio", "mime_type": "audio/wav", "data": base64.b64encode(spoken(1.0)).decode()}]})

    data = narrator.speak(["Good evening.", "Take a <b>seat</b>."], "the-key", http=httpx.Client(transport=httpx.MockTransport(answer)))
    assert data == spoken(1.0) and len(asked) == 1
    url, headers, body = asked[0]
    assert "the-key" not in str(url) and headers["x-goog-api-key"] == "the-key"
    text = body["input"][0]["content"][0]["text"]
    assert text == "Good evening. <long pause> Take a  b seat /b ." and body["generation_config"]["speech_config"] == [{"voice": narrator.VOICE}]


@pytest.mark.parametrize("status, body, says", [
    (429, {"error": {"details": [{"@type": "x.QuotaFailure", "violations": [{"quotaId": "PerDay"}]}]}}, "tomorrow"),
    (429, {}, "in a minute"), (500, {}, "HTTP 500"), (200, {}, "without a recording")])
def test_a_refusal_is_said_in_plain_words(status, body, says):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))
    with pytest.raises(narrator.NarratorError, match=says):
        narrator.speak(["Hello."], "k", http=client)
    with pytest.raises(narrator.NarratorError, match="GEMINI_API_KEY"):
        narrator.speak(["Hello."], "")


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------

def test_the_introduction_stands_in_front_of_the_vote_and_only_for_whom_it_is(made, enter, clock):
    installed(made)
    newcomer(made)
    with made() as db:
        options.write(db, "market", {"on": True})
        db.commit()
    page = enter(NEW).get("/").text
    assert "data-due" in page and 'aria-labelledby="vote-title"' not in page
    film = json.loads(unescape(re.search(r'data-film="([^"]*)"', page).group(1)))
    assert film["kind"] == "intro" and len(film["scenes"]) == len(film_scripts.MAIN["scenes"]) and film["voice"]
    assert "data-stage" not in enter(NEW).get("/settings").text  # only on the pages people work on
    for viewer in (SAM, ANN):
        assert "data-stage" not in enter(viewer).get("/").text
    client = enter(NEW)
    assert client.post(f"/films/{film['id']}/seen", data={"do": "completed", "at": "100"}).status_code == 204
    page = client.get("/").text
    assert "data-stage" not in page and 'id="vote-title"' in page  # now the vote may ask


def test_a_short_film_is_a_card_that_one_tap_puts_away(made, enter):
    installed(made)
    with made() as db:
        films.publish(db, by_name(db, "Ann"), the(db, "market-vote"), "all", None, None, SATURDAY)
        number = the(db, "market-vote").id
    client = enter(SAM)
    page = client.get("/").text
    assert 'id="film-new"' in page and "data-due" not in page and "The market vote" in page
    answer = client.post(f"/films/{number}/seen", data={"do": "skipped", "back": "/"}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    assert 'id="film-new"' not in client.get("/").text
    assert client.post(f"/films/{number}/seen", data={"do": "loved it"}).status_code == 400


def test_a_draft_is_for_the_admin_alone_and_a_preview_leaves_no_trace(made, enter):
    installed(made)
    with made() as db:
        draft, live = the(db, "firm-search").id, the(db, "main").id
    for path in (f"/films/{draft}", f"/films/{draft}/voice", f"/films/{draft}/video"):
        assert enter(SAM).get(path).status_code == 404
    assert enter(SAM).post(f"/films/{draft}/seen", data={"do": "completed"}).status_code == 404
    page = enter(ANN).get(f"/films/{draft}")
    assert page.status_code == 200 and "Nothing you do here is recorded" in page.text
    for number in (draft, live):
        assert enter(ANN).post(f"/films/{number}/seen", data={"do": "completed", "at": "100"}).status_code == 204
    with made() as db:
        assert db.scalars(select(FilmView)).all() == []
    shelf = enter(SAM).get("/films").text
    assert "Your briefing" in shelf and "Find a prop firm" not in shelf


ADMIN_PAGES = ("", "/{n}")
ADMIN_ACTIONS = ("", "/{n}", "/{n}/publish", "/{n}/stop", "/{n}/again", "/{n}/again-for", "/{n}/copy", "/{n}/restore", "/{n}/delete",
                 "/{n}/voice", "/{n}/voice-off", "/{n}/video-off")


def test_only_the_admin_reaches_the_desk(made, enter, storage):
    installed(made)
    with made() as db:
        number, before = the(db, "main").id, len(db.scalars(select(AdminLog)).all())
    for viewer in (SAM, LOOKER):
        client = enter(viewer)
        for path in ADMIN_PAGES:
            assert client.get("/admin/intro" + path.format(n=number)).status_code == 403
        for path in ADMIN_ACTIONS:
            assert client.post("/admin/intro" + path.format(n=number), data={"title": "x", "player_id": "2"}).status_code == 403, path
        assert client.post(f"/admin/intro/{number}/files/video", files={"video": ("a.mp4", b"x", "video/mp4")}).status_code == 403
        assert "/admin/intro" not in client.get("/settings").text
    with made() as db:
        assert the(db, "main").state == "live" and len(db.scalars(select(AdminLog)).all()) == before
    assert "/admin/intro" in enter(ANN).get("/settings").text


def fields(page):
    """The film's own form as a browser would send it."""
    form = page.split('aria-labelledby="words-title"', 1)[1].split("</form>", 1)[0]
    out = {m[0]: unescape(m[1]) for m in re.findall(r'<input class="input" name="([^"]+)"[^>]*? value="([^"]*)"', form)}
    out.update({m[0]: unescape(m[1]) for m in re.findall(r'<textarea class="input" name="([^"]+)"[^>]*>(.*?)</textarea>', form, re.S)})
    for name, body in re.findall(r'<select name="([^"]+)">(.*?)</select>', form, re.S):
        out[name] = re.search(r'value="([^"]*)" selected', body).group(1)
    out["count"] = re.search(r'name="count" value="(\d+)"', form).group(1)
    return {**out, "music": "1", "may_skip": "1"}


def test_the_admin_makes_a_film_from_nothing_to_up(made, enter, clock):
    installed(made)
    client = enter(ANN)
    page = client.post("/admin/intro", data={"kind": "update", "title": "Pictures", "line": "All of them in one place."})
    assert "A draft with one scene" in page.text
    number = int(re.search(r"/admin/intro/(\d+)", str(page.url)).group(1))
    form = fields(page.text)
    page = client.post(f"/admin/intro/{number}", data={**form, "do": "add-0"})
    form = fields(page.text)
    assert form["count"] == "2" and form["show-1"] == "New scene"
    form.update({"show-1": "Find\n*any of them*", "say-1": "Search by day.", "link": "/pictures"})
    page = client.post(f"/admin/intro/{number}", data={**form, "do": "up-1"})
    form = fields(page.text)
    assert form["show-0"] == "Find\n*any of them*" and form["show-1"] == "Pictures"
    page = client.post(f"/admin/intro/{number}", data={**form, "do": "drop-1"})
    assert fields(page.text)["count"] == "1"
    assert "Nothing changed." in client.post(f"/admin/intro/{number}", data={**fields(page.text), "do": "save"}).text
    refused = client.post(f"/admin/intro/{number}", data={**fields(page.text), "link": "https://evil.example", "do": "save"})
    assert "starts with one slash" in refused.text
    assert "It is up" in client.post(f"/admin/intro/{number}/publish").text
    sam = enter(SAM).get("/").text
    assert "Pictures" in sam and 'id="film-new"' in sam
    desk = enter(ANN).get("/admin/intro").text
    assert "Started the film Pictures" in desk and "2 still to see it" in desk or "3 still to see it" in desk
    assert "Stopped. Nobody" in enter(ANN).post(f"/admin/intro/{number}/stop").text
    assert 'id="film-new"' not in enter(SAM).get("/").text


def test_the_narrator_records_a_changed_film_and_the_old_file_goes(made, enter, storage, monkeypatch):
    installed(made)
    with made() as db:
        number = the(db, "market-vote").id
    monkeypatch.setattr(film_pages.narrator, "record", lambda said, key, ffmpeg: (b"mp3" + str(len(said)).encode(), {
        "of": narrator.fingerprint(said), "cues": [[n, n + 0.9] for n in range(len(said))], "length": len(said)}))
    client = enter(ANN)
    assert "The narrator has read it" in client.post(f"/admin/intro/{number}/voice").text
    with made() as db:
        first = the(db, "market-vote").voice["key"]
        assert film_pages.pack(the(db, "market-vote"))["voice"].startswith(f"/films/{number}/voice")
    assert client.get(f"/films/{number}/voice").content == b"mp35" and storage.get(first)
    client.post(f"/admin/intro/{number}/voice")
    with pytest.raises(Exception, match="missing"):
        storage.get(first)

    def refuses(*_):
        raise narrator.NarratorError("The free voice limit for today is used up. Try again tomorrow.")
    monkeypatch.setattr(film_pages.narrator, "record", refuses)
    assert "Try again tomorrow" in client.post(f"/admin/intro/{number}/voice").text
    with made() as db:
        assert films.voice_state(the(db, "market-vote")) == "ready"  # the last good one stays


def test_an_own_video_plays_in_pieces_and_only_what_every_phone_plays_is_taken(made, enter, storage, tmp_path):
    installed(made)
    with made() as db:
        number = the(db, "market-vote").id
    good, odd = tmp_path / "good.mp4", tmp_path / "odd.mp4"
    base = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=2", "-pix_fmt", "yuv420p"]
    subprocess.run([*base, "-c:v", "libx264", str(good)], check=True)
    subprocess.run([*base, "-c:v", "mpeg4", str(odd)], check=True)
    client, address = enter(ANN), f"/admin/intro/{number}/files/video"
    send = lambda name, data: client.post(address, files={"video": (name, data, "video/mp4")}).text
    assert "not an MP4" in send("a.mp4", b"<html>not a film</html>") and "Pick a video" in send("a.mp4", b"")
    assert "H.264" in send("a.mp4", odd.read_bytes())
    assert "Your video plays" in send("../../my film.mp4", good.read_bytes())
    with made() as db:
        film = the(db, "market-vote")
        assert film.video["name"] == "my film.mp4" and films.seconds(film) == 2 and film_pages.pack(film)["scenes"] == []
    data = good.read_bytes()
    whole = client.get(f"/films/{number}/video")
    assert whole.status_code == 206 and whole.content == data and whole.headers["content-range"] == f"bytes 0-{len(data) - 1}/{len(data)}"
    part = client.get(f"/films/{number}/video", headers={"Range": "bytes=10-19"})
    assert part.content == data[10:20] and part.headers["accept-ranges"] == "bytes"
    assert client.get(f"/films/{number}/video", headers={"Range": "bytes=-5"}).content == data[-5:]
    assert client.get(f"/films/{number}/video", headers={"Range": f"bytes={len(data)}-"}).status_code == 416
    assert "The scenes play again" in client.post(f"/admin/intro/{number}/video-off").text


def test_a_video_goes_out_in_pieces_the_server_can_hold():
    assert film_pages.piece_of("bytes=0-", 100_000_000) == (0, film_pages.PIECE - 1)
    assert film_pages.piece_of("bytes=99-", 100) == (99, 99)
    for wrong in ("bytes=-", "items=0-5", "bytes=9-3", "bytes=100-"):
        with pytest.raises(ValueError):
            film_pages.piece_of(wrong, 100)
