"""DazedTL's RPG Maker MV/MZ plugin that shows a movie's subtitles over it
as the game plays it (dazedtl.movies.addon installs it). It lives with the
engine's other game plugins, whose bytes no formatter changes: the game
runs it as written, in ES5 for early MV games' old NW.js."""

from pathlib import Path

NAME = "DazedTL_MovieSubtitles"
SOURCE = Path(__file__).with_name(f"{NAME}.js")
