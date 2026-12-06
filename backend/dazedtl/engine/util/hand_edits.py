"""The record of a game's lines the user edited by hand in Lines.

Each method keeps its own (`METHODS`), so a project switched between methods
keeps each one's edits apart: Guided's names lines by their place in the
game's files, Assistant-led's and Manual's by their units' IDs. Each lives
in the game's own folder, among DazedTL's files there that Git does not
track (:data:`RELATIVE` is Guided's), so it stays with the game when its
project is removed from the list and added again, and everything that reads
the game's text finds it by the game alone: the app's readers and its tool
workers read text with the edits of every method (`pairs`;
dazedtl.languages `reading_game`, util/source_text `keeping`), a paid run
froze those of its start in its own folder (source_text `STAGED`), and each
writer of translated text keeps them (dazedtl.translation.hand_edits `hold`
for Guided, `hold` here for Assistant-led).

An edit is kept by its line's ID, as Lines names the line: the file it is
in, the source it was written for, its text as it was saved, and what its
method needs to keep it and take it back, such as the window it was laid
out for and what the line held before its first edit. A record that is
missing or can't be read holds no edits.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from util import system
from util.paths import GAME_METADATA_RELATIVE, GameProjectPathError, game_metadata_dir

# Each method's record's folder in DazedTL's folder in a game, beside the
# method's other files there.
METHODS = {"guided": "guided", "len": "len-method", "manual": "manual"}
_NAME = "hand-edits.json"
RELATIVE = f"{GAME_METADATA_RELATIVE.as_posix()}/{METHODS['guided']}/{_NAME}"
VERSION = 1

# Each record last read, by its path, with the file's signature it was read
# at and the edits text is read with in each source language (`pairs`):
# text is read with a game's edits many times between two saves.
_READ: dict[str, tuple[tuple, dict[str, dict], dict[str, tuple]]] = {}


def _path(
    root: str | Path, method: str = "guided", *, create: bool = False
) -> Path | None:
    """The record of *method* in the game at *root*, or None where the
    game's folder is gone or its DazedTL folder is no normal folder,
    following no link."""
    try:
        folder = game_metadata_dir(root, create=create) / METHODS[method]
    except (OSError, ValueError, GameProjectPathError):
        return None
    path = folder / _NAME
    if folder.is_symlink() or path.is_symlink():
        return None
    return path


def stamp(root: str | Path, method: str = "guided") -> tuple | None:
    """What says the record of *method* in the game at *root* is as it was
    last read, for whoever keeps what they read with it; None without a
    record."""
    path = _path(root, method)
    try:
        status = path.stat() if path is not None else None
    except OSError:
        status = None
    return status and (status.st_mtime_ns, status.st_size, status.st_ino)


def read(root: str | Path, method: str = "guided") -> dict[str, dict[str, Any]]:
    """The hand edits *method* keeps in the game at *root*, each by its
    line's ID; none for a game without a record or whose record can't be
    read."""
    path = _path(root, method)
    if path is None:
        return {}
    signature = stamp(root, method)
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


def unreadable(root: str | Path, method: str = "guided") -> str | None:
    """Why the hand edits *method* keeps in the game at *root* can't change
    now, in the user's words: their record is there but can't be read, as
    when it is damaged or saved by a newer DazedTL, so writing it would lose
    every edit it holds. None when they can."""
    path = _path(root, method)
    if path is None or not path.exists():
        return None
    try:
        saved = json.loads(system.read_text(path))
        if (
            isinstance(saved, dict)
            and saved.get("version") == VERSION
            and isinstance(saved.get("edits"), dict)
        ):
            return None
    except (OSError, ValueError):
        pass
    return (
        f"DazedTL can't read the record of your hand edits in {path}, so it "
        "saved nothing over it: it is damaged or from a newer DazedTL. Update "
        "DazedTL, or move that file aside to start a new record."
    )


def write(
    root: str | Path, edits: dict[str, dict[str, Any]], method: str = "guided"
) -> None:
    """Replaces the hand edits *method* keeps in the game at *root* whole,
    leaving no record for none; refuses while their record can't be read
    (`unreadable`)."""
    if problem := unreadable(root, method):
        raise ValueError(problem)
    path = _path(root, method, create=bool(edits))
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
    of every method that hold text of the active source language
    (source_text `kept`), since the game's files may hold any method's."""
    found: tuple[tuple[str, str], ...] = ()
    for method in METHODS:
        found += _pairs(root, method)
    return found


def _pairs(root: str | Path, method: str) -> tuple[tuple[str, str], ...]:
    from util.languages import active_source
    from util.source_text import kept

    edits = read(root, method)
    if not edits:
        return ()
    path, language = _path(root, method), active_source()
    held = _READ.get(str(path))
    if held is None or held[1] is not edits:
        return kept((edit["source"], edit["text"]) for edit in edits.values())
    if language not in held[2]:
        held[2][language] = kept(
            (edit["source"], edit["text"]) for edit in edits.values()
        )
    return held[2][language]


def lay(text: str, box: Any, source: str) -> str:
    """A hand edit's *text* as it is written for the window *box* its line
    shows in, None for text DazedTL lays out in no window: its line breaks
    as they were typed, and from the first row too wide for the window on,
    wrapped as the fitter wraps text there (util/rpgmaker_rewrap), without
    another word. The one place an edit's line breaks are decided, for
    every method."""
    from util import rpgmaker_rewrap as rewrap

    if box is None:
        return text
    if box.kind in ("note", "variable"):
        return rewrap.fit_value(text, box, source=source)
    rows = text.split("\n")
    over = next(
        (index for index, row in enumerate(rows) if rewrap.over_width(row, box.width)),
        None,
    )
    if over is None:
        return text
    if box.kind == "scroll":
        wrapped = [
            rewrap.wrap_lines(row, box.width, target=box.target) for row in rows[over:]
        ]
    elif box.kind == "lines":
        wrapped = [
            rewrap.wrap_lines("\n".join(rows[over:]), box.width, target=box.target)
        ]
    else:
        wrapped = [
            rewrap.wrap_message(
                "\n".join(rows[over:]), box.width, target=box.target, original=source
            )
        ]
    return "\n".join([*rows[:over], *wrapped])


def _parts(pointer: str) -> list[str]:
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def value_at(document: Any, pointer: str) -> Any:
    """The value at the JSON *pointer* in *document*, None where it has
    none."""
    node = document
    try:
        for part in _parts(pointer):
            node = node[int(part)] if isinstance(node, list) else node[part]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return node


def _put(document: Any, pointer: str, value: str) -> None:
    *parents, key = _parts(pointer)
    node = document
    for part in parents:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if isinstance(node, list):
        node[int(key)] = value
    else:
        node[key] = value


def box_of(document: Any, edit: dict[str, Any], filename: str, layout: Any) -> Any:
    """The window an Assistant-led edit's text is laid out for in
    *document* (`lay`), None for none: a text over several rows and one in
    a window of its own are laid out; a single row of a message or
    scrolling text, which the game shows beside the rows around it, is
    written as typed."""
    from util import rpgmaker_rewrap as rewrap
    from util.len_originals import READING

    if layout is None:
        return None
    pointers = edit["location"]["pointers"]
    box = rewrap.boxes(document, filename, layout, READING).get(pointers[0])
    if box is not None and len(pointers) == 1 and box.kind in ("message", "scroll"):
        return None
    return box


def reading(document: Any, pointers: list[str], code: bool) -> str:
    """How the game reads the text at an edit's *pointers* in *document*
    (util/code_text `kind`), *code* where its extractor marked it code: a
    text over several rows is plain."""
    from util import code_text

    if len(pointers) != 1:
        return code_text.PLAIN
    return code_text.kind(document, pointers[0], code)


def placed(
    document: Any,
    edit: dict[str, Any],
    filename: str,
    layout: Any,
    replaced: str | None = None,
) -> list[str] | None:
    """The values an Assistant-led edit (dazedtl.translation unit_edits)
    puts at its location's pointers in *document*, the file *filename*
    fitted to *layout*: its text laid out (`lay`) over the rows, or for
    text the game reads as code (`reading`) the value with only its text's
    span changed, where the value holds its text, *replaced* (the text a
    save of it writes over, such as the line's earlier edit), the line's
    translation before its first edit or its source; None where the
    document lacks a pointer's text or a code value its words. Raises
    code_text.Refused where code can't take the text. The one rule of what
    such an edit writes: its save, and every later write of its file
    (`hold`)."""
    from util import code_text
    from util import rpgmaker_blocks as blocks

    pointers = edit["location"]["pointers"]
    values = [value_at(document, pointer) for pointer in pointers]
    if not all(isinstance(value, str) for value in values):
        return None
    how = reading(document, pointers, bool(edit.get("code")))
    text = edit["text"]
    if how != code_text.PLAIN:
        found = code_text.span(
            values[0], [text, replaced, edit.get("prior"), edit["source"]], how
        )
        if found is None:
            return None
        start, end, joiner = found
        if values[0][start:end].replace(joiner, " ") == text:
            return values
        return [code_text.written(values[0], start, end, text, how, joiner)]
    laid = lay(text, box_of(document, edit, filename, layout), edit["source"])
    return blocks.spread(laid, len(pointers))


def hold(document: Any, edits: list[dict[str, Any]], filename: str, layout: Any) -> int:
    """Writes each of an Assistant-led game's *edits* of the file *filename*
    (dazedtl.translation.unit_edits `kept`) into *document*, in place, where
    it holds other text at the edit's location (`placed`); how many it
    wrote. Every writer of the game's text calls it, before it records the
    sources it replaces and again after it fits and spaces the text, so the
    line keeps the user's words, laid out for its window."""
    from util import code_text

    count = 0
    for edit in edits:
        try:
            values = placed(document, edit, filename, layout)
        except code_text.Refused:
            continue
        pointers = edit["location"]["pointers"]
        if values is None or values == [value_at(document, p) for p in pointers]:
            continue
        for pointer, value in zip(pointers, values, strict=True):
            _put(document, pointer, value)
        count += 1
    return count
