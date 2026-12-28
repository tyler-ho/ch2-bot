"""Live-game side of crafting: reads artifact state through the bridge, runs
the crafting policy's actions, and prints the report.

    python3 -m ch2bot.crafting                      # ranked report, acts on nothing
    python3 -m ch2bot.crafting --craft-horizon 10

Paths (see ch2bot/crafting.py for the game model):
  - static data, by artifact id: currentCharacter.artifacts.constructor.
    {names,powers,statIds,slotIds,costs}.<id>
  - per character: currentCharacter.artifacts.{levels,currentCosts,
    currentMultipliers}.<id> (a missing level means not crafted) and
    .lastVisible; currentCharacter.artifactExpansions, .forgeCores;
    currentAscensionWorld.worldNumber
  - equipment: currentCharacter.equippedEtherealItems.<slot> is an index into
    etherealItemInventory, or -1 for an empty slot.

Which equipped items are artifacts: EtherealItem.artifactId is a plain int
that defaults to 0, so an ordinary rolled ethereal item also says
artifactId 0. An item counts as artifact n only if it's crafted and the
item's slot and statId match artifact n's.

The one trap: Artifacts.upgradeOrPurchase calls purchaseNew (which makes a
new ethereal item) whenever the level is 1 after its affordability check,
even if it couldn't afford the upgrade. So calling it on a level-1 artifact
you can't afford makes a duplicate. The game's own Craft button checks
forgeCores.gte(cost) first; so does this, using the game's own comparison
right before every call.
"""

from __future__ import annotations

import argparse
import math
import time
from dataclasses import dataclass

from . import crafting
from .bridge import CH2Bridge
from .crafting import LN10, Craft, CraftState, Plan, Settings, Wait, log10_of

C = "currentCharacter"
ART = f"{C}.artifacts"
STATIC = f"{ART}.constructor"
STATIC_FIELDS = ("names", "powers", "statIds", "slotIds", "costs")
EQUIPPED = f"{C}.equippedEtherealItems"
INVENTORY = f"{C}.etherealItemInventory"
SLOTS = 8                      # Character.NUMBER_OF_ETHEREAL_ITEM_SLOTS
FORGE_CORES = f"{C}.forgeCores"
EXPANSIONS = f"{C}.artifactExpansions"
LAST_VISIBLE = f"{ART}.lastVisible"
WORLD = "currentAscensionWorld.worldNumber"
UPGRADE_OR_PURCHASE = f"{ART}.upgradeOrPurchase"
CAN_AFFORD = f"{FORGE_CORES}.gte"
MAX_ACTIONS_PER_TICK = 20
FORMULA_TOLERANCE = 1e-4       # in log10; the game's static values carry 7 significant digits


@dataclass(frozen=True)
class _Static:
    name: str
    stat: int
    slot: int
    log10_power: float
    log10_base_cost: float


class CraftingReader:
    """Reads the crafting state in two snapshots. Static artifact data never
    changes, so it's read once per id and cached."""

    def __init__(self, bridge: CH2Bridge, weights_by_name: dict[str, float] | None = None):
        self.b = bridge
        self.weights_by_name = dict(crafting.DEFAULT_WEIGHTS if weights_by_name is None
                                    else weights_by_name)
        self.weights: dict[int, float] | None = None   # resolved on the first read
        self.stat_names: dict[int, str] = {}
        self.unresolved: list[str] = []                # weight names the game didn't know
        self._static: dict[int, _Static] = {}
        self.mismatches: list[str] = []                # formula vs game, from the last read

    def read(self) -> CraftState:
        head = [FORGE_CORES, EXPANSIONS, LAST_VISIBLE, WORLD]
        head += [f"{EQUIPPED}.{i}" for i in range(SLOTS)]
        if self.weights is None:
            head += self.weights_by_name
        s = self.b.snapshot(*head)
        for p in (FORGE_CORES, EXPANSIONS, LAST_VISIBLE, WORLD):
            if s[p] is None:
                raise RuntimeError(f"crafting: couldn't read {p}")
        if self.weights is None:
            ids = {n: s[n] for n in self.weights_by_name}
            self.unresolved = [n for n, v in ids.items() if v is None]
            self.weights = crafting.resolve_weights(self.weights_by_name, ids)

        last_visible = int(s[LAST_VISIBLE])
        expansions = int(s[EXPANSIONS])
        # The game fills all 8 slots with -1 when empty, so null means unreadable.
        # Don't guess "empty": a craft into a slot that's really taken goes to storage.
        if any(s[f"{EQUIPPED}.{i}"] is None for i in range(SLOTS)):
            raise RuntimeError(f"crafting: couldn't read {EQUIPPED}")
        slots = {i: int(s[f"{EQUIPPED}.{i}"]) for i in range(SLOTS)
                 if int(s[f"{EQUIPPED}.{i}"]) != -1}

        ids = range(last_visible + 2)     # every unlocked one, plus the next (locked)
        paths = [f"{ART}.{f}.{i}" for i in ids for f in ("levels", "currentCosts",
                                                        "currentMultipliers")]
        new_static = [i for i in ids if i not in self._static]
        paths += [f"{STATIC}.{f}.{i}" for i in new_static for f in STATIC_FIELDS]
        for idx in slots.values():
            paths += [f"{INVENTORY}.{idx}.{f}" for f in ("artifactId", "statId", "slot")]
        stats_needed = {self._static[i].stat for i in ids if i in self._static}
        t = self.b.snapshot(*paths)

        for i in new_static:
            f = {k: t[f"{STATIC}.{k}.{i}"] for k in STATIC_FIELDS}
            if any(v is None for v in f.values()):
                continue                  # past the last artifact (or unreadable)
            self._static[i] = _Static(str(f["names"]), int(f["statIds"]), int(f["slotIds"]),
                                      log10_of(f["powers"]), log10_of(f["costs"]))
            stats_needed.add(int(f["statIds"]))
        self._read_stat_names(stats_needed)

        artifacts = []
        for i in ids:
            st = self._static.get(i)
            cost = t[f"{ART}.currentCosts.{i}"]
            if st is None or cost is None:
                continue
            level = t[f"{ART}.levels.{i}"]
            mult = t[f"{ART}.currentMultipliers.{i}"]
            artifacts.append(crafting.Artifact(
                id=i, name=st.name, stat=st.stat, slot=st.slot,
                log10_power=st.log10_power, level=int(level or 0),
                log10_cost=log10_of(cost),
                log10_multiplier=None if mult is None else log10_of(mult)))
        by_id = {a.id: a for a in artifacts}

        equipped: dict[int, int | None] = {}
        for slot, idx in slots.items():
            aid, stat, item_slot = (t[f"{INVENTORY}.{idx}.{f}"]
                                    for f in ("artifactId", "statId", "slot"))
            a = by_id.get(int(aid)) if aid is not None else None
            is_artifact = (a is not None and a.crafted and stat is not None
                           and int(stat) == a.stat and item_slot is not None
                           and int(item_slot) == a.slot)
            equipped[slot] = a.id if is_artifact else None

        state = CraftState(tuple(artifacts), last_visible, expansions,
                           log10_of(s[FORGE_CORES]), int(s[WORLD]), equipped)
        self.mismatches = self._check_formulas(state)
        return state

    def _read_stat_names(self, stats: set[int]) -> None:
        missing = sorted(stats - set(self.stat_names))
        if not missing:
            return
        names = self.b.snapshot(*(f"STATS.{i}.displayName" for i in missing))
        for i in missing:
            self.stat_names[i] = str(names[f"STATS.{i}.displayName"] or f"stat {i}")

    def _check_formulas(self, s: CraftState) -> list[str]:
        """Our multiplier and cost formulas against the game's own numbers."""
        out = []
        for a in s.artifacts:
            if a.log10_multiplier is not None:
                ours = crafting.ln_multiplier(a.log10_power, s.expansions, a.level) / LN10
                if abs(ours - a.log10_multiplier) > FORMULA_TOLERANCE:
                    out.append(f"{a.name} L{a.level}: multiplier 10^{ours:.6g} by formula, "
                               f"10^{a.log10_multiplier:.6g} in game")
            base = self._static[a.id].log10_base_cost
            ours = base * 2 ** s.expansions + a.level * math.log10(1.1)
            if a.level > 0 and ours < 12:     # the game rounds upgrade costs up
                ours = math.log10(math.ceil(10 ** ours - 1e-9))
            if abs(ours - a.log10_cost) > FORMULA_TOLERANCE:
                out.append(f"{a.name} L{a.level}: cost 10^{ours:.6g} by formula, "
                           f"10^{a.log10_cost:.6g} in game")
        return out

    def stat_name(self, stat: int) -> str:
        return self.stat_names.get(stat, f"stat {stat}")


class CraftingController:
    """Crafts and upgrades artifacts with forge cores, checking every 2 seconds.
    Acts only when live; a dry run reports what it would do. tick() returns
    lines to log (each decision once), or None if it's not time yet."""

    def __init__(self, bridge: CH2Bridge, live: bool, horizon: float = crafting.DEFAULT_HORIZON,
                 weights_by_name: dict[str, float] | None = None, interval: float = 2.0):
        self.b = bridge
        self.live = live
        self.reader = CraftingReader(bridge, weights_by_name)
        self.horizon = horizon
        self.interval = interval
        self._last_check = 0.0
        self._last_decision: tuple | None = None
        self._seen: set[tuple] = set()      # notes already logged (skips, swaps, warnings)
        self._busy = False

    def settings(self) -> Settings:
        return Settings(self.reader.weights or {}, self.horizon)

    def tick(self) -> list[str] | None:
        now = time.monotonic()
        if now - self._last_check < self.interval:
            return None
        self._last_check = now
        lines: list[str] = []
        try:
            s = self.reader.read()
            lines += self._warnings()
            for _ in range(MAX_ACTIONS_PER_TICK):
                p = crafting.plan(s, self.settings())
                lines += self._notes(p)
                a = p.action
                key = _decision_key(a, s)
                if not self.live or isinstance(a, Wait):
                    if key != self._last_decision:
                        lines.append(describe(a, s, self.reader, live=self.live))
                        self._last_decision = key
                    break
                s, line, ok = self._act(a, s)
                self._last_decision = None
                if not ok:
                    note = ("failed", a.id, line)
                    if note not in self._seen:      # don't repeat it every check
                        self._seen.add(note)
                        lines.append(line)
                    break
                lines.append(line)
        except RuntimeError as e:
            # The game threw mid-read or mid-call (e.g. during a world
            # transition). Skip this check; the next one re-reads everything.
            if not self._busy:
                lines.append(f"crafting: game busy ({e}); skipping until it responds")
            self._busy = True
            return lines
        except ValueError as e:
            note = ("unreadable", str(e))
            if note not in self._seen:
                self._seen.add(note)
                lines.append(f"WARNING: crafting: unreadable game value ({e}); skipping")
            return lines
        self._busy = False
        return lines

    def _act(self, a, s: CraftState) -> tuple[CraftState, str, bool]:
        """Run one action, then re-read. Returns the new state, a line to log,
        and whether the level actually went up."""
        before = s.artifact(a.id)
        # The game's own comparison, right before the call: upgradeOrPurchase on
        # an unaffordable level-1 artifact would make a duplicate item.
        if self.b.call(CAN_AFFORD, {"$path": f"{ART}.currentCosts.{a.id}"}) is not True:
            return self.reader.read(), (f"crafting: couldn't afford {before.name} after all "
                                        f"(the game says no); will re-check"), False
        self.b.call(UPGRADE_OR_PURCHASE, a.id)
        s2 = self.reader.read()         # don't assume it worked: look
        after = s2.artifact(a.id)
        if after is None or after.level <= before.level:
            return s2, (f"crafting: couldn't {'craft' if isinstance(a, Craft) else 'upgrade'} "
                        f"{before.name}; its level is still {before.level}; will re-check"), False
        verb = "crafted" if isinstance(a, Craft) else "upgraded"
        where = ""
        if isinstance(a, Craft):
            where = (" (equipped)" if s2.equipped.get(after.slot) == after.id
                     else " (WARNING: went to storage, not equipped)")
        return s2, (f"crafting: {verb} {after.name} L{before.level} -> L{after.level} for "
                    f"{crafting.format_log10(before.log10_cost)} forge cores{where}; "
                    f"{crafting.format_log10(s2.log10_forge_cores)} left"), True

    def _warnings(self) -> list[str]:
        out = []
        r = self.reader
        if r.unresolved and ("unresolved",) not in self._seen:
            self._seen.add(("unresolved",))
            out.append("WARNING: crafting: the game has no " + ", ".join(r.unresolved) +
                       "; those weights are ignored")
        for m in r.mismatches:
            if ("formula", m) not in self._seen:
                self._seen.add(("formula", m))
                out.append(f"WARNING: crafting formula differs from the game: {m}")
        return out

    def _notes(self, p: Plan) -> list[str]:
        out = []
        for c in p.skipped:
            key = ("skip", c.artifact.id, c.artifact.level)
            if key not in self._seen:
                self._seen.add(key)
                out.append(f"crafting: skipped {_what(c)}: needs about {crafting.bosses_text(c)} "
                           f"(horizon {self.horizon:g})")
        for w in p.swaps:
            key = ("swap", w.artifact.id, w.replaces.id, w.replaces.level)
            if key not in self._seen:
                self._seen.add(key)
                out.append(f"crafting: would need a swap: {swap_text(w, self.reader)}")
        return out


def _what(c: crafting.Candidate) -> str:
    a = c.artifact
    return f"craft {a.name}" if c.craft else f"upgrade {a.name} to L{a.level + 1}"


def _decision_key(a, s: CraftState) -> tuple:
    # Leave out forge cores (and boss counts, which follow from them) so a
    # wait prints once, not on every boss kill.
    target = s.artifact(a.id) if getattr(a, "id", None) is not None else None
    return (type(a).__name__, getattr(a, "id", None), target.level if target else None,
            a.reason.split(" (needs")[0] if isinstance(a, Wait) else None)


def swap_text(w: crafting.Swap, r: CraftingReader) -> str:
    # Weighted multipliers, e^(weight x ln multiplier); for the same stat at
    # weight 1 these are the plain multipliers.
    return (f"{w.artifact.name} ({r.stat_name(w.artifact.stat)}, "
            f"x{crafting.format_log10(w.gain / LN10)} at L1) beats {w.replaces.name} "
            f"({r.stat_name(w.replaces.stat)}, x{crafting.format_log10(w.current / LN10)}) "
            f"in slot {w.artifact.slot}; it'd go to storage if crafted now, so swap by hand")


def describe(a, s: CraftState, r: CraftingReader, live: bool) -> str:
    cores = crafting.format_log10(s.log10_forge_cores)
    if isinstance(a, Wait):
        return f"{a.reason}   forge cores {cores}"
    art = s.artifact(a.id)
    what = (f"craft {art.name}" if isinstance(a, Craft)
            else f"upgrade {art.name} L{art.level} -> L{art.level + 1}")
    return (f"crafting: {'' if live else 'would '}{what} ({r.stat_name(art.stat)}) for "
            f"{crafting.format_log10(art.log10_cost)} of {cores} forge cores")


# ---- report -----------------------------------------------------------------

def report(s: CraftState, p: Plan, r: CraftingReader, horizon: float) -> str:
    rows = [("#", "artifact", "lvl", "stat", "gain", "cost", "gain/core", "bosses", "status")]
    for rank, c in enumerate(p.candidates, 1):
        a = c.artifact
        status = "CHOSEN" if c is p.choice else "feasible" if c.feasible else "skipped"
        rows.append((str(rank), a.name + (" (new)" if c.craft else ""), str(a.level),
                     r.stat_name(a.stat), f"{c.gain:.4g}", crafting.format_log10(a.log10_cost),
                     crafting.format_log10(c.log10_ratio),
                     "0" if c.affordable else crafting.bosses_text(c).split(" ")[0], status))
    for a, why in p.excluded:
        rows.append(("-", a.name, str(a.level), r.stat_name(a.stat), "",
                     crafting.format_log10(a.log10_cost), "", "", f"excluded: {why}"))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))

    reward = crafting.format_log10(crafting.log10_boss_reward(s.world))
    head = [f"forge cores {crafting.format_log10(s.log10_forge_cores)}; world {s.world} "
            f"(boss reward {reward}); expansions {s.expansions}; unlocked ids 0-{s.last_visible}; "
            f"horizon {horizon:g} boss rewards",
            "weights: " + (", ".join(f"{r.stat_name(k)} {v:g}" for k, v in sorted(r.weights.items()))
                           or "none"),
            "equipped: " + (", ".join(
                f"slot {k}: " + (s.artifact(v).name if v is not None else "(non-artifact)")
                for k, v in sorted(s.equipped.items())) or "nothing"),
            "ranked by gain per forge core (gain = weight x change in ln multiplier); "
            "bosses = boss rewards needed beyond the forge cores banked", ""]
    tail = ["", f"decision: {describe(p.action, s, r, live=False)}"]
    tail += [f"needs a swap: {swap_text(w, r)}" for w in p.swaps]
    tail += [f"WARNING: formula differs from the game: {m}" for m in r.mismatches]
    if r.unresolved:
        tail.append("WARNING: the game has no " + ", ".join(r.unresolved))
    return "\n".join(head + lines + tail)


def add_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--craft-horizon", type=float, default=crafting.DEFAULT_HORIZON, metavar="K",
                    help="save only for artifacts at most K boss kills' worth of forge cores "
                         f"away (default {crafting.DEFAULT_HORIZON:g})")
    ap.add_argument("--craft-weight", action="append", default=[], metavar="STAT=W",
                    help="damage weight of an artifact stat, e.g. CLICK_DAMAGE=0.7 "
                         "(defaults: DAMAGE=1, CLICK_DAMAGE=1, others 0); repeatable")


def weights_from_args(ap: argparse.ArgumentParser, args) -> dict[str, float]:
    if args.craft_horizon < 0:
        ap.error("--craft-horizon must be >= 0")
    weights = dict(crafting.DEFAULT_WEIGHTS)
    for text in args.craft_weight:
        try:
            name, w = crafting.parse_weight(text)
        except ValueError as e:
            ap.error(f"--craft-weight: {e}")
        weights[name] = w
    return weights


def report_main() -> None:
    ap = argparse.ArgumentParser(prog="python3 -m ch2bot.crafting",
                                 description="Print the crafting policy's ranked candidates "
                                             "and exit. Crafts nothing.")
    add_args(ap)
    args = ap.parse_args()
    weights = weights_from_args(ap, args)
    bridge = CH2Bridge.wait_for_game()
    r = CraftingReader(bridge, weights)
    s = r.read()
    print(report(s, crafting.plan(s, Settings(r.weights or {}, args.craft_horizon)), r,
                 args.craft_horizon))

