"""The firms' rules on file: complete, sourced, readable, and nothing filled in."""
from __future__ import annotations

import importlib.util
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import rulebook
from app.rulebook import CASUAL, KINDS, casual_rules, describe, facts, rules_for, usd

FIRMS = list(rulebook.firms().values())


def every_rule():
    for firm in FIRMS:
        for program in firm.programs:
            for stage in program.stages:
                for rule in stage.rules:
                    yield firm, program, stage, rule


def test_there_are_many_firms_and_every_one_is_named_once():
    names = [f.name for f in FIRMS] + [f.name for f in rulebook.listed()]
    assert len(FIRMS) >= 40
    assert len(set(names)) == len(names)


@pytest.mark.parametrize("firm", FIRMS, ids=lambda f: f.id)
def test_a_firm_is_complete(firm):
    assert re.fullmatch(r"[a-z0-9]+", firm.id)
    assert firm.site.startswith("https://") and firm.status in rulebook.STATUSES
    assert firm.markets and set(firm.markets) <= set(rulebook.MARKETS)
    assert firm.about and firm.programs and firm.sources
    for source in firm.sources.values():
        assert source.url.startswith("https://") and source.title
        assert date(2026, 12, 1) <= source.read <= date(2100, 1, 1)
    for program in firm.programs:
        assert program.sizes and program.stages
        ZoneInfo(program.clock["tz"])
        rulebook.parse_time(program.clock["start"])
        assert len({s.size for s in program.sizes}) == len(program.sizes)
        assert len({s.id for s in program.stages}) == len(program.stages)
        assert len({p.id for p in firm.programs}) == len(firm.programs)


def test_every_rule_is_known_sourced_and_readable():
    for firm, program, stage, rule in every_rule():
        where = f"{firm.id}/{program.id}/{stage.id}/{rule['k']}"
        assert rule["k"] in KINDS, where
        assert rule["src"] in firm.sources, where
        for value in rule.values():  # a list always lines up with the sizes
            assert not isinstance(value, list) or len(value) == len(program.sizes), where
    for firm in FIRMS:
        for program in firm.programs:
            for stage in program.stages:
                for size in program.sizes:
                    for rule in rules_for(firm, program, stage, size):
                        assert rule["text"] and "None" not in rule["text"], (firm.id, rule)
                        assert rule["url"] and rule["read"]


def test_an_amount_the_page_does_not_give_is_said_never_filled_in():
    firm = rulebook.firm("e8")
    program = firm.programs[0]
    rules = rules_for(firm, program, program.first, program.sizes[0])
    target = next(r for r in rules if r["k"] == "target")
    assert target["amount"] is None and target["unclear"]
    assert "do not print" in target["text"]
    assert facts(rules, program.sizes[0])["target"] == "Not printed"
    small = rulebook.firm("lucid").program("pro")
    kinds = lambda size: [r["k"] for r in rules_for(rulebook.firm("lucid"), small, small.first, size)]
    assert "daily_loss" not in kinds(small.size_of(25000))  # the page prints none for this size
    assert "daily_loss" in kinds(small.size_of(50000))


def test_every_account_has_a_floor_and_every_test_a_target():
    for firm in FIRMS:
        for program in firm.programs:
            for stage in program.stages:
                for size in program.sizes:
                    rules = {r["k"]: r for r in rules_for(firm, program, stage, size)}
                    assert "max_loss" in rules, (firm.id, program.id, stage.id, size.label)
                    if not stage.funded:
                        assert "target" in rules, (firm.id, program.id, stage.id, size.label)


def test_topstep_50k_reads_as_its_page_says():
    firm = rulebook.firm("topstep")
    program = firm.programs[0]
    size = program.size_near(Decimal(52000))
    texts = {r["k"]: r["text"] for r in rules_for(firm, program, program.first, size)}
    assert size.label == "$50K" and program.shape == "One step"
    assert texts["target"] == "Make $3,000 (6%)."
    assert texts["max_loss"].startswith("Never fall $2,000 (4%) below your best end-of-day balance.")
    assert "Chicago" in rulebook.clock_text(program.clock) and "15:10" in rulebook.clock_text(program.clock)


def test_a_plan_can_have_its_own_clock():
    firm = rulebook.firm("ftmo")
    assert firm.program("two-step").clock["tz"] == "Europe/Prague"
    assert firm.program("futures-pro").clock["tz"] == "America/New_York"
    assert firm.program("two-step").after("one").id == "two"
    assert firm.program("two-step").after("funded") is None


def test_casual_rules_have_the_same_shape_as_a_firms():
    preset = CASUAL["steady"]
    rules = casual_rules(Decimal(50000), Decimal(preset["target"]), Decimal(preset["max_loss"]),
                         Decimal(preset["daily_loss"]), preset["min_days"], None)
    by = {r["k"]: r for r in rules}
    assert by["target"]["amount"] == "3000" and by["max_loss"]["mode"] == "static"
    assert by["daily_loss"]["effect"] == "pause"  # a bad day is not the end
    assert "consistency" not in by
    assert all(r["text"] and r["name"] for r in rules)


def test_money_words():
    assert usd(3000) == "$3,000" and usd("66.666") == "$66.67" and usd(-250) == "−$250"
    assert rulebook.short_usd(2500) == "$2.5K" and rulebook.short_usd(1000000) == "$1M"
    assert describe({"k": "hold_time", "n": 60}, Decimal(1)) == "Hold each trade for at least a minute."


def test_the_news_dates_come_out_in_the_charts_own_time():
    found = rulebook.releases_between(datetime(2026, 12, 4), datetime(2026, 12, 5), "Europe/Sofia")
    assert (datetime(2026, 12, 4, 15, 30), "US jobs report") in found  # 08:30 in New York
    assert len(rulebook.releases()[0]) > 80


def test_the_checker_notices_a_figure_that_went_away():
    path = Path(__file__).resolve().parent.parent / "scripts" / "firms.py"
    spec = importlib.util.spec_from_file_location("firms_script", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    text = script.page_text("<p>Target&nbsp;$3,000</p><style>.x{width:99px}</style><b>15 minis</b>")
    assert script.missing(text, ("3,000", "15")) == []
    assert script.missing(text, ("2,000", "5", "99")) == ["2,000", "5", "99"]
