"""Subtitles the game shows itself: an add-on of DazedTL's that a game loads
like its own scripts and that draws each line over the movie as it plays,
from a subtitle file beside the movie, so the movie file stays as it is.

Only RPG Maker MV and MZ have one so far: DazedTL_MovieSubtitles.js, which
the game's plugins.js loads after its own plugins and which reads
movies/<name>.vtt for movies/<name>.webm or .mp4. Every other engine's
movies get the English drawn into a copy (media.draw), until the game's
own player is shown to let an add-on draw over it.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from util.movie_subtitles import NAME, SOURCE

DESCRIPTION = "Movie subtitles from DazedTL"
# The engines DazedTL has an add-on for, by a project's engine name.
ENGINES = {"MVMZ"}


def web(root: Path) -> str | None:
    """The folder of an MV/MZ game that holds js/plugins.js, as a
    game-relative prefix ("www/" or ""), or None for another game."""
    for prefix in ("www/", ""):
        if (root / prefix / "js/plugins.js").is_file():
            return prefix
    return None


def plugin(prefix: str) -> str:
    return f"{prefix}js/plugins/{NAME}.js"


def registry(prefix: str) -> str:
    return f"{prefix}js/plugins.js"


def shows(movie: str, prefix: str | None) -> bool:
    """Whether the add-on reads subtitles for `movie`, a game-relative path:
    a movie the game plays from its movies folder."""
    return (
        prefix is not None
        and PurePosixPath(movie).parent.as_posix() == f"{prefix}movies"
    )


def subtitle_file(movie: str) -> str:
    """The file the add-on reads the subtitles of `movie` from."""
    return PurePosixPath(movie).with_suffix(".vtt").as_posix()


def files(root: Path, prefix: str, on: bool) -> dict[str, bytes | None]:
    """The add-on's files as the game holds them with it `on` or taken out:
    its script, None for removed, and plugins.js, loading it after the
    game's own plugins or not at all."""
    from util.rpgmaker_plugin_registry import PluginRegistryError, update_plugin_entry

    path = root / registry(prefix)
    content = path.read_bytes().decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in content else "\n"
    entry = (
        json.dumps(
            {"name": NAME, "status": True, "description": DESCRIPTION, "parameters": {}}
        )
        if on
        else None
    )
    try:
        updated = update_plugin_entry(content, NAME, entry, newline)
    except PluginRegistryError as exc:
        raise ValueError(
            f"DazedTL can't add its movie subtitles to {registry(prefix)}: {exc}."
        ) from exc
    return {
        plugin(prefix): SOURCE.read_bytes() if on else None,
        registry(prefix): updated.encode("utf-8"),
    }
