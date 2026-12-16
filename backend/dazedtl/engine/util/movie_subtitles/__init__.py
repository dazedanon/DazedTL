"""DazedTL's add-on that shows a movie's subtitles over it as the game plays
it, from a subtitle file beside the movie, so the movie file stays as it is.

The add-on is one script, DazedTL_MovieSubtitles.js, which a game loads like
its own scripts. It lives with the engine's other game plugins, whose bytes
no formatter changes: the game runs it as written, in ES5 for early MV
games' old NW.js. `addon` knows the games it works in, each proven on the
engine itself (the movie scenarios in scripts/testkit play one):

- RPG Maker MV and MZ: js/plugins.js loads it after the game's own plugins,
  and it shows movies/<name>.vtt over movies/<name>.webm or .mp4.
- TyranoScript: index.html loads it, and it shows data/video/<name>.vtt over
  a movie in data/video that the page plays in a video element, as the
  engine's own movie tags do.

Every other game's movies get the English drawn into a copy
(dazedtl.movies.media.draw), until its own player is shown to let an add-on
draw over it.

A game holds the script only while Apply put subtitles in it, and the
script's file is DazedTL's alone, so `sync` keeps every game holding it
loading it, as DazedTL's version writes it: a write that rewrites the file
that loads it from the game's own, as Plugin files' Apply may, would
otherwise leave the subtitle files with nothing to show them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

NAME = "DazedTL_MovieSubtitles"
SOURCE = Path(__file__).with_name(f"{NAME}.js")
DESCRIPTION = "Movie subtitles from DazedTL"


def subtitle_file(movie: str) -> str:
    """The file the add-on reads the subtitles of `movie` from, both
    game-relative paths."""
    return PurePosixPath(movie).with_suffix(".vtt").as_posix()


@dataclass(frozen=True)
class Addon:
    """The add-on in one game: where its script sits, the game's file that
    loads it, and the movies it shows."""

    root: Path
    script: str
    """The add-on's script, a game-relative path as every path here."""
    loader: str
    """The game's own file that loads the script."""
    movies: str
    """The folder whose movies the game plays and the add-on shows."""
    nested: bool
    """Whether the game also plays the movies in folders inside `movies`."""
    check: str
    """What an investigation checks in the game's files before it reports
    that the game shows the subtitles itself."""
    _loading: Callable[[str, bool], str]
    _loads: Callable[[str], bool]

    def shows(self, movie: str) -> bool:
        """Whether the add-on reads subtitles for `movie`."""
        folder = PurePosixPath(movie).parent.as_posix()
        return folder == self.movies or (
            self.nested and folder.startswith(self.movies + "/")
        )

    def _loader(self) -> tuple[str, bytes]:
        raw = (self.root / self.loader).read_bytes()
        mark = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
        try:
            return raw[len(mark) :].decode("utf-8"), mark
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"DazedTL can't add its movie subtitles to {self.loader}: it isn't UTF-8 text."
            ) from exc

    def files(self, on: bool) -> dict[str, bytes | None]:
        """The add-on's files as the game holds them with it `on` or taken
        out: its script, None for removed, and the game's file that loads
        it, loading it or not at all."""
        content, mark = self._loader()
        try:
            updated = self._loading(content, on)
        except ValueError as exc:
            raise ValueError(
                f"DazedTL can't add its movie subtitles to {self.loader}: {exc}."
            ) from exc
        return {
            self.script: SOURCE.read_bytes() if on else None,
            self.loader: mark + updated.encode("utf-8"),
        }

    def sync(self, put: Callable[[str, bytes | None], None]) -> list[str]:
        """Keeps a game that holds the script loading it, as this version of
        DazedTL writes it; returns the files it changed."""
        if not (self.root / self.script).is_file():
            return []
        written = []
        source = SOURCE.read_bytes()
        if (self.root / self.script).read_bytes() != source:
            put(self.script, source)
            written.append(self.script)
        content, mark = self._loader()
        if not self._loads(content):
            put(self.loader, mark + self._loading(content, True).encode("utf-8"))
            written.append(self.loader)
        return written


# ------------------------------------------------------- RPG Maker MV and MZ


def _registry(content: str, on: bool) -> str:
    """plugins.js `content` loading the plugin after the game's own plugins,
    or with it taken out."""
    from util.rpgmaker_plugin_registry import PluginRegistryError, update_plugin_entry

    newline = "\r\n" if "\r\n" in content else "\n"
    entry = json.dumps(
        {"name": NAME, "status": True, "description": DESCRIPTION, "parameters": {}}
    )
    try:
        return update_plugin_entry(content, NAME, entry if on else None, newline)
    except PluginRegistryError as exc:
        raise ValueError(str(exc)) from exc


def _registered(content: str) -> bool:
    from util.rpgmaker_plugin_registry import loaded_entries

    return any(
        entry.get("name") == NAME and entry.get("status") is True
        for entry in loaded_entries(content)
    )


def _rpgmaker(root: Path) -> Addon | None:
    for prefix in ("www/", ""):
        if (root / prefix / "js/plugins.js").is_file():
            return Addon(
                root=root,
                script=f"{prefix}js/plugins/{NAME}.js",
                loader=f"{prefix}js/plugins.js",
                movies=f"{prefix}movies",
                nested=False,
                check=(
                    "This game is RPG Maker MV or MZ, so DazedTL can show subtitles over its movies with its own "
                    f"plugin, {NAME}, which reads movies/<name>.vtt as the engine plays movies/<name>.webm or .mp4. "
                    "Check that the game plays its movies through the engine's own player: search js/plugins.js and "
                    "js/plugins for plugins that replace Graphics.playVideo, Graphics._playVideo, Video.play or the "
                    "Play Movie command, or play movies in a window or element of their own. If it does, report "
                    'shown "game"; if a plugin plays them its own way, report "drawn" with the plugin\'s name, and '
                    "DazedTL draws the subtitles into copies instead."
                ),
                _loading=_registry,
                _loads=_registered,
            )
    return None


# -------------------------------------------------------------- TyranoScript

_TAG = f'<script src="./data/others/{NAME}.js"></script>'
# The tag with the indent before it and the line end after it.
_TAGGED = re.compile(
    rf"[ \t]*<script\b[^>]*\bdata/others/{NAME}\.js[^>]*>\s*</script>[ \t]*(?:\r?\n)?",
    re.IGNORECASE,
)
_HEAD_END = re.compile(r"^([ \t]*)</head\s*>", re.IGNORECASE | re.MULTILINE)


def _page(content: str, on: bool) -> str:
    """index.html `content` loading the script, at the end of its head, or
    with it taken out."""
    content = _TAGGED.sub("", content)
    if not on:
        return content
    newline = "\r\n" if "\r\n" in content else "\n"
    end = _HEAD_END.search(content)
    if end:
        # On a line of its own, as deep as the head's other tags.
        return (
            content[: end.start()]
            + f"{end[1]}    {_TAG}{newline}"
            + content[end.start() :]
        )
    # A page written without a head: a script at its end still runs.
    return content + ("" if content.endswith(("\n", "\r")) else newline) + _TAG + newline


def _tyrano(root: Path) -> Addon | None:
    # The game's page and engine sit in the game folder, or in resources/app
    # when the game is an Electron app that is unpacked or was.
    for prefix in ("", "resources/app/"):
        if (root / prefix / "index.html").is_file() and (
            root / prefix / "tyrano"
        ).is_dir():
            return Addon(
                root=root,
                script=f"{prefix}data/others/{NAME}.js",
                loader=f"{prefix}index.html",
                movies=f"{prefix}data/video",
                nested=True,
                check=(
                    "This game is TyranoScript, so DazedTL can show subtitles over its movies with its own script, "
                    f"{NAME}.js, which index.html loads and which reads data/video/<name>.vtt as the page plays "
                    "data/video/<name>.mp4 or .webm in a video element. The engine's own [movie], [bgmovie] and "
                    "[layermode_movie] tags play movies that way. Check that the game does: search its scenario "
                    "files and data/others for a plugin or script that plays movies another way, such as drawn "
                    'on a canvas or in a window of its own. If it plays them in video elements, report shown "game"; '
                    'if not, report "drawn" with what plays them, and DazedTL draws the subtitles into copies instead.'
                ),
                _loading=_page,
                _loads=lambda content: bool(_TAGGED.search(content)),
            )
    return None


# ------------------------------------------------------------------ the games

# The engines with an add-on, by a project's engine name.
_ENGINES = {"MVMZ": _rpgmaker, "TyranoScript": _tyrano}
_PACKED = {
    "TyranoScript": (
        " DazedTL's add-on for TyranoScript needs the game's index.html and tyrano folder in the game folder or "
        "in resources/app, and this game keeps them packed. If your patch unpacks them there, do that first, then "
        "run movies --scan and movies --investigate again for the add-on's task."
    )
}


def addon(root: str | Path, engine: str) -> Addon | None:
    """The add-on for the game at `root` of a project whose engine is
    `engine`, or None for a game that can't load it."""
    find = _ENGINES.get(engine)
    return find(Path(root)) if find else None


def check(root: str | Path, engine: str) -> str:
    """What a movie investigation does about showing subtitles in the game
    at `root`: the add-on's check, or why the subtitles are drawn in."""
    found = addon(root, engine)
    if found:
        return found.check
    return (
        f"This game's engine ({engine or 'not known'}) has no add-on of DazedTL's that shows subtitles over its "
        'movies yet, so report shown "drawn": DazedTL draws the subtitles into a copy of each movie, in its own '
        "format." + _PACKED.get(engine, "")
    )


def scripts() -> tuple[str, ...]:
    """Every game-relative path the add-on's script sits at in a game, which
    a patch of a game holding it carries."""
    return (
        f"www/js/plugins/{NAME}.js",
        f"js/plugins/{NAME}.js",
        f"data/others/{NAME}.js",
        f"resources/app/data/others/{NAME}.js",
    )


def sync(root: str | Path, put: Callable[[str, bytes | None], None],
         log: Callable[[str], None] = lambda _line: None) -> list[str]:
    """Keeps a game that holds the add-on's script loading it, as this
    version of DazedTL writes it; `put(relative, raw)` writes one game file.
    Returns the files it changed."""
    written = []
    for find in _ENGINES.values():
        found = find(Path(root))
        if found:
            written += found.sync(put)
    if written:
        log("Movie subtitles: the game loads DazedTL's add-on again")
    return written
