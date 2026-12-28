"""Which catalog variant to buy, by the stats each one carries.

How the game rolls item stats (engine: Item.generateAttributes and
Character.generateCatalogDefault; Cid: HelpfulAdventurerMain.as):
  - An item of tier t has t stat points. Tier is ceil(rank / 8), so each set
    adds one point.
  - The catalog offers up to 4 variants of the next rank. All but the last
    copy the stats of the item they replace (same slot, previous set) and add
    the new point(s) at random. The last variant rolls every point fresh.
  - Each point is one level of a stat; its bonus is level * amountOnItems
    (CH2.STATS). A stat's level never changes after purchase.
  - Every distinct stat on an item also adds its itemDamageBoost to the item's
    damage. So "buy the highest damage" quietly favors Haste, Total Mana, Mana
    Regeneration and Total Energy (0.3 each) and never favors the gold stats
    (0), whatever path you're on.

Cid's paths are detected from the trait each path's root node adds. Those
traits don't persist through ascension, so only this ascension's path shows.

This module is pure: no I/O. ch2bot/game.py reads the variants and traits.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Stats that can roll on Cid's items: CH2.STATS entries with
# appearsInAllItemSlots, minus Treasure Chest Chance, which Cid excludes.
STAT_NAMES: dict[int, str] = {
    0: "Gold Received",
    3: "Critical Damage",
    4: "Haste",
    5: "Mana Regeneration",
    8: "Clickable Gold",
    9: "Click Damage",
    11: "Monster Gold",
    13: "Total Mana",
    14: "Total Energy",
    17: "Treasure Chest Gold",
    31: "Auto Attack Damage",
}
GOLD = 0
CRIT_DAMAGE = 3
HASTE = 4
MANA_REGEN = 5
CLICKABLE_GOLD = 8
CLICK_DAMAGE = 9
MONSTER_GOLD = 11
TOTAL_MANA = 13
TOTAL_ENERGY = 14
CHEST_GOLD = 17
AUTO_ATTACK_DAMAGE = 31
# GOLD, CRIT_DAMAGE, HASTE, MANA_REGEN, CLICKABLE_GOLD, CLICK_DAMAGE = 0, 3, 4, 5, 8, 9
# MONSTER_GOLD, TOTAL_MANA, TOTAL_ENERGY, CHEST_GOLD, AUTO_ATTACK_DAMAGE = (
#     11,
#     13,
#     14,
#     17,
#     31,
# )

# The trait each path's root node adds ("0H", "0G", "0R", "0C" in Cid's tree).
PATH_TRAITS: dict[str, str] = {
    "haste": "DistributedBigClicks",
    "gold": "Resplode",
    "energy": "Discharge",
    "crit": "EnhancedPrecision",
}

# Stat priority per path, most wanted first. Stats not listed don't count, and
# when the listed stats don't separate the variants, the first catalog slot wins.
PRIORITIES: dict[str, list[int]] = {
    "haste": [TOTAL_ENERGY, TOTAL_MANA, CLICK_DAMAGE, HASTE, GOLD],
    # Gold scales the whole run's economy; clickables are frequent here.
    "gold": [
        GOLD,
        MONSTER_GOLD,
        TOTAL_ENERGY,
        CLICK_DAMAGE,
        HASTE,
        AUTO_ATTACK_DAMAGE,
        CLICKABLE_GOLD,
    ],
    "crit": [
        TOTAL_ENERGY,
        MANA_REGEN,
        TOTAL_MANA,
        CRIT_DAMAGE,
        CLICK_DAMAGE,
        AUTO_ATTACK_DAMAGE,
        HASTE,
    ],
    # "crit": [HASTE, TOTAL_ENERGY, MANA_REGEN, TOTAL_MANA, CRIT_DAMAGE, CLICK_DAMAGE],
    # Discharge turns spent energy into damage; Autoattackstorm auto-attacks.
    "energy": [TOTAL_ENERGY, AUTO_ATTACK_DAMAGE, MANA_REGEN, TOTAL_MANA, HASTE],
}


@dataclass
class Variant:
    index: int  # position in the catalog
    damage: float
    stats: dict[int, int] = field(default_factory=dict)  # stat id -> points


def detect_path(traits: dict[str, float | None]) -> str | None:
    """The path whose root trait is set, or None if none or several are."""
    found = [p for p, t in PATH_TRAITS.items() if (traits.get(t) or 0) > 0]
    return found[0] if len(found) == 1 else None


def score(v: Variant, path: str) -> tuple:
    """Sort key: points in each priority stat, in order, then the earlier slot."""
    return (*(v.stats.get(s, 0) for s in PRIORITIES.get(path, [])), -v.index)


def choose(variants: list[Variant], path: str | None) -> Variant | None:
    """The variant to buy. With no known path this is the most damage, as before."""
    if not variants:
        return None
    if path is None:
        return max(variants, key=lambda v: (v.damage, -v.index))
    return max(variants, key=lambda v: score(v, path))


def describe_stats(stats: dict[int, int]) -> str:
    return (
        ", ".join(
            f"{STAT_NAMES.get(s, f'stat {s}')} {n}"
            for s, n in sorted(stats.items(), key=lambda kv: -kv[1])
        )
        or "no stats"
    )
