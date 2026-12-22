"""Python side of the Clicker Heroes 2 bridge.

The mod (mod/BridgeMod.as) connects to a TCP server opened here and answers
newline-delimited JSON requests. Paths are dotted and resolved from the game's
CH2 class, e.g. "currentCharacter.gold":

    get(path)             read one value
    snapshot(*paths)      read many values in one round trip (missing -> None)
    call(path, *args)     call a game method; {"$path": "..."} passes a game object
    set(path, value)      assign a number, string or boolean to a property
    describe(path)        list an object's variables, accessors and methods

A path starting with "$game" resolves from the game's IdleHeroMain object
instead of CH2 (e.g. "$game.stage").

For poking around interactively:

    python3 -i -m ch2bot.bridge
    >>> explore(game, "currentCharacter")
    >>> methods(game, "currentCharacter", "item|catalog")
"""

from __future__ import annotations

import itertools
import json
import re
import socket
import xml.etree.ElementTree as ET

HOST, PORT = "127.0.0.1", 47823


class CH2Bridge:
    def __init__(self, conn: socket.socket):
        self.conn = conn
        self.file = conn.makefile("rw", encoding="utf-8", newline="\n")
        self._ids = itertools.count(1)
        hello = self._read()
        print(f"connected: {hello}")

    @classmethod
    def wait_for_game(cls, host=HOST, port=PORT) -> "CH2Bridge":
        with socket.create_server((host, port)) as srv:
            print(f"listening on {host}:{port}; start Clicker Heroes 2...")
            conn, _ = srv.accept()
        return cls(conn)

    def _read(self) -> dict:
        line = self.file.readline()
        if not line:
            raise ConnectionError("game disconnected")
        return json.loads(line)

    def request(self, cmd: str, **kwargs):
        rid = next(self._ids)
        self.file.write(json.dumps({"id": rid, "cmd": cmd, **kwargs}) + "\n")
        self.file.flush()
        while True:
            msg = self._read()
            if msg.get("type") == "result" and msg.get("id") == rid:
                if not msg["ok"]:
                    raise RuntimeError(f"{cmd} failed: {msg['error']}")
                return msg.get("value")

    # ---- convenience wrappers ------------------------------------------

    def get(self, path: str):
        return self.request("get", path=path)

    def snapshot(self, *paths: str) -> dict:
        return self.request("snapshot", paths=list(paths))

    def call(self, path: str, *args):
        return self.request("call", path=path, args=list(args))

    def set(self, path: str, value):
        return self.request("set", path=path, value=value)

    def describe(self, path: str) -> dict[str, list[str]]:
        """Returns {'variable': [...], 'accessor': [...], 'method': [...]}."""
        root = ET.fromstring(self.request("describe", path=path))
        return {
            tag: sorted(el.get("name") for el in root.iter(tag))
            for tag in ("variable", "accessor", "method")
        }


def explore(game: CH2Bridge, path: str = "currentCharacter"):
    """Print the public API of an object in the game."""
    for kind, names in game.describe(path).items():
        print(f"\n{kind}s on {path} ({len(names)}):")
        print("  " + ", ".join(names))


def methods(game: CH2Bridge, path: str, pattern: str = "") -> None:
    """Print method signatures on an object, optionally filtered by a regex."""
    root = ET.fromstring(game.request("describe", path=path))
    for m in root.iter("method"):
        if re.search(pattern, m.get("name"), re.I):
            ps = ", ".join(p.get("type") + ("?" if p.get("optional") == "true" else "")
                           for p in m.iter("parameter"))
            print(f"{m.get('name')}({ps}) -> {m.get('returnType')}")


if __name__ == "__main__":
    game = CH2Bridge.wait_for_game()
    print(game.request("ping"))
    print("character:", game.get("currentCharacter.name"))
