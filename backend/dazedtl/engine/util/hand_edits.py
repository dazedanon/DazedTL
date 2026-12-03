"""The record of a game's lines the user edited by hand in Lines.

It lives in the game's own folder, among DazedTL's files there that Git does
not track (:data:`RELATIVE`), so it stays with the game when its project is
removed from the list and added again, and everything that reads the game's
text finds it by the game alone: the app's readers and its tool workers
read text with the edits it holds (dazedtl.languages `reading_game`,
util/source_text `keeping`), a paid run froze those of its start in its own
folder (source_text `STAGED`), and each writer of translated text keeps them
(dazedtl.translation.hand_edits `hold`).

An edit is kept by its line's ID, as Lines names the line: the file it is
in, the source it was written for, its text as it was saved, the window it
was laid out for and what the line held before its first edit, which
removing the edit puts back. A record that is missing or can't be read
holds no edits.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from util import system
from util.paths import GAME_METADATA_RELATIVE, GameProjectPathError, game_metadata_dir

# The record's place in a game, in DazedTL's folder there.
_FOLDER, _NAME = "guided", "hand-edits.json"
RELATIVE = f"{GAME_METADATA_RELATIVE.as_posix()}/{_FOLDER}/{_NAME}"
VERSION = 1

# Each record last read, by its path, with the file's signature it was read
# at and the edits text is read with in each source language (`pairs`):
# text is read with a game's edits many times between two saves.
_READ: dict[str, tuple[tuple, dict[str, dict], dict[str, tuple]]] = {}


def _path(root: str | Path, *, create: bool = False) -> Path | None:
    """The record's path in the game at *root*, or None where the game's
    folder is gone or its DazedTL folder is no normal folder, following no
    link."""
    try:
        folder = game_metadata_dir(root, create=create) / _FOLDER
    except (OSError, ValueError, GameProjectPathError):
        return None
    path = folder / _NAME
    if folder.is_symlink() or path.is_symlink():
        return None
    return path


def stamp(root: str | Path) -> tuple | None:
    """What says the record of the game at *root* is as it was last read,
    for whoever keeps what they read with it; None without a record."""
    path = _path(root)
    try:
        status = path.stat() if path is not None else None
    except OSError:
        status = None
    return status and (status.st_mtime_ns, status.st_size, status.st_ino)


def read(root: str | Path) -> dict[str, dict[str, Any]]:
    """The hand edits of the game at *root*, each by its line's ID; none
    for a game without a record or whose record can't be read."""
    path = _path(root)
    if path is None:
        return {}
    signature = stamp(root)
    if signature is None:
        return {}
    kept = _READ.get(str(path))
    if kept is not None and kept[0] == signature:
        return kept[1]
    try:
        saved = json.loads(system.read_text(path))
        edits = saved["edits"] if saved.get("version") == VERSION else {}
        found = {
            str(identity): dict(edit)
            for identity, edit in edits.items()
            if isinstance(edit, dict)
            and isinstance(edit.get("file"), str)
            and isinstance(edit.get("source"), str)
            and isinstance(edit.get("text"), str)
        }
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        found = {}
    if len(_READ) > 16:
        _READ.clear()
    _READ[str(path)] = (signature, found, {})
    return found


def write(root: str | Path, edits: dict[str, dict[str, Any]]) -> None:
    """Replaces the hand edits of the game at *root* whole, leaving no
    record for none."""
    path = _path(root, create=bool(edits))
    if path is None:
        if edits:
            raise ValueError("The game's DazedTL folder can't hold your edits.")
        return
    _READ.pop(str(path), None)
    if not edits:
        system.unlink(path, missing_ok=True)
        return
    text = json.dumps(
        {"version": VERSION, "edits": edits}, ensure_ascii=False, indent=2
    )
    system.write_bytes(path, (text + "\n").encode("utf-8"), mode=0o644)


def pairs(root: str | Path) -> tuple[tuple[str, str], ...]:
    """The hand edits of the game at *root* that text is read with
    (util/source_text `keeping`), each as its line's (source, text): those
    that hold text of the active source language (source_text `kept`)."""
    from util.languages import active_source
    from util.source_text import kept

    edits = read(root)
    if not edits:
        return ()
    path, language = _path(root), active_source()
    held = _READ.get(str(path))
    if held is None or held[1] is not edits:
        return kept((edit["source"], edit["text"]) for edit in edits.values())
    if language not in held[2]:
        held[2][language] = kept(
            (edit["source"], edit["text"]) for edit in edits.values()
        )
    return held[2][language]
