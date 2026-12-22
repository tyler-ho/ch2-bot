"""A toy economy for running the policy offline.

The numbers are made up (item costs grow 6x per item and 1.08x per level;
damage grows 5.5x per item and linearly per level), but the shape is right
enough to watch the policy's behavior without the game:

    python3 -m ch2bot.sim
"""

from __future__ import annotations

from typing import Protocol

from .policy import (ITEMS_PER_SET, Buy, Item, State, Upgrade, Wait, decide, next_stop,
                     recent)


# ---- game interface ----------------------------------------------------

class Game(Protocol):
    def read_state(self) -> State: ...
    def buy_next_item(self) -> None: ...
    def upgrade(self, item_id: int, to_level: int) -> None: ...
    def wait(self, action: Wait) -> None: ...


def run(game: Game, max_steps: int | None = None, on_buy=None, on_upgrade=None) -> None:
    steps = 0
    while max_steps is None or steps < max_steps:
        s = game.read_state()
        a = decide(s)
        if isinstance(a, Buy):
            if on_buy:
                on_buy(s)
            game.buy_next_item()
        elif isinstance(a, Upgrade):
            if on_upgrade:
                on_upgrade(s, a)
            game.upgrade(a.item_id, a.to_level)
        elif a.reason in ("nothing to do", "no items left to buy"):
            break
        else:
            game.wait(a)
        steps += 1


# ---- toy economy for offline testing (numbers are made up) --------------

class FakeGame:
    def __init__(self, n_items: int = 24):
        self.n_items = n_items
        self.gold = 10.0
        self.t = 0.0
        self.levels: list[int] = []

    def _base(self, k: int) -> float:
        return 10 * 6.0 ** k

    def _level_cost(self, k: int, lvl: int) -> float:
        return self._base(k) * 1.08 ** lvl

    def _chunk_cost(self, k: int, lvl: int) -> float:
        return sum(self._level_cost(k, l) for l in range(lvl, next_stop(lvl)))

    def _dps_per_level(self, k: int) -> float:
        return 0.4 * 5.5 ** k

    def _dps(self) -> float:
        return 1 + sum(lvl * self._dps_per_level(k) for k, lvl in enumerate(self.levels))

    def read_state(self) -> State:
        items = [Item(k, k // ITEMS_PER_SET, k % ITEMS_PER_SET + 1, lvl,
                      self._chunk_cost(k, lvl), self._level_cost(k, lvl), rank=k + 1)
                 for k, lvl in enumerate(self.levels)]
        k = len(self.levels)
        return State(self.gold, items, self._base(k) if k < self.n_items else None)

    def buy_next_item(self) -> None:
        self.gold -= self._base(len(self.levels))
        self.levels.append(1)

    def upgrade(self, item_id: int, to_level: int) -> None:
        self.gold -= self._chunk_cost(item_id, self.levels[item_id])
        self.levels[item_id] = to_level

    def wait(self, action: Wait) -> None:
        dps = self._dps()
        dt = max((action.needed - self.gold) / dps, 0) if action.needed else 1.0
        self.t += dt
        self.gold += dps * dt


if __name__ == "__main__":
    game = FakeGame(n_items=24)

    def show_buy(s: State) -> None:
        desc = "  ".join(f"#{it.id}=L{it.level}" for it in recent(s.items))
        print(f"t={game.t:>9,.0f}s  buying item {len(s.items) + 1:>2}  recent: {desc}")

    run(game, on_buy=show_buy)
