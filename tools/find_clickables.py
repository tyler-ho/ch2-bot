"""Find where Clicker Heroes 2 keeps clickables, by walking the game's objects
through the bridge.

Run it while a clickable (gold pile, orange fish, pillar, ...) is on screen,
so the lists it finds aren't empty:

    python3 tools/find_clickables.py

It only reads values and type information; it never calls game methods.
A general-purpose way to discover where the game keeps something.
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere
from ch2bot.bridge import CH2Bridge  # noqa: E402

INTERESTING = re.compile(r"clickable|fish|treasure|bubble|pillar|clock|pickup", re.I)
PRIMITIVE = {"int", "uint", "Number", "String", "Boolean", "*", "void", "Function",
             "Object", "Class", "XML", "Date", "RegExp"}
# Names that lead back up the display tree or into engine internals; following
# them wastes the search budget.
SKIP = re.compile(r"Handler$|^(parent|root|stage|loaderInfo|graphics|transform|"
                  r"soundTransform|contextMenu|filters|accessibility.*)$", re.I)
MAX_DEPTH = 3
MAX_NODES = 800
START = ["", "currentCharacter", "$game"]  # "" = CH2 statics; "$game" = IdleHeroMain


def members(game: CH2Bridge, path: str) -> list[tuple[str, str, str]]:
    """(kind, name, type-or-signature) for each direct member of the object."""
    try:
        root = ET.fromstring(game.request("describe", path=path))
    except Exception:
        return []
    out = []
    for el in root:  # direct children only: for a class these are its statics
        if el.tag in ("variable", "constant") or (
                el.tag == "accessor" and el.get("access") != "writeonly"):
            out.append(("field", el.get("name"), el.get("type") or ""))
        elif el.tag == "method":
            params = ", ".join(p.get("type") + ("?" if p.get("optional") == "true" else "")
                               for p in el.findall("parameter"))
            out.append(("method", el.get("name"), f"({params}) -> {el.get('returnType')}"))
    return out


def safe_get(game: CH2Bridge, path: str):
    try:
        return game.get(path)
    except Exception as e:
        return f"<error: {e}>"


def main() -> None:
    game = CH2Bridge.wait_for_game()
    queue = deque((p, 0) for p in START)
    visited: set[str] = set()
    hits: list[tuple[str, str, str]] = []

    while queue and len(visited) < MAX_NODES:
        path, depth = queue.popleft()
        if path in visited:
            continue
        visited.add(path)
        for kind, name, typ in members(game, path):
            child = f"{path}.{name}" if path else name
            if INTERESTING.search(name) or INTERESTING.search(typ):
                hits.append((kind, child, typ))
            if (kind == "field" and depth < MAX_DEPTH and typ not in PRIMITIVE
                    and not SKIP.search(name)):
                queue.append((child, depth + 1))

    print(f"searched {len(visited)} objects\n")
    if not hits:
        print("nothing clickable-related found from CH2 or currentCharacter.")
        print("The clickables may only be reachable from the game object the mod")
        print("receives in onStartup, which the bridge doesn't expose yet.")
        return

    for kind, path, typ in hits:
        if kind == "method":
            print(f"method  {path}{typ}")
            continue
        value = safe_get(game, path)
        extra = ""
        if typ == "Array" or typ.startswith("__AS3__.vec::Vector"):
            extra = f"  length={safe_get(game, path + '.length')}"
        print(f"field   {path} : {typ} = {value!r}{extra}")


if __name__ == "__main__":
    main()
