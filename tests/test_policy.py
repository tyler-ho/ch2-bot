"""The policy is pure (State -> Action), so these tests build states by hand."""

from ch2bot.policy import (Buy, Item, State, Upgrade, Wait, cold_start, decide, greedy,
                           next_stop)


def item(i: int, rank: int, level: int, cost: float = 1.0) -> Item:
    return Item(i, (rank - 1) // 8 + 1, (rank - 1) % 8 + 1, level, cost,
                level_cost=cost, rank=rank)


def test_next_stop():
    assert [next_stop(x) for x in (1, 9, 10, 17, 109)] == [10, 10, 20, 20, 110]


def test_opening_script_runs_in_order():
    """With unlimited gold, the opening plays exactly as scripted, then hands off."""
    items: list[Item] = []
    trace = []
    while True:
        s = State(1e300, items, 1.0)
        a = cold_start(s)
        if a is None:
            break
        if isinstance(a, Buy):
            trace.append("buy")
            items.append(item(len(items), len(items) + 1, 1))
        else:
            it = items[a.item_id]
            trace.append((a.item_id, it.level, a.to_level))
            it.level = a.to_level

    singles = [(0, lvl, lvl + 1) for lvl in range(1, 10)]   # one level at a time to 10
    assert trace == (["buy"] + singles + ["buy"]
                     + [(0, 10, 20), (1, 1, 10), (0, 20, 30), "buy"]
                     + [(0, 30, 40), (1, 10, 20), (2, 1, 10), (0, 40, 50)])
    assert [it.level for it in items] == [50, 20, 10]


def test_opening_saves_when_it_cant_afford_the_step():
    a = cold_start(State(0.5, [item(0, 1, 4, cost=3.0)], 1.0))
    assert isinstance(a, Wait) and a.needed == 3.0 and a.to_level == 5


def test_greedy_takes_the_cheapest_chunk():
    items = [item(0, 1, 40, cost=5.0), item(1, 2, 20, cost=2.0), item(2, 3, 10, cost=9.0)]
    assert greedy(State(100.0, items, None)) == Upgrade(1, 30)


def test_greedy_only_considers_the_five_most_recent_items():
    items = [item(0, 1, 50, cost=0.1)]                       # cheapest, but 6th most recent
    items += [item(i, i + 1, 30, cost=float(i)) for i in range(1, 6)]
    assert greedy(State(100.0, items, None)) == Upgrade(1, 40)


def test_items_at_the_cap_drop_out():
    items = [item(0, 1, 120, cost=0.1), item(1, 2, 60, cost=5.0)]
    assert greedy(State(100.0, items, None)) == Upgrade(1, 70)


def test_buying_is_only_an_option_once_the_newest_reaches_20():
    items = [item(0, 1, 40, cost=5.0), item(1, 2, 10, cost=6.0)]
    assert greedy(State(100.0, items, next_item_cost=0.1)) == Upgrade(0, 50)
    items[1].level = 20
    assert greedy(State(100.0, items, next_item_cost=0.1)) == Buy()


def test_a_cheaper_chunk_still_beats_buying():
    items = [item(0, 1, 40, cost=1.0), item(1, 2, 20, cost=6.0)]
    assert greedy(State(100.0, items, next_item_cost=2.0)) == Upgrade(0, 50)


def test_greedy_saves_for_the_cheapest_step_instead_of_spending_elsewhere():
    items = [item(0, 1, 40, cost=50.0), item(1, 2, 20, cost=60.0)]
    a = greedy(State(10.0, items, next_item_cost=30.0))
    assert isinstance(a, Wait) and a.needed == 30.0 and a.item_id is None


def test_the_eighth_item_of_a_set_goes_to_50_before_buying():
    items = [item(i, i + 1, 100 - 10 * i, cost=1e9) for i in range(8)]  # rank 8 is newest
    items[-1].level = 20
    assert not isinstance(greedy(State(1e12, items, next_item_cost=1.0)), Buy)
    items[-1].level = 50
    assert greedy(State(1e12, items, next_item_cost=1.0)) == Buy()


def test_regression_set_two_with_affordable_steps():
    """From a real game state: the old staircase sat on its gold here. Greedy
    should take the ring 10 -> 20, which unlocks buying the next item."""
    items = [item(4, 5, 100, 4.783e25), item(5, 6, 120, 4.300e29), item(6, 7, 120, 2.373e32),
             item(7, 8, 120, 1.542e35), item(0, 9, 90, 3.080e39), item(1, 10, 60, 3.635e38),
             item(2, 11, 40, 9.523e38), item(3, 12, 10, 1.449e38)]
    s = State(9.762e38, items, 2.364e38)
    assert decide(s) == Upgrade(3, 20)
    ring = items[-1]
    ring.level, ring.chunk_cost = 20, 3.2e38   # its next chunk now costs more than the pants
    s.gold -= 1.449e38
    assert decide(s) == Buy()
