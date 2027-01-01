"""What happens once when a new generation of the app arrives, at its first start (app/seed.py).

The second one begins with a clean start: the finished weeks leave every page and stay in the
database (control.put_away, which the admin can turn back), the season gets the next number, and
the film about it waits for the admin to start it. A new install has nothing to put away.
"""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy.orm import Session

from . import control, films, options, services

GENERATION = 2


def begin(db: Session, now: datetime) -> list[str]:
    """Returns what was done, in words, or nothing when this generation began before."""
    if options.read(db, "launch")["generation"] >= GENERATION:
        return []
    options.write(db, "launch", {"generation": GENERATION})  # committed with the first change below
    done = []
    ctx = services.load_context(db)
    if ctx is not None and ctx.current.week_start > ctx.first:
        count = len([w for w in ctx.weeks if w.week_start < ctx.current.week_start])
        control.put_away(db, None, ctx.current.week_start, count)
        done.append(f"{count} finished week{'' if count == 1 else 's'} kept, not shown")
        if numbered := re.fullmatch(r"(.*?)(\d{1,3})", ctx.season.name):
            before, ctx.season.name = ctx.season.name, f"{numbered[1]}{int(numbered[2]) + 1}"
            options.log(db, None, "app", f"{before} is over. {ctx.season.name} began", {"season": before}, {"season": ctx.season.name})
            done.append(f"{ctx.season.name} began")
    if title := films.bring(db, now):
        done.append(f"the film {title} waits for the admin")
    db.commit()
    return done


def mark(db: Session) -> None:
    """A new install is of this generation from its first day."""
    options.write(db, "launch", {"generation": GENERATION})
    db.commit()
