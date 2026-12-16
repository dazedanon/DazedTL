"""A Guided project's lines for its translation file (translation/exchange):
each text the engine sends as one (file_lines `sent`), in its file's newest
working copy, named by its file and its place in the game's original file.
Guided writes a translated message over fewer commands than the original
holds, so naming a line by its original place keeps its ID whether or not
the copy is translated, and two people's copies of one game version share
their IDs while their speaker settings match.

An ID is `<file>#<JSON pointer>` into the original file: a value's own, and
for an event text block its first command's, such as a message's window,
with `/parameters/4` after it for the message's name box and `~<n>` for its
later parts. A message's or scrolling text's parts are the texts the engine
sends of the game's own rows, read by the project's speaker settings
(rpgmaker_blocks `sent_texts`): a row opening with a code such as \\SE[1]
starts one, and a nameplate on a row of its own is one and names the speaker
of the speech after it. Each text a writer keeps its own source keeps that
split: Assistant-led's writer keeps a name on a row of its own apart from its
speech (util/len_originals `READING`), so with First-line names off such a
message lists two lines where the same message laid under one source listed
one, and an older file's line for both no longer matches its source. A
choice is its label, as the engine sends it,
without the plugin condition clauses around it (rpgmaker_blocks
`split_choice`), which an import puts back. A command the original doesn't
hold at a place, such as one a game update added, keeps its pointer into the
copy.

The Lines page reads the same texts by file (`listing`, `rows`), each row a
line as Translate counts them (file_lines `state`): a message's texts are
one row under its speaker, so a file lists as many rows as its count holds
lines. An event file's code lines, which Other event text translates
(file_lines `code`), are rows of their own in play order, read-only and
counted apart (`code`); a translation file holds none of them.

Importing writes into each file's working copy, as a run's output does
(guided_inputs), and records each changed value's source as Guided does,
each text's on its first row, so Translate's Apply puts the translations in
the game as one checkpoint, fitted to the Line widths. Choice help and note
labels are left out of an import: their rows and sources follow rules of
their own.

A line edited by hand on the Lines page (hand_edits) is written the same
way, as it was typed, and its row says so (`edited`); an edit its line's
source dropped is said on the line it was made on (`dropped`).
"""

import copy
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, NamedTuple

from dazedtl import system
from dazedtl.compatibility import event_text
from dazedtl.compatibility.text import (
    engine_json,
    imported_document,
    qa_corrections,
)
from dazedtl.freshness import signature
from dazedtl.languages import reading_game

from . import comment_text, file_lines, guided_reasons, left_reason
from .files import decode_json, digest
from .results import game_line

# The rows the Lines page last read of each file of one project, each with
# what they were read from (GuidedLines._inputs), so a search across a large
# game's files reads each file once; beside them, what each row that is not
# translated asks its file's last run about (guided_reasons.of_row), or why
# it is not, and the file's code line count.
_ROWS: dict[str, dict[str, tuple[Any, list, list, Any]]] = {}
# Why each of those rows is not translated, with the last run's facts it
# was read from (guided_reasons.FileRuns.key).
_REASONS: dict[str, dict[str, tuple[Any, list]]] = {}
# Other event text's settings (GuidedLines._code_settings) by the JSON of the
# project options they are read from: each read of the Lines page makes its own
# GuidedLines, and a search makes one for each page of files.
_CODE_SETTINGS: dict[str, tuple[dict, str]] = {}


class _Asked(NamedTuple):
    """What a row that is not translated asks the last run of its file by
    the task of *phase* (guided_reasons.of_row): whether it holds a refusal
    note, and its texts that have no translation, each as (place, source)."""

    phase: str
    noted: bool
    units: list


# The kind each line is read as, beside its speaker (organize KINDS).
_KINDS = {"message": "dialogue", "scroll": "narration"}
# What a code line is in words, by its family (compatibility/event_text).
_FAMILIES: dict[str, str] = dict(zip(event_text.CODES, event_text.LABELS, strict=True))
# Lines whose rows or sources an import leaves alone.
_KEPT = {"help": "Choice help", "label": "Note labels"}
# Why a choice's translation is not imported when a choice plugin reads
# other conditions in it than in its source.
_CONDITIONS = (
    "A choice plugin such as MPP_ChoiceEX reads if(...) or en(...) in a "
    "choice as its condition, as in Open(door): keep those the source holds "
    "as they are and add none. The import keeps the game's own around it."
)


# What a line is, where no speaker says it.
_ROLES = {
    "choice": "Choice",
    "help": "Choice help",
    "map name": "Map name",
    "label": "Label",
    "name change": "Name change",
    "nickname change": "Nickname change",
    "profile change": "Profile change",
}
# What type each line is, by its kind, as Lines' Type menu names it, in the
# menu's order; a code line's type is its family's name (_FAMILIES), listed
# after these.
_TYPES = {
    "message": "Messages (401)",
    "scroll": "Scrolling text (405)",
    "choice": "Choices (102)",
    "help": "Choice help",
    "name change": "Name changes (320)",
    "nickname change": "Nickname changes (324)",
    "profile change": "Profile changes (325)",
    "map name": "Map names",
    "label": "Note labels",
    "database field": "Database text",
    "system term": "System terms",
}
# The heading each phase's files list under, as Translate names its tasks.
_SECTIONS = {"database": "Database", "dialogue": "Maps & events"}


def _words(key):
    """A field's key in words: `gameTitle` as Game title, `message1` as
    Message 1."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z0-9])|_", " ", str(key)).strip()
    return text[:1].upper() + text[1:].lower()


def _named(owner, what, place, *, translated=False):
    """An event, troop or entry by its number in words, such as EV003 from
    the *what* `EV{:03}`, after the name it keeps in the game's own
    language, or with *translated* the name the copy holds, as a database
    entry's translated name reads. Its number is its own ID, which a VX Ace
    map's list of events doesn't hold it at, or its *place* where it has
    none."""
    name, number = "", place
    if isinstance(owner, dict):
        kept = None if translated else owner.get("_original")
        name = (kept.get("name") if isinstance(kept, dict) else None) or owner.get(
            "name"
        )
        if isinstance(owner.get("id"), int):
            number = owner["id"]
    what = what.format(number)
    name = name.strip() if isinstance(name, str) else ""
    return f"{name} ({what})" if name and name != what else what


def _where(name, document, line):
    """Where *line* sits in its file, in words, as the heading its lines
    share and what it is where no speaker says it: an event page, common
    event or troop page over its choices and labels, and a database field
    over the entries holding it, since the file lists a field's lines
    together."""
    from util.original_values import at

    path = line.paths[0]
    role = _ROLES.get(line.kind, "")
    page = (
        f" \u00b7 Page {path[path.index('pages') + 1] + 1}"
        if "pages" in path[:-1] and isinstance(path[path.index("pages") + 1], int)
        else ""
    )
    if path[:1] == ("events",) and len(path) > 1:
        return _named(at(document, path[:2]), "EV{:03}", path[1]) + page, role
    if line.kind == "map name":
        return "Map properties", role
    if len(path) < 2 or name == "System.json":
        # System.json's titles and terms.
        fields = [_words(key) for key in path[:-1] if isinstance(key, str)]
        return " \u00b7 ".join(fields), role or (
            _words(path[-1]) if path and isinstance(path[-1], str) else ""
        )
    entry = at(document, path[:1])
    if "list" in path[1:]:
        what = "Troop {}" if page else "Common event {}"
        return _named(entry, what, path[0]) + page, role
    return role or _words(path[-1]), _named(entry, "{}", path[0], translated=True)


def _pointer(path):
    from util.rpgmaker_qa_preflight import pointer

    return pointer(path)


def _phases(names, database):
    """The task that translates each of a project's files *names*."""
    return {name: "database" if name in database else "dialogue" for name in names}


def _read_code_settings(native):
    """GuidedLines._code_settings of a project's record *native*."""
    from util import rpgmaker_code_text as code_text
    from util.engine_options import engine_options, validate_engine_options
    from util.rpgmaker_profiles import phase_options

    chosen = phase_options(
        native["engine_options"],
        "advanced",
        native["engine"] == "ACE",
        native["phase1_comments"],
    )
    values = {
        field["key"]: field["default"]
        for field in engine_options()["rpgmakermvmz"]["fields"]
    }
    try:
        values.update(validate_engine_options({"rpgmakermvmz": chosen})["rpgmakermvmz"])
    except ValueError:
        values = {}
    return (
        values,
        json.dumps(
            {key: values.get(key) for key in code_text.SETTINGS}, sort_keys=True
        ),
    )


class LineReader:
    """Reads a copy of a Guided project's data file into the texts the
    engine sends of it, by the project's own settings: what the Lines page
    and a translation file list (GuidedLines), and what finds a line in a
    copy about to be written (hand_edits)."""

    def __init__(self, native, inputs, files):
        self.native, self.inputs = native, inputs
        # Each file the project translates, with the task that does.
        self.files = files
        self.markers = (
            comment_text.markers(native["source"])
            if native["phase1_comments"]
            else frozenset()
        )
        self.variables = inputs.drawn_variables(self.files)
        self.changes = inputs.actor_changes(self.files, native["engine_options"])
        from util.rpgmaker_blocks import Reading

        self.reading = Reading.of(native["engine_options"])
        self._qa = None
        self._originals: tuple[str, Any] | None = None

    def _original(self, name):
        """The file *name* as the game's original version has it
        (GuidedInputs `original_document`), read once for a file's lines."""
        if self._originals is None or self._originals[0] != name:
            self._originals = (name, self.inputs.original_document(name))
        return self._originals[1]

    @classmethod
    def of_plan(cls, plan):
        """The reader of a tool action's project, as its worker builds one
        (compatibility/guided `run_refresh`)."""
        from dazedtl.compatibility.dazedmtl import ExistingBackend
        from dazedtl.compatibility.translation import TranslationEngine

        from .guided_inputs import GuidedInputs

        project = plan["project"]
        engine = TranslationEngine(Path(plan["folder"]).parent.parent)
        inputs = GuidedInputs(
            plan["folder"],
            project["source"],
            project["data"],
            engine.source_bindings,
            engine.original_bytes,
            native_exports=project["engine"] == "ACE",
        )
        database = set(ExistingBackend.phase_files(project, "database"))
        dialogue = set(ExistingBackend.phase_files(project, "dialogue"))
        return cls(project, inputs, _phases(sorted(database | dialogue), database))

    def _corrections(self, name):
        """The corrections Text QA's applies wrote into the game's copy of
        the file *name* (compatibility/text `qa_corrections`), oldest first
        with a digest of them, read once for each read of Lines."""
        if self._qa is None:
            try:
                found = qa_corrections(self.inputs.folder)
            except OSError, ValueError:
                found = {}
            self._qa = {
                file: (operations, digest(operations))
                for file, operations in found.items()
            }
        return self._qa.get(name, ((), None))

    def _carry(self, name, document):
        """Keeps in *document*, the file's newest copy, each Text QA
        correction the game still holds on a line the copy gives as Text QA
        corrected it, in place, as the next Apply keeps them (util/qa/apply
        `carry`): the copy alone shows text the game no longer has."""
        operations, _digest = self._corrections(name)
        if not operations:
            return
        from util.qa.apply import carry

        try:
            game = decode_json(system.read_bytes(self.inputs.game_copy(name)))
        except OSError, ValueError:
            return
        carry(document, game, list(operations))

    def editing(self, name):
        """shown() of the file *name* for its lines' editors (hand_edits),
        read anew, and the window each text shows in, by the text's ID,
        where DazedTL lays text out (util/rpgmaker_rewrap `boxes`)."""
        from util import rpgmaker_rewrap as rewrap

        from dazedtl.compatibility.text import fitting_layout

        if name not in self.files:
            raise ValueError("Lines doesn't list this file.")
        with reading_game(self.native["source"]):
            raw = system.read_bytes(self.inputs.newest(name))
            document = decode_json(raw)
            self._carry(name, document)
            units = self.units(name, raw, document, counted=True)
            layout = fitting_layout({"project": self.native})
            boxes = rewrap.boxes(document, name, layout, self.reading) if layout else {}
        return units, {
            unit["id"]: boxes[place]
            for unit in units
            if not unit["name_box"] and (place := _pointer(unit["paths"][0])) in boxes
        }

    def units(self, name, raw, document=None, counted=False):
        """Each sent text of the file *name* as its copy *raw* holds it,
        *document* when the caller decoded or changed it: its ID, kind,
        scene, speaker, source, translation or None, file and the paths it
        covers, in file order. Each names the line a person reads it in, as
        Translate counts them (file_lines `state`): its place among the
        file's lines (`row`), whether that line is translated (`state`),
        where it sits in words (`where`) and whether it is the line's name
        box or nameplate (`names`). *counted* adds the one line only the
        count holds, a translated map display name, whose source only the
        original game file keeps."""
        if document is None:
            document = decode_json(raw)
        return self._units_of(name, self._copy(name, raw, document), counted)

    def _copy(self, name, raw, document):
        """The file *name*'s copy *raw*, decoded as *document*, against its
        original game file (file_lines Copy). A copy translation never
        touched keeps the original's places, so only a translated one reads
        the original's."""
        if b'"_original"' in raw:
            return file_lines.Copy(document, lambda: self._original(name))
        return file_lines.Copy(document)

    def _units_of(self, name, file_copy, counted):
        """units() of the file *name*'s *file_copy* (file_lines Copy)."""
        from util import rpgmaker_blocks as blocks
        from util.rpgmaker_scope import kept
        from util.source_text import holds_source, source_left

        found = {}
        phase = self.files[name]
        document = file_copy.document
        notes = file_copy.notes()
        for row, line in enumerate(
            file_lines.read(
                name,
                document,
                phase,
                self.markers,
                file_copy.original,
                self.variables,
                self.reading,
                self.changes,
            )
        ):
            state = file_lines.state(line, notes)
            where = _where(name, document, line)
            if state == "unknown" and line.kind == "map name":
                named = (
                    self.inputs.original_names({name: line.texts[0]}).get(name)
                    if counted
                    else None
                )
                if named and holds_source(named):
                    identity = f"{name}#{_pointer(line.paths[0])}"
                    found[identity] = {
                        "id": identity,
                        "file": name,
                        "speaker": None,
                        "source": named,
                        "translation": line.texts[0],
                        "text": line.texts[0],
                        "held": line.texts[0],
                        "noted": False,
                        "paths": line.paths,
                        "line": line.kind,
                        "name_box": False,
                        "choice": None,
                        "start": None,
                        "block": None,
                        # The copy keeps no source beside it.
                        "plain": True,
                        "row": row,
                        "state": "translated",
                        "where": where,
                        "names": False,
                        "place": _pointer(line.paths[0]),
                    }
                continue
            # A block names its texts by the command it starts at.
            head = (
                file_copy.place(line.start)
                if line.kind in {"message", "scroll", "help"} and line.start
                else None
            )
            named = head is not None
            block = (name, line.start) if line.kind in _KINDS else None
            speaker = None
            part = 0
            for index, ((text, source), paths) in enumerate(
                zip(line.sent(), line.places(), strict=True)
            ):
                shown = file_lines.shown(text, source)
                choice = None
                if line.kind == blocks.CHOICE:
                    choice = blocks.split_choice(shown)
                    shown, text = choice.label, _label(text, choice)
                    source = shown if source and source.strip() else None
                name_box = named and file_lines.name_box(paths)
                nameplate = bool(line.names and line.names[index])
                said = None
                if nameplate:
                    speaker = line.names[index]
                elif not name_box and (not line.read or line.read[index]):
                    # A name box's or nameplate's speaker says the
                    # next text the engine reads alone, as it sends
                    # them; rows it skips leave it to the one after.
                    said, speaker = speaker, None
                if not holds_source(shown):
                    continue
                if head is not None and name_box:
                    identity = _pointer((*head, "parameters", 4))
                    speaker = shown
                elif head is not None:
                    identity = _pointer(head) + (f"~{part}" if part else "")
                    part += 1
                else:
                    identity = _pointer(file_copy.place(paths[0]))
                noted = any(_pointer(path) in notes for path in paths)
                translated = (
                    bool(source and source.strip())
                    and not noted
                    and bool(text.strip())
                    and not source_left(text, source)
                )
                kind = (
                    "ui"
                    if name_box or nameplate
                    else "dialogue"
                    if said
                    else "unknown"
                    if line.kind == "message"
                    else _KINDS.get(line.kind, "ui")
                )
                listed = file_copy.place(line.start[:-1]) if line.start else None
                found[f"{name}#{identity}"] = {
                    "id": f"{name}#{identity}",
                    "scene": name + ("#" + _pointer(listed) if listed else ""),
                    "group": name,
                    "kind": kind,
                    "speaker": said if kind in {"dialogue", "unknown"} else None,
                    "source": shown,
                    "translation": text if translated else None,
                    # What the copy holds for it, translated or not: as the
                    # engine reads it, and row by row as the game shows it,
                    # blank rows inside it included, which a hand edit
                    # keeps (hand_edits).
                    "text": text,
                    "held": "\n".join(
                        str(_parent(document, path)[path[-1]]) for path in paths
                    ).rstrip("\n")
                    if block is not None and not name_box
                    else text,
                    "noted": noted,
                    "file": name,
                    "paths": paths,
                    "line": line.kind,
                    "name_box": name_box,
                    # A choice's condition clauses, which the line
                    # leaves out and an import puts back.
                    "choice": choice,
                    # A message's or scrolling text's text keeps its
                    # source on its first row, as a run writes it.
                    "start": (paths[0], shown)
                    if block is not None and not name_box
                    else None,
                    "block": block,
                    # A map name translated without a source beside it,
                    # which the original game file gave (file_lines `read`).
                    "plain": line.kind == "map name"
                    and text != shown
                    and kept(document, "displayName") is None,
                    "row": row,
                    "state": state,
                    "where": where,
                    "names": name_box or nameplate,
                    # Where a run's line record names it (line_record).
                    "place": _pointer(file_copy.place(paths[0])),
                }
        return list(found.values())


class GuidedLines(LineReader):
    """The lines of a Guided project's game data files (file_lines)."""

    def __init__(self, guided, project_id, pair, quotes):
        self.guided, self.project_id = guided, project_id
        _project, native = guided.record(project_id)
        self.pair, self.quotes = pair, quotes
        super().__init__(
            native,
            guided.inputs(native),
            _phases(
                sorted(guided.supported_files(native)),
                set(guided.backend.phase_files(native, "database")),
            ),
        )
        self._found = None
        self._identities = None
        self._asked: dict = {}
        self._runs = guided_reasons.FileRuns(
            guided, self.native, self.files, self.inputs
        )
        self._code: tuple[dict, str] | None = None

    def _units(self):
        """Each sent text: its ID, kind, scene, speaker, source, translation
        or None, file and the paths it covers, by ID, in file order."""
        if self._found is None:
            with reading_game(self.native["source"]):
                self._found = {
                    unit["id"]: unit for name in self.files for unit in self._read(name)
                }
        return self._found

    def _read(self, name):
        """units() of one file's newest copy, read alone, so opening a file
        of a large game reads no other."""
        raw = system.read_bytes(self.inputs.newest(name))
        return self.units(name, raw)

    def names(self):
        """The files Lines lists, in its order: each task's together."""
        return [
            name
            for wanted in _SECTIONS
            for name, phase in self.files.items()
            if phase == wanted
        ]

    def listing(self):
        """The files Lines lists, under the task that translates each, with
        the name the game gives a map. Their counts and status are the
        Translate task's own (file_lines), which its page reads from the
        project's state, so none are counted here."""
        titles = self.guided.backend.guided_titles(self.native)
        return [
            {
                "name": name,
                "title": titles.get(name) or "",
                "section": _SECTIONS[self.files[name]],
                "lines": None,
                "translated": None,
            }
            for name in self.names()
        ]

    def _inputs(self, name):
        """What rows() reads a file's lines from: its newest copy as its
        folder lists it, the original version it is read against, the
        project's settings its lines are read by and, for a file Text QA
        corrected, its corrections and the game's copy they are kept from."""
        from util import hand_edits as edits

        path = self.inputs.newest(name)
        corrected = self._corrections(name)[1]
        if corrected is not None:
            try:
                corrected = (corrected, signature(self.inputs.game_copy(name).stat()))
            except OSError, ValueError:
                pass
        return (
            str(path),
            signature(path.stat()),
            corrected,
            json.dumps(self._identity(name), sort_keys=True),
            self.files[name],
            self.markers,
            self.variables,
            self.changes,
            json.dumps(self.native["engine_options"], sort_keys=True),
            # What selects its code lines.
            self._code_settings()[1],
            self.pair["source"],
            self.pair["target"],
            # Which lines are edited by hand, and the edits lines read with.
            edits.stamp(self.native["source"]),
        )

    def _code_settings(self):
        """Other event text's engine options as its run freezes them
        (util/rpgmaker_profiles `phase_options`) over the engine's own,
        which select a file's code lines (file_lines `code`), and the
        ones that do as a key; none when a run of them would refuse to
        start for an option the engine no longer takes."""
        if self._code is None:
            native = self.native
            read_from = json.dumps(
                [native["engine_options"], native["engine"], native["phase1_comments"]],
                sort_keys=True,
            )
            if read_from not in _CODE_SETTINGS:
                if len(_CODE_SETTINGS) >= 16:
                    _CODE_SETTINGS.clear()
                _CODE_SETTINGS[read_from] = _read_code_settings(native)
            self._code = _CODE_SETTINGS[read_from]
        return self._code

    def rows(self, name):
        """The lines of the file *name* as a person reads them, in play
        order: each line Translate counts, its texts as one under the
        speaker its name box or nameplate names, translated when the count
        reads it so, and each code line after the command before it. A
        file's rows are kept until what they were read from changes
        (_inputs), which the rows of another project end."""
        if name not in self.files:
            raise ValueError("Lines doesn't list this file.")
        return self._kept(name)[1]

    def types(self):
        """The types Lines' Type menu offers across files, in its order:
        each kind of line, then each family of code lines Other event text
        reads now (_code_settings)."""
        settings = self._code_settings()[0]
        return [*_TYPES.values()] + [
            label
            for key, label in zip(event_text.CODES, event_text.LABELS, strict=True)
            if settings.get(key) is True
        ]

    def code(self, name):
        """How many of rows(name) are code lines, {"lines", "translated"},
        which count apart from the file's own lines; None of a file with
        none."""
        return self._kept(name)[3]

    def _kept(self, name):
        # One read of Lines asks for a file's rows and their reasons.
        if name not in self._asked:
            if self.project_id not in _ROWS:
                _ROWS.clear()
                _REASONS.clear()
            kept = _ROWS.setdefault(self.project_id, {})
            inputs = self._inputs(name)
            if name not in kept or kept[name][0] != inputs:
                kept[name] = (inputs, *self._rows(name))
            self._asked[name] = kept[name]
        return self._asked[name]

    def reasons(self, name):
        """Why each of rows(name) is not translated (left_reason), None for
        a translated one. A file's are kept until its rows or what the last
        runs of its tasks left of them change."""
        inputs, _rows, asked, _code = self._kept(name)
        if all(row is None or isinstance(row, left_reason.Reason) for row in asked):
            # No run is asked what it left.
            return asked
        phases = sorted({row.phase for row in asked if isinstance(row, _Asked)})
        kept = _REASONS.setdefault(self.project_id, {})
        key = (inputs, *(self._runs.key(name, phase) for phase in phases))
        if name not in kept or kept[name][0] != key:
            facts = {phase: self._runs.of(name, phase) for phase in phases}
            kept[name] = (
                key,
                [
                    guided_reasons.of_row(facts[row.phase], row.noted, row.units)
                    if isinstance(row, _Asked)
                    else row
                    for row in asked
                ],
            )
        return kept[name][1]

    def _rows(self, name):
        from . import hand_edits

        with reading_game(self.native["source"]):
            raw = system.read_bytes(self.inputs.newest(name))
            document = decode_json(raw)
            # As the game holds the file: with Text QA's corrections.
            self._carry(name, document)
            # Its lines and code lines read the original game file, its notes
            # and its places there once for both.
            file_copy = self._copy(name, raw, document)
            # With the one line only the count holds.
            units = self._units_of(name, file_copy, counted=True)
            code = self._code_rows(name, raw, file_copy)
        held, dropped = hand_edits.marks(self.native["source"], name, units)
        phase = self.files[name]
        groups = grouped(units)
        # A value a line of the file's own lists, such as a comment Comment
        # text shows, is that line, never a code line too.
        listed = {
            tuple(path)
            for members in groups
            for unit in members
            for path in unit["paths"]
        }
        code = [entry for entry in code if entry[1] not in listed]
        rows, asked = [], []
        for members in groups:
            # Each code line before this line in play order goes first.
            while code and code[0][0] < _order(members[0]["paths"][0]):
                _key, _path, row, why = code.pop(0)
                rows.append(row)
                asked.append(why)
            asked.append(
                None
                if members[0]["state"] == "translated"
                else _Asked(
                    phase,
                    members[0]["state"] == "note",
                    [
                        (unit["place"], unit["source"])
                        for unit in members
                        if unit["translation"] is None
                    ],
                )
            )
            # A line's name box or nameplate heads its text as the game
            # holds it, codes and all; a line holding only a name, its
            # speech empty or out of scope, shows the name as its text.
            texts = [unit for unit in members if not unit["names"]] or members
            names = [unit for unit in members if unit not in texts]
            scene, role = members[0]["where"]
            translated = [unit["translation"] for unit in texts]
            rows.append(
                {
                    "id": texts[0]["id"],
                    "file": name,
                    "scene": scene,
                    "label": role,
                    "name": {
                        "source": "\n".join(unit["source"] for unit in names),
                        "translation": None
                        if any(unit["translation"] is None for unit in names)
                        else "\n".join(unit["translation"] for unit in names),
                    }
                    if names
                    else None,
                    "type": _TYPES[members[0]["line"]],
                    "family": None,
                    "source": "\n".join(unit["source"] for unit in texts),
                    "translation": None
                    if None in translated
                    else "\n".join(translated),
                    "translated": members[0]["state"] == "translated",
                    "edited": any(unit["id"] in held for unit in members),
                    # The text of an edit this line's source dropped.
                    "dropped": None
                    if members[0]["state"] == "translated"
                    else next(
                        (
                            dropped[unit["id"]]
                            for unit in members
                            if unit["id"] in dropped
                        ),
                        None,
                    ),
                }
            )
        for _key, _path, row, why in code:
            rows.append(row)
            asked.append(why)
        lines = [row for row in rows if row["family"]]
        count = (
            {
                "lines": len(lines),
                "translated": sum(row["translated"] for row in lines),
            }
            if lines
            else None
        )
        return rows, asked, count

    def _code_rows(self, name, raw, file_copy):
        """The code lines of the file *name*'s copy *raw*, decoded and
        carried as *file_copy*'s document (file_lines `code`), as rows in
        file order, each with where it sits in play order, its value's path
        and what its reason asks (reasons()). Its ID names its value as a
        line's does: by its place in the game's original file (_copy()),
        numbered after the first where more lines read the value."""
        settings = self._code_settings()[0]
        sourced = file_copy
        if b'"_original"' not in raw:
            # A copy translated without `_original` reads its sources from
            # the original file, and holds a note only where it differs.
            sourced = file_lines.Copy(
                file_copy.document,
                lambda: self._original(name),
                differs=lambda: file_lines.may_hold_notes(
                    raw, self._identity(name).get("original")
                ),
            )
        lines = file_lines.code(name, sourced, settings)
        if not lines:
            return []
        document = file_copy.document
        # Every run sends a line read as left even though it holds a reply:
        # its code keeps Japanese around the reply, or nothing is skipped.
        resent = left_reason.Reason(
            left_reason.RESENT,
            "its game code still holds Japanese with the reply written in"
            if settings.get("IGNORETLTEXT")
            else "Skip already translated text is off",
        )
        found = []
        # Two handlers may read one value, such as an MV plugin command's
        # text and the popup in it: its next lines' IDs add #2, #3 and on.
        seen = Counter()
        for line in lines:
            scene, _role = _where(name, document, _Shown((line.path,), "code"))
            translated = line.state == "translated"
            identity = f"{name}#{_pointer(file_copy.place(line.path))}"
            seen[identity] += 1
            if seen[identity] > 1:
                identity += f"#{seen[identity]}"
            found.append(
                (
                    _order(line.command),
                    line.path,
                    {
                        "id": identity,
                        "file": name,
                        "scene": scene,
                        "label": line.label,
                        "name": None,
                        "type": _FAMILIES[line.family],
                        "family": _FAMILIES[line.family],
                        "source": line.source,
                        "translation": line.text
                        if translated or line.state == "resent"
                        else None,
                        "translated": translated,
                        "edited": False,
                        "note": "Game code",
                        "dropped": None,
                    },
                    None
                    if translated
                    else resent
                    if line.state == "resent"
                    else _Asked(
                        "advanced",
                        line.state == "note",
                        [(_pointer(file_copy.place(line.command)), line.source)],
                    ),
                )
            )
        return found

    def _identity(self, name):
        """The file *name*'s identity (GuidedInputs `identities`): its
        original game file's Git blob, by `original`."""
        if self._identities is None:
            self._identities = self.inputs.identities(list(self.files))
        return self._identities[name]

    def edited(self):
        """The files holding lines the user edited by hand."""
        from util import hand_edits as record

        return {edit["file"] for edit in record.read(self.native["source"]).values()}

    def lines(self):
        return [
            {
                key: value[key]
                for key in (
                    "id",
                    "scene",
                    "group",
                    "kind",
                    "speaker",
                    "source",
                    "translation",
                )
            }
            for value in self._units().values()
        ]

    def problems(self, translations):
        from util.rpgmaker_blocks import same_conditions

        from .unit_results import import_problems

        units = self._units()
        problems = {
            identity: f"{_KEPT[units[identity]['line']]} can't be imported into Guided steps yet."
            for identity in translations
            if units[identity]["line"] in _KEPT
        }
        # A choice's label may hold a condition mixed with its text, which
        # the engine sends and its translation keeps.
        problems.update(
            {
                identity: _CONDITIONS
                for identity, text in translations.items()
                if identity not in problems
                and units[identity]["choice"] is not None
                and not same_conditions(text, units[identity]["source"])
            }
        )
        checked = {
            identity: text
            for identity, text in translations.items()
            if identity not in problems
        }
        problems.update(
            import_problems(
                self.native["source"],
                {
                    identity: {"source": units[identity]["source"], "constraints": {}}
                    for identity in checked
                },
                checked,
                self.pair["source"],
                self.pair["target"],
            )
        )
        return problems

    def idle(self, translations=()):
        """Refuses while a run or tool operation is working on the game, or
        while the provider may still answer a run that writes a file the
        *translations*, by ID, go into (at_provider): collecting that run
        would replace them, or they its paid replies."""
        self.guided.idle()
        units = self._units()
        for name in sorted({units[identity]["file"] for identity in translations}):
            if self.at_provider(name):
                raise ValueError(
                    f"{name} is with the provider in a run that hasn't answered "
                    "yet, so its lines can't be imported now. Import once the "
                    "run ends."
                )

    def at_provider(self, name):
        """Whether the provider may still answer a run that writes the file
        *name*: a run of any task holding the file still at work or watched
        at the provider (FileRuns `writing`), or a request of uncertain
        outcome holding one of its lines (left_reason `at_provider`)."""
        return self._runs.writing(name) or any(
            left_reason.at_provider(reason) for reason in self.reasons(name)
        )

    def save(self, translations, _name):
        """Writes *translations* into their files' working copies, each file
        whole, as Guided writes a reply's lines (results.game_line)."""
        units = self._units()
        by_file = defaultdict(list)
        for identity, text in translations.items():
            unit = units[identity]
            written = game_line(unit["source"], text, self.pair["target"], self.quotes)
            by_file[unit["file"]].append((unit, written))
        written = {}
        with reading_game(self.native["source"]):
            for name, rows in by_file.items():
                before = decode_json(system.read_bytes(self.inputs.newest(name)))
                written[name] = engine_json(
                    write_units(before, rows, name, self.pair["target"], self.reading)
                )
        # A stopped run of these files would write its output over them.
        self.guided.batch_monitor.retire(self.native, list(written))
        prepared = [name for name in written if not self.inputs.saved("files", name)]
        if prepared:
            self.inputs.prepare(prepared)
        for name, raw in written.items():
            system.write_bytes(self.inputs.path("translated", name), raw)
        self._found = None
        from . import hand_edits

        # An imported line is the user's newer word on it.
        hand_edits.replaced(self.native["source"], translations)


def grouped(units):
    """The *units* of a file (LineReader.units) by the line a person reads
    them in, in play order, as Translate counts lines (file_lines `state`):
    the rows of the Lines page."""
    found = defaultdict(list)
    for unit in units:
        if unit["state"] in {"translated", "untranslated", "note"}:
            found[unit["row"]].append(unit)
    return list(found.values())


def member_units(units, identity):
    """The units of the line the Lines page names *identity*, its first
    text's ID (GuidedLines._rows), or ValueError for a line the file no
    longer lists."""
    for members in grouped(units):
        texts = [unit for unit in members if not unit["names"]] or members
        if texts[0]["id"] == identity:
            return members
    raise ValueError("This line changed. Open its file on Lines again.")


def write_units(before, rows, name, target, reading, *, typed=False):
    """*before*, a copy of the file *name*, with each of *rows*, a unit of
    its own (LineReader.units) and the text it gets, written as Guided's
    own output keeps it (compatibility/text `imported_document`); *before*
    gains the sources the written texts keep. The texts a writer kept one
    source over with the ones written keep their own, as the export reads
    them (rpgmaker_blocks `keep_sources`), and each text written keeps its
    source on its first row, as a run writes the texts it sends, so each
    keeps its line and Apply fits it on its own. A choice is written with
    the condition clauses the engine keeps around its label. *typed* text,
    a hand edit's, is written as it is, without the full stops and spacing
    Guided writes a reply's messages with."""
    from util import rpgmaker_blocks as blocks

    for _name, start in {unit["block"] for unit, _text in rows} - {None}:
        listed = _parent(before, start)
        block = blocks.block_at(listed, start[-1])
        if block is not None:
            blocks.keep_sources(listed, block, reading)
    plain = [(unit, text) for unit, text in rows if unit["plain"]]
    rows = [(unit, text) for unit, text in rows if not unit["plain"]]
    for unit, _text in rows:
        if unit["start"] is not None:
            path, source = unit["start"]
            command = _parent(before, path[:-1])
            command["_original"] = source
            # The rows it lays the text over, the game's own after.
            blocks.record_rows(command, len(unit["paths"]))
    staged = copy.deepcopy(before)
    for unit, text in rows:
        paths = unit["paths"]
        if unit["name_box"]:
            holder = _parent(staged, paths[0])
            value = holder[paths[0][-1]]
            current = file_lines.speaker_name(value)
            holder[paths[0][-1]] = value.replace(current, text, 1) if current else text
        elif len(paths) > 1 or unit["line"] in _KINDS:
            for path, row in zip(paths, blocks.spread(text, len(paths)), strict=True):
                _parent(staged, path)[path[-1]] = row
        else:
            if unit["choice"] is not None:
                text = unit["choice"].written(text)
            _parent(staged, paths[0])[paths[0][-1]] = text
    if typed:
        from util.len_originals import preserve_originals

        result = preserve_originals(before, staged, filename=name, language=target)
    else:
        result = imported_document(before, staged, name, target)
    # A value whose source only the original game file keeps, such as a
    # translated map name, keeps none beside it.
    for unit, text in plain:
        path = unit["paths"][0]
        _parent(result, path)[path[-1]] = text
    return result


def _label(text, choice):
    """A choice's *text* without the condition clauses its source *choice*
    holds, as a run and an import write them around its label; text that
    lacks them, such as a hand edit's, is shown whole."""
    end = len(text) - len(choice.suffix)
    if (
        end >= len(choice.prefix)
        and text.startswith(choice.prefix)
        and text.endswith(choice.suffix)
    ):
        return text[len(choice.prefix) : end]
    return text


def _parent(document, path):
    for part in path[:-1]:
        document = document[part]
    return document


class _Shown(NamedTuple):
    """A line as _where() reads one."""

    paths: tuple
    kind: str


def _order(path):
    """A path into a file as a key that sorts the values it names in play
    order, a list's index before a dict's key at the same depth."""
    return tuple((isinstance(part, str), part) for part in path)
