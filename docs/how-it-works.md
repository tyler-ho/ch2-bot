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

## Crafting

Artifacts are the game's second economy. They're bought with forge cores, not gold, so `ch2bot/crafting.py` decides them separately from the item policy, and the two never compete.

**Where forge cores come from.** Only bosses drop them (every 25 zones), and only the first time you kill a given boss in a world (`Monster.as`: the game remembers the highest boss killed per world in `bossesKilled`). Each one is worth 10 × 1.05^(world − 1). They carry over through ascension and reset on transcension. The only thing in the game that spends them is `Artifacts.upgradeOrPurchase`.

**The formulas** (`Artifacts.as`). Each artifact has a base power *p* and a base cost *c*. Transcending can grant artifact expansions *E*, which raise both to the power 2^*E*, so let *p′* = *p*^(2^*E*). At level *L* the artifact multiplies its stat by 1 + *p′L*, and the next level costs ⌈*c*^(2^*E*) × 1.1^*L*⌉. The bot reads costs from the game's `currentCosts` rather than recomputing them, and warns if its multiplier formula ever disagrees with the game's `currentMultipliers`.

**Why log-gain per core.** Equipped artifacts with the same stat multiply together, and stats multiply into damage. So the natural measure of an artifact level is how much it adds to ln(damage): for one more level, ln(1 + *p′*(*L*+1)) − ln(1 + *p′L*), times a weight for the stat. Damage counts fully. Click Damage counts by the share of damage that comes from clicks, which for Cid is most of it, so it's 1 by default. Other stats count 0 until someone decides what gold or haste is worth in damage. The bot ranks candidates by that gain divided by cost. Within one artifact, the gain per level shrinks and the cost grows 10% per level, so the ratio only falls, and taking the best ratio each time is the right greedy rule.

The numbers outgrow floats fast. The last artifact costs about 4.3 × 10¹³⁹⁶, so all of this runs in log space. The bridge returns big numbers as strings like `2.002174e1391`, and the bot splits mantissa from exponent instead of calling `float()`. For a huge *p′L*, the gain is computed as ln(1 + *p′* / (1 + *p′L*)), which tends to ln((*L*+1)/*L*) without subtracting two enormous numbers.

**The horizon, in boss kills.** Ranking by ratio alone has a trap. A new artifact can have a far better ratio and cost 10⁴⁰ times what you have, and saving for it means never buying anything again. So a candidate only counts if its cost, minus the forge cores already banked, is at most *K* boss rewards at this world's rate (`--craft-horizon`, default 30). The bot takes the best-ratio candidate within that horizon. If it can't afford it yet, it waits for it and spends nothing else meanwhile, because it's at most *K* bosses away. Anything beyond the horizon is ignored and logged once as skipped. *K* is a tuning knob, not a derived optimum: a bigger *K* holds out longer for better value, and a smaller one spends sooner on whatever's close.

The default of 30 came from simulating a real save from world 95 to the end of its transcension. Because forge cores are drained into cheap purchases, *K* in practice caps the total price the bot will ever save for. Most purchases cost about one boss reward, since level costs rise only as fast as income allows. The ones that matter are catch-ups: a strong artifact that has fallen behind, or a newly unlocked one, at 10 to 50 boss rewards. *K* = 5 never saw those until they'd shrunk, and spent the meantime on weaker upgrades; 20 to 50 did best throughout. Because the horizon is in boss rewards at the current world's rate, it scales with income on its own.

**The equip-slot caveat.** A freshly crafted artifact equips itself only if its slot is empty. Otherwise it goes to storage, where it does nothing (`Character.placeEtherealItemInFirstOpenSpace`). So the candidates are upgrades to artifacts that are equipped now, and first crafts into empty slots. Upgrading something in storage is worth nothing, and a craft into an occupied slot would land in storage. The bot never equips or swaps anything (equipment changes can be deferred to the next world, and that's the player's call). When an uncrafted artifact would beat what's in its slot, it says so.

Two details came out of reading the game's code:

- **A duplicate trap.** `upgradeOrPurchase` checks whether you can afford the cost, but its "level is 1, so create the item" step sits outside that check. Call it on a level-1 artifact you can't afford, and you get a second copy. The game's own Craft button checks `forgeCores.gte(cost)` first, and the bot does the same through the bridge right before every call. That keeps the comparison exact, whatever the bot's own log-space estimate says. After each call it re-reads the game to confirm the level actually went up.
- **Telling artifacts from ordinary ethereal items.** An item's `artifactId` defaults to 0, so a rolled ethereal item looks like artifact 0 (Cid's Buttercup). The bot only counts an equipped item as an artifact if its slot and stat match that artifact's.

`python3 -m ch2bot.crafting` prints the whole ranking (gain, cost, gain per core, boss rewards needed, and why anything was excluded) and exits without acting.

## Limitations

- Tested on macOS only. The mod and bot should work on Windows, but the paths in the README are Mac paths.
- Gold is handled as a Python float, which tops out around 1e308. The game's numbers have stayed well under that so far. If they ever exceed it, the comparisons would need to move to log space, as crafting already does.
- Crafting values only Damage and Click Damage by default, and treats Click Damage as fully worth Damage. It doesn't value the unlock that crafting the newest artifact gives.
- The bot doesn't choose what happens at the end of a world; the game's own setting or the player does.
