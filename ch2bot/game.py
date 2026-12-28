"""Live-game adapter: turns bridge reads into a policy State, and policy
actions into game calls. Also collects clickables.

How the game models items (from the API dump):
  - inventory.items has 8 slots, one per item type (0-7).
  - Every purchase has a global rank (1, 2, 3, ...). Rank r goes into slot
    type (r - 1) % 8, replacing whatever was there. So a "set" is 8
    consecutive ranks, the game calls it a tier, and the position within the
    set is (r - 1) % 8 + 1.
  - currentCatalogRank is the rank of the newest item you own.
  - The catalog offers a few variants of the next rank at one shared price
    (getCurrentCatalogPrice). Which one to buy is ch2bot/catalog.py's call:
    by the current path's stat priority, or the most damage if no path is set.
  - levelUpItem(item, n) levels an item n times; the game's own
    "upgrade to x10" gem passes n = levelsBetweenMultipliers - level % that.
  - costForNextPurchase follows the game's buy mode: 1 level when
    shouldLevelToNextMultiplier is off, up to the next multiple of 10 when on.
    The mode resets when the game restarts, so the adapter turns it on.

Huge Click Discount (a gold-path node, trait "HugeClickDiscount"): a landed
Huge Click adds a 4-second "Huge Click Discount" buff that halves item costs
(STAT_ITEM_COST_REDUCTION 0.5). On the gold path with that node, the adapter
gives the policy half-price costs (the game's own prices while the buff is
on, halved by hand while it's off) and marks whether the buff is running, so
the policy only spends during it.

Clickables are collected the same way the game's own Automator gems do:
  - room clickables: CH2.rooms.activeRooms[i].leftClickable.onHitBoxClick()
    when that room's leftClickableId > 0 (right side checked too, if present)
  - floating bubbles: CH2.world.floatingClickables[0].pop()
"""

from __future__ import annotations

import time

from . import catalog
from .bridge import CH2Bridge
from .policy import (ITEMS_PER_SET, SINGLE_LEVEL_ITEMS, STEP, Buy, Item, State, Upgrade,
                     next_stop, recent)

C = "currentCharacter"
INV = f"{C}.inventory.items"
CAT = f"{C}.catalogItemsForSale"
DISCOUNT_TRAIT = "HugeClickDiscount"
DISCOUNT_BUFF = "Huge Click Discount"
DISCOUNT = 0.5  # the buff's item cost reduction
ITEM_FIELDS = ["rank", "tier", "level", "levelsBetweenMultipliers",
               "levelsForNextPurchase", "costForNextPurchase"]


def num(x) -> float | None:
    return None if x is None else float(x)


class BridgeGame:
    def __init__(self, bridge: CH2Bridge, live: bool = False, path: str = "auto"):
        self.b = bridge
        self.live = live
        self.path_setting = path      # "auto" (detect), "none" (damage), or a path name
        self.path: str | None = None  # path used for catalog choices this tick
        self._variants: list[catalog.Variant] | None = None
        self.rank: dict[int, int] = {}       # inventory slot -> rank
        self.level: dict[int, int] = {}      # inventory slot -> level
        self.catalog_damage: list[float] = []
        self._warned = False
        self._mode_attempts = 0

    def read_state(self) -> State:
        n_inv = int(self.b.get(f"{INV}.length"))
        n_cat = int(self.b.get(f"{CAT}.length") or 0)

        paths = [f"{C}.gold", f"{C}.shouldLevelToNextMultiplier"]
        paths += [f"{INV}.{i}.{f}" for i in range(n_inv) for f in ITEM_FIELDS]
        paths += [f"{CAT}.{j}.damage" for j in range(n_cat)]
        trait_paths = {t: f"{C}.traits.{t}" for t in catalog.PATH_TRAITS.values()}
        paths += trait_paths.values()
        paths.append(f"{C}.traits.{DISCOUNT_TRAIT}")
        s = self.b.snapshot(*paths)

        # With the game's "level to next x10" mode off, costForNextPurchase is
        # the price of a single level, not a whole chunk. Turn the mode on.
        # This only changes what the in-game level-up buttons do; it buys nothing.
        if s[f"{C}.shouldLevelToNextMultiplier"] is not True:
            if self._mode_attempts < 3:
                self._mode_attempts += 1
                self.b.call(f"{C}.setUpgradeToNextMultiplier", True)
                return self.read_state()
            if self._mode_attempts == 3:
                self._mode_attempts += 1
                print("WARNING: couldn't turn on level-to-next-x10 mode; chunk costs will be wrong")
        else:
            self._mode_attempts = 0

        ranked = []
        self.rank.clear()
        self.level.clear()
        for i in range(n_inv):
            f = {k: s[f"{INV}.{i}.{k}"] for k in ITEM_FIELDS}
            if f["rank"] is None or f["level"] is None:
                continue  # empty slot
            rank, level = int(f["rank"]), int(f["level"])
            self.rank[i], self.level[i] = rank, level
            self._check_chunk(i, f, level)
            ranked.append((rank, Item(
                id=i,
                set_index=int(f["tier"]),
                slot=(rank - 1) % ITEMS_PER_SET + 1,
                level=level,
                chunk_cost=num(f["costForNextPurchase"]),
                rank=rank,
            )))
        items = [it for _, it in sorted(ranked, key=lambda p: p[0])]  # oldest first

        # Early in a cold start the policy levels one level at a time, which
        # needs the single-level price (a method call, so only fetch it then).
        if len(items) <= SINGLE_LEVEL_ITEMS:
            for it in items:
                it.level_cost = num(self.b.call(f"{INV}.{it.id}.costForNextLevel"))

        self.catalog_damage = [num(s[f"{CAT}.{j}.damage"]) or 0.0 for j in range(n_cat)]
        self._variants = None  # read on demand: only needed when buying
        if self.path_setting == "auto":
            self.path = catalog.detect_path({t: num(s[p]) for t, p in trait_paths.items()})
        else:
            self.path = None if self.path_setting == "none" else self.path_setting
        price = num(self.b.call(f"{C}.getCurrentCatalogPrice")) if n_cat else None

        discount = None
        if self.path == "gold" and (num(s[f"{C}.traits.{DISCOUNT_TRAIT}"]) or 0) > 0:
            discount = bool(self.b.call(f"{C}.buffs.hasBuffByName", DISCOUNT_BUFF))
            if not discount:
                # Plan with the prices we'll actually pay once the buff is on.
                for it in items:
                    if it.chunk_cost is not None:
                        it.chunk_cost *= DISCOUNT
                    if it.level_cost is not None:
                        it.level_cost *= DISCOUNT
                if price is not None:
                    price *= DISCOUNT
        return State(num(s[f"{C}.gold"]), items, price, discount)

    def _check_chunk(self, i: int, f: dict, level: int) -> None:
        # costForNextPurchase is only the cost of a full chunk if the game's
        # "levels for next purchase" matches our chunk size. Warn once if not.
        step = int(f["levelsBetweenMultipliers"] or STEP)
        expected = step - level % step
        got = f["levelsForNextPurchase"]
        if step != STEP or (got is not None and int(got) != expected):
            if not self._warned:
                print(f"WARNING: slot {i} at L{level}: game's next purchase is {got} levels, "
                      f"expected {expected} (step {step}); costs may be off")
                self._warned = True

    def variants(self) -> list[catalog.Variant]:
        """The catalog's variants with their stats (two snapshots, cached per tick)."""
        if self._variants is None:
            n = len(self.catalog_damage)
            lens = self.b.snapshot(*(f"{CAT}.{j}.bonuses.length" for j in range(n)))
            counts = [int(lens[f"{CAT}.{j}.bonuses.length"] or 0) for j in range(n)]
            paths = [f"{CAT}.{j}.bonuses.{k}.{f}"
                     for j in range(n) for k in range(counts[j]) for f in ("id", "level")]
            s = self.b.snapshot(*paths) if paths else {}
            self._variants = []
            for j in range(n):
                stats: dict[int, int] = {}
                for k in range(counts[j]):
                    sid, lvl = s[f"{CAT}.{j}.bonuses.{k}.id"], s[f"{CAT}.{j}.bonuses.{k}.level"]
                    if sid is not None and lvl is not None:
                        stats[int(sid)] = stats.get(int(sid), 0) + int(lvl)
                self._variants.append(catalog.Variant(j, self.catalog_damage[j], stats))
        return self._variants

    def chosen_variant(self) -> catalog.Variant | None:
        if not self.catalog_damage:
            return None
        if self.path is None:  # most damage; no need to read stats
            j = max(range(len(self.catalog_damage)), key=self.catalog_damage.__getitem__)
            return catalog.Variant(j, self.catalog_damage[j])
        return catalog.choose(self.variants(), self.path)

    def best_catalog_index(self) -> int:
        v = self.chosen_variant()
        return 0 if v is None else v.index

    def buy_next_item(self) -> None:
        if self.live:
            self.b.call(f"{C}.purchaseCatalogItem", self.best_catalog_index())

    def upgrade(self, item_id: int, to_level: int) -> None:
        n = to_level - self.level[item_id]
        if self.live and n > 0:
            self.b.call(f"{C}.levelUpItem", {"$path": f"{INV}.{item_id}"}, n)


ROOMS = "rooms.activeRooms"
FLOATING = "world.floatingClickables"
SIDES = ("left", "right")  # the game code uses leftClickable; right is checked in case


class ClickableCollector:
    def __init__(self, bridge: CH2Bridge, live: bool, interval: float = 0.5):
        self.b = bridge
        self.live = live
        self.interval = interval   # seconds between checks
        self.pop_gap = 1.0         # seconds between floating pops, while one animates
        self._last_check = 0.0
        self._last_pop = 0.0
        self._warned: set[str] = set()

    def _call(self, path: str) -> bool:
        try:
            self.b.call(path)
            return True
        except RuntimeError as e:
            kind = path.rsplit(".", 1)[-1]
            if kind not in self._warned:
                print(f"WARNING: couldn't call {path}: {e}")
                self._warned.add(kind)
            return False

    def tick(self) -> list[str] | None:
        """Check for clickables and collect them (if live). Returns what it saw,
        or None if it's not time to check yet."""
        now = time.monotonic()
        if now - self._last_check < self.interval:
            return None
        self._last_check = now

        try:
            n_rooms = int(self.b.get(f"{ROOMS}.length") or 0)
        except (RuntimeError, ValueError):
            n_rooms = 0
        paths = [f"{FLOATING}.length"]
        for i in range(n_rooms):
            for side in SIDES:
                paths += [f"{ROOMS}.{i}.{side}ClickableId",
                          f"{ROOMS}.{i}.{side}Clickable.isActivated"]
        snap = self.b.snapshot(*paths)  # unreadable paths come back as None

        verb = "collected" if self.live else "would collect"
        events = []
        for i in range(n_rooms):
            for side in SIDES:
                cid = snap[f"{ROOMS}.{i}.{side}ClickableId"]
                activated = snap[f"{ROOMS}.{i}.{side}Clickable.isActivated"]
                # Only click a clickable that's present and not already popping.
                if cid is None or float(cid) <= 0 or activated is not False:
                    continue
                if not self.live or self._call(f"{ROOMS}.{i}.{side}Clickable.onHitBoxClick"):
                    events.append(f"{verb} clickable (room {i}, {side}, id {int(float(cid))})")

        n_float = int(snap[f"{FLOATING}.length"] or 0)
        if n_float > 0 and now - self._last_pop >= self.pop_gap:
            if not self.live or self._call(f"{FLOATING}.0.pop"):
                events.append(f"{verb} floating clickable ({n_float} on screen)")
                self._last_pop = now
        return events


# The game's own speed control. IdleHeroMain.playSpeed scales real elapsed
# time and each logic tick's length in IdleHeroMain.gameLoop; the developers'
# console command playGameAtSpeed sets it and locks the camera to the
# character. The game sets it back to 1 when a world finishes.
PLAY_SPEED = "$game.constructor.playSpeed"
CAMERA_LOCK = "user.lockCameraToCharacter"


class SpeedControl:
    def __init__(self, bridge: CH2Bridge, speed: float, interval: float = 1.0):
        self.b = bridge
        self.speed = speed
        self.interval = interval    # seconds between checks
        self._last_check = 0.0
        self._original_camera_lock = None
        self._applied_once = False
        self._disabled = False

    def tick(self) -> str | None:
        """Make sure the game is running at the chosen speed. Returns a line to
        log when it had to (re)apply it, else None."""
        now = time.monotonic()
        if self._disabled or now - self._last_check < self.interval:
            return None
        self._last_check = now
        try:
            current = self.b.get(PLAY_SPEED)
            if current is not None and float(current) == self.speed:
                return None
            if self._original_camera_lock is None:
                self._original_camera_lock = bool(self.b.get(CAMERA_LOCK))
            self.b.set(PLAY_SPEED, self.speed)
            self.b.set(CAMERA_LOCK, self.speed != 1)  # like the console command
        except RuntimeError as e:
            if "unknown cmd" in str(e) or "$game" in str(e):
                self._disabled = True
                return (f"WARNING: speed control needs the updated mod (set command and "
                        f"$game paths); rebuild it with mod/build.sh. ({e})")
            return None  # transient (e.g. mid world change); try again next check
        first, self._applied_once = not self._applied_once, True
        if first:
            return f"game speed set to {self.speed:g}x"
        return f"game reset its speed (a world ended); back to {self.speed:g}x"

    def restore(self) -> None:
        """Put the game back to normal speed and the camera as it was."""
        if not self._applied_once:
            return
        self.b.set(PLAY_SPEED, 1)
        if self._original_camera_lock is not None:
            self.b.set(CAMERA_LOCK, self._original_camera_lock)


# Pausing the character, as the Automator's pause/unpause gems do
# (Character.addPauseGemNodeType): CH2.user.pauseGame() / unpauseGame().
# currentCharacter.isPaused says whether it's paused now; CH2.user.isOnBossZone
# whether the current zone is a boss zone.
PAUSE = "user.pauseGame"
UNPAUSE = "user.unpauseGame"
IS_PAUSED = f"{C}.isPaused"
ON_BOSS = "user.isOnBossZone"


class EnergyPauser:
    """On the energy path, pause the character and unpause it right away, once
    a minute and as each boss zone begins. The minute restarts after every
    pulse, so a boss pulse isn't followed by a timed one seconds later."""

    def __init__(self, bridge: CH2Bridge, live: bool, period: float = 60.0):
        self.b = bridge
        self.live = live
        self.period = period              # seconds between timed pulses
        self._last_pulse = time.monotonic()
        self._was_on_boss: bool | None = None   # None until the first read
        self._needs_unpause = False       # paused, but the unpause failed

    def tick(self, path: str | None) -> str | None:
        """Pulse if it's due. Returns a line to log, else None. Raises
        RuntimeError if the game is busy, like the adapter's reads."""
        if self._needs_unpause:           # never leave the character paused
            self.b.call(UNPAUSE)
            self._needs_unpause = False
            return "unpaused the character (retry)"
        if path != "energy":
            self._was_on_boss = None
            return None
        s = self.b.snapshot(ON_BOSS, IS_PAUSED)
        on_boss = s[ON_BOSS] is True
        boss_start = on_boss and self._was_on_boss is False
        self._was_on_boss = on_boss
        now = time.monotonic()
        if boss_start:
            why = "boss zone started"
        elif now - self._last_pulse >= self.period:
            why = f"every {self.period:g}s"
        else:
            return None
        self._last_pulse = now
        if s[IS_PAUSED] is True:
            return f"skipped pause/unpause ({why}): the character is already paused"
        if not self.live:
            return f"would pause/unpause the character ({why})"
        self.b.call(PAUSE)
        try:
            self.b.call(UNPAUSE)
        except RuntimeError:
            self._needs_unpause = True
            raise
        return f"paused/unpaused the character ({why})"


def describe(game: BridgeGame, s: State, a, show_gold: bool = True) -> str:
    def name(it: Item) -> str:
        return f"rank {game.rank[it.id]} (set {it.set_index}, #{it.slot})"

    win = "  ".join(f"r{game.rank[it.id]}=L{it.level}" for it in recent(s.items))
    if isinstance(a, Buy):
        v = game.chosen_variant()
        if v is None:
            return f"BUY (empty catalog) for {s.next_item_cost:.3g}   recent: {win}"
        why = (f"{game.path} path: {catalog.describe_stats(v.stats)}" if game.path
               else "most damage")
        return (f"BUY catalog #{v.index} (damage {v.damage:.3g}; {why}) "
                f"for {s.next_item_cost:.3g}   recent: {win}")
    if isinstance(a, Upgrade):
        it = next(i for i in s.items if i.id == a.item_id)
        single = a.to_level == it.level + 1 and it.level_cost is not None
        cost = it.level_cost if single else it.chunk_cost
        return f"UPGRADE {name(it)} L{it.level} -> L{a.to_level} for {cost:.3g}   recent: {win}"
    reason = a.reason
    if a.item_id is not None:
        it = next(i for i in s.items if i.id == a.item_id)
        to = a.to_level if a.to_level is not None else next_stop(it.level)
        prefix = a.reason.split("saving")[0]  # "cold start: ", "greedy: ", or ""
        reason = f"{prefix}saving {a.needed:.3g} for {name(it)} L{it.level} -> L{to}"
    elif a.needed is not None:
        reason = f"{a.reason} ({a.needed:.3g})"
    gold = f"   gold {s.gold:.3g}" if show_gold else ""
    return f"wait: {reason}{gold}   recent: {win}"
