"""The admin's rules that need no database: names, and what a backup leaves out."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import admin
from app.models import Participant


def battle(*players, left=None):
    """A context with these players; `left` maps a name to the Monday they left."""
    people = [SimpleNamespace(id=i, name=name) for i, name in enumerate(players, 1)]
    spans = {p.id: Participant(battle_id=1, player_id=p.id, left_on=(left or {}).get(p.name)) for p in people}
    return SimpleNamespace(players=people, spans=spans), people


def test_names_are_trimmed_and_must_be_unique_among_those_still_playing():
    ctx, (_, sam, _) = battle("David", "Sam", "Old Friend", left={"Old Friend": date(2020, 1, 6)})
    assert admin.clean_name(ctx, "  Cleo   Rose ") == "Cleo Rose"
    with pytest.raises(admin.AdminError, match="Type a name."):
        admin.clean_name(ctx, "   ")
    with pytest.raises(admin.AdminError, match="already a player called Sam"):
        admin.clean_name(ctx, "sam")
    assert admin.clean_name(ctx, "SAM", keep=sam) == "SAM"  # renaming Sam to another spelling of Sam
    assert admin.clean_name(ctx, "Old Friend") == "Old Friend"  # someone who left can be added again
    with pytest.raises(admin.AdminError, match="40 characters"):
        admin.clean_name(ctx, "x" * 41)


def test_backup_values_are_plain_json():
    assert admin._plain(Decimal("101234.50")) == "101234.50"
    assert admin._plain(date(2026, 12, 7)) == "2026-12-07"
    assert admin._plain(datetime(2026, 12, 7, 9, 30, tzinfo=timezone.utc)) == "2026-12-07T09:30:00+00:00"
    assert admin._plain({"rows": []}) == {"rows": []}
    assert "sign_ins" in admin.SKIPPED_TABLES and ("players", "passcode_hash") in admin.SKIPPED_COLUMNS


# ---------------------------------------------------------------------------
# View only, and delete for good (an in-memory SQLite database that enforces foreign keys)
# ---------------------------------------------------------------------------

from sqlalchemy import create_engine, event, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import auth, services  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import (  # noqa: E402
    Battle, Capture, Extraction, Feedback, Insight, Player, PlayerKey, Review, Ruleset, Season, SignIn, Submission,
    Trade, UnfilledOrder, Week, WidgetKey,
)

LAST_MONDAY, THIS_MONDAY = date(2026, 11, 30), date(2026, 12, 7)
TODAY = date(2026, 12, 9)  # a Wednesday


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(admin, "today", lambda: TODAY)
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        session.add_all([battle, rules])
        session.flush()
        session.add(Season(battle_id=battle.id, name="Season 1", ruleset_id=rules.id, started_on=LAST_MONDAY))
        people = [Player(name=name, accent_color=f"p{i}", start_equity=Decimal("100000"), is_admin=name == "Ann")
                  for i, name in enumerate(("Ann", "Sam", "Dad"), 1)]
        session.add_all(people)
        session.flush()
        for player in people:  # Dad joined this week
            session.add(Participant(battle_id=battle.id, player_id=player.id,
                                    joined_on=THIS_MONDAY if player.name == "Dad" else None))
            auth.set_passcode(session, player, f"amber-otter-{player.id}{player.id}")
        session.commit()
        services.load_context(session, on=TODAY)  # makes weeks 1 and 2
        yield session


def context(db) -> services.Context:
    return services.load_context(db, on=TODAY)


def named(db, name: str) -> Player:
    return db.scalar(select(Player).where(Player.name == name))


def week_of(db, monday: date) -> Week:
    return db.scalar(select(Week).where(Week.week_start == monday))


def upload(db, player: Player, monday: date, path: str, *, confirmed: bool = False) -> Submission:
    """A submission with one capture, its reading, a trade and a cancelled order."""
    week = week_of(db, monday)
    sub = Submission(player_id=player.id, week_id=week.id, end_equity=Decimal("101000"),
                     confirmed_at=datetime(2026, 12, 8, tzinfo=timezone.utc) if confirmed else None)
    db.add(sub)
    db.flush()
    capture = Capture(submission_id=sub.id, kind="image", stored_path=path, sha256="a" * 64)
    db.add(capture)
    db.flush()
    db.add_all([
        Extraction(capture_id=capture.id, pass_no=1, raw_json={}, model="m"),
        Trade(submission_id=sub.id, player_id=player.id, week_id=week.id, capture_id=capture.id, symbol="EURUSD",
              side="buy", qty=Decimal("1"), fill_price=Decimal("1.1"), closing_time=datetime(2026, 12, 8, 10)),
        UnfilledOrder(submission_id=sub.id, player_id=player.id, week_id=week.id, capture_id=capture.id,
                      symbol="EURUSD", side="sell"),
    ])
    db.commit()
    return sub


def signed_in_devices(db, player: Player) -> int:
    return db.scalar(select(func.count()).select_from(SignIn).where(SignIn.player_id == player.id))


def test_view_only_signs_in_and_sees_but_uploads_for_nobody(db):
    sam = named(db, "Sam")
    auth.sign_in(db, sam, "phone")
    db.add(PlayerKey(player_id=sam.id, provider="groq", secret="sealed"))
    db.commit()
    assert admin.make_view_only(db, context(db), sam) == 2  # week 2, this week: Sam had not confirmed it
    span = db.scalar(select(Participant).where(Participant.player_id == sam.id))
    assert span.left_on == THIS_MONDAY and sam.view_only
    assert auth.may_sign_in(db, sam, THIS_MONDAY) and auth.may_sign_in(db, sam, THIS_MONDAY + timedelta(days=70))
    assert auth.find_player(db, "amber otter 22", THIS_MONDAY).id == sam.id
    assert signed_in_devices(db, sam) == 1  # nobody is signed out
    assert db.scalar(select(PlayerKey).where(PlayerKey.player_id == sam.id)) is None
    viewer = auth.Viewer.of(sam)
    assert viewer.view_only and not viewer.may_act_for(sam.id)
    assert not context(db).plays(sam.id, week_of(db, THIS_MONDAY))
    with pytest.raises(admin.AdminError, match="already view only"):
        admin.make_view_only(db, context(db), sam)
    with pytest.raises(admin.AdminError, match="cannot be view only"):
        admin.make_view_only(db, context(db), named(db, "Ann"))


def test_a_confirmed_week_stays_when_someone_becomes_view_only(db):
    sam = named(db, "Sam")
    upload(db, sam, THIS_MONDAY, "sam.png", confirmed=True)
    assert admin.make_view_only(db, context(db), sam) == 3
    assert context(db).plays(sam.id, week_of(db, THIS_MONDAY))
    assert not auth.Viewer.of(sam).may_act_for(sam.id)  # but no more uploads, even this week


def test_someone_who_left_can_come_back_to_watch_then_be_removed(db):
    sam = named(db, "Sam")
    admin.remove_player(db, context(db), sam)
    assert not auth.may_sign_in(db, sam, THIS_MONDAY)
    admin.make_view_only(db, context(db), sam)
    assert db.scalar(select(Participant.left_on).where(Participant.player_id == sam.id)) == THIS_MONDAY
    assert auth.find_player(db, "amber-otter-22", THIS_MONDAY).id == sam.id
    auth.sign_in(db, sam, "phone")
    admin.stop_viewing(db, sam)
    assert not sam.view_only and signed_in_devices(db, sam) == 0
    assert auth.find_player(db, "amber-otter-22", THIS_MONDAY) is None
    with pytest.raises(admin.AdminError, match="is not view only"):
        admin.stop_viewing(db, sam)


def test_the_admin_is_always_a_full_player(db):
    ann = named(db, "Ann")
    ann.view_only = True  # even if the column were ever set by hand
    assert auth.Viewer.of(ann).may_act_for(2) and not auth.Viewer.of(ann).view_only


class Bucket:
    def __init__(self):
        self.deleted = []

    def delete(self, path):
        self.deleted.append(path)


def test_delete_for_good_needs_the_name(db):
    dad = named(db, "Dad")
    with pytest.raises(admin.AdminError, match="Nothing was deleted: type Dad to confirm."):
        admin.delete_player(db, context(db), dad, "dda", Bucket())
    with pytest.raises(admin.AdminError, match="The admin cannot be deleted."):
        admin.delete_player(db, context(db), named(db, "Ann"), "Ann", Bucket())
    assert named(db, "Dad") is not None


def test_delete_for_good_takes_everything_of_theirs_and_nothing_else(db):
    dad, sam = named(db, "Dad"), named(db, "Sam")
    upload(db, dad, THIS_MONDAY, "dad.png")
    upload(db, dad, LAST_MONDAY, "both.png")  # a week before he joined, and the same file Sam uploaded
    kept = upload(db, sam, THIS_MONDAY, "both.png", confirmed=True)
    db.add_all([
        Feedback(player_id=dad.id, kind="bug", text="The button is small"),
        PlayerKey(player_id=dad.id, provider="gemini", secret="sealed"),
        WidgetKey(player_id=dad.id, token_hash="b" * 64),
        Review(week_id=week_of(db, THIS_MONDAY).id, text="Dad leads", model="m"),
        Review(week_id=week_of(db, LAST_MONDAY).id, text="Dad uploaded too", model="m"),
        Insight(week_id=week_of(db, THIS_MONDAY).id, scope="season", input_hash="h", data={}, model="m"),
    ])
    db.commit()
    auth.sign_in(db, dad, "iPhone")
    bucket = Bucket()
    result = admin.delete_player(db, context(db), dad, "  dad ", bucket)
    assert (result.name, result.uploads, result.files_left) == ("Dad", 2, 0)
    assert bucket.deleted == ["dad.png"]  # both.png is still Sam's
    assert named(db, "Dad") is None
    for model in (Submission, Trade, UnfilledOrder, Feedback, PlayerKey, WidgetKey, SignIn, Participant):
        assert db.scalar(select(func.count()).select_from(model).where(model.player_id == dad.id)) == 0, model
    assert db.scalar(select(func.count()).select_from(Capture)) == 1  # Sam's
    assert db.scalar(select(func.count()).select_from(Extraction)) == 1
    assert db.get(Submission, kept.id) is not None
    assert db.scalar(select(func.count()).select_from(Trade)) == 1
    assert db.scalar(select(func.count()).select_from(Review)) == 0  # both weeks named him; they are written again
    assert db.scalar(select(func.count()).select_from(Insight)) == 0
    assert [p.name for p in context(db).players] == ["Ann", "Sam"]


def test_a_file_that_cannot_be_deleted_is_counted(db):
    dad = named(db, "Dad")
    upload(db, dad, THIS_MONDAY, "dad.png")
    assert admin.delete_player(db, context(db), dad, "Dad", None).files_left == 1
