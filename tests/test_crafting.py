"""The crafting policy (pure) and its adapter, against a fake game (tests/fakes.py)."""

import math

import pytest

from ch2bot import crafting
from ch2bot.crafting import (LN10, Artifact, Craft, CraftState, Settings, Upgrade, Wait, decide,
                             ln_gain, ln_multiplier, log10_of, plan)
from ch2bot.crafting_io import CraftingController, CraftingReader, report
from tests.fakes import STAT_CLICK_DAMAGE, STAT_DAMAGE, STAT_GOLD, FakeArtifact, FakeGame, big

WEIGHTS = {STAT_DAMAGE: 1.0, STAT_CLICK_DAMAGE: 1.0}


def art(aid, power, level, cost, stat=STAT_DAMAGE, slot=None, name=None):
    return Artifact(aid, name or f"artifact {aid}", stat, aid if slot is None else slot,
                    log10_of(power), level, log10_of(cost))


def state(arts, cores=0, world=1, equipped=None, last_visible=None, expansions=0):
    if equipped is None:   # every crafted one equipped in its own slot
        equipped = {a.slot: a.id for a in arts if a.level > 0}
    return CraftState(tuple(arts), max(a.id for a in arts) if last_visible is None
                      else last_visible, expansions, log10_of(cores), world, equipped)


# ---- log-space numbers ------------------------------------------------------

@pytest.mark.parametrize("text, lg", [
    ("2.002174e1391", math.log10(2.002174) + 1391),
    ("4.332939e1396", math.log10(4.332939) + 1396),
    ("1.5e-7", math.log10(1.5) - 7),
    ("13082", math.log10(13082)),
    ("0.03", math.log10(0.03)),
    ("1e400", 400.0),
    (39954, math.log10(39954)),
    (2.5, math.log10(2.5)),
])
def test_bignumber_strings_parse_to_log10(text, lg):
    assert log10_of(text) == pytest.approx(lg, abs=1e-12)


def test_zero_is_minus_infinity_and_junk_is_rejected():
    assert log10_of("0") == float("-inf") and log10_of(0) == float("-inf")
    for bad in ("abc", "-5", None, "1e", "NaN"):
        with pytest.raises(ValueError):
            log10_of(bad)


@pytest.mark.parametrize("lg", [0.0, 3.5, 12.25, 307.9, 308.5, 1391.3, 1e5 + 0.7, -7.2])
def test_log10_round_trips_through_bignumber_text(lg):
    assert log10_of(big(lg)) == pytest.approx(lg, abs=1e-6)
    assert log10_of(crafting.format_log10(lg).replace(",", "")) == pytest.approx(lg, abs=0.01)


def test_subtraction_in_log_space():
    assert 10 ** crafting.log10_sub(math.log10(50), math.log10(20)) == pytest.approx(30)
    big_a = 1391 + math.log10(2)
    assert crafting.log10_sub(big_a, 1391.0) == pytest.approx(1391.0)   # 2e1391 - 1e1391
    assert crafting.log10_sub(5.0, 5.0) == float("-inf")


# ---- formulas ---------------------------------------------------------------

def test_multiplier_formula_matches_the_games_numbers():
    # 1 + p' * L, with p' = power^(2^E): the game's currentMultipliers.
    assert math.exp(ln_multiplier(math.log10(2.566097), 0, 52)) == pytest.approx(1 + 2.566097 * 52)
    assert math.exp(ln_multiplier(math.log10(0.03), 0, 68)) == pytest.approx(3.04)
    assert ln_multiplier(math.log10(3.0), 0, 0) == 0.0                     # uncrafted: x1
    # One expansion squares the power: 1 + 2.566097^2 * 52.
    assert math.exp(ln_multiplier(math.log10(2.566097), 1, 52)) == \
        pytest.approx(1 + 2.566097 ** 2 * 52)
    # Two: power^4, where float would overflow (powers reach 1e226).
    lg = ln_multiplier(226 + math.log10(1.527319), 2, 3) / LN10
    assert lg == pytest.approx(4 * (226 + math.log10(1.527319)) + math.log10(3))


@pytest.mark.parametrize("expansions", [0, 1, 2])
def test_reader_formula_reproduces_currentMultipliers(expansions):
    fake = FakeGame()
    fake.expansions = expansions
    fake.give_artifact(1, 52)
    fake.give_artifact(2, 5)
    fake.give_artifact(0, 68)
    r = CraftingReader(fake)
    s = r.read()
    for a in s.artifacts:
        game = log10_of(big(fake.art_multiplier(a.id)))   # what the game reports
        assert a.log10_multiplier == pytest.approx(game, abs=1e-6)
        assert ln_multiplier(a.log10_power, expansions, a.level) / LN10 == \
            pytest.approx(a.log10_multiplier, abs=1e-6)
    assert r.mismatches == []


def test_reader_flags_a_game_that_disagrees_with_the_formulas():
    fake = FakeGame()
    fake.give_artifact(1, 52)
    fake.art_multiplier = lambda i: 3.0                 # x1000: not 1 + p'L
    r = CraftingReader(fake)
    r.read()
    assert any("multiplier" in m for m in r.mismatches)


def test_gain_is_stable_at_both_extremes():
    # First craft: ln(1 + p').
    assert ln_gain(math.log10(2.0), 0, 0) == pytest.approx(math.log(3))
    # Huge p'L: tends to ln((L+1)/L), with no overflow or cancellation.
    assert ln_gain(1391.0, 0, 9) == pytest.approx(math.log(10 / 9), rel=1e-12)
    assert ln_gain(1391.0, 0, 0) == pytest.approx(1391 * LN10)
    # Tiny p': about p'.
    assert ln_gain(-200.0, 0, 3) == pytest.approx(1e-200, rel=1e-6)
    # Agrees with the naive formula where floats are fine.
    p, L = 1.429945, 5
    assert ln_gain(math.log10(p), 0, L) == pytest.approx(math.log((1 + p * (L + 1)) / (1 + p * L)))


# ---- ranking ----------------------------------------------------------------

def test_worked_example_from_the_game_ranks_cuirass_then_buttercup_then_gloves():
    gloves = art(1, "2.566097", 52, "13082", STAT_DAMAGE, slot=5, name="Gloves")
    cuirass = art(2, "1.429945", 5, "39954", STAT_CLICK_DAMAGE, slot=2, name="Cuirass")
    buttercup = art(0, "0.03", 68, "3264", STAT_DAMAGE, slot=1, name="Buttercup")
    p = plan(state([gloves, cuirass, buttercup], cores="1e6"), Settings(WEIGHTS))
    assert [c.artifact.name for c in p.candidates] == ["Cuirass", "Buttercup", "Gloves"]
    assert p.action == Upgrade(2)


def test_ratio_falls_with_level_within_one_artifact():
    ratios = [crafting.candidate(art(0, "2", L, str(10 * 1.1 ** L)), state([art(0, "2", L, "1")]),
                                 Settings(WEIGHTS)).log10_ratio for L in range(1, 30)]
    assert ratios == sorted(ratios, reverse=True)


def test_weights_scale_gain_and_zero_weight_stats_are_excluded():
    gold = art(0, "50", 0, "10", STAT_GOLD)
    click = art(1, "2", 0, "10", STAT_CLICK_DAMAGE)
    p = plan(state([gold, click], cores=100), Settings({STAT_CLICK_DAMAGE: 0.5}))
    assert [c.artifact.id for c in p.candidates] == [1]
    assert p.candidates[0].gain == pytest.approx(0.5 * math.log(3))
    assert (gold, "stat weight 0") in p.excluded


# ---- the horizon ------------------------------------------------------------

def horizon_case(cost_better, cost_worse="5", cores=0, world=1, k=5.0):
    """Two uncrafted artifacts: 0 has the better gain per core."""
    better = art(0, "1e1000000", 0, cost_better)     # gain ln(1 + 1e1000000) ~ 2.3e6
    worse = art(1, "0.001", 0, cost_worse)           # gain ~ 0.001
    return plan(state([better, worse], cores=cores, world=world), Settings(WEIGHTS, k))


def test_a_better_candidate_beyond_the_horizon_is_skipped():
    p = horizon_case(cost_better="1e9")              # 1e8 boss rewards away at 10 each
    assert [c.artifact.id for c in p.candidates] == [0, 1]   # 0 is better per core...
    assert not p.candidates[0].feasible                      # ...but out of reach
    assert [c.artifact.id for c in p.skipped] == [0]
    a = p.action
    assert isinstance(a, Wait) and a.id == 1 and a.bosses == pytest.approx(0.5)
    assert a.reason == "crafting: saving to craft artifact 1 (needs about 0.5 boss rewards)"


def test_a_better_candidate_inside_the_horizon_is_waited_for_and_nothing_else_is_bought():
    p = horizon_case(cost_better="40", cores=10)     # needs 30 more = 3 boss rewards
    assert isinstance(p.action, Wait) and p.action.id == 0
    assert p.action.bosses == pytest.approx(3.0)
    assert p.candidates[1].affordable                # the worse one is affordable, but waits


def test_an_affordable_best_candidate_is_bought():
    assert horizon_case(cost_better="40", cores=40).action == Craft(0)


def test_horizon_boundary_counts_boss_kills_at_this_worlds_reward():
    # World 1: 10 cores per boss. Exactly K = 5 rewards away is within reach.
    assert horizon_case(cost_better="60", cores=10).candidates[0].feasible
    assert not horizon_case(cost_better="60.001", cores=10).candidates[0].feasible
    # World 21: 10 * 1.05^20 ~ 26.53 per boss, so the same gap is within 5.
    assert horizon_case(cost_better="120", cores=10, world=21).candidates[0].feasible
    # K = 0: only what's affordable now.
    assert horizon_case(cost_better="11", cores=10, k=0).skipped


def test_waits_with_a_reason_when_nothing_is_within_reach():
    p = horizon_case(cost_better="1e300", cost_worse="1e1390")
    a = p.action
    assert isinstance(a, Wait) and a.id == 0 and "nothing within 5 boss rewards" in a.reason
    assert "1.00e299 boss rewards" in a.reason


def test_huge_costs_beyond_float_range_rank_without_overflow():
    a = art(0, "2.605522e157", 0, "2.002174e1391")
    b = art(1, "1.527319e226", 0, "4.332939e1396")
    p = plan(state([a, b], cores="1e1391"), Settings(WEIGHTS))
    assert all(math.isfinite(c.log10_ratio) for c in p.candidates)
    assert p.candidates[0].artifact.id == 0          # a 5-digit-smaller cost wins
    assert p.candidates[0].bosses == math.inf        # ~1e1390 bosses: just "inf"


# ---- exclusions -------------------------------------------------------------

def test_artifacts_in_storage_are_not_upgraded():
    stored = art(0, "2", 10, "5")
    p = plan(state([stored], cores=100, equipped={}), Settings(WEIGHTS))
    assert p.candidates == () and (stored, "in storage (not equipped)") in p.excluded
    assert isinstance(p.action, Wait)


def test_crafts_into_occupied_slots_are_excluded_but_reported_as_swaps():
    weak = art(0, "0.03", 2, "5", slot=1)            # x1.06 in slot 1
    strong = art(1, "3", 0, "5", slot=1)             # would be x4 at L1, same slot
    weaker = art(2, "0.01", 0, "5", slot=1)          # x1.01: no better than the equipped one
    p = plan(state([weak, strong, weaker], cores=100), Settings(WEIGHTS))
    assert [c.artifact.id for c in p.candidates] == [0]
    assert (strong, "slot 1 occupied") in p.excluded
    assert [(w.artifact.id, w.replaces.id) for w in p.swaps] == [(1, 0)]


def test_locked_artifacts_are_not_candidates():
    p = plan(state([art(0, "2", 0, "5"), art(1, "9", 0, "5")], cores=100, last_visible=0),
             Settings(WEIGHTS))
    assert [c.artifact.id for c in p.candidates] == [0] and p.excluded[0][1] == "locked"


def test_parse_weight_accepts_names_with_or_without_the_prefix():
    assert crafting.parse_weight("click_damage=0.7") == ("STAT_CLICK_DAMAGE", 0.7)
    assert crafting.parse_weight("STAT_GOLD=0") == ("STAT_GOLD", 0.0)
    with pytest.raises(ValueError):
        crafting.parse_weight("DAMAGE")


# ---- the adapter and fake game ----------------------------------------------

def test_reader_reads_levels_costs_equipment_and_stat_ids_from_the_game():
    fake = FakeGame()
    fake.give_artifact(1, 52)                        # Gloves, slot 5
    fake.give_artifact(2, 5)                         # Cuirass, slot 2
    fake.give_artifact(0, 68, equip=False)           # Buttercup, in storage
    fake.give_item(slot=1, stat=4)                   # a rolled item: artifactId 0, not an artifact
    fake.forge_cores, fake.world = math.log10(5e4), 3
    r = CraftingReader(fake)
    s = r.read()
    assert r.weights == {STAT_DAMAGE: 1.0, STAT_CLICK_DAMAGE: 1.0}
    # Unlocked 0-3, plus the next (locked) one.
    assert [(a.id, a.level) for a in s.artifacts] == [(0, 68), (1, 52), (2, 5), (3, 0), (4, 0)]
    assert 10 ** s.artifact(1).log10_cost == pytest.approx(13082)
    assert 10 ** s.artifact(0).log10_cost == pytest.approx(3264)
    assert s.equipped == {5: 1, 2: 2, 1: None}
    assert s.last_visible == 3 and s.world == 3
    assert 10 ** s.log10_forge_cores == pytest.approx(5e4)


def test_unreadable_equipment_is_an_error_not_an_empty_slot():
    fake = FakeGame()
    del fake.equipped[3]
    with pytest.raises(RuntimeError):
        CraftingReader(fake).read()


def test_fake_upgrade_or_purchase_behaves_like_the_game():
    fake = FakeGame()
    fake.forge_cores = math.log10(100)
    fake.call("currentCharacter.artifacts.upgradeOrPurchase", 0)   # craft Buttercup for 5
    assert fake.art_levels[0] == 1 and fake.equipped[1] == 0 and fake.last_visible == 1
    assert 10 ** fake.forge_cores == pytest.approx(95)
    fake.give_artifact(4, 1)                         # Wand: slot 0
    fake.call("currentCharacter.artifacts.upgradeOrPurchase", 1)   # Gloves into empty slot 5
    assert fake.equipped[5] == len(fake.ethereal) - 1
    # The game's trap: at level 1, an unaffordable upgrade still makes a new item.
    fake.forge_cores = float("-inf")
    n = len(fake.ethereal)
    fake.call("currentCharacter.artifacts.upgradeOrPurchase", 4)
    assert fake.art_levels[4] == 1 and len(fake.ethereal) == n + 1 and fake.storage


def methods(fake):
    return [m for m, _ in fake.calls]


def test_dry_run_reports_without_spending_and_prints_each_decision_once():
    fake = FakeGame()
    fake.forge_cores = math.log10(100)
    c = CraftingController(fake, live=False, interval=0.0)
    first = c.tick()
    assert first == ["crafting: would craft Cid's Buttercup (Damage) for 5 of 100 forge cores"]
    assert c.tick() == []                            # same decision: printed once
    assert "upgradeOrPurchase" not in methods(fake) and "gte" not in methods(fake)
    assert fake.art_levels == {}


def test_live_crafts_rereads_and_keeps_going_until_it_must_wait():
    fake = FakeGame()
    fake.forge_cores = math.log10(200)
    c = CraftingController(fake, live=True, interval=0.0)
    lines = c.tick()
    assert lines[0] == ("crafting: crafted Cid's Buttercup L0 -> L1 for 5 forge cores "
                        "(equipped); 195 left")
    assert fake.art_levels[0] >= 1 and fake.equipped[1] != -1
    # Every spend was checked with the game's own comparison first.
    calls = [m for m in methods(fake) if m in ("gte", "upgradeOrPurchase")]
    assert calls[:2] == ["gte", "upgradeOrPurchase"] and calls.count("gte") >= calls.count(
        "upgradeOrPurchase")
    assert lines[-1].startswith("crafting: saving") or lines[-1].startswith("crafting: nothing")


def test_live_never_calls_upgrade_or_purchase_when_the_game_says_unaffordable():
    class Stingy(FakeGame):
        def call(self, path, *args):
            if path.endswith("forgeCores.gte"):
                self.calls.append(("gte", args))
                return False                         # the game disagrees with our estimate
            return super().call(path, *args)

    fake = Stingy()
    fake.forge_cores = math.log10(100)
    fake.give_artifact(4, 1)                         # level 1: the duplicate-item trap
    fake.art_levels[4] = 1
    n = len(fake.ethereal)
    c = CraftingController(fake, live=True, interval=0.0)
    lines = c.tick()
    assert "upgradeOrPurchase" not in methods(fake) and len(fake.ethereal) == n
    assert any("couldn't afford" in line for line in lines)
    assert not any("couldn't afford" in line for line in c.tick())   # said once


def test_a_game_error_skips_the_tick_instead_of_crashing():
    class Busy(FakeGame):
        busy = True

        def snapshot(self, *paths):
            if self.busy:
                raise RuntimeError("snapshot failed: Error #1009")
            return super().snapshot(*paths)

    fake = Busy()
    c = CraftingController(fake, live=True, interval=0.0)
    assert c.tick() == ["crafting: game busy (snapshot failed: Error #1009); skipping until it "
                        "responds"]
    assert c.tick() == []                            # still busy: said once
    fake.busy = False
    assert c.tick()                                  # back to deciding


def test_skips_and_swaps_are_logged_once():
    fake = FakeGame()
    fake.give_artifact(0, 1)                         # Buttercup in slot 1
    fake.give_artifact(1, 1)                         # Gloves in slot 5
    # Bronze Ring competes with Buttercup for slot 1; Cuirass costs 1e40, a
    # worse ratio than anything else, so it's out of reach but not worth a note.
    fake.artifacts[3] = FakeArtifact("Cid's Bronze Ring", "2.737676e0", STAT_DAMAGE, 1, "1e6")
    fake.artifacts[2] = FakeArtifact("Cid's Cuirass", "1e6", STAT_CLICK_DAMAGE, 2, "1e40")
    fake.last_visible = 3
    fake.forge_cores = math.log10(10)                # Gloves L1 -> L2 costs 102: 9.2 bosses
    c = CraftingController(fake, live=False, horizon=5, interval=0.0)
    lines = c.tick()
    assert lines == [
        "crafting: skipped upgrade Treebeast's Forest Gloves to L2: needs about 9.2 boss "
        "rewards (horizon 5)",
        "crafting: would need a swap: Cid's Bronze Ring (Damage, x3.74 at L1) beats Cid's "
        "Buttercup (Damage, x1.03) in slot 1; it'd go to storage if crafted now, so swap by hand",
        "crafting: would upgrade Cid's Buttercup L1 -> L2 (Damage) for 6 of 10 forge cores",
    ]
    assert c.tick() == []


def test_report_lists_candidates_exclusions_and_the_decision():
    fake = FakeGame()
    fake.give_artifact(1, 52)
    fake.give_artifact(2, 5)
    fake.give_artifact(0, 68)
    fake.forge_cores = math.log10(5e4)
    r = CraftingReader(fake)
    s = r.read()
    text = report(s, plan(s, Settings(r.weights)), r, 5)
    assert "Cid's Cuirass" in text and "CHOSEN" in text and "Click Damage" in text
    assert "decision: crafting: would upgrade Cid's Cuirass L5 -> L6" in text
    assert "excluded: locked" not in text or "Cid's Wand" in text


def test_default_horizon_is_30_boss_kills():
    assert crafting.DEFAULT_HORIZON == 30 and Settings(WEIGHTS).horizon == 30
    # 29 boss rewards short (world 1: 10 each) is within the default; 31 isn't.
    near = art(0, "1e1000000", 0, "290")
    far = art(0, "1e1000000", 0, "310")
    assert plan(state([near]), Settings(WEIGHTS)).candidates[0].feasible
    assert not plan(state([far]), Settings(WEIGHTS)).candidates[0].feasible


def test_decide_is_plan_action():
    s = state([art(0, "2", 0, "5")], cores=10)
    assert decide(s, Settings(WEIGHTS)) == plan(s, Settings(WEIGHTS)).action == Craft(0)
