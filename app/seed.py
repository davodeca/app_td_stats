"""Create the battle, season, ruleset and the two players; later, rename them.

    python -m app.seed                          create if empty, otherwise apply SEED_* names
    python -m app.seed --player2 "Sam"          rename the second player
    python -m app.seed --battle "Us vs Them"    rename the battle

Values come from the command line first, then from the SEED_* environment
variables, then (only when creating) from the defaults below. On an existing
database only what was given explicitly is changed, and nothing is ever deleted.
The server runs this at every start, so changing SEED_PLAYER_2 in the host's
settings and restarting renames the player.

Both players start with the same equity. Start equity is set once, at
creation: changing it later would silently rewrite every past result.
"""
from __future__ import annotations

import argparse
import os
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import select

from .db import new_session
from .models import Battle, Participant, Player, Ruleset, Season
from .services import monday_of, today

DEFAULTS = {"player1": "David", "player2": "Player 2", "equity": "100000", "battle": "TradeBattle", "season": "Season 1"}
ENV = {"player1": "SEED_PLAYER_1", "player2": "SEED_PLAYER_2", "equity": "SEED_START_EQUITY",
       "battle": "SEED_BATTLE", "season": "SEED_SEASON"}


def given(args: argparse.Namespace, name: str) -> Optional[str]:
    """The explicitly provided value for a setting, or None. Blank counts as not provided."""
    value = getattr(args, name)
    if value is None:
        value = os.getenv(ENV[name], "")
    return value.strip() or None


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
            for name, token in ((values["player1"], "p1"), (values["player2"], "p2")):
                player = Player(name=name, accent_color=token, start_equity=equity)
                db.add(player)
                db.flush()
                db.add(Participant(battle_id=battle.id, player_id=player.id))
            db.commit()
            print(f"created: battle '{values['battle']}', season '{values['season']}', "
                  f"players {values['player1']} and {values['player2']}, start equity {equity}")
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
        for player, key in zip(players, ("player1", "player2")):
            if explicit[key] and player.name != explicit[key]:
                changed.append(f"{player.name} -> {explicit[key]}")
                player.name = explicit[key]
        db.commit()
        names = " and ".join(player.name for player in players)
        print(f"{'updated: ' + ', '.join(changed) if changed else 'already set up; nothing changed'} "
              f"(battle '{battle.name}', players {names})")


if __name__ == "__main__":
    main()
