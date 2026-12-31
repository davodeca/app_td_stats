"""Push alerts (app/push.py): the encryption and signing, the devices, the four alerts, the page.

No request leaves the machine: every push service is a stand-in that records what it was sent,
and the stand-in device decrypts it with its own private key, as a phone would.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import shutil
import struct
import subprocess
from datetime import timedelta
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main, options, push, services
from app.auth import Viewer
from app.db import Base, get_db
from app.main import app, current_viewer
from app.models import (AppSecret, Battle, Participant, Player, PushSent, PushSubscription, Ruleset, Season,
                        Submission, Week, utcnow)
from tests.conftest import WEEK_END, WEEK_START

D = Decimal
ROOT = Path(__file__).resolve().parent.parent
FCM = "https://fcm.googleapis.com/fcm/send/"
APPLE = "https://web.push.apple.com/"


# ---------------------------------------------------------------------------
# A stand-in phone: its own key pair and auth secret, and the decryption a browser does
# ---------------------------------------------------------------------------

class Device:
    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.secret = bytes(range(16))
        self.p256dh = push.b64u(push._point(self.key.public_key()))
        self.auth = push.b64u(self.secret)

    def subscription(self) -> dict:
        return {"endpoint": self.endpoint, "expirationTime": None, "keys": {"p256dh": self.p256dh, "auth": self.auth}}

    def read(self, body: bytes) -> dict:
        """RFC 8291 from the receiving end, written out here rather than borrowed from app/push.py."""
        salt, record_size, id_len = body[:16], *struct.unpack("!IB", body[16:21])
        sender_point = body[21:21 + id_len]
        assert record_size == 4096 and id_len == 65
        sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_point)
        shared = self.key.exchange(ec.ECDH(), sender)

        def hkdf(salt_: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
            prk = hmac.new(salt_, ikm, hashlib.sha256).digest()
            return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]

        mine = push._point(self.key.public_key())
        ikm = hkdf(self.secret, shared, b"WebPush: info\x00" + mine + sender_point, 32)
        key = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        plain = AESGCM(key).decrypt(nonce, body[21 + id_len:], None)
        assert plain.endswith(b"\x02")
        return json.loads(plain[:-1])


class PushService:
    """Stands in for httpx.post to every push service: answers `status`, keeps each request."""

    def __init__(self, status: int = 201):
        self.status = status
        self.sent: list[SimpleNamespace] = []

    def __call__(self, url, content=None, headers=None, timeout=None):
        self.sent.append(SimpleNamespace(url=url, body=content, headers=headers))
        status = self.status(url) if callable(self.status) else self.status
        return SimpleNamespace(status_code=status)


# ---------------------------------------------------------------------------
# The two RFCs
# ---------------------------------------------------------------------------

def test_the_encryption_gives_the_rfc_8291_worked_example_byte_for_byte():
    sender = ec.derive_private_key(
        int.from_bytes(push.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    body = push.encrypt(b"When I grow up, I want to be a watermelon",
                        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                        "BTBZMqHH6r4Tts7J_aSIgg", salt=push.unb64u("DGv6ra1nlYgDCS1FRnbzlw"), sender=sender)
    assert push.b64u(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
        "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_a_device_reads_what_was_encrypted_for_it_and_each_message_is_sealed_afresh():
    phone = Device(FCM + "a")
    first = push.encrypt(b'{"title":"Hi"}', phone.p256dh, phone.auth)
    second = push.encrypt(b'{"title":"Hi"}', phone.p256dh, phone.auth)
    assert first != second  # a new salt and a new sender key each time
    assert phone.read(first) == phone.read(second) == {"title": "Hi"}
    other = Device(FCM + "b")
    with pytest.raises(Exception):
        other.read(first)
    with pytest.raises(ValueError):
        push.encrypt(b"x" * 4096, phone.p256dh, phone.auth)


def test_the_vapid_token_is_signed_by_the_server_key_for_the_push_service_only(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://tradebattle.example")
    key = ec.generate_private_key(ec.SECP256R1())
    token = push.vapid_token(APPLE + "abc?x=1", key, push.subject(), now=1_000_000)
    header, claims, signature = token.split(".")
    assert json.loads(push.unb64u(header)) == {"typ": "JWT", "alg": "ES256"}
    assert json.loads(push.unb64u(claims)) == {"aud": "https://web.push.apple.com", "exp": 1_000_000 + 12 * 3600,
                                               "sub": "https://tradebattle.example"}
    raw = push.unb64u(signature)
    assert len(raw) == 64
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    monkeypatch.delenv("RENDER_EXTERNAL_URL")
    assert push.subject() == "https://tradebattle.invalid"  # never an email address


# ---------------------------------------------------------------------------
# A small battle in an in-memory database
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        ann = Player(name="Ann", accent_color="p1", start_equity=D("100000"))
        sam = Player(name="Sam", accent_color="p2", start_equity=D("100000"))
        session.add_all([battle, rules, ann, sam])
        session.flush()
        session.add_all([
            Participant(battle_id=battle.id, player_id=ann.id), Participant(battle_id=battle.id, player_id=sam.id),
            Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=WEEK_START),
        ])
        session.flush()
        session.add(Week(season_id=session.scalar(select(Season)).id, week_start=WEEK_START, week_end=WEEK_END))
        options.write(session, "market", {"on": False})  # its alerts have their own tests (test_voting.py)
        session.commit()
        yield session


def player(db, name: str) -> Player:
    return db.scalar(select(Player).where(Player.name == name))


def week(db) -> Week:
    return db.scalar(select(Week).where(Week.week_start == WEEK_START))


def saved_week(db, name: str, equity: str | None, added: int = 4) -> Submission:
    sub = Submission(player_id=player(db, name).id, week_id=week(db).id, end_equity=None if equity is None else D(equity),
                     confirmed_at=utcnow(), latest_batch=1, confirmed_batch=1,
                     checks={"days": [{"batch": 1, "at": None, "added": added}]})
    db.add(sub)
    db.commit()
    return sub


def device_for(db, name: str, endpoint: str) -> Device:
    phone = Device(endpoint)
    push.subscribe(db, player(db, name).id, *push.parse_subscription(phone.subscription()))
    return phone


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------

def test_only_a_known_push_service_and_well_formed_keys_are_taken():
    good = Device(FCM + "token").subscription()
    assert push.parse_subscription(good)[0] == FCM + "token"
    assert push.parse_subscription(dict(good, endpoint=APPLE + "QUJD"))
    assert push.parse_subscription(dict(good, endpoint="https://wns2-by3p.notify.windows.com/w/?token=1"))
    for endpoint in ("http://fcm.googleapis.com/fcm/send/x", "https://evil.example/fcm.googleapis.com",
                     "https://fcm.googleapis.com.evil.example/x", "https://user@fcm.googleapis.com/x",
                     "https://fcm.googleapis.com:8443/x", "https://127.0.0.1/x", "file:///etc/passwd",
                     FCM + "x" * 800, 42, None):
        assert push.parse_subscription(dict(good, endpoint=endpoint)) is None, endpoint
    off_curve = push.b64u(b"\x04" + bytes(64))
    for keys in ({"p256dh": off_curve, "auth": good["keys"]["auth"]},
                 {"p256dh": good["keys"]["p256dh"], "auth": push.b64u(bytes(8))},
                 {"p256dh": "not base64!", "auth": good["keys"]["auth"]},
                 {"p256dh": good["keys"]["p256dh"]}, "keys"):
        assert push.parse_subscription(dict(good, keys=keys)) is None, keys
    assert push.parse_subscription("nope") is None and push.parse_subscription(None) is None


def test_the_server_key_is_made_once_and_kept(db):
    first = push.public_key(db)
    assert push.public_key(db) == first
    assert len(push.unb64u(first)) == 65 and db.get(AppSecret, "vapid") is not None


def test_a_device_belongs_to_whoever_subscribed_it_last_and_the_oldest_go(db, monkeypatch):
    phone = device_for(db, "Ann", FCM + "shared")
    push.subscribe(db, player(db, "Sam").id, *push.parse_subscription(phone.subscription()))
    subs = list(db.scalars(select(PushSubscription)))
    assert len(subs) == 1 and subs[0].player_id == player(db, "Sam").id
    assert push.unsubscribe(db, player(db, "Ann").id, phone.endpoint) is False  # not Ann's to remove
    assert push.unsubscribe(db, player(db, "Sam").id, phone.endpoint) is True

    monkeypatch.setattr(push, "MAX_DEVICES", 3)
    for n in range(5):
        device_for(db, "Ann", FCM + f"phone{n}")
    assert [s.endpoint for s in push.devices(db, player(db, "Ann").id)] == [FCM + f"phone{n}" for n in (2, 3, 4)]


def test_each_alert_is_encrypted_for_its_device_and_a_gone_device_is_removed(db):
    alive, gone = device_for(db, "Ann", FCM + "alive"), device_for(db, "Ann", APPLE + "gone")
    service = PushService(lambda url: 410 if url == gone.endpoint else 201)
    alert = push.Alert("results", "Week 1: Ann won", "+3.00%, 1.00 points ahead of the next best.",
                       "/week/2026-11-09", "results-1", ttl=3600)
    items = push.deliveries(db, [player(db, "Ann")], alert)
    statuses = push.deliver(items, push.server_key(db), lambda: contextlib.nullcontext(db), post=service)
    assert statuses == {alive.endpoint: 201, gone.endpoint: 410}
    assert [s.endpoint for s in push.devices(db, player(db, "Ann").id)] == [alive.endpoint]
    assert db.scalar(select(PushSubscription)).last_sent_at is not None
    request = next(r for r in service.sent if r.url == alive.endpoint)
    assert request.headers["Content-Encoding"] == "aes128gcm" and request.headers["TTL"] == "3600"
    assert request.headers["Topic"] == "results-1" and request.headers["Urgency"] == "normal"
    assert request.headers["Authorization"].startswith("vapid t=")
    assert request.headers["Authorization"].endswith(", k=" + push.public_key(db))
    assert alive.read(request.body) == {"title": "Week 1: Ann won", "body": "+3.00%, 1.00 points ahead of the next best.",
                                        "url": "/week/2026-11-09", "tag": "results-1", "kind": "results"}


def test_a_turned_off_alert_goes_to_nobody(db):
    device_for(db, "Ann", FCM + "ann")
    ann = player(db, "Ann")
    alert = push.Alert("submitted", "Sam saved their week", "Week 1: +2.00%.", "/", "saved")
    assert len(push.deliveries(db, [ann], alert)) == 1
    push.save_choices(db, ann, ["closing", "results", "nonsense"])
    assert ann.alerts_off == "overtaken,submitted,market,message"
    assert push.deliveries(db, [ann], alert) == []
    assert push.wants(ann, "closing") and not push.wants(ann, "overtaken")


# ---------------------------------------------------------------------------
# The alerts
# ---------------------------------------------------------------------------

def test_passing_someone_tells_them_and_tells_the_rest_who_saved(db):
    sam_phone = device_for(db, "Sam", FCM + "sam")
    device_for(db, "Ann", FCM + "ann")  # Ann's own week never alerts Ann
    saved_week(db, "Sam", "102000")
    before = push.standings(db, week(db))
    assert before == {player(db, "Ann").id: None, player(db, "Sam").id: D("2")}

    ann_week = saved_week(db, "Ann", "103000")
    items = push.after_confirm(db, ann_week, before)
    assert [(i.endpoint, i.alert.kind, i.alert.title, i.alert.body) for i in items] == [
        (sam_phone.endpoint, "overtaken", "Ann passed you", "Week 1: Ann +3.00%, you +2.00%.")]
    assert items[0].alert.url == "/week/2026-11-09"

    push.save_choices(db, player(db, "Sam"), ["submitted"])  # overtaken turned off: a plain "saved" instead
    items = push.after_confirm(db, ann_week, before)
    assert [(i.alert.kind, i.alert.title, i.alert.body) for i in items] == [
        ("submitted", "Ann saved their week", "Week 1: +3.00%.")]

    push.save_choices(db, player(db, "Sam"), [])
    assert push.after_confirm(db, ann_week, before) == []


def test_already_ahead_is_not_passing_and_a_day_without_equity_is_trades_added(db):
    device_for(db, "Sam", FCM + "sam")
    saved_week(db, "Sam", "102000")
    ann_week = saved_week(db, "Ann", "103000")
    before = push.standings(db, week(db))  # Ann already ahead: a better day is no news of passing
    ann_week.end_equity = D("104000")
    db.commit()
    assert [i.alert.kind for i in push.after_confirm(db, ann_week, before)] == ["submitted"]

    db.delete(ann_week)
    db.commit()
    day = saved_week(db, "Ann", None, added=3)
    items = push.after_confirm(db, day, push.standings(db, week(db)))
    assert [(i.alert.title, i.alert.body) for i in items] == [
        ("Ann added trades", "3 trades for week 1. Their return comes with a day saved with its equity.")]


def test_week_closing_goes_once_on_sunday_evening_to_those_without_a_return(db):
    ann_phone, sam_phone = device_for(db, "Ann", FCM + "ann"), device_for(db, "Sam", FCM + "sam")
    saved_week(db, "Sam", "102000")
    close = services.week_close(week(db))
    assert push.due(db, close - timedelta(hours=7)) == []  # Sunday afternoon: not yet
    items = push.due(db, close - timedelta(hours=5, minutes=30))
    assert [(i.endpoint, i.alert.kind, i.alert.title) for i in items] == [
        (ann_phone.endpoint, "closing", "Week 1 closes tonight")]
    assert items[0].alert.body == "In about 6 hours, at midnight. Your return is not in yet."
    assert items[0].alert.url == "/submit" and 0 < items[0].alert.ttl <= 6 * 3600
    assert push.due(db, close - timedelta(hours=5)) == []  # sent once, even after a restart
    assert db.get(PushSent, f"closing:{week(db).id}") is not None
    assert sam_phone.endpoint not in [i.endpoint for i in items]


def test_results_come_the_morning_after_once_everyone_is_in(db):
    device_for(db, "Ann", FCM + "ann"), device_for(db, "Sam", FCM + "sam")
    close = services.week_close(week(db))
    saved_week(db, "Sam", "102000")
    assert push.due(db, close + timedelta(hours=9)) == []  # Ann's return is missing: no winner yet
    saved_week(db, "Ann", "103000")
    assert push.due(db, close + timedelta(hours=7)) == []  # 07:00: too early in the day
    items = push.due(db, close + timedelta(hours=9))
    assert sorted(i.endpoint for i in items) == [FCM + "ann", FCM + "sam"]
    assert {(i.alert.title, i.alert.body, i.alert.url) for i in items} == {
        ("Week 1: Ann won", "+3.00%, 1.00 points ahead of the next best.", "/week/2026-11-09")}
    assert push.due(db, close + timedelta(hours=10)) == []


def test_an_old_week_is_never_announced(db):
    device_for(db, "Ann", FCM + "ann")
    saved_week(db, "Sam", "102000")
    saved_week(db, "Ann", "103000")
    close = services.week_close(week(db))
    assert push.due(db, close + timedelta(days=9, hours=9)) == []


def test_the_clock_starts_on_render_only():
    assert push.start({}) is None
    assert push.start({"RENDER_EXTERNAL_URL": "https://x.onrender.com", "PUSH_CLOCK": "0"}) is None


# ---------------------------------------------------------------------------
# The Alerts page
# ---------------------------------------------------------------------------

def signed_in(viewer: Viewer):
    def guard(request: Request):
        request.state.viewer = viewer
        return viewer
    return guard


@pytest.fixture
def client(db, monkeypatch):
    def session():
        yield db
    monkeypatch.setattr(push, "IN_BACKGROUND", False)
    monkeypatch.setattr(main, "shell", lambda _db: None)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[current_viewer] = signed_in(Viewer(player(db, "Ann").id, "Ann", False, "p1"))
    main._last_test.clear()
    try:
        yield TestClient(app, follow_redirects=False)
    finally:
        app.dependency_overrides.clear()


def test_the_page_offers_the_tap_and_the_six_choices(client, db):
    page = client.get("/alerts")
    assert page.status_code == 200
    html = page.text
    assert f'data-push-key="{push.public_key(db)}"' in html
    assert "data-push-on hidden" in html and "Turn on alerts" in html
    assert html.count('type="checkbox" name="on"') == 6 and html.count(" checked>") == 6
    assert "No device of yours takes alerts yet" in html and "Send a test alert" not in html


def test_choices_are_saved_for_the_player(client, db):
    saved = client.post("/alerts", data={"on": ["closing", "results", "<script>"]})
    assert saved.status_code == 303 and saved.headers["location"] == "/alerts?note=saved"
    db.refresh(player(db, "Ann"))
    assert player(db, "Ann").alerts_off == "overtaken,submitted,market,message"
    assert "Your choices are saved" in client.get("/alerts?note=saved").text
    assert client.get("/alerts?note=<b>").status_code == 200


def test_the_browser_subscription_is_checked_kept_and_removed(client, db, monkeypatch):
    logged = []
    monkeypatch.setattr(main.activity, "record", lambda what, *a, **k: logged.append(what))
    phone = Device(FCM + "page")
    assert client.post("/alerts/subscribe", content="not json").status_code == 400
    assert client.post("/alerts/subscribe", json=dict(phone.subscription(), endpoint="https://evil.example/x")).status_code == 400
    took = client.post("/alerts/subscribe", json=phone.subscription())
    assert took.status_code == 200 and took.json() == {"ok": True, "new": True}
    assert [s.endpoint for s in push.devices(db, player(db, "Ann").id)] == [phone.endpoint]
    # Every visit to Alerts sends it again: stored and logged once
    assert client.post("/alerts/subscribe", json=phone.subscription()).json() == {"ok": True, "new": False}
    assert logged == ["alerts-on"] and len(push.devices(db, player(db, "Ann").id)) == 1
    assert "1 device of yours takes alerts" in client.get("/alerts").text
    assert "Turned on. To see how an alert looks, send yourself a test" in client.get("/alerts?note=on").text
    assert "Turned off here. Your other devices keep their alerts." in client.get("/alerts?note=off").text
    assert client.post("/alerts/unsubscribe", json={"endpoint": phone.endpoint}).json() == {"ok": True}
    assert push.devices(db, player(db, "Ann").id) == []
    assert client.post("/alerts/unsubscribe", json=["x"]).status_code == 400
    assert client.get("/alerts/subscribe").headers["location"] == "/alerts"


def test_a_test_alert_without_a_device_says_to_turn_alerts_on_first(client):
    assert client.post("/alerts/test").headers["location"] == "/alerts?note=none"
    assert "No device of yours takes alerts yet. Turn them on above first." in client.get("/alerts?note=none").text


def test_a_test_alert_reaches_the_device(client, db, monkeypatch):
    service = PushService(201)
    real = push.send_one
    monkeypatch.setattr(push, "send_one", lambda item, key, post=None: real(item, key, service))
    phone = device_for(db, "Ann", FCM + "page")
    sent = client.post("/alerts/test")
    assert sent.headers["location"] == "/alerts?note=sent"
    assert phone.read(service.sent[0].body)["title"] == "Alerts are on"
    assert client.post("/alerts/test").headers["location"] == "/alerts?note=wait"  # not twice in a row
    main._last_test.clear()
    service.status = 410  # the device is gone: the answer says so, and the device is removed
    assert client.post("/alerts/test").headers["location"] == "/alerts?note=failed"
    assert push.devices(db, player(db, "Ann").id) == []


def test_alerts_need_a_sign_in():
    client = TestClient(app, follow_redirects=False)
    for method, path in (("get", "/alerts"), ("post", "/alerts"), ("post", "/alerts/subscribe"),
                         ("post", "/alerts/unsubscribe"), ("post", "/alerts/test")):
        response = getattr(client, method)(path)
        assert response.status_code in (303, 401), (path, response.status_code)
        if response.status_code == 303:
            assert response.headers["location"].startswith("/login"), path


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_phone_shows_counts_and_opens_alerts_and_the_page_turns_them_on():
    """static/sw.js and static/app.js against stub browser objects (tests/js/push_alerts.js)."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "push_alerts.js"), str(ROOT / "static" / "sw.js"),
         str(ROOT / "static" / "app.js")],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 22


def test_the_migration_makes_what_the_models_describe():
    """migrations/versions/0010_push_alerts.py rendered as PostgreSQL, no database needed."""
    import importlib.util
    import io
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location("m0010", ROOT / "migrations" / "versions" / "0010_push_alerts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = io.StringIO()
    with Operations.context(MigrationContext.configure(dialect_name="postgresql",
                                                       opts={"as_sql": True, "output_buffer": out})):
        module.upgrade()
    sql = out.getvalue()
    assert "ALTER TABLE players ADD COLUMN alerts_off VARCHAR(80) DEFAULT '' NOT NULL" in sql
    for table in ("push_subscriptions", "push_sent", "app_secrets"):
        block = sql[sql.index(f"CREATE TABLE {table} ("):]
        block = block[:block.index(");")]
        for column in Base.metadata.tables[table].columns:
            assert f"\n    {column.name} " in block, (table, column.name)
    assert "UNIQUE (endpoint)" in sql and "ON DELETE CASCADE" in sql
    assert "CREATE INDEX ix_push_subscriptions_player_id" in sql


def test_the_android_app_shows_the_sites_alerts_as_its_own():
    manifest = (ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />' in manifest
    service = manifest[manifest.index('android:name="com.google.androidbrowserhelper.trusted.DelegationService"'):]
    service = service[:service.index("</service>")]
    assert 'android:exported="true"' in service and "@drawable/ic_notification" in service
    assert "android.support.customtabs.trusted.TRUSTED_WEB_ACTIVITY_SERVICE" in service
    assert "trusted.NotificationPermissionRequestActivity" in manifest
    assert (ROOT / "android" / "app" / "src" / "main" / "res" / "drawable" / "ic_notification.xml").is_file()
    assert (ROOT / "static" / "icons" / "badge-96.png").is_file()
