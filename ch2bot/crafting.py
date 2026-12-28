"""Artifact crafting policy: spend forge cores where they add the most damage.

How the game models artifacts (decompiled: models/Artifacts.as,
models/Character.as, models/Monster.as):
  - Forge cores drop only from bosses (every 25 zones), and only the first
    time a given boss is killed in a world: 10 * 1.05^(worldNumber - 1) each.
    They persist through ascension and reset on transcension. The only thing
    that spends them is Artifacts.upgradeOrPurchase, so nothing competes with
    this policy for them (the item policy spends gold).
  - With E = artifactExpansions and p' = powers[id]^(2^E), an artifact at
    level L >= 1 multiplies its stat by 1 + p' * L (1 while uncrafted). The
    next level costs ceil(costs[id]^(2^E) * 1.1^L); the adapter reads that
    from the game's currentCosts instead of recomputing it.
  - Crafting (level 0 -> 1) makes an ethereal item with the artifact's slot
    and stat. It equips itself only if that slot is empty; otherwise it goes
    to storage, where it does nothing. Equipped artifacts with the same stat
    multiply together.
  - Crafting the highest unlocked artifact unlocks the next (lastVisible).

The policy, in short: every candidate's value is weight[stat] * the change
in ln(multiplier). Rank by that gain per forge core, and buy the best one
that's within reach (see Settings.horizon). Candidates are the next level of
each equipped artifact and the first craft of each unlocked artifact whose
slot is empty. It never equips or swaps anything; it only reports crafts that
would beat what's equipped if you swapped them in by hand.

Numbers: costs reach 1e1396, far past float range, so everything here is in
log space. log10_of() parses the game's BigNumber strings ("2.002174e1391")
without going through float().

This module is pure: state in, action out. ch2bot/crafting_io.py reads the
game and runs the actions; `python3 -m ch2bot.crafting` prints a report.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Union

LN10 = math.log(10)
NEG_INF = float("-inf")

# Damage weight per stat, by its CH2.STAT_* constant name (the adapter looks
# up the ids in the game). A stat's weight is how much one unit of
# ln(multiplier) on it is worth in ln(damage):
#   STAT_DAMAGE        1.0: multiplies all damage.
#   STAT_CLICK_DAMAGE  1.0: multiplies click damage only, so its weight is the
#                      share of damage that comes from clicks. Cid deals most
#                      of his damage by clicking, hence 1.0 by default.
#   anything else      0 (not listed): excluded until someone decides what
#                      e.g. gold or haste is worth in damage.
# Override from the command line with --craft-weight NAME=W.
DEFAULT_WEIGHTS: dict[str, float] = {
    "STAT_DAMAGE": 1.0,
    "STAT_CLICK_DAMAGE": 1.0,
}

# Boss kills; see Settings.horizon. Simulating a real save (world 95) to the
# end of the transcension with the real artifact data: the bot's typical
# purchase costs about 1 boss reward, but catching up a strong artifact that's
# fallen behind, or crafting a new one, costs 10-50. K = 5 misses those until
# they've shrunk to about 5 rewards and fell well behind meanwhile; K = 20-50
# did best or tied throughout; K = 100 did slightly worse.
DEFAULT_HORIZON = 30.0

BOSS_BASE_REWARD = 10.0
BOSS_REWARD_GROWTH = 1.05   # per world


# ---- log-space numbers ------------------------------------------------------

def log10_of(x) -> float:
    """log10 of a game number: a BigNumber string ("2.002174e1391", "13082",
    "0.03"), or a plain int or float. 0 gives -inf. Never calls float() on the
    whole value, so exponents past 1e308 are fine.

    BigNumber.toString prints base * 10^power as a plain decimal when power is
    within (-5, 5), and as "<base>e<power>" otherwise."""
    if isinstance(x, bool) or x is None:
        raise ValueError(f"not a number: {x!r}")
    if isinstance(x, (int, float)):
        if x < 0 or math.isnan(x):
            raise ValueError(f"not a positive number: {x!r}")
        return NEG_INF if x == 0 else math.log10(x)
    s = str(x).strip().lower()
    mantissa, sep, exponent = s.partition("e")
    if sep and not exponent:
        raise ValueError(f"not a number: {x!r}")
    try:
        m = float(mantissa)                    # the mantissa alone always fits
        e = float(exponent) if exponent else 0.0   # an exponent like 1391 fits too
    except ValueError:
        raise ValueError(f"not a number: {x!r}") from None
    if math.isinf(e) or math.isnan(e):
        raise ValueError(f"exponent out of range: {x!r}")
    if m < 0 or math.isnan(m) or math.isinf(m):
        raise ValueError(f"not a positive number: {x!r}")
    return NEG_INF if m == 0 else math.log10(m) + e


def format_log10(lg: float, digits: int = 3) -> str:
    """A log10 value as a readable number: 13,082 or 2.00e1391."""
    if lg == NEG_INF:
        return "0"
    if lg < 6:
        v = 10 ** lg
        return f"{v:,.0f}" if v >= 100 else f"{v:.{digits}g}"
    e = math.floor(lg)
    m = 10 ** (lg - e)
    if m >= 9.995:            # rounding would print 10.00e...
        m, e = m / 10, e + 1
    return f"{m:.2f}e{e}"


def _log1p_exp(x: float) -> float:
    """ln(1 + e^x), without overflow for large x."""
    return max(x, 0.0) + math.log1p(math.exp(-abs(x)))


def log10_sub(a: float, b: float) -> float:
    """log10(10^a - 10^b) for a >= b. -inf if they're equal."""
    if b == NEG_INF:
        return a
    if b >= a:
        return NEG_INF
    return a + math.log10(-math.expm1((b - a) * LN10))


def ln_power(log10_power: float, expansions: int) -> float:
    """ln p' where p' = power^(2^E)."""
    return (2 ** expansions) * log10_power * LN10


def ln_multiplier(log10_power: float, expansions: int, level: int) -> float:
    """ln of the artifact's multiplier at a level: ln(1 + p' * L), 0 at L = 0."""
    if level <= 0:
        return 0.0
    return _log1p_exp(ln_power(log10_power, expansions) + math.log(level))


def ln_gain(log10_power: float, expansions: int, level: int) -> float:
    """ln(1 + p'(L+1)) - ln(1 + p'L), the change in ln(multiplier) from one
    more level, computed without subtracting two huge numbers.

    First craft (L = 0): ln(1 + p'). Otherwise it's ln(1 + p' / (1 + p'L)),
    which tends to ln((L+1)/L) once p'L is huge."""
    x = ln_power(log10_power, expansions)
    if level <= 0:
        return _log1p_exp(x)
    # p' / (1 + p'L) = exp(x - ln(1 + p'L)), always <= 1/L, so exp is safe.
    return math.log1p(math.exp(x - _log1p_exp(x + math.log(level))))


def log10_boss_reward(world: int) -> float:
    """log10 of the forge cores from one first-time boss kill in this world."""
    return math.log10(BOSS_BASE_REWARD) + (world - 1) * math.log10(BOSS_REWARD_GROWTH)


# ---- state and actions ------------------------------------------------------

@dataclass(frozen=True)
class Artifact:
    id: int
    name: str
    stat: int                 # CH2.STAT_* id
    slot: int                 # ethereal equipment slot (0-7)
    log10_power: float        # log10 powers[id], before expansions
    level: int                # 0 = not crafted
    log10_cost: float         # log10 currentCosts[id]: cost of the next level
    log10_multiplier: float | None = None   # log10 currentMultipliers[id], if read

    @property
    def crafted(self) -> bool:
        return self.level > 0


@dataclass(frozen=True)
class CraftState:
    artifacts: tuple[Artifact, ...]   # ids 0 .. last_visible (+1 locked, if read)
    last_visible: int                 # highest unlocked id
    expansions: int                   # currentCharacter.artifactExpansions
    log10_forge_cores: float
    world: int                        # currentAscensionWorld.worldNumber
    # Ethereal slot -> artifact id equipped there, or None if the slot holds
    # something that isn't an artifact. Empty slots are left out.
    equipped: Mapping[int, int | None] = field(default_factory=dict)

    def artifact(self, aid: int) -> Artifact | None:
        return next((a for a in self.artifacts if a.id == aid), None)


@dataclass(frozen=True)
class Settings:
    weights: Mapping[int, float]      # stat id -> weight; missing = 0 (excluded)
    # How far ahead to save, in boss kills: a candidate is within reach if its
    # cost minus the forge cores already banked is at most `horizon` boss
    # rewards (at this world's reward per boss). This is a tuning knob, not a
    # derived optimum: bigger values hold out longer for better-value
    # artifacts, smaller ones spend sooner on whatever's close. Candidates
    # beyond it are ignored, so the bot never saves for something orders of
    # magnitude out of reach.
    horizon: float = DEFAULT_HORIZON


@dataclass(frozen=True)
class Craft:
    id: int


@dataclass(frozen=True)
class Upgrade:
    id: int


@dataclass(frozen=True)
class Wait:
    reason: str
    id: int | None = None             # the artifact being saved for, if any
    bosses: float | None = None       # boss rewards still needed for it


Action = Union[Craft, Upgrade, Wait]


@dataclass(frozen=True)
class Candidate:
    artifact: Artifact
    craft: bool              # True: first craft; False: next level
    gain: float              # weight * change in ln(multiplier)
    log10_ratio: float       # log10(gain / cost)
    log10_bosses: float      # log10 of boss rewards needed beyond banked; -inf if affordable
    feasible: bool           # within the horizon

    @property
    def affordable(self) -> bool:
        return self.log10_bosses == NEG_INF

    @property
    def bosses(self) -> float:
        """Boss rewards still needed (0 if affordable, inf if astronomically many)."""
        return 0.0 if self.affordable else (
            math.inf if self.log10_bosses > 300 else 10 ** self.log10_bosses)

    def action(self) -> Action:
        return Craft(self.artifact.id) if self.craft else Upgrade(self.artifact.id)


@dataclass(frozen=True)
class Swap:
    """An uncrafted artifact that beats what's equipped in its slot, but would
    land in storage if crafted now. Swapping is left to the player."""
    artifact: Artifact
    replaces: Artifact
    gain: float              # weighted ln(multiplier) of the new one at level 1
    current: float           # weighted ln(multiplier) of the equipped one


@dataclass(frozen=True)
class Plan:
    candidates: tuple[Candidate, ...]          # best gain per core first
    excluded: tuple[tuple[Artifact, str], ...]  # (artifact, why it isn't a candidate)
    swaps: tuple[Swap, ...]
    skipped: tuple[Candidate, ...]             # out of reach and better than the choice
    choice: Candidate | None
    action: Action


# ---- policy -----------------------------------------------------------------

def bosses_needed(log10_cost: float, log10_cores: float, world: int) -> float:
    """log10 of the boss rewards needed beyond what's banked; -inf if affordable."""
    if log10_cost <= log10_cores:
        return NEG_INF
    return log10_sub(log10_cost, log10_cores) - log10_boss_reward(world)


def within_horizon(log10_bosses: float, horizon: float) -> bool:
    if log10_bosses == NEG_INF:
        return True
    if horizon <= 0:
        return False
    return log10_bosses <= math.log10(horizon) + 1e-9   # tolerate rounding at the boundary


def weighted_ln_multiplier(a: Artifact, s: CraftState, weights: Mapping[int, float],
                           level: int | None = None) -> float:
    return weights.get(a.stat, 0.0) * ln_multiplier(
        a.log10_power, s.expansions, a.level if level is None else level)


def candidate(a: Artifact, s: CraftState, st: Settings) -> Candidate:
    gain = st.weights.get(a.stat, 0.0) * ln_gain(a.log10_power, s.expansions, a.level)
    log10_ratio = (math.log10(gain) if gain > 0 else NEG_INF) - a.log10_cost
    lb = bosses_needed(a.log10_cost, s.log10_forge_cores, s.world)
    return Candidate(a, not a.crafted, gain, log10_ratio, lb, within_horizon(lb, st.horizon))


def plan(s: CraftState, st: Settings) -> Plan:
    equipped_ids = {aid for aid in s.equipped.values() if aid is not None}
    cands: list[Candidate] = []
    excluded: list[tuple[Artifact, str]] = []
    swaps: list[Swap] = []

    for a in s.artifacts:
        if a.id > s.last_visible:
            excluded.append((a, "locked"))
            continue
        if st.weights.get(a.stat, 0.0) <= 0:
            excluded.append((a, "stat weight 0"))
            continue
        if a.crafted:
            if a.id in equipped_ids:
                cands.append(candidate(a, s, st))
            else:
                excluded.append((a, "in storage (not equipped)"))
            continue
        if a.slot not in s.equipped:
            cands.append(candidate(a, s, st))
            continue
        # Its slot is taken, so a craft would go to storage and do nothing.
        excluded.append((a, f"slot {a.slot} occupied"))
        occupant = s.artifact(s.equipped[a.slot]) if s.equipped[a.slot] is not None else None
        if occupant is not None:
            new = weighted_ln_multiplier(a, s, st.weights, level=1)
            old = weighted_ln_multiplier(occupant, s, st.weights)
            if new > old:
                swaps.append(Swap(a, occupant, new, old))

    cands.sort(key=lambda c: (-c.log10_ratio, c.artifact.id))
    choice = next((c for c in cands if c.feasible), None)
    skipped = tuple(c for c in cands if not c.feasible and
                    (choice is None or c.log10_ratio > choice.log10_ratio))

    if choice is None:
        if not cands:
            action: Action = Wait("crafting: nothing to craft or upgrade")
        else:
            near = min(cands, key=lambda c: c.log10_bosses)
            action = Wait(f"crafting: nothing within {st.horizon:g} boss rewards; nearest is "
                          f"{near.artifact.name} (needs about {bosses_text(near)})",
                          near.artifact.id, near.bosses)
    elif choice.affordable:
        action = choice.action()
    else:
        what = (f"craft {choice.artifact.name}" if choice.craft else
                f"upgrade {choice.artifact.name} to L{choice.artifact.level + 1}")
        action = Wait(f"crafting: saving to {what} (needs about {bosses_text(choice)})",
                      choice.artifact.id, choice.bosses)
    return Plan(tuple(cands), tuple(excluded), tuple(swaps), skipped, choice, action)


def decide(s: CraftState, st: Settings) -> Action:
    return plan(s, st).action


def bosses_text(c: Candidate) -> str:
    if c.affordable:
        return "0 boss rewards"
    if c.log10_bosses < 6:
        b = 10 ** c.log10_bosses
        return f"{b:.1f} boss reward{'' if f'{b:.1f}' == '1.0' else 's'}"
    return f"{format_log10(c.log10_bosses)} boss rewards"


def resolve_weights(by_name: Mapping[str, float], ids: Mapping[str, int | None]) -> dict[int, float]:
    """Stat weights by CH2.STAT_* name -> by stat id, using ids read from the game.
    Names the game didn't resolve are dropped."""
    return {int(ids[n]): w for n, w in by_name.items() if ids.get(n) is not None}


def parse_weight(text: str) -> tuple[str, float]:
    """'CLICK_DAMAGE=0.5' or 'STAT_CLICK_DAMAGE=0.5' -> ('STAT_CLICK_DAMAGE', 0.5)."""
    name, sep, value = text.partition("=")
    if not sep:
        raise ValueError(f"expected NAME=WEIGHT, got {text!r}")
    name = name.strip().upper()
    if not name.startswith("STAT_"):
        name = "STAT_" + name
    w = float(value)
    if w < 0 or math.isnan(w):
        raise ValueError(f"weight must be >= 0, got {value!r}")
    return name, w


if __name__ == "__main__":
    from ch2bot.crafting_io import report_main
    report_main()
