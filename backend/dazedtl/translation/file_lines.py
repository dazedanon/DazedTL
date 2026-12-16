"""How much of a game data file is translated, read from the file itself.

Guided's Database files and Maps & events count each file's lines in its
newest copy, so the count is right whichever runs wrote it, and a file reads
finished only when nothing in it is left for the engine to send. A line is
what a person reads as one: in an event file, the game text
util/rpgmaker_scope lists (an event text block as util/rpgmaker_blocks
defines it: a message, with its name box; scrolling text; one choice of a
menu; a choice's help, or another comment a plugin shows, with Comment text
on; an actor name, nickname or profile an event changes, but for the
names of an actor the game tests the name of; a map display
name; an event's note label), and the database fields and
system terms Text QA's never-translated report lists
(util/rpgmaker_qa_preflight `visible_texts`). What another task translates,
or no task does, is left out; Other event text's lines in an event file,
the game code its engine reads (util/rpgmaker_code_text), are read apart,
under that task's own phase (`code`).

A line is in scope when its source holds Japanese (util/source_text): the
source the engine keeps in `_original`, else the text itself. The engine
sends a value while it holds Japanese read against that source, so a line is
translated when no part of it holds Japanese left (of a name box, the name the
engine translates), unless it holds a refusal note an earlier run saved in
place of a translation (`saved_refusals`). A map display name or note label
may keep no `_original`: its source is then the original game file's, read
as the engine reads it (util/rpgmaker_scope `kept`, util/original_values),
and only for a name or label that reads left without one or, a label, may be
a translation. The engine probe (tests/fixtures/engine_runtime.py) checks
that the engine sends only the lines left.
"""

import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any, NamedTuple

from . import refusals

_MAP = re.compile(r"Map\d+\.json")
# Database fields the database pass translates, beyond those players read in
# menus: map names, which some plugins show.
_MAP_INFOS = "MapInfos.json"


def speaker_name(value: Any) -> str:
    """The part of a 101's name window a new run translates: its name,
    without the colour codes and 【】 that may wrap it or the codes after it
    (engine util/speakers `name_box_name`)."""
    from util.speakers import name_box_name

    return name_box_name(value)


class Line(NamedTuple):
    """One line a person reads: its kind, the paths of its values, their
    text, and the Japanese source the engine keeps for them. A line of more
    than one value names the text the engine sends as one in *units*, each
    with its source, or None for text the engine keeps none for."""

    kind: str
    paths: tuple[tuple, ...]
    texts: tuple[str, ...]
    sources: tuple[str, ...]
    units: tuple[tuple[str, str | None], ...] = ()
    # The paths of the values each of *units* covers, in its order.
    unit_paths: tuple[tuple[tuple, ...], ...] = ()
    # The path of the command an event text block starts at, its window
    # command for a message; () for any other line.
    start: tuple = ()
    # For each of *units*, the speaker a nameplate on a row of its own names,
    # which the engine sends apart from the speech after it; "" for others.
    # Read only as lines() reads the texts the engine sends.
    names: tuple[str, ...] = ()
    # For each of *units*, whether the engine reads it, False for rows it
    # skips as holding nothing it sends (rpgmaker_blocks `Text`); read as
    # names are.
    read: tuple[bool, ...] = ()

    def sent(self) -> tuple[tuple[str, str | None], ...]:
        """The text the engine sends as one, each with its source."""
        if self.units:
            return self.units
        if len(self.texts) == 1:
            return ((self.texts[0], self.sources[0] if self.sources else None),)
        return tuple((text, None) for text in self.texts)

    def places(self) -> tuple[tuple[tuple, ...], ...]:
        """The paths of the values each text sent() gives covers."""
        if self.units:
            return self.unit_paths
        if len(self.texts) == 1:
            return (self.paths,)
        return tuple((path,) for path in self.paths)

    def shown_source(self) -> str:
        """The Japanese a person compares the line with: each sent text's
        source, else the text itself, which is its own source while the engine
        keeps none (util/source_text)."""
        shown_texts = (shown(text, source) for text, source in self.sent())
        return "\n".join(value for value in shown_texts if value.strip())


def shown(text: str, source: str | None) -> str:
    """The Japanese a person compares a sent text with: its source, else
    the text itself, which is its own source while the engine keeps none."""
    return source if source and source.strip() else text


def name_box(paths: tuple[tuple, ...]) -> bool:
    """Whether a sent text's paths are a message's name box."""
    return paths[0][-2:] == ("parameters", 4)


def _resolve(document: Any, path: tuple) -> Any:
    for part in path:
        document = document[part]
    return document


def _command_original(command: Any) -> tuple[str, ...]:
    original = command.get("_original") if isinstance(command, dict) else None
    return (original,) if isinstance(original, str) else ()


def _entry_original(document: Any, path: tuple) -> tuple[str, ...]:
    """A database field's source in its entry's `_original`, by its path."""
    try:
        entry = _resolve(document, path[:-1])
    except KeyError, IndexError, TypeError:
        return ()
    original = entry.get("_original") if isinstance(entry, dict) else None
    value = original.get(path[-1]) if isinstance(original, dict) else None
    return (value,) if isinstance(value, str) else ()


def _visible(
    name: str,
    document: Any,
    markers: frozenset[str] = frozenset(),
    variables: frozenset[int] = frozenset(),
) -> Iterator[tuple[tuple[Any, ...], Any, str, bool, str | None]]:
    """Text QA's reader (a QA engine source, read unchanged so its tasks'
    fingerprint holds): each text's path, value, kind, `_original` flag and
    the source it keeps there."""
    from util.rpgmaker_qa_preflight import visible_texts

    yield from visible_texts(name, document, markers, variables)


def lines(
    name: str,
    document: Any,
    phase: str,
    markers: frozenset[str] = frozenset(),
    variables: frozenset[int] = frozenset(),
    reading: Any = None,
    tested: frozenset[int] = frozenset(),
) -> list[Line]:
    """Each line of a phase's scope ("database" or "dialogue") in one data
    file, in file order, whether or not it is in scope. Event text reads its
    blocks as util/rpgmaker_blocks defines them; choice help, and other
    comments a plugin shows, count under *markers*, the comment markers
    Comment text translates, none while it is off. System.json's terms
    include the names of the *variables* the game's plugins draw
    (util/rpgmaker_variable_names), and an event file's name changes leave
    out those of the *tested* actors (util/rpgmaker_scope `data_tested`).
    With a *reading* (rpgmaker_blocks
    `Reading`, the project's speaker settings), a message's and scrolling
    text's units are the texts the engine sends of the game's own rows
    (rpgmaker_blocks `sent_texts`), alike in every copy, each read as the
    engine joins its rows (`text_source`); otherwise its parts, which counts
    read."""
    from util import rpgmaker_blocks as blocks
    from util.rpgmaker_scope import changes, event_file

    if phase == "database":
        return _database(name, document, variables)
    found: list[Line] = []
    if not event_file(name):
        return found
    readable = _events(name, document)
    for listed, commands in blocks.command_lists(readable):
        listing: list[Line] = []
        for change in changes(commands, tested):
            command = commands[change.index]
            path = (*listed, change.index, "parameters", 1)
            listing.append(
                Line(
                    change.kind,
                    (path,),
                    (command["parameters"][1],),
                    _command_original(command),
                )
            )
        for block in blocks.blocks(commands):
            if block.kind == blocks.CHOICE and block.head is not None:
                command = commands[block.head]
                choices = command["parameters"][0]
                original = command.get("_original")
                for choice, value in enumerate(choices):
                    source = (
                        (original[choice],)
                        if isinstance(original, list)
                        and choice < len(original)
                        and isinstance(original[choice], str)
                        else ()
                    )
                    path = (*listed, block.head, "parameters", 0, choice)
                    listing.append(Line(blocks.CHOICE, (path,), (str(value),), source))
                continue
            if block.kind in (blocks.HELP, blocks.COMMENT):
                if not block.shown(markers):
                    continue
                kind = blocks.HELP
            else:
                kind = block.kind
            paths: list[tuple] = []
            texts: list[str] = []
            sources: list[str] = []
            units: list[tuple[str, str | None]] = []
            places: list[tuple[tuple, ...]] = []
            head = commands[block.head] if block.head is not None else None
            parameters = (
                head.get("parameters")
                if isinstance(head, dict) and blocks.code(head) == 101
                else None
            )
            if (
                head is not None
                and isinstance(parameters, list)
                and len(parameters) > 4
            ):
                # The name box: only its name is translated.
                paths.append((*listed, block.head, "parameters", 4))
                texts.append(speaker_name(parameters[4]))
                named = tuple(map(speaker_name, _command_original(head)))
                sources.extend(named)
                units.append((texts[-1], named[0] if named else None))
                places.append((paths[-1],))
            for row in block.rows:
                paths.append((*listed, row, "parameters", 0))
                texts.append(blocks.text(commands[row]))
            names = [""] * len(units)
            read = [True] * len(units)
            # A message's texts as the engine sends them, read by *reading*.
            sending = reading if kind in (blocks.MESSAGE, blocks.SCROLL) else None
            if sending is not None:
                sent = [
                    (each.rows, each.source, each.name, each.sent)
                    for each in blocks.sent_texts(commands, block, sending)
                ]
            else:
                sent = [
                    (part.rows, blocks.source(commands, part), "", True)
                    for part in block.parts
                ]
            for rows, source, speaker, reached in sent:
                if source is not None:
                    sources.append(source)
                values = [blocks.text(commands[row]) for row in rows]
                units.append(
                    (
                        blocks.text_source(values)
                        if sending is not None
                        else "\n".join(value for value in values if value.strip()),
                        source,
                    )
                )
                places.append(tuple((*listed, row, "parameters", 0) for row in rows))
                names.append(speaker)
                read.append(reached)
            if paths:
                listing.append(
                    Line(
                        kind,
                        tuple(paths),
                        tuple(texts),
                        tuple(sources),
                        tuple(units),
                        tuple(places),
                        (*listed, block.start),
                        tuple(names) if reading is not None else (),
                        tuple(read) if reading is not None else (),
                    )
                )
        # In file order: by the command each line starts at.
        listing.sort(key=lambda line: line.paths[0][len(listed)])
        found.extend(listing)
    if _MAP.fullmatch(name) and isinstance(readable, dict):
        found.extend(_unkept(document))
    return found


def _unkept(document: dict, original: Any = None) -> Iterator[Line]:
    """A map's display name and its events' note labels (util/rpgmaker_scope),
    each at the field holding it, with the source its map or event keeps,
    else the one the game's *original* map gives where it differs."""
    from util.original_values import Mirror
    from util.rpgmaker_scope import kept, labels

    value = document.get("displayName")
    if isinstance(value, str):
        source = kept(document, "displayName", original)
        yield Line("map name", (("displayName",),), (value,), _kept(source))
    events = document.get("events")
    theirs = original.get("events") if isinstance(original, dict) else None
    mirror = Mirror(events, theirs) if theirs is not None else None
    for index, event in enumerate(events if isinstance(events, list) else ()):
        counterpart = mirror.of(event) if mirror is not None else None
        for label in labels(event, counterpart):
            path = (("events", index, label.field),)
            yield Line("label", path, (label.text,), _kept(label.source))


def _kept(source: str | None) -> tuple[str, ...]:
    """A map name's or label's sources: the one its map or event keeps."""
    return () if source is None else (source,)


def _pages(owner: Any, key: str) -> Any:
    """An event's, or a troop's, pages with their command lists alone."""
    if not isinstance(owner, dict) or not isinstance(owner.get(key), list):
        return owner
    return {
        key: [
            {"list": page["list"]}
            if isinstance(page, dict) and "list" in page
            else page
            for page in owner[key]
        ]
    }


def _events(name: str, document: Any) -> Any:
    """The parts of an event file the engine reads lines from, at their own
    paths: a map's name and its events' command lists, a common event's list
    and a troop's pages. The reader would walk the rest, such as a map's
    tiles and each page's settings, value by value."""
    if _MAP.fullmatch(name) and isinstance(document, dict):
        events = document.get("events")
        return {
            "displayName": document.get("displayName"),
            "events": [_pages(event, "pages") for event in events]
            if isinstance(events, list)
            else events,
        }
    if not isinstance(document, list):
        return document
    if name == "CommonEvents.json":
        return [
            {"list": event["list"]}
            if isinstance(event, dict) and "list" in event
            else event
            for event in document
        ]
    return [_pages(troop, "pages") for troop in document]


def _fields(name: str, document: Any) -> Any:
    """The database text fields the engine translates, with each entry's
    `_original`, at their own paths; the reader would walk every effect and
    trait otherwise."""
    from util.rpgmaker_qa_preflight import DATABASE_FIELDS, SYSTEM_FIELDS

    fields = (*DATABASE_FIELDS.get(name, ()), "_original")
    if isinstance(document, list):
        return [
            {key: entry[key] for key in fields if key in entry}
            if isinstance(entry, dict)
            else entry
            for entry in document
        ]
    if name == "System.json" and isinstance(document, dict):
        return {
            key: document[key]
            for key in (*SYSTEM_FIELDS, "variables", "_original")
            if key in document
        }
    return document


def _database(name: str, document: Any, variables: frozenset[int]) -> list[Line]:
    found = []
    if name == _MAP_INFOS:
        entries = (
            document.items()
            if isinstance(document, dict)
            else enumerate(document)
            if isinstance(document, list)
            else ()
        )
        for key, entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                path = (key, "name")
                found.append(
                    Line(
                        "database field",
                        (path,),
                        (entry["name"],),
                        _entry_original(document, path),
                    )
                )
        return found
    for path, value, kind, _translated, source in _visible(
        name, _fields(name, document), variables=variables
    ):
        if not isinstance(value, str) or kind not in ("database field", "system term"):
            continue
        found.append(
            Line(kind, (path,), (value,), (source,) if source is not None else ())
        )
    return found


# Lines whose source no `_original` may keep.
_UNKEPT = frozenset({"map name", "label"})


def _read(
    name: str,
    document: Any,
    phase: str,
    markers: frozenset[str],
    original: Callable[[], Any],
    variables: frozenset[int] = frozenset(),
    reading: Any = None,
    tested: frozenset[int] = frozenset(),
) -> list[Line]:
    """lines() of a file, where a map name or note label keeps no source
    and the original game file decides it, read against `original()`'s
    map: read only then, once."""
    from util.source_text import source_left

    found = lines(name, document, phase, markers, variables, reading, tested)
    if not any(
        line.kind in _UNKEPT
        and not line.sources
        and line.texts[0].strip()
        and (line.kind == "label" or source_left(line.texts[0]))
        for line in found
    ):
        return found
    theirs = original()
    if not isinstance(theirs, dict):
        return found
    sourced = _unkept(document, theirs)
    return [next(sourced) if line.kind in _UNKEPT else line for line in found]


def read(
    name: str,
    document: Any,
    phase: str,
    markers: frozenset[str],
    original: Callable[[], Any],
    variables: frozenset[int] = frozenset(),
    reading: Any = None,
    tested: frozenset[int] = frozenset(),
) -> list[Line]:
    """lines() of a file as counts read it, or with a *reading* as the
    engine sends its texts: a map name or note label keeping no source of
    its own takes the original game file's (`_read`)."""
    return _read(name, document, phase, markers, original, variables, reading, tested)


def state(line: Line, notes: frozenset[str]) -> str | None:
    """Whether a line is "translated", "untranslated" or holds a refusal
    "note"; None when it is out of scope, and "unknown" for a map name or
    note label without a source that reads finished, whose scope only the
    original game file's text decides."""
    from util.source_text import holds_source, source_left

    # Notes are rare: only then do the lines' paths become pointers.
    if notes and any(_pointer(path) in notes for path in line.paths):
        return "note"
    if any(source_left(text, source) for text, source in line.sent()):
        return "untranslated"
    if any(holds_source(source) for source in line.sources):
        return "translated"
    if line.kind in _UNKEPT and any(text.strip() for text in line.texts):
        return "unknown"
    return None


def _pointer(path: tuple) -> str:
    from util.rpgmaker_qa_preflight import pointer

    return pointer(path)


def note_pointers(document: Any, original: Callable[[], Any]) -> frozenset[str]:
    """The pointers of every value holding a refusal note with a known source;
    a pointer reads a list position the same whether a path names it as a
    number or, as System.json's `_original` does, as text."""
    from .saved_refusals import find

    return frozenset(
        _pointer(path) for note in find(document, original) for path in note.paths
    )


def may_hold_notes(raw: bytes, original_blob: str | None) -> bool:
    """Whether a file's bytes can hold a refusal note an earlier run saved
    (saved_refusals). Without an `_original`, a note is a value that differs
    from the original game file's at its path: a file without a known
    original, or byte for byte its original's (the Git blob `original_blob`),
    holds none."""
    # An escaped key could spell `_original` too.
    if b'"_original"' in raw or b"\\u" in raw:
        return True
    return original_blob is not None and not _is_blob(raw, original_blob)


def _is_blob(raw: bytes, blob: str | None) -> bool:
    """Whether *raw* is byte for byte the Git blob *blob*."""
    if not isinstance(blob, str) or len(blob) not in (40, 64):
        return False
    import hashlib

    found = hashlib.new("sha1" if len(blob) == 40 else "sha256")
    found.update(b"blob %d\0" % len(raw))
    found.update(raw)
    return found.hexdigest() == blob


_UNREAD = object()


class Copy:
    """A copy of a game data file, *document*, read against the original
    game file it was translated from, once for all of the file's lines: the
    original's document, read by *original* when a line first needs it; the
    values holding a refusal note (note_pointers); and each place in the
    copy at its place in the original, each command list paired once
    (util/original_values `commands`). *differs* false says the copy holds
    no note and reads as its own original (may_hold_notes()): neither is
    then read."""

    def __init__(
        self,
        document: Any,
        original: Callable[[], Any] = lambda: None,
        *,
        differs: Callable[[], bool] = lambda: True,
    ):
        self.document = document
        self._read = original
        self._differs: Callable[[], bool] | bool = differs
        self._original: Any = _UNREAD
        self._notes: frozenset[str] | None = None
        # Whether each list on a path is a command list, and each command
        # list's pairs, by the list's identity: every line of a file asks
        # about the same few, such as all of CommonEvents.json's about its
        # list of events.
        self._lists: dict[int, bool] = {}
        self._pairs: dict[int, tuple[list, list, dict[int, int]]] = {}

    def original(self) -> Any:
        """The original game file's document, or None when unknown."""
        if self._original is _UNREAD:
            self._original = self._read() if self._different() else None
        return self._original

    def notes(self) -> frozenset[str]:
        """note_pointers() of the copy."""
        if self._notes is None:
            self._notes = (
                note_pointers(self.document, self.original)
                if self._different()
                else frozenset()
            )
        return self._notes

    def _different(self) -> bool:
        if not isinstance(self._differs, bool):
            self._differs = bool(self._differs())
        return self._differs

    def place(self, path: tuple) -> tuple:
        """*path*'s place in the original, or *path* where the original
        holds no such place."""
        theirs = self.original()
        if theirs is None:
            return tuple(path)
        from util.original_values import at

        node, found = self.document, []
        for part in path:
            other = part
            if isinstance(theirs, list) and self._listed(node):
                other = self._paired(node, theirs).get(part)
                if other is None:
                    return tuple(path)
            found.append(other)
            node, theirs = at(node, (part,)), at(theirs, (other,))
            if theirs is None:
                return tuple(path)
        return tuple(found)

    def originals(
        self, lists: Iterable[tuple[list, Any, list[int]]]
    ) -> Callable[[Any], Any]:
        """The original game file's command of each command at the given
        positions of the copy's command *lists*, each given as (commands,
        what its place in that file holds, positions): paired as place()
        pairs them, else None."""
        pairs: dict[int, tuple[Any, Any]] = {}
        for commands, theirs, positions in lists:
            if not isinstance(theirs, list):
                continue
            paired = self._paired(commands, theirs)
            for mine in positions:
                other = paired.get(mine)
                if (
                    other is not None
                    and isinstance(commands[mine], dict)
                    and isinstance(theirs[other], dict)
                ):
                    pairs[id(commands[mine])] = (commands[mine], theirs[other])

        def of(node: Any) -> Any:
            pair = pairs.get(id(node))
            return pair[1] if pair is not None and pair[0] is node else None

        return of

    def _listed(self, node: Any) -> bool:
        from util.rpgmaker_blocks import is_command_list

        if id(node) not in self._lists:
            self._lists[id(node)] = is_command_list(node)
        return self._lists[id(node)]

    def _paired(self, commands: list, theirs: list) -> dict[int, int]:
        """Each position in *commands* paired with one in *theirs*."""
        from util.original_values import commands as paired

        kept = self._pairs.get(id(commands))
        if kept is None or kept[0] is not commands or kept[1] is not theirs:
            kept = (commands, theirs, dict(paired(commands, theirs)))
            self._pairs[id(commands)] = kept
        return kept[2]


# Raise when count() or read_counts() return other counts for the same bytes
# and inputs, such as after a change to what counts as a line or as
# translated: the counts the profile keeps (translation/derived) are then read
# again. What counts as a refusal note is refusals.RULES_VERSION, and what
# reads as Japanese left engine util/source_text RULES_VERSION, which their
# section names too (`counts_section`). System.json's counts are kept under
# the drawn variables they read too (guided_inputs line_counts). Never reuse
# a value a build kept counts under: 3 was a development build's.
COUNT_VERSION = 6


def counts_section() -> str:
    """The derived store section of the counts read_counts() gives."""
    from util import source_text

    return f"lines/{COUNT_VERSION}.{refusals.RULES_VERSION}.{source_text.RULES_VERSION}"


def read_counts(
    name: str,
    raw: bytes,
    phase: str,
    markers: frozenset[str],
    original_blob: str | None = None,
    original: Callable[[], Any] = lambda: None,
    variables: frozenset[int] = frozenset(),
    tested: frozenset[int] = frozenset(),
) -> dict[str, Any] | None:
    """count() of a file's bytes, None when they hold no game data it reads;
    `original_blob` is the original game file's Git blob, when known, and
    `original` reads its document, which a file still its original's needs
    not."""
    from .files import decode_json

    try:
        return count(
            name,
            decode_json(raw),
            phase,
            markers,
            (lambda: None) if _is_blob(raw, original_blob) else original,
            look_for_notes=may_hold_notes(raw, original_blob),
            variables=variables,
            tested=tested,
        )
    except ValueError:
        return None
    except AttributeError, IndexError, KeyError, TypeError:
        # Data shaped unlike RPG Maker's, such as a comment whose parameters
        # are an object, has no lines to count.
        return None


def count(
    name: str,
    document: Any,
    phase: str,
    markers: frozenset[str],
    original: Callable[[], Any] = lambda: None,
    *,
    look_for_notes: bool = True,
    variables: frozenset[int] = frozenset(),
    tested: frozenset[int] = frozenset(),
) -> dict[str, Any]:
    """A file's line counts: lines in scope, those translated, those holding
    a refusal note and the choice help left; `otherNotes` counts refusal notes
    in a Maps & events file's values outside these lines, such as Other event
    text (a database file counts them as lines left), and `mapName`
    is a translated map display name whose source decides its scope.
    `look_for_notes` false skips looking for notes in a file that holds
    none (may_hold_notes()). System.json counts the names of the *variables*
    the game's plugins draw (util/rpgmaker_variable_names), and an event file
    leaves out the name changes of the *tested* actors (`lines`)."""
    notes = note_pointers(document, original) if look_for_notes else frozenset()
    counted: set[str] = set()
    result: dict[str, Any] = {"lines": 0, "translated": 0}
    for line in _read(
        name, document, phase, markers, original, variables, tested=tested
    ):
        if notes:
            counted.update(map(_pointer, line.paths))
        found = state(line, notes)
        if found == "unknown" and line.kind == "map name":
            result["mapName"] = line.texts[0]
            continue
        if found is None or found == "unknown":
            continue
        result["lines"] += 1
        if found == "translated":
            result["translated"] += 1
        elif found == "note":
            result["notes"] = result.get("notes", 0) + 1
        elif line.kind == "help":
            result["help"] = result.get("help", 0) + 1
    if other := len(notes - counted):
        if phase == "database":
            # The database pass translates note tags too: a note there is
            # one more line left.
            result["lines"] += other
            result["notes"] = result.get("notes", 0) + other
        else:
            result["otherNotes"] = other
    return result


class CodeLine(NamedTuple):
    """One code line of an event file (util/rpgmaker_code_text `Part`): its
    family and where it comes from in words (`label`), the paths of its
    command and of the value holding it, the text the engine sends of the
    game's own value (`source`), the text the value holds now, and whether
    it is "translated", "untranslated", "resent" (translated, yet read as
    left, so Translate sends it on every run) or holds a refusal "note"."""

    family: str
    label: str
    command: tuple
    path: tuple
    source: str
    text: str
    state: str


def code(name: str, copy: Copy, settings: dict) -> list[CodeLine]:
    """Each code line of an event file's *copy*, in file order: the parts
    Other event text's engine reads of the game's own commands by its
    *settings* (util/rpgmaker_code_text SETTINGS), each command as the
    original game file has it, else as its `_original` keeps it. A line is
    left while the engine reads the part from the file now, against the same
    sources, so the lines left are what Translate sends; a part read now
    that the game's own command doesn't give is listed too, as its own
    source. Lines Maps & events count are none of these: these count apart,
    under the task's own phase (`advanced`). A part the engine reads but
    sends to no provider, holding no source letter, is no line
    (util/rpgmaker_code_text `sends`)."""
    from util import rpgmaker_blocks as blocks
    from util import rpgmaker_code_text as code_text
    from util.original_values import at
    from util.rpgmaker_scope import event_file

    if not event_file(name) or not any(
        settings.get(family) is True for family in code_text.FAMILIES
    ):
        return []
    readable = _events(name, copy.document)
    # Two walks, as the engine makes one for each list: the game's own
    # commands read as never translated, and the file's now. A walk keeps a
    # 355's script by the command itself, so one of each reads every list.
    before = code_text.Options(settings)
    # Only a command the reader reads gives a line, and translation keeps
    # each command's code: a file or list holding none is passed by before
    # its original is read, paired or restored.
    lists = [
        (listed, commands, read)
        for listed, commands in blocks.command_lists(readable)
        if (read := code_text.read_positions(commands, before))
    ]
    if not lists:
        return []

    def noted(path: tuple) -> bool:
        # A file's notes are looked for once it gives a line: most give none.
        notes = copy.notes()
        return bool(notes) and _pointer(path) in notes

    theirs = copy.original()
    theirs = _events(name, theirs) if theirs is not None else None
    # Read as the engine reads from its source-text level 4: a value keeping
    # no source of its own takes the original file's. Only the commands read
    # ask for theirs.
    sources = code_text.Sources(
        copy.originals(
            (commands, at(theirs, listed), read) for listed, commands, read in lists
        )
    )
    now = code_text.Options(settings, sources=sources)
    found: list[CodeLine] = []
    for listed, commands, read in lists:
        # A command the reader skips stands for itself restored, whose code
        # it keeps: all a 655 reads of the commands before it.
        restored = list(commands)
        for index in read:
            restored[index] = sources.restored(commands[index])
        for index in read:
            command = commands[index]
            try:
                was = {
                    (part.family, part.path, part.label): part
                    for part in code_text.parts(restored, index, before)
                    if code_text.sends(part)
                }
                current = {
                    (part.family, part.path, part.label): part
                    for part in code_text.parts(commands, index, now)
                    if code_text.sends(part)
                }
            except (
                AttributeError,
                IndexError,
                KeyError,
                TypeError,
                ValueError,
                re.error,
            ):
                # Data shaped unlike RPG Maker's has no code lines, nor has a
                # line a pattern that does not compile reads.
                continue
            place = (*listed, index)
            for key, part in was.items():
                path = (*place, *part.path)
                text = code_text.held(command, part)
                if noted(path):
                    state = "note"
                elif key not in current:
                    state = "translated"
                elif text != code_text.held(restored[index], part):
                    state = "resent"
                else:
                    state = "untranslated"
                found.append(
                    CodeLine(
                        part.family, part.label, place, path, part.sent, text, state
                    )
                )
            for key, part in current.items():
                if key in was:
                    continue
                path = (*place, *part.path)
                state = "note" if noted(path) else "untranslated"
                found.append(
                    CodeLine(
                        part.family,
                        part.label,
                        place,
                        path,
                        part.sent,
                        part.sent,
                        state,
                    )
                )
    return found


def left(
    name: str,
    document: Any,
    phase: str,
    markers: frozenset[str],
    original: Callable[[], Any] = lambda: None,
    variables: frozenset[int] = frozenset(),
    tested: frozenset[int] = frozenset(),
) -> list[dict[str, str]]:
    """The lines still left in a file, with their location, text and why."""
    notes = note_pointers(document, original)
    rows = []
    for line in _read(
        name, document, phase, markers, original, variables, tested=tested
    ):
        found = state(line, notes)
        if found not in {"untranslated", "note"}:
            continue
        rows.append(
            {
                "location": _pointer(line.paths[0]),
                "text": "\n".join(text for text in line.texts if text),
                "source": line.shown_source(),
                "reason": "note"
                if found == "note"
                else "help"
                if line.kind == "help"
                else "untranslated",
            }
        )
    return rows
