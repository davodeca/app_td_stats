"""Seed the battle, season, ruleset and the two players. Safe to run twice.

    venv\\Scripts\\python.exe -m app.seed
    venv\\Scripts\\python.exe -m app.seed --player2 "Sam" --equity 100000

Both players start with the same equity. Names, colours, battle and season all
live in the database; rerun with different arguments to rename.
"""
from __future__ import annotations

import argparse
import os
from decimal import Decimal

from sqlalchemy import select

from .db import new_session
from .models import Battle, Participant, Player, Ruleset, Season
from .services import monday_of, today


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed TradeBattle with its two players.")
    parser.add_argument("--player1", default=os.getenv("SEED_PLAYER_1", "David"))
    parser.add_argument("--player2", default=os.getenv("SEED_PLAYER_2", "Player 2"))
    parser.add_argument("--equity", default=os.getenv("SEED_START_EQUITY", "100000"))
    parser.add_argument("--battle", default=os.getenv("SEED_BATTLE", "TradeBattle"))
    parser.add_argument("--season", default=os.getenv("SEED_SEASON", "Season 1"))
    parser.add_argument("--if-empty", action="store_true",
                        help="do nothing when a battle already exists (used at server start)")
    args = parser.parse_args()
    equity = Decimal(args.equity)

    with new_session() as db:
        battle = db.scalar(select(Battle).order_by(Battle.id))
        if battle is not None and args.if_empty:
            print("already seeded; nothing changed")
            return
        if battle is None:
            battle = Battle(name=args.battle)
            ruleset = Ruleset(
                name="Weekly return",
                instrument_universe="Anything tradable on TradingView paper trading.",
                scoring_rule="Highest weekly return_pct wins the week. Season table is cumulative return.",
                notes="Paper trading only.",
            )
            db.add_all([battle, ruleset])
            db.flush()
            db.add(Season(battle_id=battle.id, name=args.season, ruleset_id=ruleset.id, started_on=monday_of(today())))
            created = True
        else:
            battle.name = args.battle
            season = db.scalar(select(Season).where(Season.battle_id == battle.id).order_by(Season.id.desc()))
            if season is not None:
                season.name = args.season
            created = False

        players = list(db.scalars(
            select(Player).join(Participant, Participant.player_id == Player.id)
            .where(Participant.battle_id == battle.id).order_by(Player.id)
        ))
        wanted = [(args.player1, "p1"), (args.player2, "p2")]
        for index, (name, token) in enumerate(wanted):
            if index < len(players):
                players[index].name, players[index].accent_color = name, token
            else:
                player = Player(name=name, accent_color=token, start_equity=equity)
                db.add(player)
                db.flush()
                db.add(Participant(battle_id=battle.id, player_id=player.id))
        db.commit()
        print(f"{'created' if created else 'updated'}: battle '{args.battle}', season '{args.season}', "
              f"players {args.player1} and {args.player2}, start equity {equity}")


if __name__ == "__main__":
    main()
