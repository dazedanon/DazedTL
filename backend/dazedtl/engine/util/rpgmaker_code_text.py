"""Code-read text: what the RPG Maker MV/MZ engine reads out of the event
commands a game runs as code, not shows as a message, and translates in
place, in Guided's `advanced` task (Other event text):

- a 122 that sets a selected variable to a quoted string;
- an MZ plugin command's argument (357), by the plugin registry below
  (HEADER_MAPPINGS_357, its entries on in ENABLED_PLUGINS_357) or the
  game's own handlers (CUSTOM_357), and KN_StillManager's gallery label;
- a picture's `メッセージ = ...` value (657);
- a script line one of the game's own patterns captures (355/655);
- a comment one of the markers below (PATTERNS_108) or the game's own
  patterns selects (108);
- an MV plugin command one of the game's own patterns captures (356).

`parts` is the one reader of these texts. The engine's first pass sends
each part it gives and its second writes each reply over the same part
(modules/rpgmakermvmz `_searchCodes`, which keeps the writing, since a
writer replaces by content); Guided counts and lists on Lines those it
sends to the provider (`sends`, translation/file_lines); Text QA reads the plugin registry from here; and
the investigation reads HEADER_MAPPINGS_357 and PATTERNS_108 from this
file's source (compatibility/event_text), so both stay literals. The
engine's built-in 355/655 and 356 handlers and its inline 357 handlers
read their own text and are not parts.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from util import custom_patterns, rpgmaker_blocks
from util import rpgmaker_script_strings as script_strings
from util.id_ranges import id_in_ranges
from util.languages import sendable, source_pattern
from util.original_values import at, source as differing
from util.source_text import source_left

# ─── Plugin Manager ──────────────────────────────────────────────────────────
# All known code-357 headerMapping entries. Enable entries via the engine's
# ENABLED_PLUGINS_357. The GUI reads this dict to build the checkbox list.
HEADER_MAPPINGS_357 = {
    "LL_InfoPopupWIndow": (["messageText"], None),
    "QuestSystem": (["DetailNote"], None),
    "BalloonInBattle": (["text"], None),
    "MNKR_CommonPopupCoreMZ": (["text"], None),
    "DestinationWindow": (["destination"], None),
    "_TMLogWindowMZ": (["text"], None),
    "TorigoyaMZ_NotifyMessage": (["message"], None),
    "SoR_GabWindow": (["arg1"], None),
    "DarkPlasma_CharacterText": (["text"], None),
    "DTextPicture": (["text"], None),
    "MM_UltimateTextAnimation": (["text"], None),
    "TextButtonPicture": (["text"], None),
    "TextPlacer": (["text"], None),
    "TextPicture": (["text"], None),
    "TRP_SkitMZ": (["name"], None),
    "LogMessage": (["text"], None),
    "LogWindow": (["text"], None),
    "BattleLogOutput": (["message"], None),
    "TorigoyaMZ_NotifyMessage_CommandMessage": (["message"], None),
    "NUUN_SaveScreen": (["AnyName"], None),
    "build/ARPG_Core": (["Text", "SkillByName"], None),
    "EventLabel": (["text"], None),
    "KN_MapBattle": (["enemyName"], None),
    "KN_Shop": (["goodsType"], None),
    "KN_StillManager": (["label"], None),  # OPEN_GALLERY category label in parameters[3]
    "Mano_CurrencyUnit": (["unit"], None),
    "SceneGlossary": (["category"], None),
}

# The comment markers the 108 pass reads, in the order it tries them: the
# first a comment holds decides, and its pattern's first group is the text.
PATTERNS_108 = (
    ("info:", r"info:([^,]+)"),
    ("ActiveMessage:", r"<ActiveMessage:(.*)>?"),
    ("event_text", r"event_text\s*:\s*(.*)"),
    ("Menu Name", r"Menu\sName\s*:\s*(.*)>"),
    ("text_indicator", r"text_indicator\s?:\s?(.+)"),
    ("NW名前指定", r"NW名前指定\s+(.+)"),
    ("<namePop:", r"<namePop:\s*([^>]+)>"),
)

# The engine options parts are read by, as modules/rpgmakermvmz names them.
SETTINGS = (
    "CODE122",
    "CODE122_VAR_RANGES",
    "CODE122_VAR_MIN",
    "CODE122_VAR_MAX",
    "CODE357",
    "ENABLED_PLUGINS_357",
    "CUSTOM_357",
    "CODE657",
    "CODE355655",
    "CUSTOM_355655",
    "CODE108",
    "KEEP_108",
    "CUSTOM_108",
    "CODE356",
    "KEEP_356",
    "CUSTOM_356",
    "IGNORETLTEXT",
)
# The families, each by the option that turns it on.
FAMILIES = ("CODE122", "CODE357", "CODE657", "CODE355655", "CODE108", "CODE356")

# A 657's one key players read; the others name pages, events and icons.
PICTURE_KEY = "メッセージ"
_PICTURE_PAIR = re.compile(r"^'?([^=]+?)\s*=\s*(.*?)'?$", re.DOTALL)
# KN_StillManager's OPEN_GALLERY command names its gallery in parameters[2];
# its other commands keep an internal label there.
_GALLERY = "KN_StillManager"
# A 122's quoted value: at least two quotes, and something inside them.
_QUOTE = re.compile(r"([\'\"\`])")
_QUOTED = re.compile(r"[\'\"\`](.*)[\'\"\`]")


class Part(NamedTuple):
    """One text the engine reads of a command and sends as one line: its
    family (the option that turns it on, such as CODE122), where it comes
    from in words (`label`: the variable, the plugin, a game's own handler
    as its plugin and command, the pattern, the comment marker), the path
    below the command of the value holding it, that value as it was read,
    the text sent, and for a pattern's capture its span in the value and
    how its words are joined (util/word_spacing)."""

    family: str
    label: str
    path: tuple
    value: Any
    sent: str
    span: tuple[int, int] | None = None
    spacing: str | None = None


def left(text, source=None) -> bool:
    """Whether *text* still holds source text to translate, read against
    *source*, the text it was translated from, where known: the engine's
    rule from its source-text level 3 (modules/rpgmakermvmz
    `_has_japanese_text`, util/source_text)."""
    return text is not None and bool(source_left(str(text), source))


class Sources:
    """Where an event command's values keep the source they were
    translated from: its `_original`, a scalar for one text or a tree by
    path, else from the engine's source-text level 4 the game's original
    file's command, which *original_of* gives for a list or dict of the
    open file. Without *original_of*, below level 4, a value inside a
    parameter reads with no source."""

    __slots__ = ("original_of",)

    def __init__(self, original_of: Callable[[Any], Any] | None = None):
        self.original_of = original_of

    def recorded(self, node, *path) -> str | None:
        """The original file's value at *path* below *node* where it
        differs from the node's (util/original_values `source`), or None."""
        original = self.original_of(node) if self.original_of else None
        if original is None:
            return None
        return differing(at(node, path), at(original, path))

    def param(self, command, index: int) -> str | None:
        """The source of parameters[index]: the scalar `_original`, the
        tree's, else the original file's, or None. A message's or comment's
        rows keep their own source, and their count may change with
        translation, so they take none from the original file."""
        original = command.get("_original")
        if isinstance(original, str) and original.strip():
            return original
        params = original.get("parameters") if isinstance(original, dict) else None
        if isinstance(params, dict) and index < len(command.get("parameters") or []):
            slot = params.get(str(index))
            if isinstance(slot, str):
                return slot
        if command.get("code") in rpgmaker_blocks.ROW_CODES:
            return None
        return self.recorded(command, "parameters", index)

    def command(self, command, index: int, *path) -> str | None:
        """The source of the value at *path* in parameters[index], by path
        in the tree, else the original file's. A string a reader finds
        inside that value, such as a script's quoted text, reads against
        the whole value's source. None below level 4."""
        if self.original_of is None:
            return None
        if not path:
            return self.param(command, index)
        tree = command.get("_original")
        slot = tree.get("parameters") if isinstance(tree, dict) else None
        for part in (index, *path):
            slot = slot.get(str(part)) if isinstance(slot, dict) else None
        if isinstance(slot, str):
            return slot
        return self.recorded(command, "parameters", index, *path)

    def variable(self, command) -> str | None:
        """A 122's quoted value as the game keeps it in `_original`, else
        the original file's where it differs, or None."""
        original = command.get("_original")
        if isinstance(original, str) and original.strip():
            return original
        theirs = self.original_of(command) if self.original_of else None
        if theirs is None:
            return None
        return differing(quoted(command), quoted(theirs))

    def restored(self, command):
        """*command* as the game had it before translation: the original
        file's command, else the command with each value its `_original`
        keeps put back (a 122's quoted value, another code's text, a tree's
        by path), else the command itself."""
        theirs = self.original_of(command) if self.original_of else None
        if theirs is not None:
            return theirs
        kept = command.get("_original") if isinstance(command, dict) else None
        params = command.get("parameters") if isinstance(command, dict) else None
        if kept is None or not isinstance(params, list):
            return command
        restored = {key: value for key, value in command.items() if key != "_original"}
        restored["parameters"] = params = copy.deepcopy(params)
        if isinstance(kept, str):
            if command.get("code") == 122:
                if len(params) > 4:
                    params[4] = f'"{kept}"'
            elif command.get("code") != 357 and params:
                params[0] = kept
            return restored
        tree = kept.get("parameters") if isinstance(kept, dict) else None

        def put(node, slots):
            for key, value in slots.items():
                place = int(key) if isinstance(node, list) and key.isdigit() else key
                try:
                    if isinstance(value, dict):
                        put(node[place], value)
                    elif isinstance(value, str):
                        node[place] = value
                except IndexError, KeyError, TypeError:
                    continue

        if isinstance(tree, dict):
            put(params, tree)
        return restored


def quoted(command) -> str | None:
    """A 122's quoted value as its operand holds it now, or None."""
    params = command.get("parameters") or []
    if len(params) <= 4 or not isinstance(params[4], str):
        return None
    found = re.search(r"['\"`](.*)['\"`]", params[4])
    if found and found.group(1).strip():
        return found.group(1)
    return None


def _variable_text(command) -> str | None:
    """A 122's quoted value as the engine translates it: its `_original`,
    else the operand's, which needs two quotes."""
    original = command.get("_original")
    if isinstance(original, str) and original.strip():
        return original
    params = command.get("parameters") or []
    if len(params) <= 4:
        return None
    operand = params[4]
    if not isinstance(operand, str):
        return None
    if len(_QUOTE.findall(operand)) >= 2:
        found = _QUOTED.search(operand)
        if found and found.group(1).strip():
            return found.group(1)
    return None


class Options:
    """What one walk of a command list reads its parts by: the engine
    options of SETTINGS (*values*, by name), *japanese*(text, source=None),
    whether text holds source text left to translate (`left` by default),
    and the commands' *sources*. A 655 line reads the script its 355
    starts as the walk first read that 355, before a second pass wrote it,
    so make one for each walk, read in play order."""

    def __init__(
        self,
        values: dict,
        japanese: Callable[..., bool] = left,
        sources: Sources | None = None,
    ):
        self.values = {name: values[name] for name in SETTINGS}
        self.japanese = japanese
        self.sources = sources if sources is not None else Sources()
        enabled = values["ENABLED_PLUGINS_357"]
        self.plugins = {
            key: value for key, value in HEADER_MAPPINGS_357.items() if key in enabled
        }
        # The codes of the commands the walk reads: those of a family on.
        self.codes = frozenset(code for code in _READERS if self.on(_FAMILY[code]))
        # The text of each 355 the walk read, by the command's identity.
        self._scripts: dict[int, tuple[Any, str]] = {}

    def on(self, family: str) -> bool:
        return self.values[family] is True

    def _needs(self, current, source) -> bool:
        """Whether a value is translated under the skip setting."""
        if current is None or not str(current).strip():
            return False
        return not self.values["IGNORETLTEXT"] or self.japanese(current, source)

    def _skips(self, text, source) -> bool:
        """Whether the skip setting leaves *text* alone."""
        return bool(self.values["IGNORETLTEXT"]) and not self.japanese(text, source)

    def _script(self, commands, index) -> str:
        """The first line of the script the 655 at *index* continues."""
        for before in range(index - 1, -1, -1):
            command = commands[before]
            if isinstance(command, dict) and command.get("code") == 355:
                kept = self._scripts.get(id(command))
                if kept is not None and kept[0] is command:
                    return kept[1]
                text = command["parameters"][0]
                return text if isinstance(text, str) else ""
        return ""


def reads(command: Any, options: Options) -> bool:
    """Whether parts() reads *command* under *options*: one of a family
    they turn on. Of any other command parts() reads nothing, and a 655
    looks back only for a 355, which it reads too."""
    code = command.get("code") if isinstance(command, dict) else None
    return code in options.codes


def read_positions(commands: list, options: Options) -> list[int]:
    """The positions in *commands*, an event command list, of the commands
    parts() reads under *options* (`reads`), but for one whose code no
    reader can be looked up by, such as a list, which parts() fails on."""
    codes = options.codes
    try:
        return [
            index
            for index, command in enumerate(commands)
            if isinstance(command, dict) and command.get("code") in codes
        ]
    except TypeError:
        found = []
        for index, command in enumerate(commands):
            try:
                if reads(command, options):
                    found.append(index)
            except TypeError:
                continue
        return found


def parts(commands: list, index: int, options: Options) -> Iterator[Part]:
    """The parts of the command at *index* in *commands*, an event command
    list, in the order the engine sends them, read as each is reached: the
    engine's second pass writes each reply before the next part is read,
    as the handlers it replaces did."""
    command = commands[index]
    if not reads(command, options):
        return iter(())
    code = command["code"]
    if code == 355:
        # The engine reads a script's first line before writing it.
        text = command["parameters"][0]
        options._scripts[id(command)] = (command, text if isinstance(text, str) else "")
    return _READERS[code](commands, index, options)


def _variable(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    params = command["parameters"]
    # Only explicitly selected variables; without a range string the
    # former maximum-exclusive minimum/maximum pair selects them.
    variable = params[0]
    ranges = options.values["CODE122_VAR_RANGES"]
    if ranges.strip():
        selected = id_in_ranges(variable, ranges)
    else:
        selected = variable in range(
            options.values["CODE122_VAR_MIN"], options.values["CODE122_VAR_MAX"]
        )
    if not selected:
        return
    operand = params[4]
    if not isinstance(operand, str):
        return
    # Game variables, files and indexes are values, not text.
    if "gameV" in operand or "_" in operand or '"[' in operand or "＠" in operand:
        return
    text = _variable_text(command)
    if text is None or not text.strip():
        return
    if not options._needs(quoted(command), options.sources.variable(command)):
        return
    sent = script_strings.BREAK.sub(" ", text)
    if sent != "":
        yield Part("CODE122", f"Variable {variable}", ("parameters", 4), text, sent)


def _plugin(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    header = command["parameters"][0]
    done: set = set()

    def argument(name, label):
        arguments = command["parameters"][3]
        if name not in arguments:
            return None
        value = arguments[name]
        centred = "\\ac" in value
        if options._skips(value, options.sources.command(command, 3, name)):
            return None
        sent = value.replace("\n", " ")
        if centred:
            sent = sent.replace("\\ac ", " ").replace("\\ac", "")
        return Part("CODE357", label, ("parameters", 3, name), value, sent)

    # Plugin names overlap (TextPicture is in DTextPicture): each argument
    # is read once, by the first entry whose name the header holds.
    for key, (names, _font) in options.plugins.items():
        if key in header:
            for name in names:
                if name in done:
                    continue
                if (part := argument(name, key)) is not None:
                    yield part
                done.add(name)
    # The game's own handlers name exact commands and their plain-text
    # arguments; only Japanese text is read.
    params = command["parameters"]
    for entry in options.values["CUSTOM_357"]:
        if (
            params[:2] != [entry["plugin"], entry["command"]]
            or len(params) < 4
            or not isinstance(params[3], dict)
        ):
            continue
        for name in entry["args"]:
            value = params[3].get(name)
            if (
                name not in done
                and isinstance(value, str)
                and options.japanese(value, options.sources.command(command, 3, name))
                and not custom_patterns.structured(value)
            ):
                label = f"{entry['plugin']} {entry['command']}"
                if (part := argument(name, label)) is not None:
                    yield part
                done.add(name)
    params = command["parameters"]
    if (
        header == _GALLERY
        and _GALLERY in options.values["ENABLED_PLUGINS_357"]
        and len(params) > 2
        and params[1] == "OPEN_GALLERY"
    ):
        label = params[2]
        if (
            isinstance(label, str)
            and label.strip()
            and not options._skips(label, options.sources.command(command, 2))
        ):
            yield Part("CODE357", _GALLERY, ("parameters", 2), label, label)


def _picture(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    text = command["parameters"][0]
    if not isinstance(text, str) or "_" in text:
        return
    pair = _PICTURE_PAIR.match(text)
    if not pair:
        return
    key = pair.group(1).strip()
    value = re.sub(r"^'(.*)'$", r"\1", pair.group(2).strip())
    if key != PICTURE_KEY:
        return
    if options._skips(value, options.sources.command(command, 0)):
        return
    if not value.strip():
        return
    yield Part(
        "CODE657", "Picture text", ("parameters", 0), text, re.sub(r"\n", " ", value)
    )


def _captured(family, entries, text, header, options, spacing=True):
    """A Part of the first of *entries*, the game's own patterns, that
    captures Japanese in *text*, or None."""
    found = custom_patterns.capture(entries, text, header, options.japanese)
    if not found:
        return None
    entry, start, end = found
    return Part(
        family,
        entry["name"],
        ("parameters", 0),
        text,
        text[start:end],
        (start, end),
        entry["spacing"] if spacing else None,
    )


def _script(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    text = command["parameters"][0]
    header = (
        options._scripts[id(command)][1]
        if command.get("code") == 355
        else options._script(commands, index)
    )
    part = _captured(
        "CODE355655", options.values["CUSTOM_355655"], text, header, options, False
    )
    if part is not None:
        yield part


def _comment(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    params = command.get("parameters") or []
    text = str(params[0]) if params and params[0] is not None else ""
    # The first marker it holds: a comment holding none is read by the
    # game's own patterns alone, so with none it reads as nothing at once.
    marked = next((each for each in PATTERNS_108 if each[0] in text), None)
    if marked is None and not options.values["CUSTOM_108"]:
        return
    if options._skips(text, options.sources.param(command, 0)):
        return
    if text in options.values["KEEP_108"]:
        return
    part = _captured("CODE108", options.values["CUSTOM_108"], text, "", options)
    if part is not None:
        yield part
        return
    if marked is not None:
        marker, pattern = marked
        found = re.search(pattern, text)
        if found:
            yield Part("CODE108", marker, ("parameters", 0), text, found.group(1))


def _command(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    text = command["parameters"][0]
    # Only the game's own patterns read a plugin command: with none, it
    # reads as nothing at once.
    if not options.values["CUSTOM_356"]:
        return
    if (
        options._skips(text, options.sources.param(command, 0))
        or text in options.values["KEEP_356"]
    ):
        return
    part = _captured("CODE356", options.values["CUSTOM_356"], text, "", options)
    if part is not None:
        yield part


_READERS = {
    122: _variable,
    357: _plugin,
    657: _picture,
    355: _script,
    655: _script,
    108: _comment,
    356: _command,
}
_FAMILY = {
    122: "CODE122",
    357: "CODE357",
    657: "CODE657",
    355: "CODE355655",
    655: "CODE355655",
    108: "CODE108",
    356: "CODE356",
}


def held(command, part: Part) -> str:
    """The text at *part*'s place in *command* as the command holds it now,
    where *part* was read from the command's source and a translation may
    have replaced it: the same piece of the value, else the whole value."""
    value = at(command, part.path)
    if part.family == "CODE122":
        return quoted(command) or (value if isinstance(value, str) else "")
    if not isinstance(value, str):
        return "" if value is None else str(value)
    if part.family == "CODE657":
        pair = _PICTURE_PAIR.match(value)
        if pair and pair.group(1).strip() == PICTURE_KEY:
            value = re.sub(r"^'(.*)'$", r"\1", pair.group(2).strip())
        return value.replace("\n", " ")
    if part.family == "CODE357":
        return value.replace("\n", " ").replace("\\ac ", " ").replace("\\ac", "")
    if part.span is not None:
        start, end = part.span
        before, after = part.value[:start], part.value[end:]
        if (
            value.startswith(before)
            and value.endswith(after)
            and len(value) >= len(before) + len(after)
        ):
            return value[len(before) : len(value) - len(after)]
        return value
    if part.family == "CODE108":
        pattern = dict(PATTERNS_108).get(part.label)
        found = re.search(pattern, value) if pattern else None
        if found:
            return found.group(1)
    return value


def sends(part: Part) -> bool:
    """Whether the engine's translate call sends *part* to the provider
    (util/languages `sendable`, by the pattern modules/rpgmakermvmz
    translates by, LANGREGEX): a part holding no source letter, such as a
    108 marker's reply written in after it, goes back unsent, so it is no
    line to translate."""
    return sendable(part.sent, source_pattern("mvmz"))
