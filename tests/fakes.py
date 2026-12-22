"""A fake game for tests: answers the same bridge requests the real mod does.

It models just enough of Clicker Heroes 2 for the adapter: 8 inventory slots
filled by rank, a catalog of variants for the next rank (with stat bonuses),
the x10 buy mode, character traits, room clickables, and floating bubbles.
Costs and damage are made up.
"""

from __future__ import annotations

C = "currentCharacter"
INV = f"{C}.inventory.items"
CAT = f"{C}.catalogItemsForSale"
ROOMS = "rooms.activeRooms"
FLOATING = "world.floatingClickables"


def level_cost(rank: int, level: int) -> float:
    return 10.0 ** (rank * 1.5) * 1.07 ** level


def chunk_cost(rank: int, level: int, n: int) -> float:
    return sum(level_cost(rank, level + k) for k in range(n))


def item_price(rank: int) -> float:
    return 10.0 ** (rank * 1.5 + 1)


class FakeGame:
    def __init__(self, gold: float = 1e300, slots: dict[int, tuple[int, int]] | None = None,
                 next_rank: int = 1, x10: bool = True):
        self.gold = gold
        self.slots = {s: list(v) for s, v in (slots or {}).items()}  # slot -> [rank, level]
        self.next_rank = next_rank
        self.catalog = [1.0, 1.0, 1.25, 1.0]   # damage of the 4 variants for sale
        # each variant's bonuses, as (stat id, level) pairs like Item.bonuses
        self.catalog_bonuses: list[list[tuple[int, int]]] = [[] for _ in self.catalog]
        self.traits: dict[str, float] = {}
        self.x10 = x10
        self.rooms = [{"id": 0, "activated": False}, {"id": 0, "activated": False}]
        self.floating = 0
        self.play_speed = 1.0          # IdleHeroMain.playSpeed
        self.camera_lock = False       # CH2.user.lockCameraToCharacter
        self.calls: list[tuple[str, tuple]] = []

    # ---- the bridge interface ----------------------------------------

    def get(self, path: str):
        return self._value(path)

    def snapshot(self, *paths: str) -> dict:
        out = {}
        for p in paths:
            try:
                out[p] = self._value(p)
            except (KeyError, IndexError, RuntimeError):
                out[p] = None  # like the mod: unreadable paths come back null
        return out

    def set(self, path: str, value):
        self.calls.append(("set", (path, value)))
        if path == "$game.constructor.playSpeed":
            self.play_speed = float(value)
        elif path == "user.lockCameraToCharacter":
            self.camera_lock = bool(value)
        else:
            raise RuntimeError(f"set failed: unknown {path}")
        return value

    def call(self, path: str, *args):
        method = path.rsplit(".", 1)[-1]
        self.calls.append((method, args))
        if path == f"{C}.getCurrentCatalogPrice":
            return repr(item_price(self.next_rank))
        if path == f"{C}.setUpgradeToNextMultiplier":
            self.x10 = bool(args[0])
            return None
        if path == f"{C}.levelUpItem":
            slot, n = int(args[0]["$path"].rsplit(".", 1)[-1]), args[1]
            rank, level = self.slots[slot]
            self.gold -= chunk_cost(rank, level, n)
            self.slots[slot][1] = level + n
            return None
        if path == f"{C}.purchaseCatalogItem":
            rank = self.next_rank
            self.gold -= item_price(rank)
            self.slots[(rank - 1) % 8] = [rank, 1]
            self.next_rank += 1
            return None
        if path.startswith(INV) and method == "costForNextLevel":
            rank, level = self.slots[int(path.split(".")[3])]
            return repr(level_cost(rank, level))
        if path.startswith(ROOMS) and method == "onHitBoxClick":
            room = self.rooms[int(path.split(".")[2])]
            assert not room["activated"], "clicked a clickable that was already popping"
            room["activated"] = True
            return None
        if path == f"{FLOATING}.0.pop":
            self.floating -= 1
            return None
        raise RuntimeError(f"call failed: unknown {path}")

    # ---- reads ---------------------------------------------------------

    def _value(self, path: str):
        if path == f"{INV}.length":
            return 8
        if path == f"{CAT}.length":
            return len(self.catalog)
        if path == f"{C}.gold":
            return repr(self.gold)
        if path == f"{C}.shouldLevelToNextMultiplier":
            return self.x10
        if path.startswith(INV + "."):
            slot, field = int(path.split(".")[3]), path.split(".")[4]
            rank, level = self.slots[slot]  # KeyError for an empty slot -> None
            n = 10 - level % 10 if self.x10 else 1
            return {"rank": rank, "tier": (rank - 1) // 8 + 1, "level": level,
                    "levelsBetweenMultipliers": 10, "levelsForNextPurchase": n,
                    "costForNextPurchase": repr(chunk_cost(rank, level, n))}[field]
        if path.startswith(CAT + ".") and path.endswith(".damage"):
            return repr(self.catalog[int(path.split(".")[2])])
        if path.startswith(CAT + ".") and ".bonuses." in path:
            parts = path.split(".")
            bonuses = self.catalog_bonuses[int(parts[2])]
            if parts[4] == "length":
                return len(bonuses)
            sid, level = bonuses[int(parts[4])]
            return {"id": sid, "level": level}[parts[5]]
        if path.startswith(f"{C}.traits."):
            return self.traits.get(path.rsplit(".", 1)[1])  # missing -> null, like AS3
        if path == "$game.constructor.playSpeed":
            return self.play_speed
        if path == "user.lockCameraToCharacter":
            return self.camera_lock
        if path == f"{ROOMS}.length":
            return len(self.rooms)
        if path.startswith(ROOMS + "."):
            parts = path.split(".")
            room = self.rooms[int(parts[2])]
            if parts[3] == "leftClickableId":
                return room["id"]
            if parts[3:] == ["leftClickable", "isActivated"] and room["id"]:
                return room["activated"]
            raise KeyError(path)  # no right-side clickables in this fake
        if path == f"{FLOATING}.length":
            return self.floating
        raise KeyError(path)
