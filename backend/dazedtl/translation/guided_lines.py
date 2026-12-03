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
lines.

Importing writes into each file's working copy, as a run's output does
(guided_inputs), and records each changed value's source as Guided does,
each text's on its first row, so Translate's Apply puts the translations in
the game as one checkpoint, fitted to the Line widths. Choice help and note
labels are left out of an import: their rows and sources follow rules of
their own.
"""

import copy
import json
import re
from collections import defaultdict
from typing import Any

from dazedtl import system
from dazedtl.compatibility.text import (
    engine_json,
    imported_document,
    qa_corrections,
)
from dazedtl.freshness import signature
from dazedtl.languages import reading_game

from . import comment_text, file_lines, guided_reasons
from .files import decode_json, digest
from .results import game_line

# The rows the Lines page last read of each file of one project, each with
# what they were read from (GuidedLines._inputs), so a search across a large
# game's files reads each file once; beside them, what each row that is not
# translated asks its file's last run about (guided_reasons.of_row).
_ROWS: dict[str, dict[str, tuple[Any, list, list]]] = {}
# Why each of those rows is not translated, with the last run's facts it
# was read from (guided_reasons.FileRuns.key).
_REASONS: dict[str, dict[str, tuple[Any, list]]] = {}
# The kind each line is read as, beside its speaker (organize KINDS).
_KINDS = {"message": "dialogue", "scroll": "narration"}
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
# The heading each phase's files list under, as Translate names its tasks.
_SECTIONS = {"database": "Database", "dialogue": "Maps & events"}


def _words(key):
    """A field's key in words: `gameTitle` as Game title, `message1` as
    Message 1."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z0-9])|_", " ", str(key)).strip()
    return text[:1].upper() + text[1:].lower()


def _named(owner, what, place):
    """An event, troop or entry by its number in words, such as EV003 from
    the *what* `EV{:03}`, after the name it keeps in the game's own
    language. Its number is its own ID, which a VX Ace map's list of events
    doesn't hold it at, or its *place* where it has none."""
    name, number = "", place
    if isinstance(owner, dict):
        kept = owner.get("_original")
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
    return role or _words(path[-1]), _named(entry, "{}", path[0])


def _pointer(path):
    from util.rpgmaker_qa_preflight import pointer

    return pointer(path)


def _is_commands(value):
    return isinstance(value, list) and any(
        isinstance(item, dict) and "code" in item for item in value
    )


class _Places:
    """Paths into a working copy mapped to the same places in the original
    file (util/original_values `commands`), each command list paired once."""

    def __init__(self, document, original):
        self.document, self.original = document, original
        self.pairs = {}
        # Whether each list on a path is a command list, by its identity:
        # every line of a file asks about the same few, such as all of
        # CommonEvents.json's about its list of events.
        self.lists = {}

    def _commands(self, node):
        if id(node) not in self.lists:
            self.lists[id(node)] = _is_commands(node)
        return self.lists[id(node)]

    def of(self, path):
        """*path*'s place in the original, or *path* where the original
        holds no such place."""
        if self.original is None:
            return tuple(path)
        from util.original_values import at, commands

        node, theirs, found = self.document, self.original, []
        for part in path:
            other = part
            if self._commands(node) and isinstance(theirs, list):
                if id(node) not in self.pairs:
                    self.pairs[id(node)] = (node, dict(commands(node, theirs)))
                other = self.pairs[id(node)][1].get(part)
                if other is None:
                    return tuple(path)
            found.append(other)
            node, theirs = at(node, (part,)), at(theirs, (other,))
            if theirs is None:
                return tuple(path)
        return tuple(found)


class GuidedLines:
    """The lines of a Guided project's game data files (file_lines)."""

    def __init__(self, guided, project_id, pair, quotes):
        self.guided, self.project_id = guided, project_id
        _project, self.native = guided.record(project_id)
        self.pair, self.quotes = pair, quotes
        self.inputs = guided.inputs(self.native)
        database = set(guided.backend.phase_files(self.native, "database"))
        self.files = {
            name: "database" if name in database else "dialogue"
            for name in sorted(guided.supported_files(self.native))
        }
        self.markers = (
            comment_text.markers(self.native["source"])
            if self.native["phase1_comments"]
            else frozenset()
        )
        self.variables = self.inputs.drawn_variables(self.files)
        from util.rpgmaker_blocks import Reading

        self.reading = Reading.of(self.native["engine_options"])
        self._found = None
        self._identities = None
        self._asked: dict = {}
        self._qa = None
        self._runs = guided_reasons.FileRuns(
            guided, self.native, self.files, self.inputs
        )

    def _units(self):
        """Each sent text: its ID, kind, scene, speaker, source, translation
        or None, file and the paths it covers, by ID, in file order."""
        if self._found is None:
            with reading_game(self.native["source"]):
                self._found = {
                    unit["id"]: unit for name in self.files for unit in self._read(name)
                }
        return self._found

    def _corrections(self, name):
        """The corrections Text QA's applies wrote into the game's copy of
        the file *name* (compatibility/text `qa_corrections`), oldest first
        with a digest of them, read once for each read of Lines."""
        if self._qa is None:
            try:
                found = qa_corrections(
                    self.guided.backend.workflows.folder(self.native["id"])
                )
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

    def _read(self, name, counted=False):
        """_units() of one file, read alone, so opening a file of a large
        game reads no other. Each names the line a person reads it in, as
        Translate counts them (file_lines `state`): its place among the
        file's lines (`row`), whether that line is translated (`state`),
        where it sits in words (`where`) and whether it is the line's name
        box or nameplate (`names`). *counted* reads the file as the Lines
        page shows it and a translation file doesn't hold it: with Text QA's
        corrections the game holds (_carry), and with the one line only the
        count holds, a translated map display name, whose source only the
        original game file keeps."""
        from util import rpgmaker_blocks as blocks
        from util.source_text import holds_source, source_left

        found = {}
        phase = self.files[name]
        raw = system.read_bytes(self.inputs.newest(name))
        document = decode_json(raw)
        if counted:
            self._carry(name, document)
        # A copy translation never touched keeps the original's
        # places, so only a translated one reads the original's.
        original = (
            self.inputs.original_document(name) if b'"_original"' in raw else None
        )
        places = _Places(document, original)

        def read_original(value=original):
            return value

        notes = file_lines.note_pointers(document, read_original)
        for row, line in enumerate(
            file_lines.read(
                name,
                document,
                phase,
                self.markers,
                read_original,
                self.variables,
                self.reading,
            )
        ):
            state = file_lines.state(line, notes)
            where = _where(name, document, line)
            if state == "unknown" and line.kind == "map name":
                kept = (
                    self.inputs.original_names({name: line.texts[0]}).get(name)
                    if counted
                    else None
                )
                if kept and holds_source(kept):
                    identity = f"{name}#{_pointer(line.paths[0])}"
                    found[identity] = {
                        "id": identity,
                        "file": name,
                        "speaker": None,
                        "source": kept,
                        "translation": line.texts[0],
                        "row": row,
                        "state": "translated",
                        "where": where,
                        "names": False,
                    }
                continue
            # A block names its texts by the command it starts at.
            head = (
                places.of(line.start)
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
                    identity = _pointer(places.of(paths[0]))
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
                listed = places.of(line.start[:-1]) if line.start else None
                found[f"{name}#{identity}"] = {
                    "id": f"{name}#{identity}",
                    "scene": name + ("#" + _pointer(listed) if listed else ""),
                    "group": name,
                    "kind": kind,
                    "speaker": said if kind in {"dialogue", "unknown"} else None,
                    "source": shown,
                    "translation": text if translated else None,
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
                    "row": row,
                    "state": state,
                    "where": where,
                    "names": name_box or nameplate,
                    # Where a run's line record names it (line_record).
                    "place": _pointer(places.of(paths[0])),
                }
        return list(found.values())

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
        if self._identities is None:
            self._identities = self.inputs.identities(list(self.files))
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
            json.dumps(self._identities[name], sort_keys=True),
            self.files[name],
            self.markers,
            self.variables,
            json.dumps(self.native["engine_options"], sort_keys=True),
            self.pair["source"],
            self.pair["target"],
        )

    def rows(self, name):
        """The lines of the file *name* as a person reads them, in play
        order: each line Translate counts, its texts as one under the
        speaker its name box or nameplate names, translated when the count
        reads it so. A file's rows are kept until what they were read from
        changes (_inputs), which the rows of another project end."""
        if name not in self.files:
            raise ValueError("Lines doesn't list this file.")
        return self._kept(name)[1]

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
        a translated one. A file's are kept until its rows or what its last
        run left of them change."""
        inputs, _rows, asked = self._kept(name)
        if all(row is None for row in asked):
            # Every line is translated, and no run is asked what it left.
            return asked
        kept = _REASONS.setdefault(self.project_id, {})
        key = (inputs, self._runs.key(name))
        if name not in kept or kept[name][0] != key:
            facts = self._runs.of(name)
            kept[name] = (
                key,
                [
                    None if row is None else guided_reasons.of_row(facts, *row)
                    for row in asked
                ],
            )
        return kept[name][1]

    def _rows(self, name):
        with reading_game(self.native["source"]):
            units = self._read(name, counted=True)
        grouped = defaultdict(list)
        for unit in units:
            if unit["state"] in {"translated", "untranslated", "note"}:
                grouped[unit["row"]].append(unit)
        rows, asked = [], []
        for members in grouped.values():
            asked.append(
                None
                if members[0]["state"] == "translated"
                else (
                    members[0]["state"] == "note",
                    [
                        (unit["place"], unit["source"])
                        for unit in members
                        if unit["translation"] is None
                    ],
                )
            )
            # A line holding only a name, its speech empty or out of scope,
            # shows the name itself.
            texts = [unit for unit in members if not unit["names"]] or members
            speakers = [unit["speaker"] for unit in members if unit["speaker"]]
            scene, role = members[0]["where"]
            translated = [unit["translation"] for unit in texts]
            rows.append(
                {
                    "id": texts[0]["id"],
                    "file": name,
                    "scene": scene,
                    "label": speakers[0] if speakers else role,
                    "source": "\n".join(unit["source"] for unit in texts),
                    "translation": None
                    if None in translated
                    else "\n".join(translated),
                    "translated": members[0]["state"] == "translated",
                }
            )
        return rows, asked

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
        from util.rpgmaker_blocks import conditions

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
                and sorted(conditions(text))
                != sorted(conditions(units[identity]["source"]))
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

    def idle(self):
        """Refuses while a run or tool operation is working on the game."""
        self.guided.idle()

    def save(self, translations, _name):
        """Writes *translations* into their files' working copies, each file
        whole, as Guided writes a reply's lines (results.game_line)."""
        from util import rpgmaker_blocks as blocks

        units = self._units()
        by_file = defaultdict(list)
        for identity, text in translations.items():
            unit = units[identity]
            written = game_line(unit["source"], text, self.pair["target"], self.quotes)
            if unit["choice"] is not None:
                # With the condition clauses the engine keeps around it.
                written = unit["choice"].written(written)
            by_file[unit["file"]].append((unit, written))
        written = {}
        with reading_game(self.native["source"]):
            for name, rows in by_file.items():
                before = decode_json(system.read_bytes(self.inputs.newest(name)))
                # The texts a writer kept one source over with the ones
                # written keep their own, as the export reads them
                # (rpgmaker_blocks `keep_sources`), and each text written
                # keeps its source on its first row, as a run writes the texts
                # it sends, so each keeps its line and Apply fits it on its own.
                for _name, start in {unit["block"] for unit, _text in rows} - {None}:
                    listed = _parent(before, start)
                    block = blocks.block_at(listed, start[-1])
                    if block is not None:
                        blocks.keep_sources(listed, block, self.reading)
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
                        holder[paths[0][-1]] = (
                            value.replace(current, text, 1) if current else text
                        )
                    elif len(paths) > 1 or unit["line"] in _KINDS:
                        for path, row in zip(
                            paths, blocks.spread(text, len(paths)), strict=True
                        ):
                            _parent(staged, path)[path[-1]] = row
                    else:
                        _parent(staged, paths[0])[paths[0][-1]] = text
                written[name] = engine_json(
                    imported_document(before, staged, name, self.pair["target"])
                )
        prepared = [name for name in written if not self.inputs.saved("files", name)]
        if prepared:
            self.inputs.prepare(prepared)
        for name, raw in written.items():
            system.write_bytes(self.inputs.path("translated", name), raw)
        self._found = None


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
