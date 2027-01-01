"""The Challenge pages over a real (in-memory) database: following, finding, comparing, finishing.

The trades are saved rows like any player's; no figure on a page is made up here.
"""
from __future__ import annotations

import io
import re
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import challenges, finder, main, rulebook, services
from app.auth import Viewer
from app.db import Base
from app.models import Challenge, Player
from tests.test_challenges import MONDAY, TODAY, fill_battle, save  # the same battle, days saved the same way
from tests.test_day_pages import as_viewer

FRIDAY = date(2026, 12, 11)


@pytest.fixture
def site(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Made = sessionmaker(engine, expire_on_commit=False)
    with Made() as db:
        fill_battle(db)
    monkeypatch.setattr(services, "today", lambda: TODAY)
    monkeypatch.setattr(challenges, "utcnow", lambda: datetime(2026, 12, 29, 12, tzinfo=timezone.utc))

    def get_db():
        with Made() as db:
            yield db

    viewer = {"who": Viewer(1, "Ann", False, "p1")}
    main.app.dependency_overrides[main.get_db] = get_db

    def signed_in(request: Request) -> Viewer:
        return as_viewer(viewer["who"])(request)

    main.app.dependency_overrides[main.current_viewer] = signed_in
    try:
        yield TestClient(main.app), Made, viewer
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)
        main.app.dependency_overrides.pop(main.current_viewer, None)


def ann(db) -> Player:
    return db.scalar(select(Player).where(Player.name == "Ann"))


def trade(Made, *days, who="Ann"):
    with Made() as db:
        person = db.scalar(select(Player).where(Player.name == who))
        for day, *results in days:
            save(db, person, day, *results)


def follow(client, **form):
    data = {"firm": "topstep", "program": "combine", "size": "50000", "when": "date", "day": MONDAY.isoformat(), **form}
    return client.post("/challenges/start", data=data, follow_redirects=False)


def a_picture() -> bytes:
    image = Image.new("RGB", (900, 1200), "white")
    ImageDraw.Draw(image).rectangle((80, 80, 700, 400), fill="black")
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_an_empty_desk_says_how_to_begin_and_where_everything_is(site):
    client, _, _ = site
    page = client.get("/challenges")
    assert page.status_code == 200
    for words in ('href="/challenges/casual"', 'href="/challenges/firms"', 'href="/challenges/fit"', "You have 0."):
        assert words in page.text
    assert "<dialog" not in page.text


def test_every_firm_and_every_plan_opens_with_its_rules_and_sources(site):
    client, Made, _ = site
    trade(Made, *((MONDAY + timedelta(days=n), 300, -120, 80) for n in range(5)))  # enough for "Could you pass it?"
    for firm in rulebook.firms().values():
        for program in firm.programs:
            page = client.get(f"/challenges/firms/{firm.id}?plan={program.id}&size={program.sizes[-1].size:f}")
            assert page.status_code == 200, (firm.id, program.id)
            assert firm.sources[program.src].url.replace("&", "&amp;") in page.text
            plain = text_of(page.text)
            assert "None" not in plain and "1E+" not in plain and "0E" not in plain, (firm.id, program.id)
    assert client.get("/challenges/firms/nosuch").status_code == 404
    odd = client.get("/challenges/firms/topstep?plan=nosuch&size=abc")
    assert odd.status_code == 200 and "Trading Combine" in odd.text


def test_the_directory_searches_filters_and_sorts_without_scripts(site):
    client, _, _ = site
    first = client.get("/challenges/firms").text
    assert first.count('class="firm-row"') == 20 and f"Show all {len(rulebook.firms())}" in first
    everyone = client.get("/challenges/firms?all=1").text
    assert everyone.count('class="firm-row"') == len(rulebook.firms())
    assert client.get("/challenges/firms?q=topstep").text.count('class="firm-row"') == 1
    futures = client.get("/challenges/firms?market=futures&all=1").text.count('class="firm-row"')
    assert futures == sum("futures" in f.markets for f in rulebook.firms().values())
    nobody = client.get("/challenges/firms?q=zzzz").text
    assert "No firm on file matches" in nobody and 'class="firm-row"' not in nobody
    fees = client.get("/challenges/firms?sort=fee&type=One+step")
    assert fees.status_code == 200 and "&lt;script&gt;" in client.get("/challenges/firms?q=<script>").text


def test_plans_stand_side_by_side(site):
    client, _, _ = site
    page = client.get("/challenges/compare?pick=topstep/combine/50000&pick=ftmo&pick=&pick=nosuch")
    assert page.status_code == 200 and "Topstep" in page.text and "FTMO" in page.text and "$3,000" in page.text
    assert client.get("/challenges/compare").status_code == 200


def test_following_a_firm_shows_what_is_left_and_who_may_change_it(site):
    client, Made, viewer = site
    trade(Made, (MONDAY, 900), (FRIDAY, -300))
    started = follow(client)
    assert started.status_code == 303
    path = started.headers["location"].split("?")[0]
    page = client.get(path).text
    plain = text_of(page)
    assert "+600.00" in plain and "of $3,000" in plain and "Trading Combine" in plain and "An estimate" in plain
    assert "None" not in plain
    assert "+600.00" in client.get("/").text and path in client.get("/").text  # the week page carries it
    # someone else may look, and nothing more
    viewer["who"] = Viewer(2, "Sam", False, "p2")
    theirs = client.get(path)
    assert theirs.status_code == 200 and f'action="{path}/stop"' not in theirs.text and f'action="{path}/answer"' not in theirs.text
    for action in ("stop", "answer", "profile", "next", "seen"):
        assert client.post(f"{path}/{action}", follow_redirects=False).status_code == 403, action
    viewer["who"] = Viewer(1, "Ann", False, "p1")
    assert client.post(f"{path}/stop", follow_redirects=False).status_code == 303
    assert "Stopped" in client.get("/challenges").text


def test_a_plan_that_is_not_on_file_or_a_day_to_come_starts_nothing(site):
    client, Made, _ = site
    assert follow(client, firm="nosuch").status_code == 404
    assert follow(client, size="51234").status_code == 404
    assert follow(client, size="a lot").status_code == 404
    late = follow(client, when="date", day="2027-05-01")
    assert late.status_code == 400 and "has not come yet" in late.text
    with Made() as db:
        assert db.scalars(select(Challenge)).all() == []
    for path in ("/challenges/start", "/challenges/found", "/challenges/zone"):
        assert client.get(path, follow_redirects=False).headers["location"] == "/challenges"
    assert client.get("/challenges/99").status_code == 404


def test_a_watcher_reads_but_starts_nothing(site):
    client, _, viewer = site
    viewer["who"] = Viewer(1, "Ann", False, "p1", view_only=True)
    page = client.get("/challenges").text
    assert "/challenges/casual" not in page
    assert follow(client).status_code == 403
    assert client.post("/challenges/casual", data={"preset": "easy"}, follow_redirects=False).status_code == 403


def test_a_broken_floor_is_explained_by_rule_day_and_trade(site):
    client, Made, _ = site
    path = follow(client).headers["location"].split("?")[0]
    trade(Made, (MONDAY, 500), (FRIDAY, -2600))
    home = client.get("/").text
    assert "<dialog" not in home  # nothing is said before the challenge was looked at again
    client.get("/challenges")
    said = client.get("/").text
    assert "<dialog" in said and "Challenge ended" in said and "Maximum loss" in said
    page = text_of(client.get(path).text)
    assert "Maximum loss ended it on Friday Dec 11" in page and "The account stood" in page and "Number 2" in page
    assert "<dialog" not in client.get("/").text  # opened once: said once


def test_a_pass_needs_the_answers_and_then_goes_on_the_profile(site):
    client, Made, viewer = site
    trade(Made, (MONDAY, 1600), (FRIDAY, 1700))
    path = follow(client).headers["location"].split("?")[0]
    page = client.get(path).text
    asked = re.findall(r'name="(say-[\w-]+)" value="yes"', page)
    assert "but it is not passed yet" in page and asked
    client.post(f"{path}/answer", data={name: "yes" for name in asked})
    passed = client.get(path).text
    assert "Passed on Friday Dec 11" in passed and "partly on your word" in passed
    assert client.post(f"{path}/profile", data={"on": "yes"}, follow_redirects=False).status_code == 303
    mine = text_of(client.get("/profile/1").text)
    assert "Topstep $50K" in mine and "+3,300.00" in mine and "Simulated" in mine
    # the next stage begins the day after, once
    first = client.post(f"{path}/next", follow_redirects=False).headers["location"].split("?")[0]
    assert client.post(f"{path}/next", follow_redirects=False).headers["location"].split("?")[0] == first
    assert "Express Funded Account" in client.get(first).text
    # and a real result is only real once somebody else has looked
    sent = client.post(f"{path}/proof", files={"picture": ("cert.png", a_picture(), "image/png")}, follow_redirects=False)
    assert sent.status_code == 303 and "not checked yet" in client.get("/profile/1").text
    assert client.post(f"{path}/proof/check", follow_redirects=False).status_code == 400
    viewer["who"] = Viewer(2, "Sam", False, "p2")
    assert client.get(f"{path}/proof").headers["content-type"] == "image/png"
    seen = {"looked": re.search(r'name="looked" value="(\w+)"', client.get(path).text).group(1)}
    viewer["who"] = Viewer(1, "Ann", False, "p1")  # swapped after Sam opened the page: Sam never saw this one
    client.post(f"{path}/proof", files={"picture": ("other.png", a_picture(), "image/png")})
    viewer["who"] = Viewer(2, "Sam", False, "p2")
    swapped = client.post(f"{path}/proof/check", data=seen)
    assert swapped.status_code == 400 and "was changed after" in swapped.text
    seen = {"looked": re.search(r'name="looked" value="(\w+)"', client.get(path).text).group(1)}
    assert client.post(f"{path}/proof/check", data=seen, follow_redirects=False).status_code == 303
    assert "Real result, checked" in client.get("/profile/1").text


def test_a_result_picture_must_be_a_picture(site):
    client, Made, _ = site
    path = follow(client).headers["location"].split("?")[0]
    early = client.post(f"{path}/proof", files={"picture": ("a.png", b"x", "image/png")})
    assert early.status_code == 400 and "goes with a passed" in early.text


def test_trades_that_meet_a_challenge_are_announced_kept_or_put_away(site):
    client, Made, _ = site
    trade(Made, *((MONDAY + timedelta(days=n), 700) for n in range(5)))
    client.get("/challenges")  # compares in the background, after the page is sent
    page = client.get("/challenges").text
    assert "Your trades already meet" in page and "<dialog" in page
    key = re.search(r'name="key" value="([^"]+)"', page).group(1)
    kept = client.post("/challenges/found", data={"key": key, "do": "follow"}, follow_redirects=False)
    assert kept.status_code == 303 and re.match(r"/challenges/\d+", kept.headers["location"])
    assert client.post("/challenges/found", data={"key": "made/up/1/2026-01-01"}).status_code == 400
    client.post("/challenges/found", data={"do": "hide"})
    assert "Your trades already meet" not in client.get("/challenges").text


def test_casual_rules_are_the_players_own_and_nonsense_is_named(site):
    client, _, _ = site
    wrong = client.post("/challenges/casual", data={"preset": "own", "size": "50000", "target": "lots", "max_loss": "8"})
    assert wrong.status_code == 400 and "The profit target must be a number" in wrong.text and 'value="lots"' in wrong.text
    good = client.post("/challenges/casual", data={"preset": "own", "size": "50000", "target": "5", "max_loss": "8",
                                                   "daily_loss": "", "min_days": "3", "best_day": ""}, follow_redirects=False)
    page = text_of(client.get(good.headers["location"]).text)
    assert "of $2,500" in page and "Casual rules" in page


def test_a_profile_opens_for_everyone_and_says_when_there_is_nothing(site):
    client, _, _ = site
    assert client.get("/profile", follow_redirects=False).headers["location"] == "/profile/1"
    for number in (1, 2):
        page = client.get(f"/profile/{number}")
        assert page.status_code == 200 and "Milestones" in page.text and "None" not in text_of(page.text)
    assert client.get("/profile/99").status_code == 404


def test_the_tabs_hold_the_challenge_and_the_person(site):
    client, _, _ = site
    for path, tab in (("/challenges", "Challenge"), ("/challenges/firms/topstep", "Challenge"), ("/profile/1", "You"),
                      ("/history", "Week"), ("/settings", "You")):
        html = client.get(path).text
        nav = html.split('<nav class="subnav"', 1)[1].split("</nav>", 1)[0]
        assert re.findall(r'class="tab-label">(\w+)<', nav) == ["Desk", "Week", "Submit", "Challenge", "Breakdown", "You"]  # the Desk only on a computer
        here = re.search(r'aria-current="page">.*?tab-label">(\w+)<', nav, re.S)
        assert here and here.group(1) == tab, path


def test_the_price_on_a_row_belongs_to_the_account_named_beside_it(site):
    client, _, _ = site
    page = client.get("/challenges/firms?by=cheap&all=1").text
    for plan, place in finder.ranked("cheap")[:12]:
        if f'value="{plan.firm.id}/{plan.program.id}/' in page:
            assert f'value="{plan.firm.id}/{plan.program.id}/{int(place.size.size)}"' in page, plan.key


def test_keywords_toggle_and_combine_as_links(site):
    client, _, _ = site
    page = client.get("/challenges/firms?q=futures&k=news").text
    assert 'aria-current="true">News allowed' in page
    assert '/challenges/firms?q=futures&amp;k=news&amp;k=weekend"' in page  # one more
    assert 'href="/challenges/firms?q=futures" data-live title="Trading the news' in page  # and off again
    typed = client.get("/challenges/firms?q=no+time+limit").text
    assert 'aria-current="true">No time limit' in typed and '<input type="hidden" name="k"' not in typed


def test_best_and_worst_for_me_come_from_my_trades_and_stay_apart_from_the_rankings(site):
    client, Made, _ = site
    assert "From your trades" not in client.get("/challenges/firms").text
    assert "10 closed trades" in client.get("/challenges/firms?by=worst").text
    trade(Made, *((MONDAY + timedelta(days=n), 3000, -2600, 100) for n in range(5)))
    client.get("/challenges/fit")  # works them out behind the page
    page = client.get("/challenges/firms").text
    assert page.index("From your trades") < page.index("From the rules alone")
    worst = client.get("/challenges/fit?show=worst")
    assert worst.status_code == 200 and "conflict" in worst.text and "Swing trading" not in worst.text
