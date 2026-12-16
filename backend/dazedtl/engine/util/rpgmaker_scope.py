"""What a Maps & events run translates in an RPG Maker MV/MZ event file.

The engine (modules/rpgmakermvmz.py) translates, and Guided's line counts
(translation/file_lines.py) count, the same game text:

- the text blocks of every event command list (util/rpgmaker_blocks):
  messages, scrolling text, choices, and the comments a plugin shows while
  Comment text is on
- the actor names, nicknames and profiles events change (:func:`changes`)
  whose codes the project's Event text sources turn on (:class:`Names`),
  but for the names of an actor whose name the game tests
  (:func:`data_tested`)
- a map's display name
- the labels a map's events show from their notes (:func:`labels`), such as
  EventLabel's ``<LB:...>``

Each is translated while it holds Japanese (util/source_text). A map's
name and its events' labels keep no `_original` as commands do, but where a
translation of a map's name or an event's <LB> name keeps letters of its
source, as a Chinese one keeps a name's kanji, the map or event keeps that
source in its own `_original`, under the field holding it (:func:`kept`), so
the translation reads translated. A note label reads against the note an
event keeps, such as an assistant's write keeps; the engine keeps none, since
a note holds other tags too. Where a map or event keeps no source, a reader
holding the game's original map gives it from there (util/original_values),
as its *original*.
"""

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

from util import rpgmaker_blocks as blocks
from util.original_values import source as differing

# Note tags whose text a plugin shows over the event, in the order the
# engine translates them.
NOTE_TAGS = (
    re.compile(r"<namePop:\s?([\w一-龠ぁ-ゔァ-ヴーａ-ｚＡ-Ｚ０-９｡-ﾟ]+)", re.DOTALL),
    re.compile(r"<LB:(.*?)\s?>.*", re.DOTALL),
    re.compile(r"<dn:\s*(.*?)>.*", re.DOTALL),
)
# EventLabel shows the event's own name over an event whose note holds <LB>.
NAME_TAG = "<LB>"
# Change Name, Change Nickname and Change Profile: each sets an actor's text
# from its second parameter.
CHANGES = {320: "name change", 324: "nickname change", 325: "profile change"}
# A name change holding these sets a name some games read as a file name.
FILE_NAME = re.compile(r"[■_]")
# A script comparing an actor's name, as a Conditional Branch's script
# condition or a Script command may: $gameActors.actor(3).name() === "...",
# either way round.
_SCRIPT_TEST = re.compile(
    r"\$gameActors\.actor\((\d+)\)\.(?:name\(\)|_name)\s*[!=]="
    r"|[!=]=\s*\$gameActors\.actor\((\d+)\)\.(?:name\(\)|_name)"
)
# What a file holding a name test holds: a Conditional Branch's actor name
# condition ([4, actor, 1, name]) or a script reading an actor's name.
_MAY_TEST = re.compile(r"\[\s*4\s*,\s*\d+\s*,\s*1\s*,\s*\"|\.name\(\)|\._name\b")


def event_file(name: str) -> bool:
    """Whether a data file by this name holds events: a map, the common
    events or the troops."""
    return bool(re.fullmatch(r"Map\d+\.json", name)) or name in {
        "CommonEvents.json",
        "Troops.json",
    }


class Names(NamedTuple):
    """Which actor texts events change a Maps & events run translates: those
    of the change *codes* (of :data:`CHANGES`) the project's Event text
    sources turn on, the assistant's call, but for the names of the
    *tested* actors (:func:`data_tested`). None by default."""

    codes: frozenset[int] = frozenset()
    tested: frozenset[int] = frozenset()

    @classmethod
    def of(cls, options: Any, tested: frozenset[int] = frozenset()) -> "Names":
        """The changes engine *options* turn on (CODE320, CODE324, CODE325),
        with the *tested* actors when they turn on name changes."""
        codes = frozenset(
            code
            for code in CHANGES
            if isinstance(options, dict) and options.get(f"CODE{code}") is True
        )
        return cls(codes, tested if 320 in codes else frozenset())

    def key(self) -> list[list[int]]:
        """These as a saved key holds them (:meth:`read`)."""
        return [sorted(self.codes), sorted(self.tested)]

    @classmethod
    def read(cls, key: Any) -> "Names":
        """The :meth:`key` *key* holds; none for anything else."""
        try:
            codes, tested = key
            return cls(
                frozenset(codes) & frozenset(CHANGES),
                frozenset(item for item in tested if type(item) is int),
            )
        except TypeError, ValueError:
            return cls()


class Change(NamedTuple):
    """An actor text an event command sets: its kind and its position in the
    command list."""

    kind: str
    index: int


def changes(commands: Any, names: Names | None = None) -> list[Change]:
    """The actor names, nicknames and profiles a command list sets that
    *names* translates (none without), in order, but for the names
    :func:`kept_name` keeps."""
    names = names if names is not None else Names()
    found = []
    for index, command in enumerate(commands if isinstance(commands, list) else ()):
        code = blocks.code(command)
        parameters = command.get("parameters") if code in names.codes else None
        if not isinstance(parameters, list) or len(parameters) < 2:
            continue
        text = parameters[1]
        if not isinstance(text, str):
            continue
        source = command.get("_original")
        if code == 320 and kept_name(
            parameters[0], source if isinstance(source, str) else text, names.tested
        ):
            continue
        found.append(Change(CHANGES[code], index))
    return found


def kept_name(actor: Any, source: str, tested: frozenset[int]) -> bool:
    """Whether a name change (320) of *actor* to a name whose source is
    *source* stays as it is: the source holds what :data:`FILE_NAME`
    matches, or the actor is one of the *tested* actors
    (:func:`data_tested`)."""
    return (type(actor) is int and actor in tested) or bool(FILE_NAME.search(source))


def tested_actors(documents: Iterable[Any]) -> frozenset[int]:
    """The actors whose names the event commands of these data files test:
    a Conditional Branch on an actor's name, or a script comparing one
    (:data:`_SCRIPT_TEST`). A game that tests an actor's name keeps state in
    it, such as a pose, an expression or an outfit, which players never
    read, so a translated name would no longer match its test."""
    found: set[int] = set()
    for document in documents:
        for _path, commands in blocks.command_lists(document):
            for command in commands:
                parameters = command.get("parameters")
                if not isinstance(parameters, list):
                    continue
                if (
                    blocks.code(command) == 111
                    and len(parameters) > 3
                    and parameters[0] == 4
                    and parameters[2] == 1
                    and type(parameters[1]) is int
                ):
                    found.add(parameters[1])
                for value in parameters:
                    if isinstance(value, str):
                        for match in _SCRIPT_TEST.finditer(value):
                            found.add(int(match.group(1) or match.group(2)))
    return frozenset(found)


# Each event file's tested actors, by its path and its stat, while it holds
# them; and each data folder's, by its event files' stats.
_FILES: dict[tuple, frozenset[int]] = {}
_FOLDERS: dict[tuple, frozenset[int]] = {}


def data_tested(data_folder: str | Path) -> frozenset[int]:
    """:func:`tested_actors` of the event files (maps, common events and
    troops) of the game whose data folder this is: kept until one of them
    changes, and each file's until it does."""
    data = Path(data_folder)
    stats = []
    for path in sorted(data.glob("*.json")):
        if not event_file(path.name):
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        stats.append((path, info.st_mtime_ns, info.st_size))
    key = (str(data), tuple(stats))
    found = _FOLDERS.get(key)
    if found is None:
        actors: set[int] = set()
        for stat in stats:
            known = _FILES.get(stat)
            if known is None:
                known = _keep(_FILES, stat, _file_tested(stat[0]), 8192)
            actors |= known
        found = _keep(_FOLDERS, key, frozenset(actors))
    return found


def game_tested(game_root: str | Path) -> frozenset[int]:
    """:func:`data_tested` for a game by its folder (rpgmaker_markers
    `game_data`); none for a game without one."""
    from util.rpgmaker_markers import game_data

    data = game_data(game_root)
    return data_tested(data) if data is not None else frozenset()


def _file_tested(path: Path) -> frozenset[int]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError, UnicodeDecodeError:
        return frozenset()
    if not _MAY_TEST.search(text):
        return frozenset()
    try:
        return tested_actors([json.loads(text)])
    except ValueError:
        return frozenset()


def _keep(cache: dict, key: tuple, value: Any, limit: int = 16) -> Any:
    if len(cache) >= limit:
        cache.clear()
    cache[key] = value
    return value


class Label(NamedTuple):
    """A label an event shows: the field holding it ("name" or "note"), its
    text as the field holds it, and the source the event keeps for it, or
    None (:func:`kept`)."""

    field: str
    text: str
    source: str | None = None


def kept(owner: Any, field: str, original: Any = None) -> str | None:
    """The source a map or event keeps for its *field* in `_original`, as
    the field held it before a translation that kept letters of it; else,
    given the map or event in the game's *original* file, its field there
    where it differs (util/original_values `source`); None without one."""
    record = owner.get("_original") if isinstance(owner, dict) else None
    value = record.get(field) if isinstance(record, dict) else None
    if isinstance(value, str):
        return value
    if isinstance(owner, dict) and isinstance(original, dict):
        return differing(owner.get(field), original.get(field))
    return None


def tag_source(
    event: Any, tag: re.Pattern[str], original: Any = None
) -> str | None:
    """The source of the label note *tag* finds in an event's note, as the
    note the event keeps has it, else as the event's *original* note has it
    where it differs; or None."""
    source = kept(event, "note")
    if source is None:
        source = original.get("note") if isinstance(original, dict) else None
        if not isinstance(source, str):
            return None
        match = tag.search(note(event))
        found = tag.search(source)
        return differing(match[1], found[1]) if match and found else None
    match = tag.search(source)
    return match[1] if match else None


def note(event: Any) -> str:
    """An event's note as text."""
    value = event.get("note") if isinstance(event, dict) else None
    return value if isinstance(value, str) else "" if value is None else str(value)


def labels(event: Any, original: Any = None) -> list[Label]:
    """The labels a map event shows: its name under <LB>, then the first
    text of each note tag, each with its source (:func:`kept`), from the
    event's *original* where it keeps none."""
    found = []
    text = note(event)
    name = event.get("name") if isinstance(event, dict) else None
    if NAME_TAG in text and isinstance(name, str) and name:
        found.append(Label("name", name, kept(event, "name", original)))
    for tag in NOTE_TAGS:
        match = tag.search(text)
        if match:
            found.append(Label("note", match[1], tag_source(event, tag, original)))
    return found
