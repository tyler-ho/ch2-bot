# ch2-bot

Automating my own equipment-buying routine in **Clicker Heroes 2**, so I can spend my attention on the bigger strategy.

<!-- Add a GIF of the bot's log next to the game here: ![demo](docs/demo.gif) -->

## Why

Playing Clicker Heroes 2, I settled on a buying routine that felt optimal: a fixed opening for each new run, then a steady pattern for which equipment to level and when to buy the next piece. Every run meant clicking through the same steps by hand. This project automates that routine (buying, leveling, and collecting clickables), so I can focus on the decisions that actually shape a run: the skill tree, when to ascend, and which world to take on next.

Getting there took two pieces: an ActionScript 3 mod that runs inside the game and exposes it over a JSON/TCP bridge, and a Python bot that runs my routine through it.

## How it works

```mermaid
flowchart LR
    subgraph game ["Clicker Heroes 2 (Adobe AIR)"]
        CH2["game objects<br/>CH2.currentCharacter, rooms, world"]
        MOD["BridgeMod.swf<br/>(AS3 mod)"]
    end
    MOD <-->|reflection| CH2
    MOD <-->|"JSON over TCP<br/>127.0.0.1:47823"| BR["ch2bot.bridge"]
    BR <--> AD["ch2bot.game<br/>adapter + clickables"]
    AD -->|State| POL["ch2bot.policy<br/>pure: State → Action"]
    POL -->|Action| AD
    SIM["ch2bot.sim<br/>toy economy"] -->|State| POL
```

- **The mod** (`mod/BridgeMod.as`) connects out to a local Python server and answers requests on any dotted path in the game: `get`, `snapshot`, `call`, and `describe`. It doesn't hardcode any game API. Python passes paths like `currentCharacter.inventory.items.0.level`, and the mod resolves them by reflection. A `{"$path": "..."}` argument lets Python hand a live game object to a method.
- **The adapter** (`ch2bot/game.py`) turns bridge reads into a plain `State` and the policy's decisions into game calls.
- **The policy** (`ch2bot/policy.py`) is a pure function from `State` to `Action`, with no I/O. The same code runs against the live game, the toy simulator (`ch2bot/sim.py`), and the tests.

## Highlights

**Turning my routine into a policy.** I first wrote the routine down literally: a scripted opening, then fixed level gaps between the newest items, buying the next one at 100 / 70 / 50 / 20. Watching the bot play, I realized the gaps were a side effect of a simpler rule: always take the cheapest next ×10 upgrade among the 5 newest items, and treat buying the next item as one more option once the newest reaches level 20. That rule reproduces the same staircase on its own, because it keeps upgrade prices roughly equal. If each new item costs *r* times the last and each level costs *g* times the previous, neighboring items settle about log *r* / log *g* levels apart. So the hardcoded gaps came out, and the bot now adapts to whatever the game's prices actually are. [The policy in detail →](docs/how-it-works.md#the-policy)

**A silent crash, traced to one compiler flag.** The first build of the mod made the game open a black window and quit, with no error. A do-nothing test mod crashed the same way, which ruled out my code and pointed at the toolchain. I wrote a SWF parser (`tools/swf_inspect.py`) to compare my build against the game's own mods and found the difference: the game's mods use bytecode format ABC 46.16, and the modern AIR compiler emits 47.16 (the float-enabled format), which the game's 2017-era runtime rejects. `-compiler.float=false` fixed it. [The full investigation →](docs/how-it-works.md#the-silent-crash)

**Built to survive a live game.** There's a dry-run mode that buys nothing. The bot backs off and retries when the game throws mid-transition (for example, when a world ends and its catalog briefly doesn't exist). The tests run entirely against fakes, so no game is needed.

## Running it

Requirements: Clicker Heroes 2 on Steam (tested on macOS), the [Harman AIR SDK](https://airsdk.harman.com/) with `amxmlc` on your `PATH`, and Python 3.9+.

1. **Point the build at the game.** The game's folder path has spaces, which the AIR SDK's scripts handle badly, so link it somewhere short:
   ```bash
   ln -s "$HOME/Library/Application Support/Steam/steamapps/common/Clicker Heroes 2/ClickerHeroes2.app/Contents/Resources" ~/ch2
   ```
   Or set `CH2_RESOURCES` to wherever that folder is.
2. **Build and install the mod:** `./mod/build.sh`
3. **Enable it.** Back up your saves, then add `BridgeMod.swf` on its own line to `~/Library/Application Support/ClickerHeroes2/Local Store/mods.txt`. Keep the file's Windows line endings.
4. **Run the bot**, before or after starting the game:
   ```bash
   python3 -m ch2bot          # dry run: logs what it would do
   python3 -m ch2bot --live   # buys, upgrades, collects clickables
   ```
   Options: `--opening greedy` skips the scripted opening, `--no-clickables` turns off collecting, `--path` sets whose stat priority picks catalog variants (default `auto` detects this ascension's path; `none` buys the most damage), and `--speed 5` runs the game 5× faster using its own built-in speed setting (it also works in a dry run, so you can play sped-up yourself). On the energy path, the bot pauses and immediately unpauses the character once a minute and as each boss zone begins; `--no-energy-pause` turns that off. Turn off any in-game Automator gems that buy or level items, or they'll compete with the bot for gold.

   The bot also spends forge cores on artifacts, crafting and upgrading whichever adds the most damage per core. `--no-crafting` turns that off. `--craft-horizon K` (default 30) is how far ahead it will save, in boss kills: it ignores anything more than K bosses' worth of forge cores away. `--craft-weight CLICK_DAMAGE=0.7` changes how much a stat counts toward damage (Damage and Click Damage count fully by default; other stats don't count). It never equips or swaps artifacts; it only tells you when a swap would help. To check its ranking before going live:
   ```bash
   python3 -m ch2bot.crafting   # ranked table of what it would craft, and why; acts on nothing
   ```
   [How crafting decides →](docs/how-it-works.md#crafting)

To explore the game's API yourself: `python3 -i -m ch2bot.bridge`, then `explore(game, "currentCharacter")` or `methods(game, "currentCharacter", "item")`.

## Project layout

```
mod/        BridgeMod.as (the in-game mod) and build.sh
ch2bot/     bridge.py, policy.py, catalog.py (variant choice), game.py (adapter + clickables),
            crafting.py (artifact policy), crafting_io.py (its adapter + report), sim.py, __main__.py (CLI)
tools/      swf_inspect.py, swf_decompress.py, find_clickables.py
tests/      pytest suite, run against a fake game (tests/fakes.py)
docs/       how-it-works.md
```

## Tests

```bash
pip install pytest
python3 -m pytest
```

## Notes

This is a fan project, not affiliated with Playsaurus. It uses Clicker Heroes 2's official mod support, works on single-player saves, and includes no game files or game code. To build it, you need your own copy of the game, which ships the library the mod compiles against.

## License

MIT
