"""A project's translation file (translation_file), whichever method
translates it: exporting its lines with their current translations, and
importing a file's translations back onto the same lines.

Each method names its lines its own way, and a line set gives the rest one
interface: its lines in play order with their current translations, why a
translation would not be kept, and how translations are saved. Assistant-led
and Manual name lines by their units' IDs and keep translations in the
accepted results, where an imported translation is a receipt of its own
(unit_results.save_import), so every later run and export reads it as a
run's; Guided names them by their place in the game's files (guided_lines).
The game's glossary travels with its lines, and an import only adds the terms
the glossary lacks.

The Lines page reads the same sets a file at a time: `listing` names a set's
files, a Guided game's data files and another method's groups, and `rows`
gives one file's lines as a person reads them, each with where it sits and
who says it. Nothing here is polled: the page asks when it opens a file.
"""

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from dazedtl.freshness import signature
from dazedtl.projects.store import working_method
from dazedtl.settings import language_pair

from . import (
    hand_edits,
    left_reason,
    line_tasks,
    organize,
    translation_file,
    unit_edits,
    unit_reasons,
    unit_results,
)
from .files import project_path, read_json
from .project import MANUAL_UNITS
from .results import run_quotes

# The most lines a search across files lists.
SEARCH_LIMIT = 200
# How long one read of a large game's files, counting their translated
# lines or searching them, works before it answers with what it has, in
# seconds: requests share the lock every status poll needs, so the page asks
# again for the rest.
BUDGET = 0.15


# What type each unit is, by its kind (organize KINDS), as Lines' Type menu
# names it, in the menu's order.
_UNIT_TYPES = {
    "dialogue": "Dialogue",
    "narration": "Narration",
    "ui": "Interface text",
    "unknown": "Unsorted",
}


def _scene(scene, group):
    """A scene's name under its file's heading: without the file's own name
    ahead of it, which leaves a table that is its own scene, such as Items,
    none."""
    if not scene.startswith(group):
        return scene
    return scene[len(group) :].lstrip("/#:. ")


class UnitLines:
    """The lines of a units file and their translations in the accepted
    results, which Assistant-led's assistant or a Manual project's own
    extractor wrote. The Lines page reads them a group at a time, and the
    set is kept between its reads (Exchange) so each group's translations
    are read once (unit_results.GroupTranslations): `read` takes the
    receipts saved now, which `listing` and `rows` then answer from. The
    set's *method*, "len" or "manual", names the record of its hand edits
    (unit_edits), and *places* where each unit sits in the game and how
    carefully its text is edited (organize `places`)."""

    def __init__(
        self,
        store,
        project_id,
        root,
        units,
        pair,
        quotes,
        at_work=lambda: (),
        *,
        method,
        places=None,
    ):
        self.store, self.project_id, self.root = store, project_id, Path(root)
        # The IDs of the project's runs at work now (jobs.Jobs.at_work).
        self.at_work = at_work
        self._runs = unit_reasons.UnitRuns(store, project_id, at_work)
        self.units = units
        self.by_id = {unit["id"]: unit for unit in units}
        self.pair, self.quotes = pair, quotes
        self.method, self.places = method, places or {}
        self.groups = unit_results.GroupTranslations(
            store, project_id, self.root, units, pair["source"], pair["target"], quotes
        )

    def lines(self):
        """Each unit's fields with its current translation, or None."""
        found = unit_results.translations(
            self.store,
            self.project_id,
            self.root,
            self.units,
            self.pair["source"],
            self.pair["target"],
            self.quotes,
        )
        return [
            {
                "id": unit["id"],
                "scene": unit["scene"],
                "group": unit["group"],
                "kind": unit["kind"],
                "speaker": unit["speaker"],
                "source": unit["source"],
                "translation": found.get(unit["id"]),
                **({"field": unit["field"]} if unit["field"] else {}),
                **unit["constraints"],
            }
            for unit in self.units
        ]

    def read(self):
        self.groups.refresh()
        self._runs = unit_reasons.UnitRuns(self.store, self.project_id, self.at_work)

    def names(self):
        """The groups Lines lists as files, in the units file's order."""
        return list(self.groups.groups)

    def listing(self):
        """The groups Lines lists as files, each with its lines and how
        many hold a translation. Counting a large game's groups for the
        first time reads every receipt, so one call counts for about
        BUDGET seconds, one group at least, and leaves the rest None for
        the next call."""
        until = time.monotonic() + BUDGET
        listed, counted = [], False
        for group, units in self.groups.groups.items():
            translated = None
            if self.groups.known(group) or not counted or time.monotonic() < until:
                counted = counted or not self.groups.known(group)
                translated = len(self.groups.of(group))
            listed.append(
                {
                    "name": group,
                    "title": "",
                    "section": "",
                    "lines": len(units),
                    "translated": translated,
                }
            )
        return listed

    def rows(self, name):
        """The lines of the group *name*, in play order, each with what
        Lines says of its hand edit (unit_edits `notes`)."""
        if name not in self.groups.groups:
            raise ValueError("Lines doesn't list this file.")
        found = self.groups.of(name)
        units = self.groups.groups[name]
        notes = unit_edits.notes(self, units)
        rows = []
        for unit in units:
            said = notes[unit["id"]]
            translated = unit["id"] in found
            rows.append(
                {
                    "id": unit["id"],
                    "file": name,
                    "scene": _scene(unit["scene"], name),
                    "label": unit["speaker"] or "",
                    "type": _UNIT_TYPES[unit["kind"]],
                    "source": unit["source"],
                    "translation": found.get(unit["id"]),
                    "translated": translated,
                    "edited": said["edited"],
                    "note": said["note"],
                    # A dropped edit is said while its line waits for a
                    # translation.
                    **(
                        {"dropped": said["dropped"]}
                        if "dropped" in said and not translated
                        else {}
                    ),
                }
            )
        return rows

    def types(self):
        """The types Lines' Type menu offers across groups, in its order."""
        return list(_UNIT_TYPES.values())

    def edited(self):
        """The groups holding lines with a hand edit in force."""
        held, _dropped = unit_edits.marks(self)
        return frozenset(self.by_id[identity]["group"] for identity in held)

    def at_provider(self, identity):
        """Whether a request holding the unit *identity* is at the provider
        (unit_reasons.UnitRuns `at_provider`)."""
        return self._runs.at_provider(identity, self.by_id[identity]["source"])

    def reasons(self, name):
        """Why each of rows(name) is not translated (left_reason), None for
        a translated one: what the project's runs left of its unit
        (unit_reasons), read once for each read() that asks."""
        found = self.groups.of(name)
        units = self.groups.groups[name]
        # Another read of Lines may start meanwhile (read).
        left = self._runs.left(
            {unit["id"]: unit for unit in units if unit["id"] not in found}
        )
        return [
            None if unit["id"] in found else left.get(unit["id"], left_reason.NOT_SENT)
            for unit in units
        ]

    def problems(self, translations):
        return unit_results.import_problems(
            self.root,
            self.by_id,
            translations,
            self.pair["source"],
            self.pair["target"],
        )

    def idle(self, _translations=()):
        """Nothing beyond the Translation service's own checks (idle,
        check_settled)."""

    def save(self, translations, name):
        unit_results.save_import(
            self.root,
            self.by_id,
            translations,
            self.pair["source"],
            self.pair["target"],
            name,
        )
        # The import is the user's newer word on a line edited by hand.
        unit_edits.replaced(self.root, self.method, translations)


def units_file(root, relative):
    """The validated units of the units file at *relative* in the game."""
    return unit_edits.units_of(root, relative)[0]


# What each run organize compiled reads its lines from and writes them as,
# by its record's ID and plan: a plan of a large game takes long to read, and
# a state poll asks often.
_ORGANIZED: dict[tuple[str, str], dict[str, Any] | None] = {}


def assistant_run(store, project_id, jobs=None):
    """The newest run the assistant's organize compiled, and what it was laid
    out from and writes: the game-relative path of its units file (`units`),
    its target language (`target`) and whether it writes corner brackets as
    quotes (`quotes`, results.run_quotes); None before one or when that file
    can't be named. *jobs*, the project's runs newest first, spares listing
    them again."""
    for job in store.list(project_id) if jobs is None else jobs:
        if job["kind"] != "translation":
            continue
        key = (job["id"], job["plan_sha256"])
        if key not in _ORGANIZED:
            try:
                _job, plan = store.load(job["id"], project_id)
            except OSError, ValueError:
                continue
            relative = plan.get("input_path")
            if plan.get("method") or not relative or not organize.owns(relative):
                _ORGANIZED[key] = None
            else:
                try:
                    inputs = read_json(project_path(plan["source"], relative))["inputs"]
                    _ORGANIZED[key] = {
                        "units": str(inputs[0]),
                        "target": plan["configuration"]["language"],
                        "quotes": run_quotes(plan),
                    }
                except OSError, ValueError, KeyError, IndexError, TypeError:
                    return None
        if (organized := _ORGANIZED[key]) is not None:
            return job, organized
    return None


def glossary_entries(root):
    """The game glossary's entries, each a section, source, translation and
    note; the shipped base glossary and rows that aren't `source
    (translation)` stay out."""
    from util.vocab import read_game_vocab, split_glossary_row

    section = ""
    entries = []
    for row in read_game_vocab(root, create=False).splitlines():
        text = row.strip()
        if text.startswith("#"):
            section = text.lstrip("#").strip()
            continue
        parsed = split_glossary_row(text) if section else None
        if not parsed or not parsed[1]:
            continue
        source, translation, rest = parsed
        note = rest.strip().removeprefix("-").strip()
        entries.append(
            {
                "section": section,
                "source": source,
                "translation": translation,
                "note": note,
            }
        )
    return entries


def glossary_counts(root, entries):
    """What importing glossary *entries* adds: the terms whose sources no row
    of the game glossary covers, in any section or as a slash variant
    (util.vocab glossary_row_sources), by section, so an imported name never
    competes with one the game has, such as a character row outranking a
    speaker's; and how many it covers already, the same or not."""
    from util.vocab import glossary_row_sources

    held = {}
    for entry in glossary_entries(root):
        for source in glossary_row_sources(entry["source"], entry["section"]):
            held.setdefault(source, entry["translation"])
    added: dict[str, list] = {}
    counts = {"added": 0, "same": 0, "differs": 0}
    for entry in entries:
        sources = glossary_row_sources(entry["source"], entry["section"])
        known = {held[source] for source in sources if source in held}
        if not known:
            for source in sources:
                held[source] = entry["translation"]
            added.setdefault(entry["section"], []).append(
                (entry["source"], entry["translation"], entry["note"])
            )
            counts["added"] += 1
        elif known == {entry["translation"]}:
            counts["same"] += 1
        else:
            counts["differs"] += 1
    return added, counts


# What a line says whose source the game changed under the user's edit, in
# Guided and in the methods that name lines by unit.
_DROPPED = (
    "The game's text changed, so your edit \u201c{}\u201d was dropped. "
    "Translate sends this line."
)
_UNIT_DROPPED = (
    "This line's Japanese changed, so your edit \u201c{}\u201d was dropped. "
    "The next estimate sends this line."
)


class Exchange:
    """Translation files for the projects the Translation service and
    *guided* hold (translation/guided), and the Lines page's reads and
    edits of their lines."""

    def __init__(self, translation, guided):
        self.translation = translation
        self.guided = guided
        # The unit line set last read and what it was read from, so the
        # Lines page's reads of one game parse its units file once.
        self._units: tuple[Any, UnitLines] | None = None

    def _unit_lines(self, project_id, root, relative, pair, quotes, method):
        """The line set of the units file at *relative* in the game, kept
        while that file, the language pair, *quotes* and the *method* stay
        as they were, reading the receipts saved now."""
        path = project_path(root, relative)
        key = (
            project_id,
            str(path),
            signature(path.stat()),
            pair["source"],
            pair["target"],
            quotes,
            method,
        )
        if self._units is None or self._units[0] != key:
            units, places = unit_edits.units_of(root, relative)
            lines = UnitLines(
                self.translation.jobs.store,
                project_id,
                root,
                units,
                pair,
                quotes,
                lambda: self.translation.jobs.at_work(project_id),
                method=method,
                places=places,
            )
            self._units = (key, lines)
        lines = self._units[1]
        lines.read()
        return lines

    def _found(self, project_id):
        """The project's record, game folder, language pair and line set,
        or in the set's place what the method still lacks: "file" before a
        Manual project's text file is loaded and "organize" before an
        Assistant-led one's text is organized."""
        record, project = self.translation.project(project_id)
        root = project.root
        settings = self.translation.settings
        pair = language_pair.pair(settings, root)
        # A game whose method was never chosen reads as Assistant-led's.
        method = working_method(record, True)
        if method == "guided":
            return (
                record,
                root,
                pair,
                self.guided.translation_lines(
                    project_id, pair, settings.convert_quotes()
                ),
            )
        quotes = settings.convert_quotes()
        if method == "manual":
            if not project_path(root, MANUAL_UNITS, exists=False).is_file():
                return record, root, pair, "file"
            return (
                record,
                root,
                pair,
                self._unit_lines(
                    project_id, root, MANUAL_UNITS, pair, quotes, "manual"
                ),
            )
        found = assistant_run(self.translation.jobs.store, project_id)
        try:
            if found is None:
                raise ValueError
            lines = self._unit_lines(
                project_id, root, found[1]["units"], pair, quotes, "len"
            )
        except OSError, ValueError, KeyError, IndexError, TypeError:
            return record, root, pair, "organize"
        return record, root, pair, lines

    def _lines(self, project_id):
        """_found(), refused while the method has no lines yet."""
        record, root, pair, lines = self._found(project_id)
        if lines == "file":
            raise ValueError("Load your text file first.")
        if isinstance(lines, str):
            raise ValueError(
                "Your assistant hasn't organized the game's text yet, so there are no lines to export or import."
            )
        return record, root, pair, lines

    def files(self, project_id):
        """The files the Lines page lists, in order, and what the method
        still `lacks` while it has none. A Guided file's counts are None:
        the Translate task's count in the project's state counts it. A
        large game's unit files are counted over several calls
        (UnitLines.listing), each giving the counts read so far and whether
        `more` are left for the next. An Assistant-led game's lines saved
        by hand that its assistant writes in are `waiting`."""
        lines = self._found(project_id)[-1]
        if isinstance(lines, str):
            return {"lacks": lines, "files": [], "more": False, "types": []}
        files = lines.listing()
        units = isinstance(lines, UnitLines)
        more = units and any(listed["translated"] is None for listed in files)
        late = unit_edits.waiting(lines) if units else {}
        return {
            "lacks": None,
            "files": files,
            "more": more,
            "editable": True,
            "types": lines.types(),
            "waiting": {
                "lines": len(late),
                "files": [
                    name
                    for name in lines.names()
                    if any(lines.by_id[key]["group"] == name for key in late)
                ],
            }
            if units and lines.method == "len"
            else None,
            "handed": line_tasks.current(self.translation.workspace, project_id, lines),
        }

    def line(self, project_id, file, line):
        """The editor of the line *line*, a row of rows(), of the file
        *file* (hand_edits `view`, unit_edits `view`)."""
        lines = self._lines(project_id)[-1]
        if isinstance(lines, UnitLines):
            return unit_edits.view(lines, file, line)
        return hand_edits.view(lines, file, line)

    def edit(self, project_id, file, line, parts, remove=False):
        """Starts saving the texts an editor changed, *parts*, as the line
        *line*, or with *remove* taking the line's edit back (hand_edits
        `start`, unit_edits `start`): the operation that saves it, what its
        row says once saved at once, or why it is refused."""
        lines = self._lines(project_id)[-1]
        if isinstance(lines, UnitLines):
            return unit_edits.start(
                self.translation,
                self.guided,
                lines,
                project_id,
                file,
                line,
                parts,
                remove,
            )
        return hand_edits.start(
            lines.guided, lines, project_id, file, line, parts, remove
        )

    def edit_lines(self, project_id, file, edits):
        """Starts saving several lines of the file *file* as the user's
        edits, as edit() saves one: *edits* gives each line's texts by the
        ID of each text (line() `parts`), and a text it leaves out stays.
        {"operation": the tool operation writing them into the game, or
        None, "saved": lines saved at once, "unchanged": lines given as they
        are, "refused": why each refused line is, by line ID}; raises
        ValueError while the file can't be saved (hand_edits `start_lines`,
        unit_edits `start_lines`)."""
        lines = self._lines(project_id)[-1]
        if isinstance(lines, UnitLines):
            return unit_edits.start_lines(
                self.translation,
                self.guided,
                lines,
                project_id,
                file,
                {
                    identity: texts[identity]
                    for identity, texts in edits.items()
                    if identity in texts
                },
            )
        return {
            "saved": [],
            **hand_edits.start_lines(lines.guided, lines, project_id, file, edits),
        }

    def _handed(self, project_id, lines, name, listed):
        """The rows *listed* of the file *name* and why each is not
        translated, with what the lines handed to the assistant say of them
        (line_tasks `overlay`)."""
        return line_tasks.overlay(
            self.translation.workspace,
            project_id,
            line_tasks.method_of(lines),
            name,
            listed,
            lines.reasons(name),
        )

    def rows(
        self,
        project_id,
        file=None,
        query="",
        untranslated=False,
        after=None,
        edited=False,
        line_type=None,
    ):
        """The lines of one of files()'s files in play order, or with no
        *file* those of every file, in file order: the ones whose source or
        translation holds *query*, whatever its case, with *untranslated*
        only those not translated yet, with *edited* only those the user
        edited by hand and with *line_type* only those of that type (row
        `type`), read from the files that hold any. Across files it gives
        nothing until one of the four narrows them, lists
        SEARCH_LIMIT lines at most, saying whether there are `more`, and
        reads a large game's files for about BUDGET seconds a call: `next`
        then is what to pass as *after* for the lines of the `left` files.
        A line that is not translated says why (`reason`, left_reason
        `sentence`, or that the game's new text dropped the user's edit of
        it), and an opened file sums its left lines by reason
        (`reasons`, left_reason `summary`) and counts its lines of each type
        (`types`, in the order types() lists them), whatever narrows its
        rows, and counts its code lines apart (GuidedLines `code`)."""
        lines = self._found(project_id)[-1]
        wanted = query.strip().casefold()
        done = {
            "rows": [],
            "more": False,
            "next": None,
            "left": 0,
            "reasons": None,
            "types": None,
            "code": None,
        }
        if isinstance(lines, str) or (
            file is None
            and not wanted
            and not untranslated
            and not edited
            and not line_type
        ):
            return done

        def found(name, reasons=None, listed=None):
            # rows refuses a file Lines doesn't list.
            if listed is None:
                listed = lines.rows(name)
            kept = [
                index
                for index, row in enumerate(listed)
                if not (untranslated and row["translated"])
                and not (edited and not row.get("edited"))
                and (not line_type or row["type"] == line_type)
                and (
                    not wanted
                    or any(
                        wanted in (text or "").casefold()
                        for text in (
                            row["source"],
                            row["translation"],
                            *(row.get("name") or {}).values(),
                        )
                    )
                )
            ]
            # A search asks only the files it finds lines in why.
            if kept and reasons is None:
                listed, reasons = self._handed(project_id, lines, name, listed)
            for index in kept:
                reason = (reasons or [])[index]
                row = {
                    key: value
                    for key, value in listed[index].items()
                    if key != "waiting"
                }
                dropped = row.pop("dropped", None)
                said = _UNIT_DROPPED if isinstance(lines, UnitLines) else _DROPPED
                yield {
                    **row,
                    "name": row.get("name"),
                    "family": row.get("family"),
                    "edited": row.get("edited", False),
                    "note": row.get("note", ""),
                    "handable": line_tasks.handable(listed[index], reason),
                    "reason": said.format(" ".join(dropped.split()))
                    if dropped
                    else reason and left_reason.sentence(reason),
                }

        if file is not None:
            listed, reasons = self._handed(project_id, lines, file, lines.rows(file))
            counted = Counter(row["type"] for row in listed)
            order = {name: index for index, name in enumerate(lines.types())}
            return {
                **done,
                "rows": list(found(file, reasons, listed)),
                "reasons": left_reason.summary(
                    reason for reason in reasons if reason is not None
                ),
                "types": [
                    {"type": name, "lines": counted[name]}
                    for name in sorted(
                        counted, key=lambda name: order.get(name, len(order))
                    )
                ],
                "code": None if isinstance(lines, UnitLines) else lines.code(file),
            }
        names = lines.names()
        if edited:
            mine = lines.edited()
            names = [name for name in names if name in mine]
        first, held = 0, 0
        if after is not None:
            try:
                last, held = json.loads(after)
                first = names.index(last) + 1
            except ValueError, TypeError:
                # Its files changed under the search, which its page starts
                # again when the game's state says so.
                return done
        until = time.monotonic() + BUDGET
        rows = []
        for index in range(first, len(names)):
            if index > first and time.monotonic() >= until:
                return {
                    **done,
                    "rows": rows,
                    "next": json.dumps([names[index - 1], held + len(rows)]),
                    "left": len(names) - index,
                }
            for row in found(names[index]):
                if held + len(rows) == SEARCH_LIMIT:
                    return {**done, "rows": rows, "more": True}
                rows.append(row)
        return {**done, "rows": rows}

    def export(self, project_id, path):
        """Writes the project's lines with their current translations and
        the game glossary to *path*, outside the game, and says how many
        lines it holds and how many are translated."""
        record, root, pair, lines = self._lines(project_id)
        target = translation_file.destination(path, root)
        rows = lines.lines()
        glossary = glossary_entries(root)
        translation_file.write(
            target,
            translation_file.document(
                pair,
                rows,
                glossary if target.suffix.lower() == ".json" else (),
                {
                    "title": record.get("name") or root.name,
                    "engine": record.get("engine") or "",
                    "method": record.get("method"),
                },
            ),
        )
        return {
            "path": str(target),
            "lines": len(rows),
            "translated": sum(row["translation"] is not None for row in rows),
            "glossary": len(glossary) if target.suffix.lower() == ".json" else 0,
        }

    def _matched(self, project_id, path):
        _record, root, pair, lines = self._lines(project_id)
        value = translation_file.read(path)
        translation_file.check_languages(value["languages"], pair)
        current = {
            row["id"]: {"source": row["source"], "translation": row["translation"]}
            for row in lines.lines()
        }
        write, summary = translation_file.matched(
            value["lines"], current, lines.problems
        )
        added, glossary = glossary_counts(root, value["glossary"])
        return (
            root,
            lines,
            value,
            write,
            added,
            {
                **summary,
                "name": Path(path).name,
                "sha256": value["sha256"],
                "glossary": glossary,
            },
        )

    def preview(self, project_id, path):
        """What importing the translation file at *path* would change,
        without changing anything; its sha256 binds the import."""
        return self._matched(project_id, path)[-1]

    def apply(self, project_id, path, sha256):
        """Imports the translation file at *path*, the one its preview read
        (*sha256*): each line whose ID and source match takes its
        translation, and the glossary gains the terms it lacks."""
        self.translation.idle(project_id)
        root, lines, _value, write, added, summary = self._matched(project_id, path)
        if summary["sha256"] != sha256:
            raise ValueError(
                "The file changed after it was checked. Check it again before importing."
            )
        lines.idle(write)
        if not (write or added):
            return summary
        # What can refuse goes first, so a refusal writes nothing: a run the
        # provider may still answer, then the game-write gateway. Requests
        # read the lines and the glossary, so the runs that would send them
        # again end before the lines change.
        store = self.translation.jobs.store
        store.check_settled(project_id)
        if added:
            self.translation.engine.glossary_add(root, added, "Import glossary terms")
        store.retire(project_id)
        if write:
            lines.save(write, summary["name"])
        return summary
