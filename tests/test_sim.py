"""Whole-game behavior on the toy economy."""

from ch2bot.policy import State, recent
from ch2bot.sim import FakeGame, run


def test_greedy_forms_a_staircase_on_its_own():
    """No offsets are hardcoded, but each buy should find the recent items in
    descending order (older items further along), with the newest at its buy
    threshold."""
    game = FakeGame(n_items=24)
    snapshots: list[list[int]] = []
    run(game, on_buy=lambda s: snapshots.append([it.level for it in recent(s.items)]))

    assert len(snapshots) == 24
    for levels in snapshots[5:]:              # past the opening
        assert levels == sorted(levels, reverse=True)
        assert levels[-1] in (20, 50)         # 50 when the newest is the 8th of a set


def test_everything_is_eventually_bought():
    game = FakeGame(n_items=12)
    run(game)
    assert len(game.levels) == 12
    assert State(game.gold, [], None) is not None
