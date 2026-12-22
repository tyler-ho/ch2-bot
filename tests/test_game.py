"""The live adapter and clickable collector, against a fake game (tests/fakes.py)."""

from ch2bot.game import BridgeGame, ClickableCollector
from ch2bot.policy import Buy, Upgrade, decide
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
