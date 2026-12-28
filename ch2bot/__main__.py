"""Run the bot:

    python3 -m ch2bot                  # dry run: shows what it would do, spends nothing
    python3 -m ch2bot --live           # buys, upgrades, and collects clickables
    python3 -m ch2bot --opening greedy # skip the cold-start script
    python3 -m ch2bot --no-clickables
    python3 -m ch2bot --speed 5        # run the game at 5x, using its own speed setting
    python3 -m ch2bot --path gold      # pick catalog stats for a path (default: detect)
    python3 -m ch2bot --no-energy-pause  # energy path: skip the pause/unpause pulses
    python3 -m ch2bot --no-crafting    # don't spend forge cores on artifacts
    python3 -m ch2bot --craft-horizon 10  # save for artifacts up to 10 boss kills away
    python3 -m ch2bot.crafting         # print the crafting policy's ranking and exit

Start it before or after the game; the mod reconnects every 2 seconds.
Turn off any Automator gems that buy or level items while this runs, or the
two will fight over your gold.
"""

from __future__ import annotations

import argparse
import time

from . import catalog, crafting_io, policy
from .bridge import CH2Bridge
from .game import BridgeGame, ClickableCollector, EnergyPauser, SpeedControl, describe
from .policy import Buy, Upgrade, decide


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="actually buy, upgrade, and collect clickables")
    ap.add_argument("--poll", type=float, default=0.25, help="seconds between checks while waiting")
    ap.add_argument("--opening", choices=["script", "greedy"], default=policy.OPENING,
                    help="script: the cold-start script while 3 or fewer items are owned")
    ap.add_argument("--no-clickables", action="store_true", help="don't collect clickables")
    ap.add_argument("--path", choices=["auto", "none", *catalog.PRIORITIES], default="auto",
                    help="whose stat priority picks catalog variants: auto detects this "
                         "ascension's path, none buys the most damage")
    ap.add_argument("--speed", type=float, default=None,
                    help="run the game this many times faster (e.g. 2, 5, 10), using the "
                         "game's own speed setting; restored to 1x when the bot stops")
    ap.add_argument("--no-energy-pause", action="store_true",
                    help="on the energy path, don't pause/unpause the character every "
                         "minute and as each boss zone begins")
    ap.add_argument("--no-crafting", action="store_true",
                    help="don't craft or upgrade artifacts with forge cores")
    crafting_io.add_args(ap)
    args = ap.parse_args()
    if args.speed is not None and args.speed <= 0:
        ap.error("--speed must be positive")
    craft_weights = crafting_io.weights_from_args(ap, args)
    policy.OPENING = args.opening

    bridge = CH2Bridge.wait_for_game()
    game = BridgeGame(bridge, live=args.live, path=args.path)
    clickables = None if args.no_clickables else ClickableCollector(bridge, live=args.live)
    speed = None if args.speed is None else SpeedControl(bridge, args.speed)
    pauser = None if args.no_energy_pause else EnergyPauser(bridge, live=args.live)
    # Crafting spends forge cores and the item policy spends gold, so they
    # never compete for the same currency.
    crafter = None if args.no_crafting else crafting_io.CraftingController(
        bridge, live=args.live, horizon=args.craft_horizon, weights_by_name=craft_weights)
    print("LIVE: buying and upgrading" if args.live else
          "DRY RUN: nothing will be bought (use --live to act)")
    print(f"opening: {args.opening}, then greedy; clickables: "
          f"{'off' if clickables is None else 'on'}; speed: "
          f"{'unchanged' if speed is None else f'{args.speed:g}x'}; crafting: "
          f"{'off' if crafter is None else f'horizon {args.craft_horizon:g} boss kills'}")

    last = None
    last_path = "unset"
    last_seen: list[str] = []
    busy_since = None  # when the game started failing requests, if it is now
    try:
        while True:
            if speed is not None:
                note = speed.tick()   # speed applies in dry runs too; it spends nothing
                if note:
                    print(time.strftime("%H:%M:%S"), note)
            # Crafting handles the game's errors itself (it skips that check),
            # so a crafting hiccup never holds up the item policy.
            for line in (crafter.tick() or []) if crafter is not None else []:
                print(time.strftime("%H:%M:%S"), line)
            try:
                seen = clickables.tick() if clickables is not None else None
                if seen is not None:
                    # Live, each line is a real collection. In a dry run the same
                    # clickable is reported on every check, so print only new ones.
                    for e in seen:
                        if args.live or e not in last_seen:
                            print(time.strftime("%H:%M:%S"), e)
                    last_seen = seen
                s = game.read_state()
                a = decide(s)
                if game.path != last_path:
                    print(time.strftime("%H:%M:%S"), "catalog picks: " +
                          (f"{game.path} path priority" if game.path else "most damage"))
                    last_path = game.path
                note = pauser.tick(game.path) if pauser is not None else None
                if note:
                    print(time.strftime("%H:%M:%S"), note)
            except RuntimeError as e:
                # The game threw while we read or acted, e.g. "Error #1010" from
                # getCurrentCatalogPrice while a world is ending and its data is
                # briefly missing. Pause and retry instead of crashing.
                if busy_since is None:
                    busy_since = time.monotonic()
                    print(time.strftime("%H:%M:%S"), f"game busy ({e}); retrying...")
                time.sleep(1.0)
                continue
            if busy_since is not None:
                print(time.strftime("%H:%M:%S"),
                      f"game responding again after {time.monotonic() - busy_since:.0f}s")
                busy_since = None
                last = None  # the world may have changed; print the next decision

            # Print each decision once. Gold changes every tick, so leave it out of
            # the comparison or every wait would print again.
            key = describe(game, s, a, show_gold=False)
            if key != last:
                print(time.strftime("%H:%M:%S"), describe(game, s, a))
                last = key
            try:
                if args.live and isinstance(a, Buy):
                    game.buy_next_item()
                elif args.live and isinstance(a, Upgrade):
                    game.upgrade(a.item_id, a.to_level)
                else:
                    time.sleep(args.poll)
            except RuntimeError as e:
                print(time.strftime("%H:%M:%S"), f"action failed ({e}); will re-check")
                time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nstopped")
        if speed is not None:
            try:
                speed.restore()
                print("game speed back to 1x")
            except (RuntimeError, ConnectionError, OSError):
                print("couldn't restore the game speed; it resets to 1x when the game restarts")
    except ConnectionError:
        print("\ngame disconnected (closed or reloaded); restart the bot to reconnect")


if __name__ == "__main__":
    main()
