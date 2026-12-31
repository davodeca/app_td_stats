"""The firm search: keywords, words and rankings come from the rules on file and nothing else."""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from app import finder, rulebook

PLANS = {p.key: p for p in finder.plans()}


def rules_of(plan, kind):
    return [r for r in (plan.rule(kind, stage) for stage in plan.program.stages) if r]


def test_every_plan_has_its_keywords_and_every_keyword_means_something():
    truths = finder.truths()
    assert set(truths) == set(PLANS)
    for word in finder.KEYWORDS:
        held = sum(word.key in true for true in truths.values())
        assert 0 < held < len(PLANS), word.key  # one that fits every plan, or none, would be no filter
        assert word.about.endswith(".") and word.group in finder.GROUPS
    assert len({w.key for w in finder.KEYWORDS}) == len(finder.KEYWORDS)


def test_a_keyword_needs_the_page_to_say_so():
    truths = finder.truths()
    for key, plan in PLANS.items():
        true = truths[key]
        for word in ("news", "weekend"):
            if word in true:
                said = rules_of(plan, word)
                assert said and all(r["ok"] and not r.get("unclear") for r in said), (key, word)
        if "overnight" in true:
            assert not any(r.get("ok") is False for r in rules_of(plan, "overnight"))
        if "anytime" in true:
            assert all(plan.rule("time_limit", s) and not plan.rule("time_limit", s).get("n") for s in plan.tests), key
        if "nobest" in true:
            assert not rules_of(plan, "consistency") and not rules_of(plan, "spread")
        if "nodaily" in true:
            assert not rules_of(plan, "daily_loss")
        if "fixed" in true:
            assert all(plan.rule("max_loss", s)["mode"] == "static" for s in plan.tests)
        if "fee50" in true:
            assert min(s.fee for s in plan.program.sizes if s.fee is not None) < 50 and "fee100" in true
        if "keep90" in true:
            assert plan.split >= 90
        assert len(true & {"one", "two", "many", "instant"}) == 1, key


@pytest.mark.parametrize("typed, keys, words", [
    ("no time limit 50k", ("anytime",), ("50k",)),
    ("$50,000", (), ("50000",)),
    ("No consistency rules, 1-step", ("nobest", "one"), ()),
    ("static drawdown futures", ("fixed",), ("futures",)),
    ("firms that allow news trading", ("news",), ()),
    ("weekend holding allowed", ("weekend",), ()),
    ("FTMO", (), ("ftmo",)),
    ("   ", (), ()),
])
def test_what_is_typed_is_understood(typed, keys, words):
    asked = finder.asked(typed)
    assert set(asked.keywords) == set(keys) and asked.words == words


def test_words_find_firms_sizes_rules_and_countries():
    firms = lambda q: {key.split("/")[0] for key in finder.matches(finder.wanted(q))}
    assert firms("topstep") == {"topstep"}
    assert firms("zzzz") == set()
    sold = {p.firm.id for p in finder.plans() if p.program.size_of(D(50000))}
    assert firms("50k") == sold == firms("$50,000")
    assert "tradeify" in firms("bulgaria")
    held = finder.matches(finder.wanted("bots"))
    assert held and all(any("bot" in text.lower() for _, text in lines) for lines in held.values())  # the line that says so is shown
    assert all(not lines for lines in finder.matches(finder.wanted("ftmo")).values())  # the name itself needs no line


def test_a_figure_only_counts_beside_its_words():
    for lines in finder.matches(finder.wanted("news 2 minutes")).values():
        assert len(lines) == 1 and "2" in lines[0][1].replace(",", " ").split()


def test_choices_narrow_together_and_the_count_on_a_keyword_is_what_is_left():
    want = finder.wanted(market="futures", keys=["news"])
    held = finder.matches(want)
    assert held and all("futures" in PLANS[k].program.markets and "news" in finder.truths()[k] for k in held)
    left = finder.counts(want)
    for word in ("weekend", "one", "fee100", "nobest"):
        more = finder.matches(finder.wanted(market="futures", keys=["news", word]))
        assert left[word] == len({k.split("/")[0] for k in more}), word
    dear = finder.matches(finder.wanted(size="100000", budget="200"))
    assert dear and all(PLANS[k].program.size_of(D(100000)).fee <= 200 for k in dear)


def test_nonsense_in_the_address_is_left_out():
    want = finder.wanted("a" * 500, "moon", "1e9", "-5", ["news", "news", "nosuch"])
    assert len(want.q) == 80 and want.market == "" and want.size is None and want.budget is None and want.keys == ("news",)


@pytest.mark.parametrize("ranking", finder.RANKINGS, ids=lambda r: r.key)
def test_a_ranking_is_in_order_explains_itself_and_owns_up_to_gaps(ranking):
    rows = finder.ranked(ranking.key)
    assert len(rows) >= 10
    assert [place.order for _, place in rows] == sorted(place.order for _, place in rows)
    assert len(rows) + finder.left_out(ranking.key) == sum(p.firm.status == "open" for p in finder.plans())
    for plan, place in rows:
        assert place.figure and place.why.rstrip().endswith("."), plan.key
        assert "None" not in place.why and "E+" not in place.figure + place.why
    leaders = finder.leaders(ranking.key)
    assert len({p.firm.id for p, _ in leaders}) == len(leaders) == 3


def test_the_cheapest_is_the_lowest_printed_price_and_names_a_second_payment():
    rows = dict((p.key, place) for p, place in finder.ranked("cheap"))
    assert "/".join(["the5ers", "high-stakes"]) in rows
    lowest = min(s.fee for p in finder.plans() for s in p.program.sizes if s.fee is not None)
    first, place = finder.ranked("cheap")[0]
    assert first.fee[0] == lowest
    assert "activation fee" in rows["fortraders/pay-after-pass"].why  # $9 is only the first part
    assert all(p.key != "fortraders/pay-after-pass" for p, _ in finder.ranked("value"))
    assert rows["ftmo/futures-growth"].figure.endswith("a month")
    assert "activation" not in rows["ftmo/futures-growth"].why


def test_luck_follows_the_arithmetic_of_a_fair_game():
    """A fixed floor: room / (room + target), once per test. A simulated coin-flip walk agrees for a moving one."""
    import random
    fixed = next(p for p in finder.plans() if len(p.program.tests) == 1 and p.rule("max_loss").get("mode") == "static" and p.rule("target").get("amount"))
    aim, room = float(fixed.rule("target")["amount"]), float(fixed.rule("max_loss")["amount"])
    assert finder.luck(fixed) == pytest.approx(room / (room + aim))
    moving = next(p for p in finder.plans() if len(p.program.tests) == 1 and finder.luck(p)
                  and p.rule("max_loss").get("mode") == "live" and p.rule("max_loss").get("lock") is None)
    aim, room = float(moving.rule("target")["amount"]), float(moving.rule("max_loss")["amount"])
    step, dice, won = min(aim, room) / 25, random.Random(4), 0
    for _ in range(1500):
        level = top = 0.0
        while level < aim and level > top - room:
            level += step if dice.random() < 0.5 else -step
            top = max(top, level)
        won += level >= aim
    assert finder.luck(moving) == pytest.approx(won / 1500, abs=0.05)
    two = next(p for p in finder.plans() if len(p.program.tests) == 2 and finder.luck(p))
    assert finder.luck(two) < 1


def test_every_payout_sentence_is_read_or_left_open():
    pace = finder.payout_pace
    assert pace("You keep 80%. Every 14 days.") == 14 and pace("Every two weeks.") == 14 and pace("Every 7 days.") == 7
    assert pace("On demand first, then every 14 days.") == 0 and pace("Every day. At most $8,000 of profit per day.") == 0
    assert pace("Every week.") == 7 and pace("Every five business days.") == 5 and pace("The first after 28 days.") is None
    assert pace("Eight qualifying days between payouts.") is None and pace("") is None
    known = [p for p in finder.plans() if p.paid_every is not None]
    assert len(known) > 60 and all(0 <= p.paid_every <= 15 or p.paid_every <= 31 for p in known)


def test_the_most_realistic_test_changes_least():
    rows = finder.ranked("real")
    assert rows[0][1].figure == "Same rules"
    plan, place = next(row for row in rows if row[1].figure != "Same rules")
    assert place.why.startswith("Once funded, ") and rulebook.firm(plan.firm.id)


def test_a_chosen_size_is_ranked_by_its_own_figures():
    for plan, place in finder.ranked("cheap", D(100000)):
        assert place.size.size == D(100000) and place.figure.startswith(rulebook.usd(place.size.fee)), plan.key
