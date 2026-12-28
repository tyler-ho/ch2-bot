"""A fake game for tests: answers the same bridge requests the real mod does.

It models just enough of Clicker Heroes 2 for the adapter: 8 inventory slots
filled by rank, a catalog of variants for the next rank (with stat bonuses),
the x10 buy mode, character traits, room clickables, and floating bubbles.
Costs and damage are made up.

Artifacts follow the game's formulas (models/Artifacts.as) and keep its
numbers as log10 values, so costs past 1e308 work. upgradeOrPurchase copies
the game's behavior, including its trap: at level 1 it makes a new ethereal
item even when the upgrade wasn't affordable.
"""

from __future__ import annotations

import math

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


ART = f"{C}.artifacts"
STAT_DAMAGE, STAT_CLICK_DAMAGE, STAT_GOLD = 20, 9, 0   # CH2.STAT_* in the game
STAT_DISPLAY = {STAT_DAMAGE: "Damage", STAT_CLICK_DAMAGE: "Click Damage", STAT_GOLD: "Gold Received"}


def big(lg: float) -> str:
    """A log10 value printed the way BigNumber.toString prints it."""
    if lg == float("-inf"):
        return "0"
    e = math.floor(lg)
    if -5 < e < 5:
        return repr(round(10 ** lg, 9))
    return f"{10 ** (lg - e):.6f}e{e}"


class FakeArtifact:
    def __init__(self, name: str, power: str, stat: int, slot: int, cost: str):
        from ch2bot.crafting import log10_of
        self.name, self.stat, self.slot = name, stat, slot
        self.power, self.cost = power, cost
        self.lp, self.lc = log10_of(power), log10_of(cost)


# The first artifacts in the game, with their real numbers.
GAME_ARTIFACTS = [
    FakeArtifact("Cid's Buttercup", "3.000000e-2", STAT_DAMAGE, 1, "5.000000e0"),
    FakeArtifact("Treebeast's Forest Gloves", "2.566097e0", STAT_DAMAGE, 5, "9.209514e1"),
    FakeArtifact("Cid's Cuirass", "1.429945e0", STAT_CLICK_DAMAGE, 2, "2.480792e4"),
    FakeArtifact("Cid's Bronze Ring", "2.737676e0", STAT_CLICK_DAMAGE, 3, "1.584266e6"),
    FakeArtifact("Cid's Wand", "1.099731e1", STAT_CLICK_DAMAGE, 0, "6.057703e10"),
]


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
        self.buffs: set[str] = set()   # names of active buffs
        self.x10 = x10
        self.rooms = [{"id": 0, "activated": False}, {"id": 0, "activated": False}]
        self.floating = 0
        self.play_speed = 1.0          # IdleHeroMain.playSpeed
        self.camera_lock = False       # CH2.user.lockCameraToCharacter
        self.paused = False            # currentCharacter.isPaused
        self.on_boss = False           # CH2.user.isOnBossZone
        self.pauses = 0                # pauseGame calls
        self.calls: list[tuple[str, tuple]] = []
        # artifacts and ethereal equipment
        self.artifacts = [FakeArtifact(a.name, a.power, a.stat, a.slot, a.cost)
                          for a in GAME_ARTIFACTS]   # copies: tests may change them
        self.art_levels: dict[int, int] = {}     # Artifacts.levels; missing = never crafted
        self.last_visible = 0
        self.expansions = 0
        self.forge_cores = float("-inf")         # log10
        self.world = 1
        self.ethereal: list[dict] = []           # etherealItemInventory
        self.equipped = {i: -1 for i in range(8)}
        self.storage: list[int] = []

    # ---- artifacts (models/Artifacts.as, Character.as) -------------------

    def art_cost(self, i: int) -> float:
        """log10 currentCosts[i]."""
        a, lvl = self.artifacts[i], self.art_levels.get(i, 0)
        lg = a.lc * 2 ** self.expansions + lvl * math.log10(1.1)
        if lvl > 0 and lg < 12:
            lg = math.log10(math.ceil(10 ** lg - 1e-9))
        return lg

    def art_multiplier(self, i: int) -> float:
        """log10 currentMultipliers[i]."""
        from ch2bot.crafting import LN10, ln_multiplier
        return ln_multiplier(self.artifacts[i].lp, self.expansions, self.art_levels.get(i, 0)) / LN10

    def give_artifact(self, i: int, level: int, equip: bool | None = None) -> None:
        """Set up an already-crafted artifact. equip=None: like crafting it
        (equipped only if its slot is empty)."""
        self.art_levels[i] = level
        self.ethereal.append({"artifactId": i, "statId": self.artifacts[i].stat,
                              "slot": self.artifacts[i].slot})
        self._place(len(self.ethereal) - 1, equip)
        self.last_visible = max(self.last_visible, min(i + 1, len(self.artifacts) - 1))

    def give_item(self, slot: int, stat: int) -> None:
        """Equip an ordinary rolled ethereal item (artifactId stays 0)."""
        self.ethereal.append({"artifactId": 0, "statId": stat, "slot": slot})
        self.equipped[slot] = len(self.ethereal) - 1

    def _place(self, idx: int, equip: bool | None = None) -> None:
        slot = self.ethereal[idx]["slot"]
        if equip is True or (equip is None and self.equipped[slot] == -1):
            self.equipped[slot] = idx
        else:
            self.storage.append(idx)

    def _upgrade_or_purchase(self, i: int) -> None:
        if self.forge_cores >= self.art_cost(i):
            from ch2bot.crafting import log10_sub
            self.forge_cores = log10_sub(self.forge_cores, self.art_cost(i))
            self.art_levels[i] = self.art_levels.get(i, 0) + 1
        if self.art_levels.get(i) == 1:          # outside the check, as in the game
            self.ethereal.append({"artifactId": i, "statId": self.artifacts[i].stat,
                                  "slot": self.artifacts[i].slot})
            self._place(len(self.ethereal) - 1)
            if i >= self.last_visible and self.last_visible < len(self.artifacts) - 1:
                self.last_visible += 1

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
        if path == "user.pauseGame":
            self.paused, self.pauses = True, self.pauses + 1
            return None
        if path == "user.unpauseGame":
            self.paused = False
            return None
        if path == f"{C}.buffs.hasBuffByName":
            return args[0] in self.buffs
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
        if path == f"{ART}.upgradeOrPurchase":
            self._upgrade_or_purchase(int(args[0]))
            return None
        if path == f"{C}.forgeCores.gte":
            other = args[0]["$path"]
            assert other.startswith(f"{ART}.currentCosts."), other
            return self.forge_cores >= self.art_cost(int(other.rsplit(".", 1)[1]))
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
        if path == f"{C}.isPaused":
            return self.paused
        if path == "user.isOnBossZone":
            return self.on_boss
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
        return self._artifact_value(path)

    def _artifact_value(self, path: str):
        parts = path.split(".")
        if path == f"{C}.forgeCores":
            return big(self.forge_cores)
        if path == f"{C}.artifactExpansions":
            return self.expansions
        if path == f"{ART}.lastVisible":
            return self.last_visible
        if path == "currentAscensionWorld.worldNumber":
            return self.world
        if path in ("STAT_DAMAGE", "STAT_CLICK_DAMAGE", "STAT_GOLD"):
            return {"STAT_DAMAGE": STAT_DAMAGE, "STAT_CLICK_DAMAGE": STAT_CLICK_DAMAGE,
                    "STAT_GOLD": STAT_GOLD}[path]
        if parts[0] == "STATS" and parts[2:] == ["displayName"]:
            return STAT_DISPLAY[int(parts[1])]
        if path.startswith(f"{C}.equippedEtherealItems."):
            return self.equipped[int(parts[2])]
        if path.startswith(f"{C}.etherealItemInventory."):
            return self.ethereal[int(parts[2])][parts[3]]
        if path.startswith(f"{ART}.constructor."):
            a = self.artifacts[int(parts[4])]        # IndexError past the end -> null
            return {"names": a.name, "powers": a.power, "statIds": a.stat,
                    "slotIds": a.slot, "costs": a.cost}[parts[3]]
        if path.startswith(f"{ART}.levels."):
            return self.art_levels[int(parts[3])]     # KeyError if never crafted -> null
        if path.startswith(f"{ART}.currentCosts."):
            i = int(parts[3])
            self.artifacts[i]
            return big(self.art_cost(i))
        if path.startswith(f"{ART}.currentMultipliers."):
            i = int(parts[3])
            self.artifacts[i]
            return big(self.art_multiplier(i))
        raise KeyError(path)
