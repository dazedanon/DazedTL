"""Editing an Assistant-led or Manual game's lines by hand on the Lines page,
and what keeps such an edit through every later write of its line.

These methods name lines by their units' IDs (exchange.UnitLines). An edit
is checked as Guided's is (hand_edits `refusal`) and saved as a receipt of
its own in the accepted results (unit_results `save_edit`), which answers
its unit before any other, so no later run sends the line and every run's
results give the user's text, and in the method's record of hand edits
(util/hand_edits), by unit ID. Where the game's text is then depends on the
method and on what the assistant's units file says of the line:

- An Assistant-led unit with a `location` in a data file of an RPG Maker
  game (organize `places`), whose text is still there, is written into the
  game at once, as one checkpoint, by a tool operation of its own (`start`,
  `save`): its text laid out for its window over the location's rows, or,
  for text the game reads as code, only its span of the value changed
  (util/hand_edits `placed`, util/code_text). Undoing the checkpoint takes
  the edit out of the record and the results too (`follow`).
- Any other Assistant-led unit waits for the assistant, which writes it in
  with its other work: the save reopens injection, whose brief names the
  line (`briefed`), and Lines says it is saved, not in the game yet, until
  injection is done again (`waiting`).
- A Manual unit's game is written by the user's own tools, from an export
  of the translations.

An edit is in force while its unit keeps the source it was written for.
Every writer of an Assistant-led game's text holds it (`kept`, util/hand_edits
`hold`), a run's export and results give it (`in_place`), an estimate whose requests
hold it can't be approved (`refuse_estimate`), Text QA leaves its corrections
of it out (`left_out`, `kept_findings`), and a translation file import that
gives the line other words replaces it (`replaced`).
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from util import code_text, workers
from util import hand_edits as record

from dazedtl import system
from dazedtl.storage import write_json

from . import hand_edits, organize, unit_results
from .files import decode_json, project_path, read_json
from .hand_edits import _AT_PROVIDER, ACTION, EDITS_FILE, STALE, Refused, typed

LEN, MANUAL = "len", "manual"
# What Lines says beside a line saved where the game doesn't hold it yet,
# and beside a line the game reads as code.
WAITING = "Saved, not in the game yet"
CODE = "Game code"
# What a Manual line says once its edit is saved, where the game takes it;
# an Assistant-led line's note and the edits its assistant writes in say it
# there (`notes`, `waiting`).
_SAVED = {
    MANUAL: "Saved. Export translations on Progress, and your tools write it "
    "into the game."
}
_REMOVED = "Removed your edit."
# Why only a code line's words change, by how the game reads it, where its
# extractor gave no reason of its own.
_CARE = {
    code_text.SCRIPT: "the game runs this line as a script, so only the words "
    "inside its quotes can change.",
    code_text.WORDS: "the plugin reads the rest of this command, so only its "
    "words can change.",
}
_CARE_OTHER = "the game reads the rest of this line, so only its words can change."
_AFTER = {
    LEN: " Your assistant checks the game still starts.",
    MANUAL: " Your own tools write it into the game.",
}
_UNKEPT = (
    "Not saved. DazedTL can't keep this line's Japanese text in the game's "
    "file, so it can't change it here. Ask your assistant to change it."
)
ESTIMATE = (
    "A line this estimate would pay to translate was edited by hand since, "
    "so it can no longer be approved. A new estimate leaves that line out."
)


def _words(text):
    return "".join(str(text or "").split())


# Each units file last read, by its path, with its signature then: Lines
# and every writer of the game read it, and a large game's takes long to
# check.
_UNITS: dict[str, tuple[Any, list, dict]] = {}


def units_of(root, relative):
    """The units of the units file at *relative* in the game at *root*, as
    organize checks them (units_input), and where each sits and how
    carefully its text is edited, by unit ID (organize `places`), read
    once while the file is unchanged."""
    from dazedtl.freshness import signature

    path = project_path(root, relative)
    key = signature(path.stat())
    kept = _UNITS.get(str(path))
    if kept is None or kept[0] != key:
        value = read_json(path)
        kept = (key, organize.units_input(value), organize.places(value))
        if len(_UNITS) > 4:
            _UNITS.clear()
        _UNITS[str(path)] = kept
    return kept[1], kept[2]


def _in_force(edits, sources):
    """The *edits* whose units keep the source they were written for, each
    unit's source by its ID in *sources*, and the text of each other one,
    by unit ID: every reader of an edit counts it only while it is in
    force."""
    held, dropped = {}, {}
    for identity, edit in edits.items():
        if identity in sources and sources[identity] == edit["source"]:
            held[identity] = edit
        else:
            dropped[identity] = edit["text"]
    return held, dropped


def marks(lines):
    """What the Lines page says of the hand edits of the unit line set
    *lines* (exchange.UnitLines): the edit in force on each unit, by its ID,
    and the text of each edit whose unit's source changed."""
    return _in_force(record.read(lines.root, lines.method), _sources(lines.by_id))


def _sources(by_id):
    """Each unit's source by its ID, of the units by their IDs *by_id*."""
    return {identity: unit["source"] for identity, unit in by_id.items()}


def _late(workspace, project_id, held):
    """The Assistant-led edits of *held* the game doesn't hold yet, by unit
    ID: saved where DazedTL could not write them, until the assistant's
    injection reports done after the save (phases `done_at`)."""
    from . import phases

    done = phases.done_at(workspace, project_id, "injection") if held else ""
    return {
        identity: edit
        for identity, edit in held.items()
        if not edit.get("placed") and not (done > edit.get("saved", ""))
    }


def waiting(lines):
    """The edits in force of the line set *lines* that the game doesn't hold
    yet, by unit ID (`_late`): an Assistant-led game's, since a Manual
    game's own tools write it."""
    if lines.method != LEN:
        return {}
    held, _dropped = marks(lines)
    return _late(lines.store.workspace, lines.project_id, held) if held else {}


def briefed(workspace, project_id, root):
    """The Assistant-led game's units edited by hand that its assistant
    writes in with its injection (`waiting`), each its ID and group, in the
    units file's order, for the phase's brief (len_steps `_injection`)."""
    from .jobs import RunStore

    edits = record.read(root, LEN)
    found = (
        _assistant_units(RunStore(Path(workspace)), project_id, root) if edits else None
    )
    if found is None:
        return []
    units, _places = found
    held, _dropped = _in_force(edits, {unit["id"]: unit["source"] for unit in units})
    late = _late(workspace, project_id, held)
    return [
        {"id": unit["id"], "group": unit["group"]}
        for unit in units
        if unit["id"] in late
    ]


def notes(lines, units):
    """What Lines says beside each of *units*, rows of one group of the line
    set *lines*: whether the user edited it by hand, its note (Game code,
    and Saved, not in the game yet) and the text of an edit its unit's new
    source dropped, by unit ID."""
    held, dropped = marks(lines)
    late = waiting(lines) if held else {}
    found = {}
    for unit in units:
        identity = unit["id"]
        said = (
            [CODE] if (lines.places.get(identity) or {}).get("care", "") != "" else []
        )
        if identity in late:
            said.append(WAITING)
        found[identity] = {
            "edited": identity in held,
            "note": " · ".join(said),
            **({"dropped": dropped[identity]} if identity in dropped else {}),
        }
    return found


def _assistant_units(store, project_id, root):
    """The units of the run organize compiled last and their places, or
    None before one."""
    from .exchange import assistant_run

    found = assistant_run(store, project_id)
    if found is None:
        return None
    try:
        return units_of(root, found[1]["units"])
    except OSError, ValueError, KeyError:
        return None


class _Where:
    """Where a unit's text sits in the game's file: its game-relative path,
    bytes and JSON document, its location's pointers and the values there,
    whether its extractor marked it code, and how the game reads it
    (util/hand_edits `reading`)."""

    def __init__(self, relative, raw, document, pointers, code):
        self.relative, self.raw, self.document = relative, raw, document
        self.pointers, self.code = pointers, code
        self.how = record.reading(document, pointers, code)
        self.values = [record.value_at(document, pointer) for pointer in pointers]


def _where(root, unit, place, texts):
    """Where the Assistant-led *unit* sits in an RPG Maker game's data file,
    by its *place* (organize `places`), while that file holds its text
    there: any of *texts*, such as its translation and its source, over the
    location's rows, or once in a value the game reads as code; None for a
    unit DazedTL can't write itself."""
    from util.project_preparation import rpgmaker_layout

    place = place or {}
    location = place.get("location")
    if not location:
        return None
    layout = rpgmaker_layout(Path(root))
    if layout is None:
        return None
    try:
        path = project_path(root, location["file"])
        data = Path(layout["data_path"]).resolve()
        if path.is_symlink() or path.resolve().parent != data or not path.is_file():
            return None
        raw = system.read_bytes(path)
        document = decode_json(raw)
    except OSError, ValueError:
        return None
    where = _Where(
        location["file"], raw, document, location["pointers"], place["care"] != ""
    )
    if not all(isinstance(value, str) for value in where.values):
        return None
    if where.how != code_text.PLAIN:
        found = code_text.span(where.values[0], texts, where.how)
        return where if found is not None else None
    if _words("".join(where.values)) in {_words(text) for text in texts if text}:
        return where
    # A line Text QA corrected keeps its source beside it in the game.
    command = record.value_at(document, where.pointers[0].rsplit("/parameters/", 1)[0])
    if isinstance(command, dict) and _words(command.get("_original")) == _words(
        unit["source"]
    ):
        return where
    return None


def _holds(where, edit):
    """Whether the game's file *where* reads holds *edit*'s text at its
    location."""
    if where.how != code_text.PLAIN:
        return code_text.span(where.values[0], [edit["text"]], where.how) is not None
    return _words("".join(where.values)) == _words(edit["text"])


def _breaks(root, unit, where, texts):
    """Whether a unit's text may hold line breaks, as a Guided line's may
    (hand_edits `_breaks`): one laid out over several rows, a message's or
    scrolling text's or one in a window of more than one row, a message's
    or narration's the assistant writes in, or one that holds a break
    already; text the game reads as code never does."""
    if where is not None and where.how != code_text.PLAIN:
        return False
    if any("\n" in (text or "") for text in texts):
        return True
    if where is None:
        return unit["kind"] in {"dialogue", "narration"}
    if len(where.pointers) > 1:
        return True
    from util import rpgmaker_rewrap as rewrap
    from util.len_originals import READING
    from util.rpgmaker_rewrap import Layout

    layout = Layout.of_game(root)
    box = (
        rewrap.boxes(where.document, Path(where.relative).name, layout, READING).get(
            where.pointers[0]
        )
        if layout is not None
        else None
    )
    return box is not None and (box.kind in ("message", "scroll") or box.rows != 1)


def _care(lines, identity, where):
    """What the editor says of a line the game reads as code, "" for plain
    text: the extractor's reason, or one for how the game reads it."""
    reason = (lines.places.get(identity) or {}).get("care", "")
    how = where.how if where is not None else code_text.PLAIN
    if reason == "" and how == code_text.PLAIN:
        return ""
    reason = (reason or _CARE.get(how, _CARE_OTHER)).strip()
    if not reason.endswith((".", "!", "?")):
        reason += "."
    return "Game code: " + reason + _AFTER[lines.method]


def _opened(lines, name, identity):
    """The unit *identity* of the group *name*, its current translation or
    None, the edit in force on it and, for an Assistant-led unit, where the
    game holds its text (`_where`)."""
    unit = lines.by_id.get(identity)
    if unit is None or unit["group"] != name:
        raise ValueError(STALE)
    current = lines.groups.of(name).get(identity)
    held, _dropped = marks(lines)
    edit = held.get(identity)
    where = None
    if lines.method == LEN:
        texts = [current, edit and edit.get("prior"), unit["source"]]
        where = _where(lines.root, unit, lines.places.get(identity), texts)
    return unit, current, edit, where


def view(lines, name, identity):
    """The editor of the unit *identity* of the group *name*, as
    hand_edits `view` gives a Guided line's: its one text with the
    translation it holds now (`loaded`, which a save names it by), the
    codes it must keep, whether it may hold line breaks, and for text the
    game reads as code the parts around its words, which stay as they are,
    with why (`care`)."""
    unit, current, edit, where = _opened(lines, name, identity)
    draft = current if current is not None else unit["source"]
    before = after = ""
    if where is not None and where.how != code_text.PLAIN:
        texts = [current, edit and edit.get("prior"), unit["source"]]
        found = code_text.span(where.values[0], texts, where.how)
        if found is not None:
            before, after = where.values[0][: found[0]], where.values[0][found[1] :]
    return {
        "id": identity,
        "file": name,
        "locked": "",
        "edited": edit is not None,
        "care": _care(lines, identity, where),
        "parts": [
            {
                "id": identity,
                "name": False,
                "source": unit["source"],
                "text": typed(draft),
                "loaded": current or "",
                "codes": sorted(
                    {*hand_edits._codes(unit["source"]), *hand_edits._codes(draft)}
                ),
                "breaks": _breaks(lines.root, unit, where, [unit["source"], current]),
                "before": before.strip(),
                "after": after.strip(),
            }
        ],
    }


def _entry(pair, unit, text, current, edit, where):
    """The record of an edit of *unit* to *text*, kept by its unit's ID, in
    the language *pair*; its receipt is added once saved."""
    return {
        "file": unit["group"],
        "source": unit["source"],
        "text": text,
        "language": pair["source"],
        "target": pair["target"],
        "constraints": unit["constraints"],
        # What taking the edit back puts back: the translation before its
        # first edit, and the game's values there for one written in.
        "prior": edit["prior"] if edit else current,
        "receipt": "",
        "saved": workers.now(),
        "placed": where is not None,
        **(
            {
                "location": {"file": where.relative, "pointers": where.pointers},
                "code": where.code,
                "before": edit["before"]
                if edit and edit.get("before")
                else where.values,
            }
            if where is not None
            else {}
        ),
    }


def _apply(where, entry, document, root, identity, removing=False, replaced=None):
    """Writes *entry*'s edit into *document*, a copy of the game file
    *where* reads that other edits of a save may have written too, at the
    unit's location over *replaced*, the line's translation now, or with
    *removing* the values it held before the edit; raises ValueError with
    why it can't be."""
    from util.rpgmaker_rewrap import Layout

    name = Path(where.relative).name
    try:
        values = (
            entry["before"]
            if removing
            else record.placed(document, entry, name, Layout.of_game(root), replaced)
        )
    except code_text.Refused as refused:
        raise Refused(str(refused), (), identity) from None
    if values is None or len(values) != len(where.pointers):
        raise ValueError(STALE)
    for pointer, value in zip(where.pointers, values, strict=True):
        record._put(document, pointer, value)


def _rendered(where, document):
    """The bytes of the game file *where* reads as *document* holds it, its
    sources kept; raises ValueError where the game's text can't keep them."""
    from util.len_originals import _rendered_like, keep_sources

    try:
        keep_sources(where.document, document, filename=Path(where.relative).name)
    except ValueError:
        raise ValueError(_UNKEPT) from None
    return _rendered_like(document, where.raw).encode("utf-8")


def _written(where, entry, root, identity, removing=False, replaced=None):
    """The bytes of the game file *where* reads with *entry*'s edit written
    at its location over *replaced*, the line's translation now, or with
    *removing* the values it held before the edit, its sources kept; raises
    ValueError with why it can't be."""
    document = copy.deepcopy(where.document)
    _apply(where, entry, document, root, identity, removing, replaced)
    return _rendered(where, document)


def start(translation, guided, lines, project_id, name, identity, parts, remove=False):
    """Starts saving the *parts* of the unit *identity* an editor changed,
    or taking its edit back with *remove*, as hand_edits `start` does a
    Guided line's: {"operation": the tool operation writing it into the
    game} for an Assistant-led line DazedTL writes itself, {"saved": what
    its row says beside it, if anything} for one saved at once or where
    nothing changed, or {"problem": why not, "missing": the codes a text
    lacks, "part": that text}. A save is refused only while a request
    holds the line at the provider: it ends no estimate and no stopped
    run, and sends nothing."""
    nothing = {
        "operation": None,
        "saved": "",
        "problem": "",
        "missing": [],
        "part": None,
    }
    try:
        if problem := record.unreadable(lines.root, lines.method):
            raise ValueError(problem)
        unit, current, edit, where = _opened(lines, name, identity)
        text = None
        if remove:
            if edit is None:
                raise ValueError(STALE)
        else:
            if len(parts) != 1 or parts[0].get("id") != identity:
                raise ValueError(STALE)
            if parts[0].get("loaded", "") != (current or ""):
                raise ValueError(STALE)
            text = typed(parts[0]["text"])
            if text == typed(current if current is not None else unit["source"]):
                return nothing
            found = hand_edits.refusal(
                lines.root,
                identity,
                unit["source"],
                text,
                breaks=_breaks(lines.root, unit, where, [unit["source"], current]),
                constraints=unit["constraints"],
            )
            if found is not None:
                raise Refused(found[0], found[1], identity)
        if lines.at_provider(identity):
            raise ValueError(_AT_PROVIDER)
        if (
            where is not None
            and remove
            and not (edit and edit.get("placed") and _holds(where, edit))
        ):
            # The game holds other text there now, which stays.
            where = None
        if where is not None:
            translation.idle(project_id, "operation")
            # Refused now as the save would refuse it, before it starts.
            _written(
                where,
                edit
                if remove
                else _entry(lines.pair, unit, text, current, edit, where),
                lines.root,
                identity,
                removing=remove,
                replaced=current,
            )
            native = _native(translation, guided, project_id)
            if native is not None:
                return {
                    **nothing,
                    "operation": _operation(
                        translation,
                        guided,
                        native,
                        lines,
                        name,
                        [{"line": identity, "text": text, "loaded": current or ""}],
                    ),
                }
    except ValueError as failure:
        return {
            **nothing,
            "problem": str(failure),
            "missing": failure.missing if isinstance(failure, Refused) else [],
            "part": failure.part if isinstance(failure, Refused) else None,
        }
    return {
        **nothing,
        "saved": _save_now(translation, lines, project_id, unit, text, current, edit),
    }


def start_lines(translation, guided, lines, project_id, name, edits):
    """Starts saving several units of the group *name*, as `start` saves
    one: *edits* gives each unit's text by its ID. Each is checked as
    `start` checks it, and one refused leaves the others to save. Units
    DazedTL writes into the game go in one tool operation and one
    checkpoint; the others are saved at once. {"operation": its ID or None,
    "saved": the units saved at once, "unchanged": those given as they
    are, "refused": why each refused unit is, by unit ID}."""
    outcome: dict[str, Any] = {
        "operation": None,
        "saved": [],
        "unchanged": [],
        "refused": {},
    }
    if problem := record.unreadable(lines.root, lines.method):
        raise ValueError(problem)
    placed, later = [], []
    for identity, text in edits.items():
        try:
            unit, current, edit, where = _opened(lines, name, identity)
            text = typed(text)
            if text == typed(current if current is not None else unit["source"]):
                outcome["unchanged"].append(identity)
                continue
            found = hand_edits.refusal(
                lines.root,
                identity,
                unit["source"],
                text,
                breaks=_breaks(lines.root, unit, where, [unit["source"], current]),
                constraints=unit["constraints"],
            )
            if found is not None:
                raise Refused(found[0], found[1], identity)
            if lines.at_provider(identity):
                raise ValueError(_AT_PROVIDER)
            if where is not None:
                # Refused now as the save would refuse it, before it starts.
                _written(
                    where,
                    _entry(lines.pair, unit, text, current, edit, where),
                    lines.root,
                    identity,
                    replaced=current,
                )
                placed.append((unit, text, current, edit))
            else:
                later.append((unit, text, current, edit))
        except ValueError as failure:
            outcome["refused"][identity] = hand_edits._refused(failure)
    if placed:
        native = None
        try:
            translation.idle(project_id, "operation")
            native = _native(translation, guided, project_id)
        except ValueError as failure:
            for unit, *_rest in placed:
                outcome["refused"][unit["id"]] = hand_edits._refused(failure)
            placed = []
        if native is None:
            # The game can't take a checkpoint now: the edits wait for the
            # assistant, as `start` saves one.
            later += placed
        elif placed:
            outcome["operation"] = _operation(
                translation,
                guided,
                native,
                lines,
                name,
                [
                    {"line": unit["id"], "text": text, "loaded": current or ""}
                    for unit, text, current, _edit in placed
                ],
            )
    for unit, text, current, edit in later:
        _save_now(translation, lines, project_id, unit, text, current, edit)
        outcome["saved"].append(unit["id"])
    return outcome


def _native(translation, guided, project_id):
    """The Guided workspace an Assistant-led line's save is published from,
    as Text QA's apply publishes one (text_qa `native`); None where the game
    can't take a checkpoint now, such as before its version tracking is set
    up, so the edit waits for the assistant instead."""
    try:
        translation.ready(project_id)
        if not guided.projects.get(project_id).get("backend_id"):
            guided.open(project_id)
        return guided.record(project_id)[1]
    except ValueError:
        return None


def _operation(translation, guided, native, lines, name, saved):
    """Starts the tool operation that writes Assistant-led lines into their
    game (`save`), on the game's Guided workspace *native*: *saved* names
    each line's unit ID, its text, None to take its edit back, and the
    translation it replaces (`loaded`); its ID."""
    from . import phases

    backend = guided.backend
    folder = backend.workflows.folder(native["id"])
    removing = saved[0]["text"] is None
    job = backend.operations.start(
        {
            "project_id": native["id"],
            "project": copy.deepcopy(native),
            "folder": str(folder),
            "action": ACTION,
            "label": (
                "Remove an edit in "
                if removing
                else f"Edit {len(saved)} lines in "
                if len(saved) > 1
                else "Edit a line in "
            )
            + name,
            "guard": backend.guided_guard(native, folder),
            "options": {
                "method": LEN,
                "workspace": str(translation.workspace),
                "translation": lines.project_id,
                "file": name,
                "lines": saved,
                "remove": removing,
                "pair": dict(lines.pair),
                "quotes": lines.quotes,
            },
        }
    )
    # The game's checks and its patch follow its new text.
    phases.reopened(
        translation.workspace, lines.project_id, ["checks", "patch"], unreported=True
    )
    return job["id"]


def _swap(root, method, identity, entry):
    """Puts *entry* in place of the record of the unit's edit, None taking
    it out; the record it replaced and what puts that back."""
    edits = dict(record.read(root, method))
    previous = edits.get(identity)
    if entry is None:
        edits.pop(identity, None)
    else:
        edits[identity] = entry
    record.write(root, edits, method)

    def undo():
        mine = dict(record.read(root, method))
        if previous is None:
            mine.pop(identity, None)
        else:
            mine[identity] = previous
        record.write(root, mine, method)

    return previous, undo


def _receipt(root, entry, identity):
    """Saves *entry*'s text as its unit's edit receipt; its fingerprint."""
    unit = {
        "id": identity,
        "source": entry["source"],
        "constraints": entry.get("constraints") or {},
    }
    return unit_results.save_edit(
        root, unit, entry["text"], entry["language"], entry["target"]
    )


def _save_now(translation, lines, project_id, unit, text, current, edit):
    """Saves an edit the game's text doesn't take now, or takes one back
    (*text* None): its receipt and record, and in Assistant-led injection
    to do again; what the row says beside it, if anything."""
    from . import progress_report

    root, identity = lines.root, unit["id"]
    said = ""
    if text is None:
        _swap(root, lines.method, identity, None)
        unit_results.drop_edit(root, edit["receipt"])
    else:
        entry = _entry(lines.pair, unit, text, current, edit, None)
        entry["receipt"] = _receipt(root, entry, identity)
        _swap(root, lines.method, identity, entry)
        if edit is not None:
            unit_results.drop_edit(root, edit["receipt"])
        said = _SAVED.get(lines.method, "")
    if lines.method == LEN:
        _record, project = translation.project(project_id)
        progress_report.reopen(
            translation.workspace,
            project_id,
            translation.engine,
            project.root,
            project.read()["options"],
            "injection",
        )
    return said


def save(plan, log):
    """Runs the save of Assistant-led lines DazedTL writes into its game, or
    the taking back of a line's edit (`start`, `start_lines`), each checked
    again first: the game's files with each edit written at its unit's
    location and their sources kept, published as one checkpoint, with each
    edit's receipt and record. A publication that fails leaves the records
    and the results as they were."""
    from . import publication
    from .exchange import assistant_run
    from .jobs import RunStore

    options, project = plan["options"], plan["project"]
    root, folder = project["source"], Path(plan["folder"])
    # Plans saved before several lines could be saved name one.
    asked = options.get("lines") or [
        {"line": options["line"], "text": options["text"], "loaded": options["loaded"]}
    ]
    removing = options["remove"]
    store, pair = RunStore(Path(options["workspace"])), options["pair"]
    found = assistant_run(store, options["translation"])
    if found is None:
        raise ValueError(STALE)
    units, places = units_of(root, found[1]["units"])
    by_id = {unit["id"]: unit for unit in units}
    chosen = []
    for line in asked:
        unit = by_id.get(line["line"])
        if unit is None or unit["group"] != options["file"]:
            raise ValueError(STALE)
        chosen.append(unit)
    current = unit_results.translations(
        store,
        options["translation"],
        root,
        chosen,
        pair["source"],
        pair["target"],
        options["quotes"],
    )
    held, _dropped = _in_force(record.read(root, LEN), _sources(by_id))
    # Each game file the save writes: where its first line found it, and
    # the copy every line of the save is written into.
    files: dict[str, tuple[_Where, Any]] = {}
    saved = []
    for line, unit in zip(asked, chosen, strict=True):
        identity = unit["id"]
        now = current.get(identity)
        if (now or "") != line["loaded"]:
            raise ValueError(STALE)
        edit = held.get(identity)
        texts = [now, edit and edit.get("prior"), unit["source"]]
        where = _where(root, unit, places.get(identity), texts)
        if where is None or (removing and not (edit or {}).get("before")):
            raise ValueError(STALE)
        if where.relative not in files:
            files[where.relative] = (where, copy.deepcopy(where.document))
        document = files[where.relative][1]
        if removing:
            entry = None
            _apply(where, edit, document, root, identity, removing=True)
        else:
            entry = _entry(pair, unit, line["text"], now, edit, where)
            _apply(where, entry, document, root, identity, replaced=now)
        saved.append((identity, entry))
    written = {
        relative: data
        for relative, (where, document) in files.items()
        if (data := _rendered(where, document)) != where.raw
    }
    for _identity, entry in saved:
        if entry is not None:
            entry["receipt"] = _receipt(root, entry, _identity)
    swapped = [
        (identity, *_swap(root, LEN, identity, entry)) for identity, entry in saved
    ]
    try:
        if written:
            frozen = publication.freeze(folder, root, written, ACTION)
            write_json(
                folder / "text-publications" / frozen["id"] / EDITS_FILE,
                {
                    "version": 1,
                    "method": LEN,
                    "file": next(iter(written)),
                    "entries": {
                        identity: [previous, entry]
                        for (identity, previous, _undo), (_same, entry) in zip(
                            swapped, saved, strict=True
                        )
                    },
                },
            )
            publication.publish(folder, root, frozen, log)
    except BaseException:
        for _identity, _previous, undo in reversed(swapped):
            undo()
        for _identity, entry in saved:
            if entry is not None:
                unit_results.drop_edit(root, entry["receipt"])
        raise
    for _identity, previous, _undo in swapped:
        if previous is not None:
            unit_results.drop_edit(root, previous["receipt"])
    return {
        "message": _REMOVED
        if removing
        else "Saved your edit."
        if len(saved) == 1
        else f"Saved {len(saved)} edits.",
        "saved": True,
        "file": options["file"],
        "line": saved[0][0],
    }


def follow(saved, depth, root):
    """Follows a restore of a save's checkpoint (hand_edits `follow`), whose
    edits file is *saved*: each unit's record and receipt become what that
    restore leaves, the edit before the save for an even *depth*, the one
    it saved for an odd one. A unit edited again since keeps its newer
    edit."""
    method = saved["method"]
    for identity, pair in saved["entries"].items():
        wanted, taken = pair[depth % 2], pair[1 - depth % 2]
        edits = dict(record.read(root, method))
        now = edits.get(identity)
        if (now and (now["source"], now["text"])) != (
            taken and (taken["source"], taken["text"])
        ):
            continue
        if now is not None:
            unit_results.drop_edit(root, now["receipt"])
        if wanted is None:
            edits.pop(identity, None)
        else:
            edits[identity] = {**wanted, "receipt": _receipt(root, wanted, identity)}
        record.write(root, edits, method)


def kept(workspace, project_id, root, files):
    """The Assistant-led game's hand edits in force that its writers hold
    (util/hand_edits `hold`) in the game-relative *files*, by the path of
    the file each is in: each edit where the units file places its unit
    now, or where its save wrote it, while the game holds its unit's text
    there, as a save checks (`_where`). One whose place holds other text,
    such as another line's, waits for the assistant. Nothing without
    edits."""
    from .jobs import RunStore

    edits = record.read(root, LEN)
    found = (
        _assistant_units(RunStore(Path(workspace)), project_id, root) if edits else None
    )
    if found is None:
        return {}
    units, places = found
    by_id = {unit["id"]: unit for unit in units}
    held, _dropped = _in_force(edits, _sources(by_id))
    by_file: dict[str, list] = {}
    for identity, edit in held.items():
        place = places.get(identity) or {}
        if not place.get("location"):
            # Where its save wrote it.
            place = {
                "location": edit.get("location"),
                "care": CODE if edit.get("code") else "",
            }
        if not place["location"] or place["location"]["file"] not in files:
            continue
        unit = by_id[identity]
        texts = [edit["text"], edit.get("prior"), unit["source"]]
        where = _where(root, unit, place, texts)
        if where is None:
            continue
        by_file.setdefault(where.relative, []).append(
            {**edit, "location": place["location"], "code": where.code}
        )
    return by_file


def _held_in(source, plan, requests_only):
    """The hand edits in force on the units an Assistant-led or Manual run
    plan of the game at *source* holds, by unit ID: its requests', and unless *requests_only* the
    units it reuses an earlier translation for and those it converts
    itself."""
    method = plan.get("method")
    method = MANUAL if method == MANUAL else LEN if not method else None
    edits = record.read(source, method) if method else {}
    if not edits:
        return {}
    sources = {}
    if not requests_only:
        reused = plan.get("reused") or {"units": {}, "requests": {}}
        for identity, row in reused["units"].items():
            given = (reused["requests"].get(row["request"]) or {}).get("sources", {})
            if identity in given:
                sources[identity] = given[identity]
        for identity, unit in (plan.get("converted") or {}).items():
            sources[identity] = unit["source"]
    for request in plan["requests"]:
        sources.update(request["sources"])
    target = plan["configuration"]["language"]
    held, _dropped = _in_force(edits, sources)
    return {
        identity: edit
        for identity, edit in held.items()
        if edit.get("target") == target
    }


def in_place(source, plan, listing):
    """The receipts that answer the run *plan*'s lines now in place of the
    ones it names (unit_results `answering`), which its progress export and
    results read (Results.export, Translation `results`): each line the
    user edited by hand gives their text, whatever its requests answered,
    and a line whose edit was edited again or taken back gives what answers
    it now. *source* is its game's folder and *listing* Results.listing."""
    edits = _held_in(source, plan, requests_only=False)
    return unit_results.answering(
        source,
        plan,
        listing,
        {identity: edit["receipt"] for identity, edit in edits.items()},
    )


def refuse_estimate(plan):
    """Refuses to approve an estimate whose requests hold a unit the user
    edited by hand since it was organized: it would pay for a line whose
    translation is theirs. Approval checks it beside the run's inputs
    (Translation `start`), not before each send, so a run already approved
    goes on and its answer for the line loses to the edit (`in_place`)."""
    if _held_in(plan["source"], plan, requests_only=True):
        raise ValueError(ESTIMATE)


def left_out(root, corrections, sources):
    """The corrections of Text QA (units_qa, Translation `correct_lines`)
    that would write over a line of an Assistant-led game edited by hand,
    each by its label with why: the line keeps the user's text. *sources*
    gives each line's source by unit ID, which its edit must be for."""
    held, _dropped = _in_force(record.read(root, LEN), sources)
    found = {}
    for label, lines in corrections.items() if held else ():
        mine = [held[identity]["text"] for identity in lines if identity in held]
        if mine:
            found[label] = hand_edits.kept_reason(mine[0])
    return found


def kept_findings(plan, operations, inventory):
    """The findings of Text QA whose correction *operations* (util/qa/apply
    `correction_map`) write over a line of an Assistant-led game that holds
    its hand edit, each by its ID with that edit's text (hand_edits
    `kept_from`): each edit where the game holds it (`_edit_places`), which
    *inventory*, the QA task's inventory.json, helps find."""
    project = plan["project"]
    root = project["source"]
    edits = record.read(root, LEN)
    if not edits or not operations:
        return {}
    try:
        prefix = (
            Path(project["data"]).resolve().relative_to(Path(root).resolve()).as_posix()
        )
    except ValueError:
        return {}
    found: dict[str, str] = {}
    for edit, places in _edit_places(plan, root, edits, prefix, inventory):
        for operation in operations:
            relative = f"{prefix}/{operation['file']}"
            if any(
                file == relative and hand_edits.writes_over(operation, pointers)
                for file, pointers in places
            ):
                found.setdefault(operation["finding_id"], edit["text"])
    return found


def _flat(text):
    """Text as Text QA's leave-out compares an edit with the game's: blind
    to whitespace, underscores, `\\n` escapes and a backslash before a quote
    or a backslash, which a value the game reads as code may add to the
    words an edit gave it, as an injector or a fitter writes them."""
    text = str(text or "").replace("\\n", "")
    text = re.sub(r"\\([\\'\"`])", r"\1", text)
    return "".join(text.split()).replace("_", "")


def _edit_places(plan, root, edits, prefix, inventory):
    """Each hand edit on the plan's game with where the game holds it:
    pairs of a game-relative file and JSON pointers. That is its location,
    where the assistant's units place its unit now or its save wrote it,
    while the values there hold its text any number of times; otherwise
    each line of the QA *inventory* whose source and text hold the edit's,
    or that the edit's hold, such as a name row of one unit over a name
    and its speech, and only lines whose source is the edit's own when any
    is (`_search`). Whether the units still give the edit's source is no
    test here: an extractor reading a game the edit is in may take its
    words for the source, and a line whose source changed no longer holds
    the edit's."""
    from .jobs import RunStore

    linked = plan.get("translation")
    found = (
        _assistant_units(
            RunStore(Path(linked["workspace"])), linked["project_id"], root
        )
        if linked
        else None
    )
    places = found[1] if found is not None else {}
    documents: dict[str, Any] = {}
    lines = None
    for identity, edit in edits.items():
        location = (places.get(identity) or {}).get("location") or edit.get("location")
        if location and _held_at(root, location, edit, documents):
            yield edit, [(location["file"], location["pointers"])]
            continue
        if lines is None:
            lines = _lines(inventory, prefix)
        yield edit, _search(lines, edit, location and location["file"])


def _held_at(root, location, edit, documents):
    """Whether the values at an edit's *location* in the game hold its
    text; *documents* keeps each file read, by its game-relative path."""
    relative = location["file"]
    if relative not in documents:
        try:
            documents[relative] = decode_json(
                system.read_bytes(project_path(root, relative))
            )
        except OSError, ValueError:
            documents[relative] = None
    document = documents[relative]
    if document is None:
        return False
    values = [record.value_at(document, pointer) for pointer in location["pointers"]]
    text = _flat(edit["text"])
    return (
        bool(text)
        and all(isinstance(value, str) for value in values)
        and text in _flat("".join(values))
    )


def _lines(inventory, prefix):
    """The lines of the QA *inventory* (util/rpgmaker_qa_manifest), each its
    game-relative file, its live pointers and its source and text as
    `_flat` reads them; none when it can't be read."""
    try:
        lines = read_json(Path(inventory)).get("records") or []
    except OSError, ValueError, AttributeError:
        return []
    return [
        (
            f"{prefix}/{line['file']}",
            line["live_pointers"],
            _flat(line.get("source")),
            _flat(line.get("live")),
        )
        for line in lines
        if isinstance(line, dict) and line.get("live_pointers")
    ]


def _search(lines, edit, located=None):
    """Where the QA *lines* (`_lines`) hold an edit no location places, which
    its assistant's injection wrote in. It is searched among the lines of
    the file *located* names when the edit has a location that no longer
    holds it, as after a game update changed its line; otherwise among the
    lines of the file its unit's group names, or every line when none of
    that file's holds it (a group may name the map a common event plays
    in). It is at the lines whose source is the edit's and whose text holds
    its text, when any is; otherwise those whose source and text hold the
    edit's, such as a message of which the edit is a row, or that the
    edit's hold, such as one unit's name row and speech, which QA reads as
    two lines."""
    source, text = _flat(edit["source"]), _flat(edit["text"])
    if not source or not text:
        return []

    def holding(lines, own_first=True):
        own = [
            (file, at) for file, at, was, now in lines if was == source and text in now
        ]
        return (own if own_first else []) or [
            (file, at)
            for file, at, was, now in lines
            if (source in was and text in now)
            or (was and now and was in source and now in text)
        ]

    def within(file):
        name = Path(file).stem.casefold()
        return holding(
            [line for line in lines if Path(line[0]).stem.casefold() == name]
        )

    # Across files, a line reading the edit's words whole, such as an item's
    # name, is no sign the edit is there rather than in a script.
    return (
        within(located)
        if located
        else within(edit["file"]) or holding(lines, own_first=False)
    )


def replaced(root, method, translations):
    """Drops the hand edit of each unit a translation file import gave
    other words, *translations* by unit ID, with its receipt: the import is
    the user's newer word on it."""
    edits = record.read(root, method)
    gone = {
        identity: edit
        for identity, edit in edits.items()
        if identity in translations
        and _words(translations[identity]) != _words(edit["text"])
    }
    if not gone:
        return
    record.write(
        root, {key: value for key, value in edits.items() if key not in gone}, method
    )
    for edit in gone.values():
        unit_results.drop_edit(root, edit["receipt"])
