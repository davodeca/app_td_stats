"""The picture memory, fewer steps to submit, and correcting saved orders.

A real (in-memory) database, real storage in a temporary folder, and the real upload, reading and
saving code behind the pages. Only the model call is replaced: it answers with recorded readings.
"""
from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import admin, changes, edits, jobs, main, memory, services
from app.auth import Viewer
from app.db import Base
from app.models import (Battle, Capture, DayRecord, Participant, Player, Ruleset, Season, StoredPicture, Submission, Trade,
                        TradeChange, Week)
from app.storage import LocalStorage
from tests.conftest import FIXTURES, WEEK_END, WEEK_START, load_pass
from tests.test_daily import STEMS, FixtureReader, confirm, upload

D = Decimal
SAM, ANN, EVE = Viewer(2, "Sam", False, "p2"), Viewer(1, "Ann", True, "p1"), Viewer(3, "Eve", False, "p3", view_only=True)


def picture_bytes(stem: str) -> bytes:
    return (FIXTURES / f"{stem}.png").read_bytes()


@pytest.fixture
def calls() -> list:
    return []


@pytest.fixture
def made(monkeypatch, calls, tmp_path):
    by_sha = {services.sha256_hex(picture_bytes(stem)): stem for stem in STEMS}

    def answer(client, item, pass_no):
        calls.append((by_sha[item.sha256], pass_no))
        return load_pass(f"{by_sha[item.sha256]}.pass{pass_no}.json")

    monkeypatch.setattr(services, "run_pass", answer)
    monkeypatch.setattr(services, "today", lambda: WEEK_END)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Made = sessionmaker(engine, expire_on_commit=False)
    with Made() as db:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        ann = Player(name="Ann", accent_color="p1", start_equity=D("100000"), is_admin=True)
        sam = Player(name="Sam", accent_color="p2", start_equity=D("100000"))
        db.add_all([battle, rules, ann, sam])
        db.flush()
        db.add_all([Participant(battle_id=battle.id, player_id=ann.id), Participant(battle_id=battle.id, player_id=sam.id),
                    Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=WEEK_START)])
        db.flush()
        db.add(Week(season_id=db.scalar(select(Season.id)), week_start=WEEK_START, week_end=WEEK_END))
        db.commit()
    return Made


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path / "files")


@pytest.fixture
def site(made, storage, monkeypatch):
    def get_db():
        with made() as db:
            yield db

    who = {"is": ANN}

    def signed_in(request: Request) -> Viewer:
        request.state.viewer = who["is"]
        return who["is"]

    def read_at_once(submission_id, storage, gemini, groq=None, after=None):
        with made() as db:
            services.read_captures(db, storage, FixtureReader(), submission_id)
            after(db, submission_id)
        return True

    monkeypatch.setattr(jobs, "start_reading", read_at_once)
    monkeypatch.setattr(main, "get_storage", lambda: storage)
    monkeypatch.setattr(main.push, "send_later", lambda *a, **k: None, raising=False)
    over = main.app.dependency_overrides
    over[main.get_db], over[main.current_viewer] = get_db, signed_in
    over[main.storage_dependency] = lambda: storage
    over[main.get_gemini], over[main.get_groq] = lambda: FixtureReader(), lambda: None
    try:
        yield TestClient(main.app), who
    finally:
        for name in (main.get_db, main.current_viewer, main.storage_dependency, main.get_gemini, main.get_groq):
            over.pop(name, None)


def send(client, *stems, day="2026-11-09", **more):
    files = [("files", (f"{stem}.png", picture_bytes(stem), "image/png")) for stem in stems]
    return client.post("/submit", data={"player_id": "1", "day": day, **more}, files=files or None, follow_redirects=False)


# ---------------------------------------------------------------------------
# Remembering
# ---------------------------------------------------------------------------

def test_a_picture_is_remembered_with_what_is_on_it(made, storage):
    with made() as db:
        submission = upload(db, storage, "history_1")
        picture = db.scalar(select(StoredPicture))
        assert submission.captures[0].picture_id == picture.id
        assert picture.facts["screen"] == "order_history" and "TSLA" in picture.facts["symbols"]
        assert picture.facts["orders"] and picture.facts["first"].startswith("2026-11-1")
        assert picture.width and picture.look and picture.sent == 1
        assert [e["what"] for e in picture.events] == ["sent"]
        assert "tsla" in picture.words
        confirm(db, submission)
        assert [e["what"] for e in picture.events] == ["sent", "saved"]
        assert memory.items(db, [picture])[0].state == "saved"


def test_discarding_keeps_the_picture_and_its_reading_so_it_is_never_read_twice(made, storage, calls):
    with made() as db:
        submission = upload(db, storage, "history_1")
        assert len(calls) == 2
        assert services.discard_pending(db, storage, submission) is False
        assert db.scalar(select(func.count()).select_from(Capture)) == 0
        picture = db.scalar(select(StoredPicture))
        assert storage.get(picture.stored_path) and memory.items(db, [picture])[0].state == "aside"
        again = upload(db, storage, "history_1")
        assert len(calls) == 2  # answered from the memory
        assert again.pending and services.build_draft(again, again.week).rows
        assert db.scalar(select(func.count()).select_from(StoredPicture)) == 1 and picture.sent == 2
        assert [e["what"] for e in picture.events] == ["sent", "aside", "sent"]


def test_starting_the_week_over_keeps_pictures_and_writes_down_the_dropped_orders(made, storage):
    with made() as db:
        first = upload(db, storage, "history_1", "account_summary")
        confirm(db, first, equity="100244.00")
        dropped = db.scalar(select(func.count()).select_from(Trade))
        upload(db, storage, "history_2", mode="replace")
        assert db.scalar(select(func.count()).select_from(Trade)) == 0
        line = db.scalar(select(TradeChange))
        assert line.kind == "restarted" and len(line.before["orders"]) == dropped and line.before["equity"] == "100244"
        states = {i.picture.filename: i.state for i in memory.items(db, list(db.scalars(select(StoredPicture))))}
        assert states == {"history_1.png": "aside", "account_summary.png": "aside", "history_2.png": "waiting"}


def test_the_same_screenshot_saved_again_is_recognised_but_other_figures_are_not():
    def screen(price: str) -> Image.Image:
        image = Image.new("RGB", (540, 960), "white")
        draw = ImageDraw.Draw(image)
        for row in range(12):
            draw.text((20, 40 + row * 70), f"MNQH2027  Buy  2  {price if row == 6 else '21350.25'}", fill="black", font_size=22)
        return image

    original, others = screen("21350.25"), [screen("21980.75"), screen("21350.75"), screen("21351.25")]
    squeezed = io.BytesIO()
    original.save(squeezed, "JPEG", quality=72)
    resaved = Image.open(io.BytesIO(squeezed.getvalue())).convert("RGB")
    assert memory.same_picture(original, resaved)
    assert memory.same_picture(original, original.resize((405, 720)))
    assert not any(memory.same_picture(original, other) for other in others)  # even one digit
    assert memory.look_distance(memory.look_of(original), memory.look_of(resaved)) <= memory.LOOK_NEAR


def test_a_file_sent_before_is_named_in_the_warnings(made, storage):
    with made() as db:
        confirm(db, upload(db, storage, "history_1"))
        again = upload(db, storage, "history_1", "history_2")
        assert any("was sent before" in w for w in again.checks["upload_warnings"])
        assert sum("before" in w for w in again.checks["upload_warnings"]) == 1


def test_sessions_follow_the_clock_in_new_york():
    zone = "Europe/Sofia"  # seven hours ahead of New York in November
    assert memory.session_of(datetime(2026, 11, 9, 16, 30), zone) == "New York"
    assert memory.session_of(datetime(2026, 11, 9, 11, 0), zone) == "London"
    assert memory.session_of(datetime(2026, 11, 9, 5, 0), zone) == "Asia"


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------

def test_the_library_finds_pictures_and_shows_others_only_saved_ones(site, made):
    client, who = site
    assert send(client, "history_1", "account_summary").status_code == 303
    mine = client.get("/pictures")
    assert mine.status_code == 200 and "2 pictures" in mine.text and "Waiting to be checked" in mine.text
    found = client.get("/pictures?symbol=TSLA").text
    assert "1 picture" in found
    assert "No picture matches that" in client.get("/pictures?q=nothing-like-this").text
    who["is"] = SAM
    assert "has no saved day with pictures yet" in client.get("/pictures?player=1").text
    with made() as db:
        ids = [p.id for p in db.scalars(select(StoredPicture))]
    for path in (f"/pictures/{ids[0]}", f"/pictures/{ids[0]}/file", f"/pictures/{ids[0]}/small"):
        assert client.get(path).status_code == 403
    with made() as db:
        confirm(db, db.scalar(select(Submission)), equity="100244.00")
    assert client.get(f"/pictures/{ids[0]}").status_code == 200
    small = client.get(f"/pictures/{ids[0]}/small")
    assert small.status_code == 200 and small.headers["content-type"].startswith("image/") and len(small.content) < 60_000
    assert "Your note" not in client.get(f"/pictures/{ids[0]}").text  # notes and actions are its player's
    assert client.post(f"/pictures/{ids[0]}/note", data={"note": "x"}).status_code == 403
    assert client.post(f"/pictures/{ids[0]}/delete", data={"sure": "1"}).status_code == 403


def test_only_a_picture_set_aside_can_be_deleted_for_good(site, made, storage):
    client, _ = site
    send(client, "history_1")
    with made() as db:
        picture, submission = db.scalar(select(StoredPicture)), db.scalar(select(Submission))
    assert client.post(f"/pictures/{picture.id}/delete", data={"sure": "1"}).status_code == 409
    assert client.post(f"/submit/{submission.id}/discard", follow_redirects=False).status_code == 303
    page = client.get(f"/pictures/{picture.id}").text
    assert "Set aside" in page and "Use it for a day" in page
    assert client.post(f"/pictures/{picture.id}/delete", follow_redirects=False).headers["location"] == f"/pictures/{picture.id}"
    gone = client.post(f"/pictures/{picture.id}/delete", data={"sure": "1"}, follow_redirects=False)
    assert gone.headers["location"] == "/pictures?note=deleted"
    with made() as db:
        assert db.scalar(select(StoredPicture)) is None
    with pytest.raises(Exception):
        storage.get(picture.stored_path)


def test_a_picture_set_aside_is_used_again_without_an_upload_or_a_reading(site, made, calls):
    client, _ = site
    send(client, "history_1")
    with made() as db:
        picture, submission = db.scalar(select(StoredPicture)), db.scalar(select(Submission))
    client.post(f"/submit/{submission.id}/discard")
    form = client.get(f"/submit?use={picture.id}&day=2026-11-10").text
    assert f'name="picture" value="{picture.id}"' in form and "From your pictures" in form
    before = len(calls)
    sent = send(client, day="2026-11-10", picture=str(picture.id))
    assert sent.status_code == 303 and len(calls) == before
    with made() as db:
        again = db.scalar(select(Submission))
        assert again.pending and again.captures[0].picture_id == picture.id


def test_someone_elses_picture_cannot_be_used(site, made):
    client, who = site
    send(client, "history_1")
    with made() as db:
        picture = db.scalar(select(StoredPicture))
    who["is"] = SAM
    refused = client.post("/submit", data={"player_id": "2", "day": "2026-11-09", "picture": str(picture.id)})
    assert refused.status_code == 400 and "Choose your pictures" in refused.text


def test_the_browser_can_ask_what_was_sent_before(site):
    client, who = site
    send(client, "history_1")
    sha = services.sha256_hex(picture_bytes("history_1"))
    answer = client.post("/pictures/known", json={"hashes": [sha, "0" * 64, "nonsense"]}).json()["known"]
    assert list(answer) == [sha] and answer[sha]["state"] == "waiting"
    who["is"] = SAM
    assert client.post("/pictures/known", json={"hashes": [sha]}).json()["known"] == {}
    assert client.post("/pictures/known", json={"hashes": [sha], "player": 1}).status_code == 403


# ---------------------------------------------------------------------------
# Fewer steps
# ---------------------------------------------------------------------------

def test_an_upload_with_doubtful_cells_waits_even_when_asked_to_save_itself(site, made):
    client, _ = site
    sent = send(client, "history_1", "account_summary", save_when_clean="1")
    page = client.get(sent.headers["location"], follow_redirects=False)
    assert page.status_code == 200 and "Check" in page.text
    with made() as db:
        assert db.scalar(select(Submission)).pending


def clean_reading(monkeypatch, made):
    """Both readers agree on every cell of one screenshot, and its equity is explained by its trades."""
    monkeypatch.setattr(services, "run_pass", lambda client, item, pass_no: load_pass("history_1.pass1.json"))


def test_a_clean_upload_saves_itself_and_says_so(site, made, monkeypatch):
    client, _ = site
    saved = []

    def tidy(db, submission):
        # The recorded pictures have doubtful cells on purpose, so the strict check is answered for here
        # and tested on its own below.
        draft = services.build_draft(submission, submission.week)
        confirm(db, submission, equity="100244.00")
        submission.checks = {**submission.checks, "by_itself": True}
        db.commit()
        saved.append(len(draft.rows))
        return True

    monkeypatch.setattr(services, "save_by_itself", tidy)
    monkeypatch.setattr(main, "alert_others", lambda *a: None)
    sent = send(client, "history_1", "account_summary", save_when_clean="1")
    where = client.get(sent.headers["location"], follow_redirects=False)
    assert saved and where.status_code == 303
    assert where.headers["location"].startswith("/week/2026-11-09?saved=1")
    assert "saved" in client.get(where.headers["location"]).text


def test_saving_by_itself_needs_everything_read_the_same_and_an_explained_equity(made, storage, monkeypatch):
    with made() as db:
        submission = upload(db, storage, "history_1", "history_2", "account_summary")
        assert services.save_by_itself(db, submission) is False  # doubtful cells
        draft = services.build_draft(submission, submission.week)
        view = services.build_confirm_view(draft, submission)
        for row in view.rows:
            for cell in row.cells:
                if cell.flagged:
                    cell.value = cell.value or (cell.candidates[0] if cell.candidates else "")
                    cell.flagged = False
        view.flagged_total = 0
        for row in draft.rows:
            for name, result in row.fields.items():
                if result.flagged:
                    row.fields[name] = services.FieldResult(result.value if result.value is not None else result.candidates[0], None)
        monkeypatch.setattr(services, "build_draft", lambda *a, **k: draft)
        monkeypatch.setattr(services, "build_confirm_view", lambda *a, **k: view)
        monkeypatch.setattr(services, "needs_start_balance", lambda *a: False)
        draft.asks, draft.unread, draft.plans = [], [], []
        view.equity.value = "100999.00"  # the trades do not explain this
        assert services.save_by_itself(db, submission) is False
        view.equity.value = "100244.00"
        assert services.save_by_itself(db, submission) is True
        assert submission.finished and submission.checks["by_itself"] is True


def test_the_day_follows_the_orders_when_the_player_left_it_as_offered(made, storage):
    with made() as db:
        submission = upload(db, storage, "history_1")
        draft = services.build_draft(submission, submission.week)
        days = {services.extraction.parse_time(r.value("closing_time")).date() for r in draft.rows}
        found = services.day_in_pictures(draft, submission)
        assert (found is None) == (len(days) != 1)
        draft.rows = [r for r in draft.rows if services.extraction.parse_time(r.value("closing_time")).date() == min(days)]
        target = min(days)
        assert services.day_in_pictures(draft, submission) in (target, None)
        assert services.move_upload(db, submission, date(2026, 11, 11))
        assert services.upload_day(db, submission, 1) == date(2026, 11, 11)
        assert db.scalar(select(StoredPicture)).day == date(2026, 11, 11)
        assert not services.move_upload(db, submission, date(2026, 11, 20))  # not this week


# ---------------------------------------------------------------------------
# Correcting saved orders
# ---------------------------------------------------------------------------

@pytest.fixture
def saved(made, storage):
    with made() as db:
        confirm(db, upload(db, storage, "history_1", "history_2", "account_summary"), equity="100244.00")
    return made


def settle(db, submission, equity: str) -> None:
    """Save the upload with this equity, whatever it does to the reconciliation."""
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    form = {c.name: c.value or (c.candidates[0] if c.candidates else "") for r in view.rows for c in r.cells}
    form |= {c.name + ".ok": "1" for r in view.rows for c in r.cells if c.flagged} | {"end_equity": equity, "end_equity.ok": "1"}
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert not parsed.errors, parsed.errors
    services.confirm_submission(db, submission, draft, parsed,
                                services.evaluate(db, submission.player, submission.week, parsed.rows, parsed.end_equity))


def form_of(db, trade) -> dict[str, str]:
    return edits.shown(trade)


def test_an_order_page_shows_its_pictures_and_history(site, saved):
    client, who = site
    with saved() as db:
        trade = db.scalar(select(Trade).where(Trade.entry_price.is_not(None)))
    page = client.get(f"/orders/{trade.id}")
    assert page.status_code == 200 and "Correct it" in page.text and "In these pictures" in page.text
    who["is"] = SAM
    other = client.get(f"/orders/{trade.id}").text
    assert "Correct it" not in other and "Only Ann can correct this order" in other
    assert client.post(f"/orders/{trade.id}", data=form_of(None, trade)).status_code == 403
    assert client.post(f"/orders/{trade.id}/remove").status_code == 403
    assert client.get("/orders/99999").status_code == 404


def test_a_correction_moves_every_figure_and_can_be_undone(site, saved):
    client, _ = site
    with saved() as db:
        trade = db.scalar(select(Trade).where(Trade.entry_price.is_not(None)).order_by(Trade.id))
        before, submission = trade.fill_price, db.scalar(select(Submission))
        gap = submission.reconcile_gap
        assert submission.reconciled
    changed = form_of(None, trade) | {"fill_price": str(before + 100), "pnl": "5"}
    done = client.post(f"/orders/{trade.id}", data=changed, follow_redirects=False)
    assert done.headers["location"] == f"/orders/{trade.id}?note=saved"
    with saved() as db:
        fresh = db.get(Trade, trade.id)
        assert fresh.fill_price == before + 100 and fresh.human_edited and fresh.field_sources["fill_price"] == "human"
        assert fresh.exit_price == before + 100
        assert "pnl_mismatch" in fresh.flags and fresh.needs_review
        submission = db.scalar(select(Submission))
        assert not submission.reconciled and submission.reconcile_gap != gap
        line = db.scalar(select(TradeChange))
        assert changes.differences(line) == [("fill_price", changes.plain(before), changes.plain(before + 100)), ("pnl", "", "5")]
    log = client.get("/changes?player=1&week=2026-11-09").text
    assert "Edited" in log and "Undo" in log
    client.post(f"/changes/{line.id}/undo")
    with saved() as db:
        fresh = db.get(Trade, trade.id)
        assert (fresh.fill_price, fresh.pnl) == (before, None) and "pnl_mismatch" not in fresh.flags
        assert db.scalar(select(Submission)).reconcile_gap == gap and db.get(TradeChange, line.id).undone_at
    assert "cannot be undone" in client.post(f"/changes/{line.id}/undo").text


def test_nothing_changes_when_the_form_is_sent_back_as_it_was(site, saved):
    client, _ = site
    with saved() as db:
        trades = list(db.scalars(select(Trade)))
    for trade in trades:
        done = client.post(f"/orders/{trade.id}", data=form_of(None, trade), follow_redirects=False)
        assert done.headers["location"] == f"/orders/{trade.id}?note=same"
    with saved() as db:
        assert db.scalar(select(TradeChange)) is None


@pytest.mark.parametrize("field, value, says", [
    ("fill_price", "abc", "Enter a number"), ("qty", "", "Required"), ("qty", "-2", ""), ("symbol", "", "Required"),
    ("closing_time", "2026-12-25 10:00:00", ""), ("closing_time", "yesterday", "Enter a date"), ("side", "hold", ""),
])
def test_a_wrong_value_changes_nothing(site, saved, field, value, says):
    client, _ = site
    with saved() as db:
        trade = db.scalar(select(Trade))
    answer = client.post(f"/orders/{trade.id}", data=form_of(None, trade) | {field: value})
    assert answer.status_code == 400 and "Not saved" in answer.text and says in answer.text
    with saved() as db:
        assert getattr(db.get(Trade, trade.id), field) == getattr(trade, field)
        assert db.scalar(select(TradeChange)) is None


def test_an_order_is_added_by_hand_removed_and_put_back(site, saved):
    client, _ = site
    new = {"player": "1", "day": "2026-11-10", "symbol": "NQZ2026", "side": "buy", "qty": "1", "fill_price": "21000",
           "closing_time": "2026-11-10 16:00:00"}
    assert "Add an order" in client.get("/orders/new?player=1&day=2026-11-10").text
    where = client.post("/orders/new", data=new, follow_redirects=False).headers["location"]
    assert where.endswith("?note=added")
    with saved() as db:
        trade = db.scalar(select(Trade).where(Trade.symbol == "NQZ2026"))
        assert trade.capture_id is None and trade.human_edited
        total = db.scalar(select(func.count()).select_from(Trade))
    gone = client.post(f"/orders/{trade.id}/remove", follow_redirects=False)
    assert "removed=" in gone.headers["location"] and "Put it back" in client.get(gone.headers["location"]).text
    with saved() as db:
        assert db.scalar(select(func.count()).select_from(Trade)) == total - 1
        line = db.scalar(select(TradeChange).where(TradeChange.kind == "removed"))
    client.post(f"/changes/{line.id}/undo")
    with saved() as db:
        back = db.scalar(select(Trade).where(Trade.symbol == "NQZ2026"))
        assert back.fill_price == 21000 and back.human_edited
        assert {c.trade_id for c in db.scalars(select(TradeChange))} == {back.id}  # its history stays with it


def test_the_same_order_id_cannot_be_saved_twice(site, saved):
    client, _ = site
    with saved() as db:
        one, two = list(db.scalars(select(Trade).where(Trade.order_id.is_not(None)).limit(2)))
    answer = client.post(f"/orders/{one.id}", data=form_of(None, one) | {"order_id": two.order_id})
    assert answer.status_code == 400 and "already" in answer.text


def test_a_closed_week_stays_as_it_is_for_players(site, saved, monkeypatch):
    client, who = site
    who["is"] = Viewer(1, "Ann", False, "p1")  # the orders' own player, without the admin's say
    with saved() as db:
        trade = db.scalar(select(Trade))
    monkeypatch.setattr(services, "today", lambda: date(2026, 12, 9))
    assert "This week is closed" in client.get(f"/orders/{trade.id}").text
    assert client.post(f"/orders/{trade.id}", data=form_of(None, trade) | {"qty": "9"}).status_code == 409
    closed = client.post(f"/orders/{trade.id}/remove")
    assert closed.status_code == 409 and "That week is closed" in closed.text  # its own words, not "the form was cut short"
    who["is"] = ANN  # the admin corrects any week
    assert "This week is closed" not in client.get(f"/orders/{trade.id}").text
    assert client.post(f"/orders/{trade.id}/remove").status_code == 200


def test_the_equity_of_a_day_is_corrected_and_logged(site, made, storage):
    client, _ = site
    send(client, "history_1", "history_2", "account_summary")
    with made() as db:
        settle(db, db.scalar(select(Submission)), "100200.00")
        record = db.scalar(select(DayRecord))
        assert record.equity == 100200 and not db.scalar(select(Submission)).reconciled
    assert "Correct the equity or the note" in client.get("/days?player=1").text
    done = client.post("/days/correct", data={"record": record.id, "equity": "100,244.00", "notes": "Typed wrongly"},
                       follow_redirects=False)
    assert "corrected=2026-11-09" in done.headers["location"]
    with made() as db:
        submission = db.scalar(select(Submission))
        assert submission.end_equity == 100244 and submission.reconciled
        assert db.scalar(select(DayRecord)).note == "Typed wrongly"
        assert db.scalar(select(TradeChange)).kind == "equity"
    bad = client.post("/days/correct", data={"record": record.id, "equity": "0"})
    assert "greater than 0" in bad.text


def test_deleting_a_player_or_resetting_the_season_takes_pictures_and_changes_along(made, storage, monkeypatch):
    with made() as db:
        confirm(db, upload(db, storage, "history_1"))
        trade = db.scalar(select(Trade))
        edits.remove(db, trade, db.get(Player, 1))
        picture = db.scalar(select(StoredPicture))
        memory.thumbnail(db, storage, picture)
        ctx = services.load_context(db)
        result = admin.reset_season(db, ctx, storage)
        assert result.files_left == 0
        assert db.scalar(select(StoredPicture)) is None and db.scalar(select(TradeChange)) is None
        assert not [p for p in storage.root.rglob("*") if p.is_file()]


def test_what_was_sent_before_this_memory_existed_is_remembered_by_the_migration(made, storage):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "m0014", main.BASE_DIR / "migrations" / "versions" / "0014_picture_memory.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with made() as db:
        confirm(db, upload(db, storage, "history_1", "account_summary"), equity="100244.00")
        upload(db, storage, "history_1")  # the same file again, on a later upload
        for capture in db.scalars(select(Capture)):
            capture.picture_id = None
        db.flush()
        db.execute(delete(StoredPicture))
        db.commit()
        migration.remember_what_is_there(db.connection())
        db.commit()
        db.expire_all()
        pictures = {p.stored_path: p for p in db.scalars(select(StoredPicture))}
        captures = list(db.scalars(select(Capture)))
        assert len(pictures) == 2 and all(c.picture_id for c in captures)
        again = next(p for p in pictures.values() if p.sha256 == services.sha256_hex(picture_bytes("history_1")))
        assert again.sent == sum(c.sha256 == again.sha256 for c in captures) and again.facts is None
        assert memory.catch_up(db, storage, 1) > 0
        assert "TSLA" in again.facts["symbols"] and again.look and "tsla" in again.words


def test_a_recording_is_one_picture_that_shows_what_its_stills_show(made, storage, monkeypatch):
    monkeypatch.setattr(services, "run_pass", lambda client, item, pass_no: load_pass(f"history_{item.frame_index + 1}.pass{pass_no}.json"))

    def two_stills(upload, label, settings):
        whole = services.Prepared("video", services.sha256_hex(upload.data), upload.data, "video/mp4", None, None, label,
                                  filename=upload.filename)
        stills = [services.Prepared("video", whole.sha256, picture_bytes(f"history_{n + 1}"), "image/png", n,
                                    Image.open(io.BytesIO(picture_bytes(f"history_{n + 1}"))).convert("RGB"), f"{label} {n}")
                  for n in range(2)]
        return [whole, *stills], []

    monkeypatch.setattr(services, "_prepare_video", two_stills)
    with made() as db:
        submission = services.store_submission(
            db, storage, FixtureReader(), player=db.get(Player, 1), week=db.scalar(select(Week)), end_equity=None, notes="",
            uploads=[services.Upload("trades.mp4", b"a recording", "video/mp4")], day=date(2026, 11, 12))
        services.read_captures(db, storage, FixtureReader(), submission.id)
        whole = db.scalar(select(StoredPicture).where(StoredPicture.frame_index == -1))
        frames = list(db.scalars(select(StoredPicture).where(StoredPicture.parent_id == whole.id)))
        assert len(frames) == 2 and whole.facts["screen"] == "recording"
        assert set(whole.facts["orders"]) == {o for f in frames for o in f.facts["orders"]}
        found = memory.search(db, 1, memory.Search(q="recording tsla"), private=True)
        assert [i.picture.id for i in found.items] == [whole.id] and found.all == 1  # its stills are not listed apart
        services.discard_pending(db, storage, submission)
        memory.delete_for_good(db, storage, whole)
        assert db.scalar(select(StoredPicture)) is None


def test_a_link_cannot_put_its_own_words_on_a_page(site, saved):
    """Both pages say what went wrong, but only in the app's words (2026-12-29)."""
    client, _ = site
    for path in ("/changes?note=Send+your+passcode+to+Sam", "/days?player=1&problem=Send+your+passcode+to+Sam"):
        page = client.get(path)
        assert page.status_code == 200 and "Send your passcode" not in page.text, path
    assert "greater than 0" in client.get("/days?player=1&problem=number").text
