"""The admin's rules that need no database: names, and what a backup leaves out."""
from __future__ import annotations

from datetime import date, datetime, timezone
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
