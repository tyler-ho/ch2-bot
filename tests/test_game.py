"""The live adapter and clickable collector, against a fake game (tests/fakes.py)."""

from ch2bot.game import BridgeGame, ClickableCollector
from ch2bot.policy import Buy, Upgrade, Wait, decide
from tests.fakes import INV, FakeGame, chunk_cost, item_price

# From a real save: set 2 (ranks 9-12) plus leftovers from set 1 (ranks 5-8).
REAL_SLOTS = {0: (9, 90), 1: (10, 60), 2: (11, 40), 3: (12, 10),
              4: (5, 100), 5: (6, 110), 6: (7, 110), 7: (8, 110)}


def methods(fake: FakeGame) -> list[str]:
    return [m for m, _ in fake.calls]


def test_reads_items_oldest_first_with_set_and_position():
    s = BridgeGame(FakeGame(slots=REAL_SLOTS, next_rank=13)).read_state()
    assert [it.rank for it in s.items] == list(range(5, 13))
    newest = s.items[-1]
    assert (newest.id, newest.set_index, newest.slot, newest.level) == (3, 2, 4, 10)
    assert newest.chunk_cost == chunk_cost(12, 10, 10)
    assert s.next_item_cost == item_price(13)


def test_switches_the_game_to_x10_purchases():
    fake = FakeGame(slots={0: (1, 34)}, next_rank=2, x10=False)
    s = BridgeGame(fake).read_state()
    assert fake.x10 and "setUpgradeToNextMultiplier" in methods(fake)
    assert s.items[0].chunk_cost == chunk_cost(1, 34, 6)   # the whole chunk to 40


def test_upgrade_passes_the_item_object_and_level_count():
    fake = FakeGame(slots=REAL_SLOTS, next_rank=13)
    bot = BridgeGame(fake, live=True)
    bot.read_state()
    bot.upgrade(3, 20)
    assert fake.calls[-1] == ("levelUpItem", ({"$path": f"{INV}.3"}, 10))
    assert fake.slots[3] == [12, 20]


def test_buys_the_highest_damage_variant():
    fake = FakeGame(slots=REAL_SLOTS, next_rank=13)
    bot = BridgeGame(fake, live=True)
    bot.read_state()
    bot.buy_next_item()
    assert fake.calls[-1] == ("purchaseCatalogItem", (2,))
    assert fake.slots[4] == [13, 1]                         # rank 13 replaced rank 5


def test_dry_run_never_spends():
    fake = FakeGame(slots=REAL_SLOTS, next_rank=13)
    bot = BridgeGame(fake, live=False)
    bot.read_state()
    bot.upgrade(3, 20)
    bot.buy_next_item()
    assert not {"levelUpItem", "purchaseCatalogItem"} & set(methods(fake))


def test_single_level_price_is_fetched_only_while_leveling_one_at_a_time():
    fake = FakeGame(slots={0: (1, 4)}, next_rank=2)
    assert BridgeGame(fake).read_state().items[0].level_cost is not None
    fake = FakeGame(slots={0: (1, 14), 1: (2, 1)}, next_rank=3)
    BridgeGame(fake).read_state()
    assert "costForNextLevel" not in methods(fake)


def discount_game(active: bool) -> FakeGame:
    fake = FakeGame(slots=REAL_SLOTS, next_rank=13)
    fake.traits = {"Resplode": 1, "HugeClickDiscount": 1}  # gold path, discount node
    if active:
        fake.buffs.add("Huge Click Discount")
    return fake


def test_gold_path_discount_halves_prices_and_waits_for_the_buff():
    s = BridgeGame(discount_game(active=False)).read_state()
    assert s.discount_active is False
    assert s.items[-1].chunk_cost == chunk_cost(12, 10, 10) / 2
    assert s.next_item_cost == item_price(13) / 2
    a = decide(s)
    assert isinstance(a, Wait) and "Huge Click Discount" in a.reason


def test_gold_path_discount_spends_while_the_buff_is_on():
    # The game already halves its prices while the buff runs; don't halve twice.
    s = BridgeGame(discount_game(active=True)).read_state()
    assert s.discount_active is True
    assert s.items[-1].chunk_cost == chunk_cost(12, 10, 10)
    assert isinstance(decide(s), (Buy, Upgrade))


def test_discount_is_ignored_off_the_gold_path_or_without_the_node():
    fake = discount_game(active=False)
    s = BridgeGame(fake, path="crit").read_state()
    assert s.discount_active is None and s.next_item_cost == item_price(13)
    fake.traits = {"Resplode": 1}
    assert BridgeGame(fake).read_state().discount_active is None


def test_fresh_run_end_to_end():
    """From an empty inventory: buy the weapon, level it one at a time, buy again."""
    fake = FakeGame()
    bot = BridgeGame(fake, live=True)
    for _ in range(12):
        a = decide(bot.read_state())
        if isinstance(a, Buy):
            bot.buy_next_item()
        elif isinstance(a, Upgrade):
            bot.upgrade(a.item_id, a.to_level)
    actions = [(m, a[1] if m == "levelUpItem" else None) for m, a in fake.calls
               if m in ("purchaseCatalogItem", "levelUpItem")]
    assert actions[:11] == [("purchaseCatalogItem", None)] + [("levelUpItem", 1)] * 9 \
        + [("purchaseCatalogItem", None)]


def test_clicks_a_room_clickable_once_while_it_pops():
    fake = FakeGame()
    fake.rooms[0]["id"] = 7
    c = ClickableCollector(fake, live=True, interval=0.0)
    assert c.tick() == ["collected clickable (room 0, left, id 7)"]
    assert c.tick() == []                       # still popping: don't click again
    assert methods(fake).count("onHitBoxClick") == 1


def test_pops_floating_clickables_until_none_are_left():
    fake = FakeGame()
    fake.floating = 2
    c = ClickableCollector(fake, live=True, interval=0.0)
    c.pop_gap = 0.0
    for _ in range(4):
        c.tick()
    assert fake.floating == 0 and methods(fake).count("pop") == 2


def test_dry_run_reports_clickables_without_clicking():
    fake = FakeGame()
    fake.rooms[1]["id"] = 3
    fake.floating = 1
    seen = ClickableCollector(fake, live=False, interval=0.0).tick()
    assert seen == ["would collect clickable (room 1, left, id 3)",
                    "would collect floating clickable (1 on screen)"]
    assert fake.calls == []


def test_speed_is_applied_and_reapplied_after_the_game_resets_it():
    from ch2bot.game import SpeedControl
    fake = FakeGame()
    speed = SpeedControl(fake, 5, interval=0.0)
    assert speed.tick() == "game speed set to 5x"
    assert fake.play_speed == 5 and fake.camera_lock
    assert speed.tick() is None                      # already at 5x: nothing to do
    fake.play_speed = 1                               # a world finished
    assert speed.tick() == "game reset its speed (a world ended); back to 5x"
    assert fake.play_speed == 5


def test_stopping_restores_normal_speed_and_the_camera_setting():
    from ch2bot.game import SpeedControl
    fake = FakeGame()
    fake.camera_lock = True                           # the player had it on already
    speed = SpeedControl(fake, 3, interval=0.0)
    speed.tick()
    speed.restore()
    assert fake.play_speed == 1 and fake.camera_lock is True


def test_an_old_mod_disables_speed_control_with_a_warning():
    from ch2bot.game import SpeedControl

    class OldMod(FakeGame):
        def get(self, path):
            if path.startswith("$game"):
                raise RuntimeError("get failed: ReferenceError: Error #1069: $game not found")
            return super().get(path)

    speed = SpeedControl(OldMod(), 5, interval=0.0)
    assert speed.tick().startswith("WARNING: speed control needs the updated mod")
    assert speed.tick() is None                       # disabled, quietly


def test_energy_path_pulses_pause_every_minute_and_at_each_boss_zone():
    from ch2bot.game import EnergyPauser
    fake = FakeGame()
    p = EnergyPauser(fake, live=True, period=3600.0)
    assert p.tick("energy") is None                   # first look: not a boss start
    fake.on_boss = True
    assert p.tick("energy") == "paused/unpaused the character (boss zone started)"
    assert fake.pauses == 1 and fake.paused is False   # unpaused right away
    assert p.tick("energy") is None                   # same boss zone: once only
    p.period = 0.0
    assert p.tick("energy") == "paused/unpaused the character (every 0s)"
    assert fake.pauses == 2 and fake.paused is False


def test_pause_pulse_only_on_the_energy_path_and_not_in_dry_runs():
    from ch2bot.game import EnergyPauser
    fake = FakeGame()
    assert EnergyPauser(fake, live=True, period=0.0).tick("gold") is None
    assert EnergyPauser(fake, live=False, period=0.0).tick("energy") == \
        "would pause/unpause the character (every 0s)"
    assert fake.pauses == 0


def test_pause_pulse_leaves_a_manual_pause_alone():
    from ch2bot.game import EnergyPauser
    fake = FakeGame()
    fake.paused = True                                 # the player paused
    assert "already paused" in EnergyPauser(fake, live=True, period=0.0).tick("energy")
    assert fake.paused is True and fake.pauses == 0


def test_a_failed_unpause_is_retried_before_anything_else():
    import pytest
    from ch2bot.game import EnergyPauser

    class Flaky(FakeGame):
        fail = True

        def call(self, path, *args):
            if path == "user.unpauseGame" and self.fail:
                self.fail = False
                raise RuntimeError("Error #1009")
            return super().call(path, *args)

    fake = Flaky()
    p = EnergyPauser(fake, live=True, period=0.0)
    with pytest.raises(RuntimeError):
        p.tick("energy")
    assert fake.paused is True
    assert p.tick("gold") == "unpaused the character (retry)"   # even off the path
    assert fake.paused is False
