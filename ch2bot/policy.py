"""Item buying/upgrading policy for Clicker Heroes 2.

Two phases:

1. Opening (OPENING = "script", the default): a fixed cold-start script while
   3 or fewer items are owned.
       0 items: buy the first item (the weapon) as soon as possible
       1 item:  level item 0 one level at a time to 10, then buy
       2 items: item 0 -> 20, item 1 -> 10, item 0 -> 30, then buy
       3 items: item 0 -> 40, item 1 -> 20, item 2 -> 10, item 0 -> 50
   (OPENING = "greedy" skips the script and runs greedy from the start.)

2. Greedy, for the rest of the game: the candidates are the next x10 chunk of
   each of the GREEDY_WINDOW (5) most recent items, skipping items already at
   ITEM_CAP (120). Once the newest item reaches BUY_AT (20; SET_END_BUY_AT for
   the 8th of a set), "buy the next item" joins the list at the catalog price.
   The cheapest candidate wins; if it isn't affordable yet, the bot saves for
   it. Newer items cost more per level, so taking the cheapest chunk naturally
   keeps older items ahead of newer ones: the staircase comes from the cost
   curves instead of fixed offsets.

All upgrades are chunks to the next multiple of STEP (10), except the opening's
one-level-at-a-time phase.

Huge Click Discount (gold path): the adapter passes prices already halved and
sets State.discount_active. While the discount isn't running, any Buy or
Upgrade becomes a Wait, so gold is only spent at half price.

This module is pure: it maps a State to an Action and never touches the game.
ch2bot/game.py feeds it live state; ch2bot/sim.py feeds it a toy economy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union

ITEMS_PER_SET = 8
STEP = 10  # upgrades are chunks to the next multiple of this
BUY_AT = 20  # "buy next item" becomes a candidate once the newest is here
SET_END_BUY_AT = 50  # ...or here, when the newest is the 8th of its set
GREEDY_WINDOW = 5  # how many of the most recent items greedy levels
ITEM_CAP = 110  # an item at this level drops out of the candidates

# Cold-start script: for each number of items owned, ordered steps of
# (item index by age, 0 = oldest; target level). The first unmet step is
# done next. When every step is met, buy the next item, except at 3 items,
# where greedy takes over.
COLD_START: dict[int, list[tuple[int, int]]] = {
    1: [(0, 10)],
    2: [(0, 20), (1, 10), (0, 30)],
    3: [(0, 40), (1, 20), (2, 10), (0, 50)],
}
SINGLE_LEVEL_ITEMS = 1  # with this many items owned, level one level at a time

OPENING = "script"  # "script" (cold start) or "greedy" (no script)


# ---- state and actions -------------------------------------------------


@dataclass
class Item:
    id: int  # unique id the adapter can use to upgrade it
    set_index: int  # which set it belongs to
    slot: int  # 1..8 within its set
    level: int
    chunk_cost: float  # total cost to reach next_stop(level)
    level_cost: float | None = None  # cost of one level (only needed in cold start)
    rank: int | None = None  # global purchase order, 1 = first item bought


@dataclass
class State:
    gold: float
    items: list[Item]  # oldest first
    next_item_cost: float | None  # None if there's nothing left to buy
    # None: no discount to wait for. False/True: the Huge Click Discount buff
    # is owned and is off/on; spending waits for it to be on.
    discount_active: bool | None = None


@dataclass(frozen=True)
class Buy:
    pass


@dataclass(frozen=True)
class Upgrade:
    item_id: int
    to_level: int


@dataclass(frozen=True)
class Wait:
    reason: str
    needed: float | None = None  # gold needed for the action we're saving for
    item_id: int | None = None  # item being saved for, if it's an upgrade
    to_level: int | None = None  # level that upgrade would reach


Action = Union[Buy, Upgrade, Wait]


def next_stop(level: int) -> int:
    """Next multiple of STEP strictly above level (1 -> 10, 10 -> 20, 17 -> 20)."""
    return (level // STEP + 1) * STEP


def recent(items: list[Item]) -> list[Item]:
    """The items greedy considers: the GREEDY_WINDOW most recent, oldest first."""
    return items[-GREEDY_WINDOW:]


# ---- policy ------------------------------------------------------------


def buy_or_wait(s: State) -> Action:
    if s.next_item_cost is None:
        return Wait("no items left to buy")
    if s.gold >= s.next_item_cost:
        return Buy()
    return Wait("saving for next item", s.next_item_cost)


def cold_start(s: State) -> Action | None:
    """The scripted opening. Returns None once it's done and greedy should
    decide."""
    n = len(s.items)
    if n == 0:
        return buy_or_wait(s)
    steps = COLD_START.get(n)
    if steps is None:
        return None

    for idx, target in steps:
        it = s.items[idx]
        if it.level >= target:
            continue
        if n <= SINGLE_LEVEL_ITEMS:
            to = it.level + 1
            cost = it.level_cost if it.level_cost is not None else it.chunk_cost
        else:
            to, cost = min(next_stop(it.level), target), it.chunk_cost
        if s.gold >= cost:
            return Upgrade(it.id, to)
        return Wait(f"cold start: saving for item {it.id} -> L{to}", cost, it.id, to)

    if n < max(COLD_START):
        return buy_or_wait(s)
    return None  # script finished: hand over to greedy


def greedy(s: State) -> Action:
    """Cheapest next step: the next x10 chunk of the most recent items
    (skipping any at ITEM_CAP), plus buying the next item once the newest is
    at its buy threshold."""
    if not s.items:
        return buy_or_wait(s)

    options: list[tuple[float, Action, Item | None]] = [
        (it.chunk_cost, Upgrade(it.id, min(next_stop(it.level), ITEM_CAP)), it)
        for it in recent(s.items)
        if it.level < ITEM_CAP
    ]
    newest = s.items[-1]
    buy_at = SET_END_BUY_AT if newest.slot == ITEMS_PER_SET else BUY_AT
    if newest.level >= buy_at and s.next_item_cost is not None:
        options.append((s.next_item_cost, Buy(), None))
    if not options:
        return Wait("nothing to do")

    cost, action, it = min(options, key=lambda o: o[0])
    if s.gold >= cost:
        return action
    if it is None:
        return Wait("greedy: saving for next item", cost)
    return Wait(
        f"greedy: saving for item {it.id} -> L{action.to_level}",
        cost,
        it.id,
        action.to_level,
    )


def decide(s: State) -> Action:
    action = None
    if OPENING == "script":
        action = cold_start(s)
    if action is None:
        action = greedy(s)
    if s.discount_active is False and isinstance(action, (Buy, Upgrade)):
        what = (
            "buy next item"
            if isinstance(action, Buy)
            else f"upgrade item {action.item_id} -> L{action.to_level}"
        )
        return Wait(f"waiting for Huge Click Discount to {what}")
    return action
