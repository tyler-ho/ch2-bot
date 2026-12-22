# How it works

## The bridge

Clicker Heroes 2 is an Adobe AIR app with official mod support: mods are SWFs the game loads at startup, and they get full access to the game's ActionScript classes. `BridgeMod.as` uses that access to open a socket to `127.0.0.1:47823`, retrying every 2 seconds, so the bot and the game can start in either order. It then answers newline-delimited JSON requests:

| Request | What it does |
|---|---|
| `get` | Resolve a dotted path from the `CH2` class and return the value |
| `snapshot` | Resolve many paths in one round trip; any that fail come back `null` |
| `call` | Call the method at a path; an argument `{"$path": "..."}` is replaced with the game object at that path |
| `describe` | Return `describeType()` XML: every variable, accessor, and method, with types |

Paths normally start from the `CH2` class. A path beginning with `$game` starts from the main game object instead, the one the game hands to a mod at startup, for things that aren't reachable from `CH2`.

Values that JSON can't carry (big-number objects, game objects) come back as their `toString()`. The game's big numbers print as `1.234e56`, which Python's `float()` parses directly.

Requests are handled inside the socket's event callback, which runs on the game's single ActionScript thread. So a request never runs concurrently with game logic, and the bridge needs no locking.

The mod deliberately knows nothing about the game's API. Everything game-specific lives in Python, so learning a new part of the game never means rebuilding the mod.

## Discovering the API

The game's API isn't documented beyond a few examples, so it had to be learned through `describe`. Dumping `currentCharacter` lists about 770 members. Following the promising ones, together with the source code the game ships for its default character, gave the model the adapter uses:

- `inventory.items` holds 8 slots, one per item type. Every purchase has a global `rank`, and rank *r* goes into slot `(r − 1) % 8`, replacing what was there. So a "set" is 8 consecutive ranks; the game calls it a `tier`.
- The catalog offers several variants of the next rank at one shared price (`getCurrentCatalogPrice()`); the bot buys the one with the most damage.
- `levelUpItem(item, n)` takes an item *object* and a level count. That's why the bridge supports `$path` arguments.
- The game has a "level to the next multiple of 10" purchase mode (`setUpgradeToNextMultiplier`). With it on, each item's `costForNextPurchase` is the price of a whole 10-level chunk. The mode resets when the game restarts, so the adapter turns it on whenever it finds it off.

## The silent crash

The first build of the mod made the game open a black window and close. There was no error message and nothing in the logs.

1. **Mod or bundle?** Removing the mod from the load list fixed the launch. Keeping the file in the mods folder but not loading it also launched fine. So the crash happened when the game loaded the mod.
2. **SWF version.** Each SWF's header has a version byte. The game's own SWF was 37 and mine was 51, from the newest AIR SDK. Rebuilding with `-swf-version=37` still crashed.
3. **Compression.** My build was LZMA-compressed, the game's uncompressed. Decompressing it (`tools/swf_decompress.py`) still crashed.
4. **Linking.** I tried linking the game library both externally (a 3 KB SWF) and merged in, which matched the official mods' size (about 4 MB). Both crashed.
5. **Rule out the code.** A mod with one empty class also crashed. That meant the problem was the build, not anything I'd written.
6. **Diff against a known-good file.** I wrote `tools/swf_inspect.py` to print a SWF's tag structure and compared my empty mod with one of the game's official mods. Almost everything matched except the version stamp on the bytecode block: **ABC 46.16** in the official mod and **47.16** in mine.

ABC 47.16 is the bytecode format with support for a `float` type, which Adobe experimented with and never shipped in its runtimes. The modern Harman AIR compiler emits it by default, and the game's 2017-era runtime rejects the whole block before running a single instruction. That's why even the empty mod died before its startup code ran. `-compiler.float=false` makes the compiler emit 46.16, and the mod loaded.

Two things carried the investigation: shrinking the input until the failure had to be the toolchain's, and then diffing against an artifact known to work, instead of guessing at more flags.

## The policy

The policy is the routine I followed when playing by hand, written down. `ch2bot/policy.py` is a pure function from game state to an action: buy the next item, upgrade an item to a given level, or wait (with how much gold it's saving for).

**Opening.** This is how I start every run. While 3 or fewer items are owned, it follows a short script: buy the weapon and level it one level at a time to 10; buy the second item; take item 0 to 20, item 1 to 10, and item 0 to 30; buy the third; then take item 0 to 40, item 1 to 20, item 2 to 10, and item 0 to 50. Early on, a single level is often all you can afford, so buying in 10-level chunks would just sit idle.

**Greedy.** After that, the candidates are the next 10-level chunk of each of the 5 newest items, skipping any at level 120. Once the newest item reaches level 20 (50 for the last item of a set), buying the next item joins the list at its catalog price. The bot takes the cheapest candidate, saving up for it if needed.

**Where the staircase comes from.** Taking the cheapest chunk repeatedly pushes the newest items' chunk prices toward each other. An item's chunk price grows roughly like *b·gᴸ*, for base price *b*, per-level growth *g*, and level *L*. Each new item's base price is about *r* times the last one's. Equal prices then mean *gᴸ* ≈ *r·gᴸ'*, so neighboring items settle about

  *L − L'* ≈ log *r* / log *g*

levels apart. The toy economy uses *r* = 6 and *g* = 1.08, which gives about 23 levels. Rounded to 10-level chunks, the simulator shows 110 / 80 / 60 / 40 / 20 before each buy.

The first version of the bot hardcoded the gaps I used by hand. Once it was clear the greedy rule produces them on its own, the offsets came out: greedy gets the same shape for free and adapts to the real game's own *r* and *g*.

## Catalog choices

Each catalog offers up to 4 variants of the next item at one price. From the game's code (`Item.generateAttributes`, `Character.generateCatalogDefault`): an item of tier *t* carries *t* stat points, all variants but the last copy the stats of the item they replace and add the new point at random, and the last variant rolls everything fresh. A stat's level is fixed once bought, so the variant you pick is the only stat decision an item gets.

The bot used to buy the variant with the most damage. That isn't neutral: every distinct stat on an item adds its `itemDamageBoost` to the item's damage, which is 0.3 for Haste, Total Mana, Mana Regeneration and Total Energy and 0 for every gold stat. So the old rule never picked gold stats, even on the Gold path.

`ch2bot/catalog.py` now picks by a stat priority for the current path, comparing variants by their points in each priority stat in order. Stats not in the list don't count, and if the listed stats don't separate the variants, the first catalog slot wins. The path comes from the trait each path's root node adds (`DistributedBigClicks`, `Resplode`, `Discharge`, `EnhancedPrecision`). Those traits don't persist through ascension, so only the current ascension's path is found. With no path detected, it falls back to the most damage. `--path` overrides detection.

## Clickables

The game spawns clickables (gold piles, an orange fish, energy and mana pillars) that you collect by clicking. The game's Automator can collect them too, and its source shows how. Room clickables are collected with `CH2.rooms.activeRooms[i].leftClickable.onHitBoxClick()` when the room's `leftClickableId > 0`. Floating bubbles are collected with `CH2.world.floatingClickables[0].pop()`. The bot calls the same functions every half second and skips any clickable whose `isActivated` is already true, so one that's mid-animation isn't clicked twice.

## Game speed

The game has a speed setting that's normally only reachable from its password-locked developer console. Its `playGameAtSpeed` command sets a public static, `IdleHeroMain.playSpeed`, and locks the camera to the character. The game loop multiplies real elapsed time by `playSpeed` and lengthens each logic tick by the same factor, so at 5× the game advances 5 seconds per real second in the same number of ticks per frame.

`--speed` sets that same value through the bridge (`$game.constructor.playSpeed`, using a `set` command added to the mod for this). The game puts it back to 1 whenever a world finishes, so the bot checks once a second and re-applies it, and it restores normal speed and the camera setting when it stops.

The game keeps an input log for replaying runs, and it doesn't record tick length for normal frames, so a sped-up stretch wouldn't replay identically. That replay (`Validate`) only runs from the developer console against a local log file and shows the result in a popup; nothing in the client runs it on its own or acts on it.

## Limitations

- Tested on macOS only. The mod and bot should work on Windows, but the paths in the README are Mac paths.
- Gold is handled as a Python float, which tops out around 1e308. The game's numbers have stayed well under that so far. If they ever exceed it, the comparisons would need to move to log space.
- The bot doesn't choose what happens at the end of a world; the game's own setting or the player does.
