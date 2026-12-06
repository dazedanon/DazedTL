"""Editing a Guided game's lines by hand on the Lines page, and the one rule
that keeps such an edit through every later write of the line.

A save writes the line into its file's working copy, as a translation file
import writes one (guided_lines `write_units`), then publishes that file to
the game as one checkpoint, as Apply does (compatibility/text), in a tool
operation of its own (`start`, `save`). The text is written as it was
typed: its line breaks stay, and only a row too wide for its window is
wrapped, with what follows it (util/hand_edits `lay`), so no command is
added or dropped.

The edit is recorded in the game (util/hand_edits) by its line's ID, with
the source it was written for, its text, the window it was laid out for
and what the line held before. It is in force while its line keeps that
source (`in_force`): text is read with it (dazedtl.languages
`reading_game`), so a line that keeps source text, such as Sakura (桜), is
not left and no run sends it, and every writer of translated text keeps it
(`hold` for what goes into the game, `collected` for a run's output). An
edit whose line's source changed is dropped, and said on that line while
it is not translated. Undoing a save's checkpoint takes the edit out of
the working copy and the record too, and undoing that undo brings it back
(`follow`).
"""

from __future__ import annotations

import re
import zlib
from collections import Counter
from pathlib import Path

from dazedtl import system
from dazedtl.languages import reading_game
from dazedtl.storage import write_json

from . import left_reason
from .files import decode_json, digest, read_json
from .guided_lines import LineReader, _pointer, member_units, write_units

ACTION = "line_edit"
# Beside a save's receipt (publication): the file and, for each line it
# edited, the line's record before and after, which undoing it follows.
EDITS_FILE = "edits.json"
# Beside it, the file's translated copy as it was before the save,
# compressed, which undoing the save puts back where nothing wrote it since.
_BEFORE = "working.before"
# In a Guided workspace: each file's working copy a hand edit wrote, by its
# digest, with the digest of the copy it was written over, which a
# collection compares in its place (`under`).
_COPIES = "hand-edited-copies.json"
# Lines Lines shows and can't edit yet, with why.
_READ_ONLY = {
    "help": "Choice help can't be edited here yet: the game's choice "
    "plugin reads it row by row.",
    "label": "Note labels can't be edited here yet: the game reads them "
    "from its notes by a pattern.",
}
STALE = (
    "This line changed since you opened it. Close the editor and open the line again."
)
_AT_PROVIDER = (
    "This line is with the provider in a run that hasn't answered yet, so "
    "it can't be edited now. Edit it once the run ends."
)
_OUTSIDE = (
    "This file was changed in the game since its last Apply. Apply it on "
    "Translate first, then edit the line."
)
_BREAKS = re.compile("\r\n?|[\u2028\u2029]")


def locked(row):
    """Whether Lines can't edit the line its row (GuidedLines.rows) shows,
    by its type, as `view` says why (`locked`)."""
    from .guided_lines import _TYPES

    return row.get("type") in {_TYPES[kind] for kind in _READ_ONLY}


class Refused(ValueError):
    """Why a save writes nothing, with the codes its text lacks and the ID
    of that text."""

    def __init__(self, message, missing=(), part=None):
        super().__init__(message)
        self.missing, self.part = list(missing), part


def typed(text):
    """Text as an editor gives it, with one kind of line break, whatever
    was pasted in, and none at its end."""
    return _BREAKS.sub("\n", str(text)).rstrip("\n")


def _words(text):
    return "".join(str(text).split())


def _record():
    from util import hand_edits

    return hand_edits


def _of_file(edits, name):
    return {identity: edit for identity, edit in edits.items() if edit["file"] == name}


def in_force(units, edits):
    """Which of a file's hand *edits* hold on its *units* (LineReader.units):
    each unit's edit by the unit's ID, the edits that hold on another line
    than they name, old ID to new, and the edits dropped. An edit holds on
    the line it names while that line keeps the source it was written for.
    One whose line is gone or has another source, as after a game update
    moved the line, holds on the first line with its source that holds its
    words and no edit; any other is dropped."""
    by_id = {unit["id"]: unit for unit in units}
    held, loose = {}, {}
    for identity, edit in edits.items():
        unit = by_id.get(identity)
        if unit is not None and unit["source"] == edit["source"]:
            held[identity] = edit
        else:
            loose[identity] = edit
    moved, dropped = {}, {}
    for identity, edit in loose.items():
        words = _words(edit["text"])
        found = next(
            (
                unit["id"]
                for unit in units
                if unit["id"] not in held
                and unit["source"] == edit["source"]
                and _words(unit["held"]) == words
            ),
            None,
        )
        if found is None:
            dropped[identity] = edit
        else:
            held[found] = edit
            moved[identity] = found
    return held, moved, dropped


def marks(root, name, units):
    """What the Lines page says of the hand edits of the file *name* of the
    game at *root*: the edit in force on each of *units*, by the unit's ID,
    and the text of each dropped edit, by the ID of the line it was made
    on."""
    edits = _of_file(_record().read(root), name)
    if not edits:
        return {}, {}
    held, _moved, dropped = in_force(units, edits)
    return held, {identity: edit["text"] for identity, edit in dropped.items()}


def _shape(box):
    return None if box is None else [box.width, box.rows, box.kind]


def _breaks(unit, box):
    """Whether a text may hold line breaks: a message's or scrolling
    text's, one in a window of more than one row, or one that holds a break
    already."""
    return (
        (unit["line"] in ("message", "scroll") and not unit["names"])
        or (box is not None and box.rows != 1)
        or "\n" in unit["held"]
    )


def _codes(text):
    from util.runtime_text import split_protected_codes

    return split_protected_codes(text)[1::2]


def _refusal(root, unit, text, box):
    """Why *text* can't be saved as *unit*'s (`refusal`)."""
    return refusal(
        root,
        unit["id"],
        unit["source"],
        text,
        breaks=_breaks(unit, box),
        choice=unit["choice"] is not None,
    )


def refusal(root, identity, source, text, *, breaks, choice=False, constraints=None):
    """Why *text* can't be saved as the line *identity* whose source is
    *source*, as its sentence and the codes it lacks, or None: the check a
    translation file import passes (unit_results `import_problems`), with
    the line's *constraints*, read with the edit itself, so the source text
    it keeps is no problem. A text that may not hold line breaks
    (*breaks*) holds none, and a *choice* keeps the conditions its plugin
    reads. Every method's hand edit is checked here (unit_edits too)."""
    from util import rpgmaker_blocks as blocks
    from util.languages import active_source, active_target
    from util.source_text import keeping

    from .unit_results import import_problems

    if not text.strip():
        return "A line can't be saved empty.", []
    if "\n" in text and not breaks:
        return (
            (
                "Not saved. This text is on one row in the game, so it can't "
                "hold a line break."
            ),
            [],
        )
    if choice and sorted(blocks.conditions(text)) != sorted(blocks.conditions(source)):
        return (
            (
                "Not saved. A choice plugin reads if(...) or en(...) in a "
                "choice as a condition, so a choice can't hold one that the "
                "game's own text doesn't."
            ),
            [],
        )
    with keeping([*_record().pairs(root), (source, text)]):
        found = import_problems(
            root,
            {identity: {"source": source, "constraints": constraints or {}}},
            {identity: text},
            active_source(),
            active_target(),
        ).get(identity)
    if not found:
        return None
    if "control codes" in found:
        mine, theirs = Counter(_codes(text)), Counter(_codes(source))
        missing = list((theirs - mine).elements())
        extra = list((mine - theirs).elements())
        if missing:
            return "Not saved. This line must keep the codes the game reads.", missing
        if extra:
            return (
                "Not saved. This line holds a code the game's own text "
                "doesn't have: " + " ".join(extra) + ".",
                [],
            )
    return "Not saved. " + found, []


def _draft(unit):
    """What a text's editor opens with: what the game holds for it, or its
    source where that is a refusal note."""
    return unit["source"] if unit["noted"] else unit["held"]


def view(lines, name, identity):
    """The editor of the line *identity* of the file *name*, a row of
    GuidedLines.rows: each of its texts with what the game holds for it
    row by row (`loaded`, which a save names it by), what the editor opens
    with (`text`), the codes it must keep, drawn as chips, whether it may
    hold line breaks, and the conditions a choice plugin reads around a
    choice's label (`before`, `after`); `locked` says why a line can't be
    edited."""
    units, boxes = lines.editing(name)
    members = member_units(units, identity)
    held, _dropped = marks(lines.native["source"], name, units)
    return {
        "id": identity,
        "file": name,
        "locked": _READ_ONLY.get(members[0]["line"], ""),
        "edited": any(unit["id"] in held for unit in members),
        # Why only a code line's words change (unit_edits `view`).
        "care": "",
        "parts": [
            {
                "id": unit["id"],
                "name": bool(unit["names"]),
                "source": unit["source"],
                "text": typed(_draft(unit)),
                "loaded": unit["held"],
                "codes": sorted({*_codes(unit["source"]), *_codes(_draft(unit))}),
                "breaks": _breaks(unit, boxes.get(unit["id"])),
                # What a choice plugin reads around a choice's label, which
                # stays as it is.
                "before": unit["choice"].prefix if unit["choice"] else "",
                "after": unit["choice"].suffix if unit["choice"] else "",
            }
            for unit in members
        ],
    }


def _changes(root, name, units, boxes, identity, parts):
    """What saving *parts*, each a text's `id`, `text` and the `loaded` text
    its editor opened on, writes to the line *identity*: each changed unit
    with its text laid out and its window; raises ValueError with the
    refusal (`Refused`)."""
    from util.source_text import keeping

    members = {unit["id"]: unit for unit in member_units(units, identity)}
    if next(iter(members.values()))["line"] in _READ_ONLY:
        raise ValueError(_READ_ONLY[next(iter(members.values()))["line"]])
    changes = []
    for part in parts:
        unit = members.get(part["id"])
        if unit is None or unit["held"] != part["loaded"]:
            raise ValueError(STALE)
        text = typed(part["text"])
        if text == typed(_draft(unit)):
            continue
        box = boxes.get(unit["id"])
        refused = _refusal(root, unit, text, box)
        if refused is not None:
            raise Refused(refused[0], refused[1], unit["id"])
        with keeping([*_record().pairs(root), (unit["source"], text)]):
            changes.append((unit, _record().lay(text, box, unit["source"]), box))
    return changes


def _at_provider(lines, name, identity):
    """Whether a request holding the line is sending, queued at the
    provider or uncertain: the line is not translated and its file's last
    run says so (left_reason)."""
    rows = lines.rows(name)
    for row, reason in zip(rows, lines.reasons(name), strict=True):
        if row["id"] == identity:
            return left_reason.at_provider(reason)
    return False


def _ready(guided, lines, project_id, name):
    """Refuses a save of the file *name* while DazedTL can't write it: a
    tool operation or run that writes the game, a project not ready, a
    record of hand edits it can't read, Git not on the translation branch,
    or the game's file changed since it was read."""
    guided.idle(isolated_workers=True)
    guided.translation.ready(project_id)
    if problem := _record().unreadable(lines.native["source"]):
        raise ValueError(problem)
    waiting = guided.checkout_waiting(project_id)
    if waiting:
        raise ValueError(waiting)
    if guided.changed_sources(lines.native, [name]):
        raise ValueError(
            f"{name} changed in the game. Reload it from the game on "
            "Translate before editing its lines."
        )


def _refused(failure):
    """A refusal in the words a save answers with."""
    return {
        "problem": str(failure),
        "missing": failure.missing if isinstance(failure, Refused) else [],
        "part": failure.part if isinstance(failure, Refused) else None,
    }


def _operation(guided, lines, label, options):
    """Starts the tool operation saving *options* (`save`); its ID."""
    from copy import deepcopy

    native, backend = lines.native, guided.backend
    folder = backend.workflows.folder(native["id"])
    job = backend.operations.start(
        {
            "project_id": native["id"],
            "project": deepcopy(native),
            "folder": str(folder),
            "action": ACTION,
            "label": label,
            "guard": backend.guided_guard(native, folder),
            "options": options,
        }
    )
    return job["id"]


def _kept_parts(parts):
    return [{key: part[key] for key in ("id", "text", "loaded")} for part in parts]


def start(guided, lines, project_id, name, identity, parts, remove=False):
    """Starts saving the *parts* of the line *identity* an editor changed,
    or taking its edit back with *remove*, as a tool operation (`save`):
    {"operation": its ID}, or {"problem": why not, "missing": the codes a
    text lacks, "part": that text}; neither where nothing changed. A save
    is refused only while a request holds the line at the provider: it
    ends no estimate and no stopped run, and sends nothing."""
    refused = {
        "operation": None,
        "saved": "",
        "problem": "",
        "missing": [],
        "part": None,
    }
    try:
        _ready(guided, lines, project_id, name)
        units, boxes = lines.editing(name)
        root = lines.native["source"]
        if remove:
            held, _dropped = marks(root, name, units)
            if not any(unit["id"] in held for unit in member_units(units, identity)):
                raise ValueError(STALE)
        elif not _changes(root, name, units, boxes, identity, parts):
            return refused
        if _at_provider(lines, name, identity):
            raise ValueError(_AT_PROVIDER)
    except ValueError as failure:
        return {**refused, **_refused(failure)}
    return {
        **refused,
        "operation": _operation(
            guided,
            lines,
            ("Remove an edit in " if remove else "Edit a line in ") + name,
            {
                "file": name,
                "line": identity,
                "parts": _kept_parts(parts),
                "remove": bool(remove),
            },
        ),
    }


def start_lines(guided, lines, project_id, name, edits):
    """Starts saving several lines of the file *name* as one tool operation
    and one checkpoint (`save`), as `start` saves one: *edits* gives each
    line's texts by the ID of the text (view `parts`), and a text it leaves
    out stays as it is. Each line is checked as `start` checks it, and one
    refused leaves the others to save: {"operation": its ID, or None where
    no line changes, "unchanged": the lines it gave as they are,
    "refused": why each refused line is, by line ID}. Raises ValueError
    while the file can't be saved at all."""
    _ready(guided, lines, project_id, name)
    units, boxes = lines.editing(name)
    root = lines.native["source"]
    reasons = dict(
        zip((row["id"] for row in lines.rows(name)), lines.reasons(name), strict=True)
    )
    asked, unchanged, refused = [], [], {}
    for identity, texts in edits.items():
        try:
            parts = [
                {
                    "id": unit["id"],
                    "text": texts.get(unit["id"], typed(_draft(unit))),
                    "loaded": unit["held"],
                }
                for unit in member_units(units, identity)
            ]
            if not _changes(root, name, units, boxes, identity, parts):
                unchanged.append(identity)
                continue
            if left_reason.at_provider(reasons.get(identity)):
                raise ValueError(_AT_PROVIDER)
        except ValueError as failure:
            refused[identity] = _refused(failure)
            continue
        asked.append({"line": identity, "parts": parts})
    operation = None
    if asked:
        many = len(asked) != 1
        operation = _operation(
            guided,
            lines,
            (f"Edit {len(asked)} lines in " if many else "Edit a line in ") + name,
            {"file": name, "lines": asked, "remove": False},
        )
    return {"operation": operation, "unchanged": unchanged, "refused": refused}


def _copies(folder):
    path = Path(folder) / _COPIES
    try:
        return read_json(path) if path.is_file() and not path.is_symlink() else {}
    except OSError, ValueError:
        return {}


def under(folder):
    """How a working copy that hand edits were written into is told from the
    copies under them, in the Guided workspace *folder*: a function that
    gives, for a file's name and a copy's digest, the digests the copy
    counts as: itself, and for the copy the edits were last written into,
    each copy they were written over, back to the one under them all, such
    as a run's output. A run's collection compares them and a file's run is
    found by them, so edits, even ones saved between a run's start and its
    collection, make a file's translation no stranger to the run that saved
    or started from it."""
    copies = _copies(folder)

    def counted(name, value):
        kept = copies.get(name)
        if isinstance(kept, dict) and kept.get("digest") == value:
            return frozenset({value, kept.get("base"), *kept.get("over", [])})
        return frozenset({value})

    return counted


def _keep(folder, name, value, written):
    """Records that the working copy of *name* with the digest *value* is
    hand edits written over the copy with the digest *written*, and so over
    every copy that one was written over (`under`)."""
    kept = _copies(folder).get(name)
    if isinstance(kept, dict) and kept.get("digest") == written:
        base, over = kept.get("base"), [*kept.get("over", []), written]
    else:
        base, over = written, []
    write_json(
        Path(folder) / _COPIES,
        {**_copies(folder), name: {"digest": value, "base": base, "over": over}},
    )


def _target(project):
    from dazedtl.compatibility.text import fitting_layout

    layout = fitting_layout({"project": project})
    return layout, layout.target if layout else None


def _put(document, written):
    """Makes *document* hold *written* in place, for whoever holds it."""
    if isinstance(document, dict):
        document.clear()
        document.update(written)
    else:
        document[:] = written


def _held(reader, name, document, edits, layout, target):
    """*document*, a copy of the file *name* about to be written, with each
    hand edit in force on it written where it holds other text, or None
    where it holds them all. With a *layout* the copy is fitted to the game's
    Line widths: there an edit laid out for another window keeps the
    fitter's rewrap of its own words, and is laid out for this one
    (util/hand_edits `lay`) under any other text."""
    from util import rpgmaker_rewrap as rewrap

    # units() reads the original's places for a copy that holds sources.
    units = reader.units(name, b'"_original"', document, counted=True)
    held, _moved, _dropped = in_force(units, edits)
    boxes = rewrap.boxes(document, name, layout, reader.reading) if layout else {}
    rows = []
    for unit in units:
        edit = held.get(unit["id"])
        if edit is None or unit["held"] == edit["text"]:
            continue
        text = edit["text"]
        if layout is not None and not unit["name_box"]:
            box = boxes.get(_pointer(unit["paths"][0]))
            if _shape(box) != edit.get("box"):
                if _words(unit["held"]) == _words(text):
                    continue
                text = _record().lay(text, box, unit["source"])
        rows.append((unit, text))
    if not rows:
        return None
    return write_units(document, rows, name, target, reader.reading, typed=True)


def hold(plan, name, document, layout):
    """Keeps the hand edits of the plan's game in *document*, the file
    *name* as a tool action is about to write it to the game, fitted to
    *layout*, in place; whether it changed. Every writer of a Guided
    game's text calls it: Apply, Reapply of an older output, a save's own
    publication and a fit to new Line widths."""
    project = plan["project"]
    edits = _of_file(_record().read(project["source"]), name)
    if not edits:
        return False
    reader = LineReader.of_plan(plan)
    written = _held(reader, name, document, edits, layout, _target(project)[1])
    if written is None:
        return False
    _put(document, written)
    return True


def collected(project, folder, name, output):
    """What the working copy of the file *name* becomes when a run's
    *output*, its bytes, is collected into the Guided workspace *folder*:
    the output with the game's hand edits kept, recorded as written over
    it (`under`); the output itself for a file without edits."""
    from dazedtl.compatibility.text import engine_json

    root = project["source"]
    edits = _of_file(_record().read(root), name)
    if not edits:
        return output
    with reading_game(root):
        reader = LineReader.of_plan({"project": project, "folder": str(folder)})
        written = _held(
            reader, name, decode_json(output), edits, None, _target(project)[1]
        )
    if written is None:
        return output
    held = engine_json(written, newline=output.endswith(b"\n"))
    _keep(folder, name, digest(held), digest(output))
    return held


def replaced(root, translations):
    """Drops the hand edit of each line a translation file import gave
    other words, *translations* by line ID: the import is the user's newer
    word on it."""
    record = _record()
    edits = record.read(root)
    kept = {
        identity: edit
        for identity, edit in edits.items()
        if identity not in translations
        or _words(translations[identity]) == _words(edit["text"])
    }
    if len(kept) != len(edits):
        record.write(root, kept)


def kept_reason(text):
    """Why every method's Text QA leaves out a correction of a line the user
    edited by hand to *text*."""
    return (
        f"You edited “{' '.join(text.split())}” by hand on Lines, "
        "and a line you edited keeps your text."
    )


def writes_over(operation, places):
    """Whether a Text QA correction *operation* (util/qa/apply
    `correction_map`) writes over a line at the JSON pointers *places* of
    its file: the same value, or one inside the other, as a correction of a
    Show Text header names its command's parameters."""
    pointers = (
        [operation["pointer"]]
        if operation.get("kind") == "show-text"
        else operation["live_pointers"]
    )
    return any(
        place == pointer
        or place.startswith(pointer + "/")
        or pointer.startswith(place + "/")
        for place in places
        for pointer in pointers
    )


def kept_from(plan, operations, inventory):
    """The findings of Text QA whose correction *operations* (util/qa/apply
    `correction_map`) would write over a line edited by hand, each by its
    ID with that edit's text: the line keeps the user's text, so an apply
    leaves those corrections out. An Assistant-led game's edits count where
    the game holds them, which *inventory*, the QA task's inventory.json,
    helps find (unit_edits `kept_findings`)."""
    from .unit_edits import kept_findings

    project = plan["project"]
    edits = _record().read(project["source"])
    if not edits:
        return kept_findings(plan, operations, inventory)
    by_file: dict[str, list] = {}
    for operation in operations:
        by_file.setdefault(operation["file"], []).append(operation)
    found: dict[str, str] = {}
    reader = None
    for name, corrections in by_file.items():
        mine = _of_file(edits, name)
        if not mine:
            continue
        reader = reader or LineReader.of_plan(plan)
        # The corrections name places in the game's copy.
        units = reader.units(
            name, system.read_bytes(reader.inputs.game_copy(name)), counted=True
        )
        held, _moved, _dropped = in_force(units, mine)
        for unit in units:
            if unit["id"] not in held:
                continue
            places = [_pointer(path) for path in unit["paths"]]
            for operation in corrections:
                if writes_over(operation, places):
                    found.setdefault(operation["finding_id"], held[unit["id"]]["text"])
    return {**kept_findings(plan, operations, inventory), **found}


def _write(reader, root, folder, name, changes, entries, target):
    """Writes *changes*, each a unit's ID with its text, into the working
    copy of the file *name*, and *entries*, each line's record or None for
    none, into the game's record of its hand edits; returns what puts both
    back, each line's record as written, and the file's translated copy:
    its bytes before, None for none, its digest after and what was recorded
    of it before (`_COPIES`). A file read from the game until now gets its
    input copy first, as an import gives it one."""
    from dazedtl.compatibility.text import engine_json

    record, inputs = _record(), reader.inputs
    edits = dict(record.read(root))
    path = inputs.newest(name)
    raw = system.read_bytes(path)
    before = decode_json(raw)
    units = {unit["id"]: unit for unit in reader.units(name, raw, before, counted=True)}
    rows = [(units[identity], text) for identity, text in changes.items()]
    data = engine_json(
        write_units(before, rows, name, target, reader.reading, typed=True),
        newline=raw.endswith(b"\n"),
    )
    if not inputs.saved("files", name):
        inputs.prepare([name])
    destination = inputs.path("translated", name)
    old = system.read_bytes(destination) if destination.is_file() else None
    copies = _copies(folder).get(name)
    system.write_bytes(destination, data)
    _keep(folder, name, digest(data), digest(raw))
    after = reader.units(name, data, counted=True)
    # The record follows the file: an edit that moved with its line is
    # named by its new place, and a dropped one goes once nothing shows it.
    mine = _of_file(edits, name)
    _held_now, moved, dropped = in_force(after, mine)
    for was, now in moved.items():
        edits[now] = edits.pop(was)
    by_id = {unit["id"]: unit for unit in after}
    for identity in dropped:
        if identity not in by_id or by_id[identity]["state"] == "translated":
            edits.pop(identity)
    previous = dict(record.read(root))
    for identity, entry in entries.items():
        if entry is None:
            edits.pop(identity, None)
        else:
            edits[identity] = {**entry, "text": by_id[identity]["held"]}
    record.write(root, edits)

    def undo():
        if old is None:
            system.unlink(destination, missing_ok=True)
        else:
            system.write_bytes(destination, old)
        write_json(
            Path(folder) / _COPIES,
            {
                key: value
                for key, value in {**_copies(folder), name: copies}.items()
                if value is not None
            },
        )
        record.write(root, previous)

    return (
        undo,
        {identity: edits.get(identity) for identity in entries},
        {"before": old, "after": digest(data), "kept": copies},
    )


def save(plan, log):
    """Runs a save of a line, of several lines of a file (`start_lines`),
    or the taking back of a line's edit: the working copy and the record of
    hand edits (`_write`), then the file's
    publication to the game as one checkpoint, fitted to the Line widths
    with every hand edit held (compatibility/text `frozen_edit`). A
    publication that fails leaves the working copy and the record as they
    were. An Assistant-led line's save is unit_edits `save`."""
    from dazedtl.compatibility import text as publishing

    from . import publication

    if plan["options"].get("method"):
        from . import unit_edits

        return unit_edits.save(plan, log)
    project, folder, options = plan["project"], Path(plan["folder"]), plan["options"]
    root, name = project["source"], options["file"]
    # Several lines saved together (`start_lines`), or one line.
    asked = options.get("lines") or [
        {"line": options["line"], "parts": options.get("parts", [])}
    ]
    identity = asked[0]["line"]
    reader = LineReader.of_plan(plan)
    _layout, target = _target(project)
    units, boxes = reader.editing(name)
    held, _dropped = marks(root, name, units)
    shown = {unit["id"]: unit for unit in units}
    if options["remove"]:
        mine = [unit for unit in member_units(units, identity) if unit["id"] in held]
        if not mine:
            raise ValueError(STALE)
        changes = {unit["id"]: held[unit["id"]]["prior"] for unit in mine}
        entries = dict.fromkeys(changes)
    else:
        found = [
            change
            for line in asked
            for change in _changes(
                root, name, units, boxes, line["line"], line["parts"]
            )
        ]
        if not found:
            return {"message": "Nothing changed.", "saved": False}
        changes = {unit["id"]: text for unit, text, _box in found}
        entries = {
            unit["id"]: {
                "file": name,
                "source": unit["source"],
                "text": text,
                "box": _shape(box),
                # What taking the edit back puts back: the line as it was
                # before its first edit.
                "prior": held[unit["id"]]["prior"]
                if unit["id"] in held
                else shown[unit["id"]]["held"],
            }
            for unit, text, box in found
        }
    if publishing.edited_outside(plan, name):
        raise ValueError(_OUTSIDE)
    before = {identity: held.get(identity) for identity in entries}
    undo, written, copy = _write(reader, root, folder, name, changes, entries, target)
    try:
        # Read with the edit just recorded, which the fit keeps its rows by.
        with reading_game(root):
            frozen = publishing.frozen_edit(plan, name)
        if frozen is not None:
            base = folder / "text-publications" / frozen["id"]
            if copy["before"] is not None:
                system.write_bytes(base / _BEFORE, zlib.compress(copy["before"]))
            write_json(
                base / EDITS_FILE,
                {
                    "version": 1,
                    "file": name,
                    "copy": [
                        copy["before"] and digest(copy["before"]),
                        copy["after"],
                    ],
                    "kept": copy["kept"],
                    "entries": {key: [before[key], written[key]] for key in entries},
                },
            )
            publication.publish(folder, root, frozen, log)
    except BaseException:
        undo()
        raise
    return {
        "message": "Removed your edit."
        if options["remove"]
        else "Saved your edit."
        if len(asked) == 1
        else f"Saved {len(asked)} edits.",
        "saved": True,
        "file": name,
        "line": identity,
    }


def follow(folder, root, restored):
    """Follows a restore of the batch *restored* in the Guided workspace
    *folder*, made through the game's checkpoints: when the batch is a
    save of a line, its edit leaves the working copy and the record too,
    and when it is the restore of one, the edit comes back. A line that
    changed its source since is left as it is."""
    from . import publication

    rows = {row["id"]: row for row in publication.records(folder)}
    depth, batch = 0, restored
    while batch.get("restores"):
        batch = rows.get(batch["restores"])
        depth += 1
        if batch is None:
            return
    path = Path(folder) / "text-publications" / batch["id"] / EDITS_FILE
    if batch.get("kind") != ACTION or not path.is_file() or path.is_symlink():
        return
    saved = read_json(path)
    if saved.get("method"):
        from . import unit_edits

        unit_edits.follow(saved, depth, root)
        return
    name = saved["file"]
    # Each line's record as this restore leaves it, and as it was.
    wanted = {key: pair[depth % 2] for key, pair in saved["entries"].items()}
    taken = {key: pair[1 - depth % 2] for key, pair in saved["entries"].items()}
    from desktop.backend.workflow import located

    # The workspace's record names its files inside the game, wherever the
    # game is.
    project = located(read_json(Path(folder) / "project.json"), root)
    with reading_game(root):
        reader = LineReader.of_plan({"project": project, "folder": str(folder)})
        translated = reader.inputs.path("translated", name)
        raw = system.read_bytes(reader.inputs.newest(name))
        if depth % 2 == 0 and translated.is_file() and digest(raw) == saved["copy"][1]:
            # Nothing wrote the working copy since the save: it and the
            # record are again what they were, to the byte.
            was = saved["copy"][0]
            if was is None:
                system.unlink(translated, missing_ok=True)
            else:
                data = zlib.decompress(system.read_bytes(path.parent / _BEFORE))
                if digest(data) != was:
                    raise ValueError("A saved edit's earlier copy changed.")
                system.write_bytes(translated, data)
            write_json(
                Path(folder) / _COPIES,
                {
                    key: value
                    for key, value in {**_copies(folder), name: saved["kept"]}.items()
                    if value is not None
                },
            )
            edits = dict(_record().read(root))
            for identity, entry in wanted.items():
                edits.pop(identity, None)
                if entry is not None:
                    edits[identity] = entry
            _record().write(root, edits)
            return
        units = {unit["id"]: unit for unit in reader.units(name, raw, counted=True)}
        changes, entries = {}, {}
        for identity, entry in wanted.items():
            unit, other = units.get(identity), taken[identity]
            if unit is None or unit["source"] != (entry or other)["source"]:
                continue
            entries[identity] = entry
            changes[identity] = entry["text"] if entry else other["prior"]
        if changes:
            _write(reader, root, folder, name, changes, entries, _target(project)[1])
