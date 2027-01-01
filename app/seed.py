"""Create the battle, season, ruleset and the admin player; later, rename them and
apply the admin's passcode.

    python -m app.seed                          create if empty, otherwise apply the admin passcode
    python -m app.seed --player2 "Sam"          also create (or rename) a second player
    python -m app.seed --battle "Us vs Them"    rename the battle

Values come from the command line first, then from the SEED_* environment
variables, then (only when creating) from the defaults below. On an existing
database only what was given explicitly is changed, and nothing is ever deleted.
Player names from SEED_PLAYER_* apply only when the database is created: after
that the admin page names players, and a restart must not undo it. The server
runs this at every start.

The first player runs the battle (the admin). Everyone else is added on the admin
page, which hands out their passcodes; SEED_PLAYER_2 is only for local scripts.
ADMIN_PASSCODE, when set, becomes the admin's passcode at every start: changing it
and restarting is how the admin gets back in (it signs the admin's devices out).

Every player starts with the same equity. Start equity is set once, at creation:
changing it later would silently rewrite every past result.
"""
from __future__ import annotations

import argparse
import os
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import select

from . import auth, films, launch
from .config import get_settings
from .db import new_session
from .models import Battle, Participant, Player, Ruleset, Season
from .services import monday_of, now, today

DEFAULTS = {"player1": "David", "player2": "", "equity": "100000", "battle": "TradeBattle", "season": "Season 1"}
ENV = {"player1": "SEED_PLAYER_1", "player2": "SEED_PLAYER_2", "equity": "SEED_START_EQUITY",
       "battle": "SEED_BATTLE", "season": "SEED_SEASON"}


def given(args: argparse.Namespace, name: str) -> Optional[str]:
    """The explicitly provided value for a setting, or None. Blank counts as not provided."""
    value = getattr(args, name)
    if value is None:
        value = os.getenv(ENV[name], "")
    return value.strip() or None


def apply_admin_passcode(db, players: list[Player]) -> str:
    """Make sure one player is the admin and holds ADMIN_PASSCODE. Returns what was done."""
    if not players:
        return ""
    admin = next((p for p in players if p.is_admin), None)
    note = []
    if admin is None:
        admin = players[0]
        admin.is_admin = True
        note.append(f"{admin.name} is the admin")
    code = get_settings().admin_passcode
    if not code:
        if admin.passcode_hash is None:
            note.append("ADMIN_PASSCODE is not set, so nobody can sign in yet")
        return "; ".join(note)
    if len(auth.normalise(code)) < auth.MIN_LENGTH:
        note.append(f"ADMIN_PASSCODE is shorter than {auth.MIN_LENGTH} characters and was not applied")
    elif not auth.verify_passcode(code, admin.passcode_hash):
        auth.set_passcode(db, admin, code)
        note.append(f"{admin.name}'s passcode set from ADMIN_PASSCODE")
    return "; ".join(note)


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or rename TradeBattle's battle, season and players.")
    for name in DEFAULTS:
        parser.add_argument(f"--{name}", default=None)
    args = parser.parse_args()
    explicit = {name: given(args, name) for name in DEFAULTS}

    with new_session() as db:
        battle = db.scalar(select(Battle).order_by(Battle.id))
        if battle is None:
            values = {name: explicit[name] or DEFAULTS[name] for name in DEFAULTS}
            try:
                equity = Decimal(values["equity"].replace(",", ""))
            except InvalidOperation:
                raise SystemExit(f"Start equity '{values['equity']}' is not a number.") from None
            if equity <= 0:
                raise SystemExit("Start equity must be greater than 0.")
            battle = Battle(name=values["battle"])
            ruleset = Ruleset(
                name="Weekly return",
                instrument_universe="Anything tradable on TradingView paper trading.",
                scoring_rule="Highest weekly return_pct wins the week. Season table is cumulative return.",
                notes="Paper trading only.",
            )
            db.add_all([battle, ruleset])
            db.flush()
            db.add(Season(battle_id=battle.id, name=values["season"], ruleset_id=ruleset.id,
                          started_on=monday_of(today())))
            names = [values["player1"]] + ([values["player2"]] if values["player2"] else [])
            players = []
            for name, token in zip(names, ("p1", "p2")):
                player = Player(name=name, accent_color=token, start_equity=equity, is_admin=not players)
                db.add(player)
                db.flush()
                db.add(Participant(battle_id=battle.id, player_id=player.id))
                players.append(player)
            note = apply_admin_passcode(db, players)
            db.commit()
            films.install(db, now())
            launch.mark(db)
            print(f"created: battle '{values['battle']}', season '{values['season']}', "
                  f"players {' and '.join(names)}, start equity {equity}")
            if note:
                print(f"sign-in: {note}")
            return

        changed = []
        if explicit["battle"] and battle.name != explicit["battle"]:
            battle.name = explicit["battle"]
            changed.append(f"battle -> {battle.name}")
        season = db.scalar(select(Season).where(Season.battle_id == battle.id).order_by(Season.id.desc()))
        if season is not None and explicit["season"] and season.name != explicit["season"]:
            season.name = explicit["season"]
            changed.append(f"season -> {season.name}")
        players = list(db.scalars(
            select(Player).join(Participant, Participant.player_id == Player.id)
            .where(Participant.battle_id == battle.id).order_by(Player.id)
        ))
        typed = {key: (getattr(args, key) or "").strip() for key in ("player1", "player2")}  # command line only
        for player, key in zip(players, ("player1", "player2")):
            if typed[key] and player.name != typed[key]:
                changed.append(f"{player.name} -> {typed[key]}")
                player.name = typed[key]
        if len(players) == 1 and typed["player2"]:  # a second player for local scripts
            second = Player(name=typed["player2"], accent_color="p2", start_equity=players[0].start_equity)
            db.add(second)
            db.flush()
            db.add(Participant(battle_id=battle.id, player_id=second.id))
            players.append(second)
            changed.append(f"added {second.name}")
        note = apply_admin_passcode(db, players)
        db.commit()
        if new := films.install(db, now()):
            changed.append("films added: " + ", ".join(new))
        changed += launch.begin(db, now())
        names = ", ".join(player.name for player in players)
        print(f"{'updated: ' + ', '.join(changed) if changed else 'already set up; nothing changed'} "
              f"(battle '{battle.name}', players {names})")
        if note:
            print(f"sign-in: {note}")


if __name__ == "__main__":
    main()
