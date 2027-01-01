"""Scoring. All arithmetic lives here, in Python, on Decimals.

Per-trade statistics are computed from fill rows alone (anything with the
attributes symbol, side, qty, fill_price, commission, pnl, closing_time), so a
future data source can insert rows into `trades` without touching this module.
Weekly return needs each player's end-of-week equity, which is passed in.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable, Hashable, Mapping, Optional, Sequence

from .instruments import bare, point_value

HUNDRED = Decimal(100)
ZERO = Decimal(0)
# Marks a fill can carry (Trade.flags). Its time is not printed anywhere, so it stands at the time of
# its close; and it closed a position whose opening is not among the player's saved orders.
TIME_UNKNOWN = "time_unknown"
OPENED_EARLIER = "opened_earlier"
PNL_STATS = ("win_rate", "avg_win", "avg_loss", "biggest_win", "biggest_loss")


# ---------------------------------------------------------------------------
# Weekly return and the equity chain
# ---------------------------------------------------------------------------

def return_pct(start_equity: Decimal, end_equity: Decimal) -> Decimal:
    if start_equity == 0:
        raise ValueError("start equity is zero; a percentage return is undefined")
    return (end_equity - start_equity) / start_equity * HUNDRED


@dataclass(frozen=True)
class WeekReturn:
    start_equity: Decimal
    end_equity: Optional[Decimal]
    return_pct: Optional[Decimal]
    # P&L of trades that do not count that week (app/voting.py): in the equity, not in the return.
    aside: Decimal = ZERO
    void: bool = False  # the admin said this week does not count: the equity moves on, the return is not scored
    points: Decimal = ZERO  # percentage points the admin added to the return, or took from it

    @property
    def change(self) -> Optional[Decimal]:
        """What the week's return is made of: the change in equity without the trades that do not count."""
        return None if self.end_equity is None else self.end_equity - self.start_equity - self.aside


def equity_chain(
    start_equity: Decimal, end_equities: Sequence[Optional[Decimal]], asides: Optional[Sequence[Decimal]] = None,
    void: Optional[Sequence[bool]] = None, points: Optional[Sequence[Decimal]] = None,
) -> list[WeekReturn]:
    """One entry per week, in order. None marks a week with no confirmed submission.

    start_of_week_equity is the previous confirmed end_equity, or the player's
    start_equity before their first submission. A skipped week does not reset it.
    `asides` is, per week, the P&L of trades that do not count: it stays in the
    account (the next week starts from the real equity) but not in the return. A `void`
    week has no return at all; the next one starts from the equity it ended with. `points`
    move a week's return without touching the account.
    """
    chain, current = [], start_equity
    for index, end in enumerate(end_equities):
        aside = Decimal(asides[index]) if asides else ZERO
        if end is None:
            chain.append(WeekReturn(current, None, None, void=bool(void and void[index])))
        elif void and void[index]:
            chain.append(WeekReturn(current, end, None, void=True))
            current = end
        else:
            extra = Decimal(points[index]) if points else ZERO
            chain.append(WeekReturn(current, end, return_pct(current, end - aside) + extra, aside, points=extra))
            current = end
    return chain


def compounded(chain: Sequence[WeekReturn]) -> Optional[Decimal]:
    """The weekly returns of a chain multiplied out.

    When every trade counts that is the latest confirmed equity against the starting equity,
    and it is worked out that way. It is deliberately not the sum of the weekly percentages,
    which would overstate a volatile season.
    """
    known = [week for week in chain if week.end_equity is not None]
    if not any(not week.void for week in known):
        return None
    if not any(week.aside or week.void or week.points for week in known):
        return return_pct(chain[0].start_equity, known[-1].end_equity)
    factor = Decimal(1)
    for week in known:
        factor *= 1 + (week.return_pct or ZERO) / HUNDRED
    return (factor - 1) * HUNDRED


def cumulative_return_pct(start_equity: Decimal, end_equities: Sequence[Optional[Decimal]]) -> Optional[Decimal]:
    """Compounded season return when every trade counts."""
    return compounded(equity_chain(start_equity, end_equities))


def week_winner(returns: Mapping[Hashable, Optional[Decimal]]) -> Optional[Hashable]:
    """The participant with the strictly highest return, once everyone has one."""
    if len(returns) < 2 or any(value is None for value in returns.values()):
        return None
    return best_of(returns)


def best_of(returns: Mapping[Hashable, Decimal]) -> Optional[Hashable]:
    """Whoever has the highest return, if only one does."""
    best = max(returns.values(), default=None)
    leaders = [who for who, value in returns.items() if value == best]
    return leaders[0] if len(leaders) == 1 else None


@dataclass(frozen=True)
class Decisions:
    """What the admin decided about the results, per week (app/control.py). Empty: the returns decide alone."""
    named: Mapping[int, Optional[Hashable]] = field(default_factory=dict)  # week -> who won it by the admin's word; None: nobody
    points: Mapping[Hashable, Sequence[Decimal]] = field(default_factory=dict)  # participant -> points per week
    short: frozenset = frozenset()  # (participant, week): did not do what a win takes, so cannot win it
    without: frozenset = frozenset()  # weeks that go to the best of those who sent, once nothing more can come in
    by_wins: bool = False  # the season table goes by weeks won instead of the total return


@dataclass
class PlayerSeason:
    chain: list[WeekReturn]
    outcomes: list[Optional[str]]  # per week: "won" | "lost" | "draw" | None (no data)
    weeks_won: int
    streak: int
    cumulative_return_pct: Optional[Decimal]


@dataclass
class SeasonSummary:
    winners: list[Optional[Hashable]]  # per week
    decided: list[bool]  # per week: every participant has a confirmed figure
    players: dict[Hashable, PlayerSeason]
    ranking: list[Hashable]
    final: list[bool] = field(default_factory=list)  # per week: over, and won, drawn or named


def season_summary(
    start_equity: Mapping[Hashable, Decimal],
    end_equities: Mapping[Hashable, Sequence[Optional[Decimal]]],
    plays: Optional[Mapping[Hashable, Sequence[bool]]] = None,
    closed: Optional[Sequence[bool]] = None,
    asides: Optional[Mapping[Hashable, Sequence[Decimal]]] = None,
    void: Optional[Sequence[bool]] = None,
    decisions: Decisions = Decisions(),
) -> SeasonSummary:
    """Season table for any number of participants. Weeks are positional.

    `plays` says, per participant and week, whether they take part that week (a
    player who joins mid-season, or leaves). A week is decided once everyone who
    takes part has a figure; the others neither win, lose nor hold it up. With `closed`
    (per week), a week still open has a leader but no win or loss yet: equity comes in
    every day, so its figures are only "so far" until it closes. `asides` and `void`: see equity_chain; a void week is
    never decided, so nobody wins it. `decided` always means that everyone has a figure; a week the
    admin named a winner for, or one that goes to the best of those who sent, is won without it.
    """
    ids = list(start_equity)
    chains = {pid: equity_chain(start_equity[pid], end_equities[pid], (asides or {}).get(pid), void, decisions.points.get(pid))
              for pid in ids}
    n_weeks = max((len(c) for c in chains.values()), default=0)
    winners: list[Optional[Hashable]] = []
    decided: list[bool] = []
    final: list[bool] = []
    outcomes: dict[Hashable, list[Optional[str]]] = {pid: [] for pid in ids}
    for index in range(n_weeks):
        playing = [pid for pid in ids if plays is None or plays[pid][index]]
        returns = {pid: chains[pid][index].return_pct for pid in playing}
        is_decided = len(playing) >= 2 and all(value is not None for value in returns.values())
        over = closed is None or closed[index]
        named = over and index in decisions.named and not (void and void[index])
        partly = over and not is_decided and len(playing) >= 2 and index in decisions.without and any(value is not None for value in returns.values())
        is_final = named or partly or (is_decided and over)
        if named:
            winner = decisions.named[index]
        elif partly or (is_decided and over):
            winner = best_of({pid: value for pid, value in returns.items() if value is not None and (pid, index) not in decisions.short})
        else:
            winner = week_winner(returns)
        winners.append(winner)
        decided.append(is_decided)
        final.append(is_final)
        for pid in ids:
            if not is_final or pid not in returns:
                outcomes[pid].append(None)
            elif winner is None:
                outcomes[pid].append("draw")
            else:
                outcomes[pid].append("won" if winner == pid else "lost")

    players = {}
    for pid in ids:
        streak = 0
        for outcome in reversed(outcomes[pid]):
            if outcome is None:
                continue  # a week with no data neither extends nor breaks a streak
            if outcome != "won":
                break
            streak += 1
        players[pid] = PlayerSeason(
            chain=chains[pid],
            outcomes=outcomes[pid],
            weeks_won=outcomes[pid].count("won"),
            streak=streak,
            cumulative_return_pct=compounded(chains[pid]),
        )

    def rank_key(pid: Hashable):
        cumulative = players[pid].cumulative_return_pct
        by_return = (cumulative is None, -(cumulative or ZERO))
        return (-players[pid].weeks_won, *by_return) if decisions.by_wins else (*by_return, -players[pid].weeks_won)

    return SeasonSummary(winners, decided, players, sorted(ids, key=rank_key), final)


# ---------------------------------------------------------------------------
# FIFO pairing of fills
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Closure:
    """What one fill closed, matched first-in first-out against earlier fills."""
    closed_qty: Decimal
    entry_price: Decimal  # quantity-weighted average of the lots it closed
    direction: int  # +1 closed a long, -1 closed a short
    gross: Decimal  # sum over lots of (exit - entry) * qty * direction * point value


def marked(fill: Any, mark: str) -> bool:
    return mark in (getattr(fill, "flags", None) or ())


def pair_fifo(fills: Sequence[Any]) -> dict[int, Closure]:
    """Pair fills per symbol, FIFO. Returns closures keyed by position in `fills`.

    A fill opposite to the open position closes the oldest lots first; whatever
    is left over opens a new position in its own direction.
    """
    order = sorted(range(len(fills)), key=lambda i: (fills[i].closing_time, i))
    books: dict[str, deque] = defaultdict(deque)
    closures: dict[int, Closure] = {}
    for index in order:
        fill = fills[index]
        sign = 1 if fill.side == "buy" else -1
        price, remaining = Decimal(fill.fill_price), Decimal(fill.qty)
        per_point = point_value(fill.symbol)  # a futures contract moves the account by its point value
        book = books[bare(fill.symbol)]  # MNQH2027 closes what CME_MINI:MNQH2027 opened
        closed = cost = gross = ZERO
        direction = 0
        while remaining > 0 and book and book[0][0] == -sign:
            lot = book[0]  # [direction, qty, price]
            take = min(remaining, lot[1])
            direction = lot[0]
            gross += (price - lot[2]) * take * direction * per_point
            cost += lot[2] * take
            closed += take
            remaining -= take
            lot[1] -= take
            if lot[1] == 0:
                book.popleft()
        if closed > 0:
            closures[index] = Closure(closed, cost / closed, direction, gross)
        if remaining > 0 and not marked(fill, OPENED_EARLIER):  # such a fill closed something unseen: it opens nothing
            book.append([sign, remaining, price])
    return closures


def realised_pnl(fill: Any, closure: Optional[Closure]) -> Optional[Decimal]:
    """What one fill realised: the capture's P&L column when it had one, otherwise
    the FIFO gross less that fill's commission. None for a fill that closed nothing."""
    if fill.pnl is not None:
        return Decimal(fill.pnl)
    if closure is not None:
        return closure.gross - Decimal(fill.commission or 0)
    return None


def open_positions(fills: Sequence[Any]) -> dict[str, Decimal]:
    """Net signed quantity still open per symbol after all fills."""
    net: dict[str, Decimal] = defaultdict(lambda: ZERO)
    shown: dict[str, str] = {}
    for fill in fills:
        if marked(fill, OPENED_EARLIER):
            continue
        key = bare(fill.symbol)
        shown.setdefault(key, fill.symbol)
        net[key] += Decimal(fill.qty) * (1 if fill.side == "buy" else -1)
    return {shown[key]: qty for key, qty in net.items() if qty != 0}


# ---------------------------------------------------------------------------
# Per-trade statistics for one player's week
# ---------------------------------------------------------------------------

@dataclass
class WeekStats:
    trade_count: int = 0  # filled orders in the week
    closed_count: int = 0  # of those, how many closed a position
    win_rate: Optional[Decimal] = None  # percent of closed trades with P&L > 0
    avg_win: Optional[Decimal] = None
    avg_loss: Optional[Decimal] = None
    biggest_win: Optional[Decimal] = None
    biggest_loss: Optional[Decimal] = None
    total_commission: Decimal = ZERO
    most_traded_symbol: Optional[str] = None
    closed_pnl: Decimal = ZERO  # sum of realised P&L over closing fills
    opening_commission: Decimal = ZERO  # commission on fills that closed nothing
    partial: dict[str, str] = field(default_factory=dict)  # stat -> why it is incomplete
    trade_pnl: dict[int, Decimal] = field(default_factory=dict)  # position in `fills` -> realised P&L
    closures: dict[int, Closure] = field(default_factory=dict)
    aside_count: int = 0  # filled orders in the week that do not count
    aside_pnl: Decimal = ZERO  # what they realised, less the commission on those that closed nothing


def week_stats(
    fills: Sequence[Any],
    week_start: date,
    week_end: date,
    reconciled: Optional[bool] = None,
    counts: Optional[Callable[[Any], bool]] = None,
) -> WeekStats:
    """Statistics for the fills inside [week_start, week_end], or for those that count
    (`counts`, app/voting.py). Pairing always sees every fill: a trade that does not count
    still opened or closed something.

    `fills` should hold the player's fills up to the end of the week, including
    earlier weeks: a position opened last week and closed this week needs last
    week's entry for the FIFO match.
    P&L per closing fill is the P&L column when the capture had one, otherwise
    FIFO gross minus that fill's commission. A stat that cannot be trusted is
    listed in `partial` with the reason instead of being shown as if exact.
    """
    stats = WeekStats()
    stats.closures = pair_fifo(fills)
    in_week = [
        i for i, f in enumerate(fills) if week_start <= f.closing_time.date() <= week_end
    ]
    for i in [i for i in in_week if counts is not None and not counts(fills[i])]:
        in_week.remove(i)
        pnl = realised_pnl(fills[i], stats.closures.get(i))
        stats.aside_count += 1
        stats.aside_pnl += pnl if pnl is not None else -Decimal(fills[i].commission or 0)
        if pnl is not None:
            stats.trade_pnl[i] = pnl
    stats.trade_count = len(in_week)
    if not in_week:
        return stats

    missing_commission = 0
    mismatched = 0
    results: list[Decimal] = []
    for i in in_week:
        fill = fills[i]
        commission = fill.commission
        if commission is None:
            missing_commission += 1
            commission = ZERO
        commission = Decimal(commission)
        stats.total_commission += commission
        pnl = realised_pnl(fill, stats.closures.get(i))
        if pnl is None:
            stats.opening_commission += commission
        if pnl is not None:
            stats.trade_pnl[i] = pnl
            results.append(pnl)
        if "pnl_mismatch" in (getattr(fill, "flags", None) or ()):
            mismatched += 1

    symbols = Counter(fills[i].symbol for i in in_week)
    top = max(symbols.values())
    stats.most_traded_symbol = sorted(s for s, n in symbols.items() if n == top)[0]

    stats.closed_count = len(results)
    stats.closed_pnl = sum(results, ZERO)
    wins = [p for p in results if p > 0]
    losses = [p for p in results if p < 0]
    if results:
        stats.win_rate = Decimal(len(wins)) / Decimal(len(results)) * HUNDRED
    if wins:
        stats.avg_win = sum(wins, ZERO) / len(wins)
        stats.biggest_win = max(wins)
    if losses:
        stats.avg_loss = sum(losses, ZERO) / len(losses)
        stats.biggest_loss = min(losses)

    if missing_commission:
        reason = (
            f"The commission column was not visible for {missing_commission} of "
            f"{len(in_week)} trades; those are counted as 0."
        )
        stats.partial["total_commission"] = reason
    pnl_reason = None
    if reconciled is False:
        pnl_reason = (
            "This week did not reconcile with the equity change, so a trade may be "
            "missing or misread."
        )
    elif mismatched:
        pnl_reason = (
            f"{mismatched} trade(s) have a P&L column that does not match the arithmetic."
        )
    elif missing_commission and results:
        pnl_reason = "Commission was not visible for some trades, so P&L ignores it there."
    if pnl_reason:
        for name in PNL_STATS:
            stats.partial[name] = pnl_reason
    return stats
