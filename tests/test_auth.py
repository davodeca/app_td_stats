"""Sign-in and players: passcodes, where a sign-in may send you, wrong-passcode limits,
and a battle of more than two players who join and leave."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from app import auth, scoring
from app.models import Participant


def test_passcodes_are_three_words_and_a_number():
    for _ in range(50):
        assert re.fullmatch(r"[a-z]+-[a-z]+-[a-z]+-[1-9]\d", auth.generate_passcode())
    assert len(set(auth.WORDS)) == len(auth.WORDS) and all(word.isalpha() for word in auth.WORDS)


def test_capitals_spaces_and_separators_do_not_matter():
    assert auth.normalise("  Maple River 42 ") == "maple-river-42"
    assert auth.normalise("MAPLE_river--42") == "maple-river-42"
    stored = auth.hash_passcode("maple-river-42")
    assert auth.verify_passcode("Maple River 42", stored)
    assert not auth.verify_passcode("maple-river-43", stored)
    assert not auth.verify_passcode("", stored)
    assert not auth.verify_passcode("maple-river-42", None)
    assert not auth.verify_passcode("maple-river-42", "not a hash")
    assert "maple" not in stored  # only the hash is kept
    assert auth.hash_passcode("maple-river-42") != stored  # salted: the same passcode hashes differently


def test_after_sign_in_only_pages_of_this_site_are_followed():
    assert auth.safe_next("/history?week=2") == "/history?week=2"
    for elsewhere in ("//evil.example", "https://evil.example", "/\\evil.example", "", "history", "/login?next=/"):
        assert auth.safe_next(elsewhere) == "/", elsewhere


def test_wrong_passcodes_lead_to_a_wait():
    throttle = auth.Throttle(limit=3, window=60)
    for second in range(3):
        assert throttle.blocked_for("phone", now=second) == 0
        throttle.failed("phone", now=second)
    assert throttle.blocked_for("phone", now=10) == 51  # until the first failure is a minute old
    assert throttle.blocked_for("laptop", now=10) == 0  # counted per address
    assert throttle.blocked_for("phone", now=61) == 0
    throttle.failed("laptop", now=0)
    throttle.succeeded("laptop")
    assert len(throttle._failures.get("laptop", [])) == 0


def test_players_act_for_themselves_and_the_admin_for_anyone():
    player, admin = auth.Viewer(2, "Sam", False, "p2"), auth.Viewer(1, "David", True, "p1")
    assert player.may_act_for(2) and not player.may_act_for(1)
    assert admin.may_act_for(1) and admin.may_act_for(2)


def test_a_player_takes_part_from_the_week_they_join_until_the_week_they_leave():
    always = Participant(battle_id=1, player_id=1)
    late = Participant(battle_id=1, player_id=2, joined_on=date(2026, 11, 16))
    gone = Participant(battle_id=1, player_id=3, left_on=date(2026, 11, 23))
    weeks = [date(2026, 11, 9), date(2026, 11, 16), date(2026, 11, 23)]
    assert [always.plays(w) for w in weeks] == [True, True, True]
    assert [late.plays(w) for w in weeks] == [False, True, True]
    assert [gone.plays(w) for w in weeks] == [True, True, False]


def test_three_players_one_joining_late_one_leaving():
    start = {"a": Decimal("100000"), "b": Decimal("100000"), "c": Decimal("100000")}
    ends = {
        "a": [Decimal("101000"), Decimal("102000"), Decimal("101000")],
        "b": [Decimal("100500"), Decimal("103000"), None],  # left after week 2
        "c": [None, Decimal("100100"), Decimal("101500")],  # joined in week 2
    }
    plays = {"a": [True, True, True], "b": [True, True, False], "c": [False, True, True]}
    summary = scoring.season_summary(start, ends, plays)
    assert summary.decided == [True, True, True]  # nobody holds up a week they are not part of
    assert summary.winners == ["a", "b", "c"]
    assert summary.players["c"].outcomes == [None, "lost", "won"]
    assert summary.players["b"].outcomes == ["lost", "won", None]
    assert [summary.players[p].weeks_won for p in "abc"] == [1, 1, 1]
    # without the mask the same figures leave weeks 1 and 3 open
    assert scoring.season_summary(start, ends).decided == [False, True, False]


def test_a_week_with_one_player_left_is_not_a_contest():
    summary = scoring.season_summary(
        {"a": Decimal("100"), "b": Decimal("100")},
        {"a": [Decimal("101")], "b": [None]},
        {"a": [True], "b": [False]},
    )
    assert summary.decided == [False] and summary.players["a"].outcomes == [None]
