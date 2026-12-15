"""DazedTL's RPG Maker MV/MZ plugin that shows a movie's subtitles over it
as the game plays it (dazedtl.movies.addon installs it). It lives with the
engine's other game plugins, whose bytes no formatter changes: the game
runs it as written, in ES5 for early MV games' old NW.js.

A game holds the plugin only while Apply put subtitles in it, and the
plugin's file is DazedTL's alone, so `sync` keeps every game holding it
loading the plugin from plugins.js, as DazedTL's version writes it: a write
that rewrites plugins.js from the game's own, as Plugin files' Apply may,
would otherwise leave the subtitle files with nothing to show them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

NAME = "DazedTL_MovieSubtitles"
SOURCE = Path(__file__).with_name(f"{NAME}.js")
DESCRIPTION = "Movie subtitles from DazedTL"


def registry(content: str, on: bool) -> str:
    """plugins.js `content` loading the plugin after the game's own plugins,
    or with it taken out."""
    from util.rpgmaker_plugin_registry import update_plugin_entry

    newline = "\r\n" if "\r\n" in content else "\n"
    entry = json.dumps(
        {"name": NAME, "status": True, "description": DESCRIPTION, "parameters": {}}
    )
    return update_plugin_entry(content, NAME, entry if on else None, newline)


def sync(root: str | Path, put: Callable[[str, bytes | None], None],
         log: Callable[[str], None] = lambda _line: None) -> list[str]:
    """Keeps a game that holds the plugin loading it, as this version of
    DazedTL writes it; `put(relative, raw)` writes one game file. Returns
    the files it changed."""
    from util.rpgmaker_plugin_registry import loaded_entries

    root = Path(root)
    written = []
    for prefix in ("www/", ""):
        plugin, plugins = f"{prefix}js/plugins/{NAME}.js", f"{prefix}js/plugins.js"
        if not (root / plugin).is_file() or not (root / plugins).is_file():
            continue
        source = SOURCE.read_bytes()
        if (root / plugin).read_bytes() != source:
            put(plugin, source)
            written.append(plugin)
        content = (root / plugins).read_bytes().decode("utf-8-sig")
        if not any(
            entry.get("name") == NAME and entry.get("status") is True
            for entry in loaded_entries(content)
        ):
            put(plugins, registry(content, True).encode("utf-8"))
            written.append(plugins)
    if written:
        log("Movie subtitles: the game loads DazedTL's plugin again")
    return written
