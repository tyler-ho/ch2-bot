"""Catalog variant choice: pure rules, and the adapter reading stats from a fake game."""

from ch2bot import catalog
from ch2bot.catalog import (CLICK_DAMAGE, GOLD, HASTE, MONSTER_GOLD, TOTAL_ENERGY, Variant,
                            choose, detect_path)
from ch2bot.game import BridgeGame
from tests.fakes import FakeGame
from tests.test_game import REAL_SLOTS


def test_detects_the_path_from_its_root_trait():
    assert detect_path({"DistributedBigClicks": 1}) == "haste"
    assert detect_path({"Resplode": 1, "DistributedBigClicks": 0}) == "gold"


def test_no_path_or_an_ambiguous_one_means_none():
    assert detect_path({}) is None
    assert detect_path({"Resplode": None}) is None
    assert detect_path({"Resplode": 1, "Discharge": 1}) is None


def test_first_priority_stat_wins_even_over_damage():
    vs = [Variant(0, 2.0, {GOLD: 2}), Variant(1, 1.0, {GOLD: 1, TOTAL_ENERGY: 1})]
    assert choose(vs, "haste").index == 1


def test_priorities_are_compared_in_order():
    # Same total energy: the next stats in the haste list decide, in order.
    vs = [Variant(0, 1.0, {TOTAL_ENERGY: 2, HASTE: 3}), Variant(1, 1.0, {TOTAL_ENERGY: 2, CLICK_DAMAGE: 1})]
    assert choose(vs, "haste").index == 1


def test_ties_on_the_priority_stats_go_to_the_first_slot():
    vs = [Variant(0, 1.0, {MONSTER_GOLD: 1}), Variant(1, 1.5, {MONSTER_GOLD: 1})]
    assert choose(vs, "gold").index == 0
    # Stats outside the list don't count either: still a tie, still slot 0.
    vs = [Variant(0, 1.0, {TOTAL_ENERGY: 1}), Variant(1, 1.0, {GOLD: 3})]
    assert choose(vs, "crit").index == 0


def test_without_a_path_the_most_damage_wins():
    vs = [Variant(0, 1.0, {MONSTER_GOLD: 1}), Variant(1, 1.5, {MONSTER_GOLD: 1})]
    assert choose(vs, None).index == 1
    assert choose([], "gold") is None


def test_every_priority_stat_can_roll_on_items():
    for path, prio in catalog.PRIORITIES.items():
        assert prio and all(s in catalog.STAT_NAMES for s in prio), path


def game_with_catalog(path_setting="auto", **traits):
    fake = FakeGame(slots=REAL_SLOTS, next_rank=13)
    fake.catalog = [1.0, 1.1, 1.3, 1.0]
    fake.catalog_bonuses = [[(GOLD, 1), (HASTE, 1)], [(GOLD, 2)],
                            [(TOTAL_ENERGY, 2)], [(GOLD, 1), (MONSTER_GOLD, 1)]]
    fake.traits = traits
    bot = BridgeGame(fake, live=True, path=path_setting)
    bot.read_state()
    return fake, bot


def test_buys_by_the_detected_paths_priority():
    fake, bot = game_with_catalog(Resplode=1)
    assert bot.path == "gold"
    bot.buy_next_item()
    assert fake.calls[-1] == ("purchaseCatalogItem", (1,))   # 2 gold beats 1 gold + extras


def test_haste_path_takes_the_total_energy_variant():
    fake, bot = game_with_catalog(DistributedBigClicks=1)
    bot.buy_next_item()
    assert fake.calls[-1] == ("purchaseCatalogItem", (2,))


def test_without_a_path_it_buys_the_most_damage_and_reads_no_stats():
    fake, bot = game_with_catalog()
    assert bot.path is None
    assert bot.best_catalog_index() == 2
    assert bot._variants is None


def test_path_setting_overrides_detection():
    _, bot = game_with_catalog("energy", Resplode=1)
    assert bot.path == "energy" and bot.best_catalog_index() == 2
    _, bot = game_with_catalog("none", Resplode=1)
    assert bot.path is None and bot.best_catalog_index() == 2
