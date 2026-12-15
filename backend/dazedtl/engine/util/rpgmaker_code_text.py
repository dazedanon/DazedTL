"""Code-read text: what the RPG Maker MV/MZ engine reads out of the event
commands a game runs as code, not shows as a message, and translates in
place, in Guided's `advanced` task (Other event text):

- a 122 that sets a selected variable to a quoted string;
- an MZ plugin command's argument (357), by the plugin registry below
  (HEADER_MAPPINGS_357, its entries on in ENABLED_PLUGINS_357) or the
  game's own handlers (CUSTOM_357), and KN_StillManager's gallery label;
- a picture's `メッセージ = ...` value (657);
- a script line one of the game's own patterns or the script patterns
  below (PATTERNS_355655, its entries on in ENABLED_PATTERNS_355655)
  captures (355/655);
- a comment one of the markers below (PATTERNS_108) or the game's own
  patterns selects (108);
- an MV plugin command one of the game's own patterns or the built-in
  handlers below (PATTERNS_356, POPUP_356) captures (356).

`parts` is the one reader of these texts. The engine's first pass sends
each part it gives and its second writes each reply over the same part
(modules/rpgmakermvmz `_searchCodes`, which keeps the writing, since a
writer replaces by content); Guided counts and lists on Lines those it
sends to the provider (`sends`, translation/file_lines); Text QA reads
the plugin registry from here; and the investigation and the engine
options read the registries and patterns from this file's source
(compatibility/event_text, util/engine_options), so they stay literals.
The engine also reads by `left_alone` which MV plugin commands it
translates, by `named` the names they show, which it translates by
itself, and by `block` the script lines a block pattern reads: these, the
engine's inline 357 handlers and its other inline 355/655 and 356
handlers send their own text, and are not parts.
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
    ("ActiveMessage:", r"<ActiveMessage:([^>]*)"),
    ("event_text", r"event_text\s*:\s*(.*)"),
    ("Menu Name", r"Menu\sName\s*:\s*(.*)>"),
    ("text_indicator", r"text_indicator\s?:\s?(.+)"),
    ("NW名前指定", r"NW名前指定\s+(.+)"),
    ("<namePop:", r"<namePop:\s*([^>]+)>"),
)

# ─── Scripts ─────────────────────────────────────────────────────────────────
# All known code-355/655 script patterns, by the key a script line holds:
# the pattern, whose last group is the text, and whether it reads a block.
# Enable entries via the engine's ENABLED_PATTERNS_355655; the GUI reads
# this dict to build the checkbox list. Of a line, the first entry on whose
# key it holds decides: a pattern that misses reads nothing, and one whose
# capture holds no letter, or text the skip setting leaves, gives way to
# the next. A block entry deciding a 355 reads its 655 lines instead
# (`block`), and reads a 655 as one line.
PATTERNS_355655 = {
    "テキスト-": (r"テキスト-(.+)", False),
    "CBR-エロステータス": (r"テキスト-(.+)", True),
    # Only the second string argument is message text; retain the other arguments.
    "$gameScreen.OriginalMessage": (
        r"\$gameScreen\.OriginalMessage\(\s*(['\"])(?:\\.|(?!\1)[^\\])*\1\s*,\s*"
        r"(['\"])((?:\\.|(?!\2)[^\\])*)\2\s*(?=,|\))",
        False,
    ),
    "=": (r'=\s?"?((?:\\.|[^"\\])*)",', False),
    "var text": (r'var\stext\d+\s=\s\"(.+)\"', False),
    "logtxt = ": (r"logtxt\s=\s'(.+)'", False),
    ".setNickname": (r'.setNickname\(\\?"(.+?)\\?"\)', False),
    "_subject=": (r'_subject=(.+?)(?=[_\\"\]])', False),
    "text =": (r"text\s*=\s*'(.+[^\\])'", False),
    "const text": (r'const\stext\s?=\s?"((?:\\.|[^"\\])*)"', False),
    "ex_a_name": (r'ex_a_name\(\d+,"(.+)"\)', False),
    "gameVariables.setValue": (r'\$gameVariables\.setValue\(\d+,\s*"([^"]*)"\)', False),
    "$gameVariables._data": (r"\$gameVariables\._data(?:\[[^\]]+\])+\s*=\s*['\"]((?:\\.|[^'\"\\])*)['\"]", False),
    "$gameMessage.show(this,": (r"'((?:\\.|[^'\\])*)'\s*\)", True),
    "$gameMessage.add": (r"\$gameMessage\.add\(.+?\)(.+)", True),
    "if (BattleManager.canEscape())": (
        r'\$gameMessage\.add\(\s*"((?:\\.|[^"\\])*)"\s*\)',
        True,
    ),
    "BattleManager._logWindow.push('addText'": (r"BattleManager._logWindow.push\('addText',\s'(.+)'\)", False),
    # Supports addText('msg'), addText("msg"), and addText(expr+'msg') where expr contains () e.g. .members()
    "BattleManager._logWindow.addText": (
        r"BattleManager\._logWindow\.addText\(\s*(?:(?:[^()]|\([^)]*\))*\+\s*)?(['\"])((?:\\.|(?!\1).)*)\1\s*\)",
        True,
    ),
    "let out": (r"let\s+out\d+\s*=\s*\(.+?\)(.+)", True),
    "moji": (r"(?:let\s+)?moji\s*\+?=\s*(['\"`])((?:\\.|(?!\1)[^\\])*)\1", True),
    "this.BLogAdd": (r'this\.BLogAdd\(.*?\\?"(.+?)\\?"\)', False),
    "Fuki_Set": (r'Fuki_Set\([\s,\d\w\W]+?"(.+?)",', False),
    "_EventSetting": (r'_EventSetting[\s,\d\w\W]+?"(.+?)";', False),
    "this.Menu_SexTxtSet(": (r'"(.+)"', True),
    "Rn_RsltTxtArr": (r'"(.+)"', True),
    "_章切り替えStart": (r'_章切り替えStart\(\s*\\?"\s?,?.+?\\?"\s?,?\s?\\?"(.+?)\\?"', False),
    "SkillLogAdd": (r'SkillLogAdd\((?:.+?\+\s*)?\\?"(?:\\\\+[A-Za-z]\[\d+\])?(.+?)\\?"', False),
    "MobNameSet": (r'MobNameSet\(\\?"(.+?)\\?"\)', False),
    "AddAddress": (r'AddAddress\(\d+,\s*\\?"(.+?)\\?"', False),
}
# A letter of a script pattern's capture, without which it is no text.
_LETTER = re.compile(r"[a-zA-Z一-龠ぁ-ゔァ-ヴーａ-ｚＡ-Ｚ０-９\uFF61-\uFF9F]")
# CBR_eroStatus splits each CBR_eroSta_change string on _ and =, reading @_,
# @= and @@ as the characters themselves; `_subject=` captures one row's
# text (the engine writes a reply back the same way).
_CBR_ESCAPE = re.compile(r"@([@_=])")

# ─── MV plugin commands ──────────────────────────────────────────────────────
# The engine's built-in MV plugin-command handlers whose text is a line of
# its own, in the order it tries them: the first whose key a command holds
# decides, and its pattern's group is the text, read with the command's
# line breaks as underscores and sent with them as spaces. A text that
# starts with a speaker (\ow[n]\c[n]) is a name instead (`named`).
PATTERNS_356 = (
    ("D_TEXT ", r"D_TEXT\s*(.+?)(?:\s+\d+)?$"),
    ("ShowInfo", r"ShowInfo\s(.*)"),
    ("PushGab", r"PushGab\s(.*)"),
    ("addLog", r"addLog\s(.*)"),
    ("DW_", r"DW_.*\s\d+\s(.+)"),
    ("CommonPopup", r"CommonPopup\sadd\stext:(.+?)(?=\s+count:|\s*$)"),
    ("AddCustomChoice", r"AddCustomChoice\s\d+\s(.+)\s\d"),
)
# LL_InfoPopupWIndowMV's popup, read the same way after them, of a command
# one of them reads too.
POPUP_356 = ("LL_InfoPopupWIndowMV", r"LL_InfoPopupWIndowMV\sshowWindow\s(.+?) .+")
# A standing picture's name: a command holding its key is a name before
# any of them reads it, named or not.
NAME_356 = ("Tachie showName", r"Tachie showName (.+)")
_SPEAKER_356 = re.compile(r"[\\]+ow\[\d+\][\\]+c\[\d+\](.+)")
# Any key a built-in handler above reads a command by.
_KEYS_356 = re.compile(
    "|".join(re.escape(key) for key, _ in (*PATTERNS_356, POPUP_356, NAME_356))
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
    "ENABLED_PATTERNS_355655",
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
    as its plugin and command, the pattern or handler, the comment marker),
    the path below the command of the value holding it, that value as it
    was read, the text sent, and for a pattern's capture its span in the
    value and, for one of the game's own patterns (`own`), how its words
    are joined (util/word_spacing)."""

    family: str
    label: str
    path: tuple
    value: Any
    sent: str
    span: tuple[int, int] | None = None
    spacing: str | None = None
    own: bool = False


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

    def comment(self, command) -> str | None:
        """The source of a comment's first row as the code-read handlers
        read it: `param`'s, else from level 4 the original file's 108. Its
        rows take none from the original file, but these handlers write a
        comment's 108 in place, one for one, and the original file pairs a
        comment's 108 even where its rows changed."""
        source = self.param(command, 0)
        if source is None and self.original_of is not None:
            source = self.recorded(command, "parameters", 0)
        return source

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
        enabled = values["ENABLED_PATTERNS_355655"]
        # The script patterns on, in the order a line tries them.
        self.patterns = tuple(
            (key, pattern, block)
            for key, (pattern, block) in PATTERNS_355655.items()
            if key in enabled
        )
        # The codes of the commands the walk reads: those of a family on.
        self.codes = frozenset(code for code in _READERS if self.on(_FAMILY[code]))
        # The text of each 355 the walk read, by the command's identity.
        self._scripts: dict[int, tuple[Any, str]] = {}
        # What each 355 the walk read starts (`_header`), by its identity.
        self._headers: dict[int, tuple[Any, str, _Header]] = {}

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

    def _skips_in(self, text, command) -> bool:
        """Whether the skip setting leaves *text*, found in parameters[0] of
        *command*, alone, read against that value's source."""
        return bool(self.values["IGNORETLTEXT"]) and not self.japanese(
            text, self.sources.command(command, 0)
        )

    def _first(self, command) -> str:
        """The text of the 355 *command* as the walk first read it."""
        kept = self._scripts.get(id(command))
        if kept is not None and kept[0] is command:
            return kept[1]
        text = command["parameters"][0]
        return text if isinstance(text, str) else ""

    def _script(self, commands, index) -> str:
        """The first line of the script the 655 at *index* continues."""
        for before in range(index - 1, -1, -1):
            command = commands[before]
            if isinstance(command, dict) and command.get("code") == 355:
                return self._first(command)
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
        if options._skips(value, options.sources.command(command, 3, name)):
            return None
        return Part(
            "CODE357", label, ("parameters", 3, name), value, plugin_text(value)
        )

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


# The centring code the engine writes in front of each row of a plugin
# command's text it found centred (modules/rpgmakermvmz _write_357).
_CENTRED_ROW = re.compile(r"^\\ac ?", re.MULTILINE)


def plugin_text(value: str) -> str:
    """A plugin command argument's text as it is sent and read: on the rows
    the game draws it on, without the \\ac centring code that starts them."""
    return _CENTRED_ROW.sub("", value).replace("\\ac ", " ").replace("\\ac", "")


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


def _captured(family, entries, text, header, options, source, spacing=True):
    """A Part of the first of *entries*, the game's own patterns, that
    captures Japanese in *text*, or None: Japanese left, read against
    *source*, the command's, so a kaomoji a reply kept from it, such as the
    ﾉ of (・ω・)ﾉ, is no text left to send again."""
    found = custom_patterns.capture(
        entries, text, header, lambda value: options.japanese(value, source)
    )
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
        True,
    )


class Block(NamedTuple):
    """The 655 lines of a script a block pattern of PATTERNS_355655 reads
    from its 355 (`key`): of each line it reads, the line's index and the
    span of its text there; and the index past the script's last 655. The
    engine sends them as the 355's and writes each reply in its own line,
    and no other reader reads any 655 of the script."""

    key: str
    lines: tuple[tuple[int, int, int], ...]
    end: int


class _Header(NamedTuple):
    # What a 355 reads: the part of its own line, or its block.
    part: Part | None
    block: Block | None


def block(commands: list, index: int, options: Options) -> Block | None:
    """The block the 355 at *index* in *commands* starts, as the walk
    first read it (parts() reads it first), or None: of a command no block
    pattern decides, a block of no line left to translate, and any other
    command."""
    command = commands[index]
    if not isinstance(command, dict) or command.get("code") != 355:
        return None
    return _header(commands, index, options).block


def _script(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    if command.get("code") == 355:
        part = _header(commands, index, options).part
    else:
        text = command["parameters"][0]
        # A line no pattern can read reads as nothing at once.
        if not options.values["CUSTOM_355655"] and not any(
            key in text for key, _pattern, _block in options.patterns
        ):
            return
        if _claimed(commands, index, options):
            return
        part = _line(command, text, options._script(commands, index), options)
    if isinstance(part, Part):
        yield part


def _header(commands, index, options) -> _Header:
    """What the 355 at *index* reads as the walk first read it, once."""
    command = commands[index]
    text = options._first(command)
    kept = options._headers.get(id(command))
    if kept is not None and kept[0] is command and kept[1] == text:
        return kept[2]
    found = _line(command, text, text, options)
    if isinstance(found, str):
        read = _Header(None, _block(commands, index, found, options))
    else:
        read = _Header(found, None)
    options._headers[id(command)] = (command, text, read)
    return read


def _line(command, text, header, options) -> Part | str | None:
    """What the script line *text* of *command*, of the script whose first
    line is *header*, reads as: the part the game's own patterns capture
    first, else the first script pattern on whose key it holds decides (see
    PATTERNS_355655), with a part, the key of a block pattern deciding a
    355, or None."""
    part = _captured(
        "CODE355655",
        options.values["CUSTOM_355655"],
        text,
        header,
        options,
        options.sources.command(command, 0),
        False,
    )
    if part is not None:
        return part
    for key, pattern, reads_block in options.patterns:
        if key not in text:
            continue
        if reads_block and command["code"] == 355:
            return key
        found = re.search(pattern, text)
        if not found:
            return None
        start, end = found.span(found.lastindex)
        captured = text[start:end]
        if not _LETTER.search(captured) or options._skips_in(captured, command):
            continue
        sent = _CBR_ESCAPE.sub(r"\1", captured) if key == "_subject=" else captured
        return Part("CODE355655", key, ("parameters", 0), text, sent, (start, end))
    return None


def _block(commands, index, key, options) -> Block | None:
    """The block the pattern of *key* reads of the 655 lines after the 355
    at *index*, or None where it reads no line left to translate."""
    pattern = PATTERNS_355655[key][0]
    lines = []
    end = index + 1
    while end < len(commands) and commands[end]["code"] == 655:
        params = commands[end]["parameters"]
        line = params[0] if params else ""
        found = re.search(pattern, line)
        if found:
            start, stop = found.span(found.lastindex)
            if not options._skips_in(line[start:stop], commands[end]):
                lines.append((end, start, stop))
        end += 1
    return Block(key, tuple(lines), end) if lines else None


def _claimed(commands, index, options) -> bool:
    """Whether a block takes the 655 at *index*: the 355 its run of 655
    lines follows starts one."""
    start = index - 1
    while start >= 0 and commands[start].get("code") == 655:
        start -= 1
    return (
        start >= 0
        and commands[start].get("code") == 355
        and _header(commands, start, options).block is not None
    )


def _comment(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    params = command.get("parameters") or []
    text = str(params[0]) if params and params[0] is not None else ""
    # The first marker it holds: a comment holding none is read by the
    # game's own patterns alone, so with none it reads as nothing at once.
    marked = next((each for each in PATTERNS_108 if each[0] in text), None)
    if marked is None and not options.values["CUSTOM_108"]:
        return
    source = options.sources.comment(command)
    if options._skips(text, source):
        return
    if text in options.values["KEEP_108"]:
        return
    part = _captured("CODE108", options.values["CUSTOM_108"], text, "", options, source)
    if part is not None:
        yield part
        return
    if marked is not None:
        marker, pattern = marked
        found = re.search(pattern, text)
        if found:
            yield Part("CODE108", marker, ("parameters", 0), text, found.group(1))


def left_alone(command, options: Options) -> bool:
    """Whether every handler of the MV plugin command *command* leaves it
    alone under *options*: the skip setting leaves its text, or KEEP_356
    names it."""
    text = command["parameters"][0]
    return (
        bool(options.values["IGNORETLTEXT"])
        and not options.japanese(text, options.sources.param(command, 0))
    ) or text in options.values["KEEP_356"]


class Name(NamedTuple):
    """A name an MV plugin command shows, which the engine translates by
    itself as a name: the handler that reads it (`label`), the text it
    writes it back into, and the name, None where the command names none."""

    label: str
    value: str
    text: str | None


def named(command) -> Name | None:
    """The name the MV plugin command *command* shows, which takes it from
    the built-in handlers (PATTERNS_356, POPUP_356), or None: Tachie's
    (NAME_356), else a speaker the text the first handler reads starts
    with. It is read after `left_alone` and the game's own patterns."""
    raw = command["parameters"][0]
    key, pattern = NAME_356
    if key in raw:
        names = re.findall(pattern, raw)
        return Name(key, raw, names[0] if names else None)
    row = _row(raw)
    speaker = _SPEAKER_356.search(row[2].group(1)) if row else None
    if speaker is None:
        return None
    return Name(row[0], row[1], speaker.group(1))


def _row(raw):
    """Of an MV plugin command's text *raw*, the first built-in handler of
    PATTERNS_356 whose key it holds, the text it reads, the command's line
    breaks as underscores, and its pattern's match there; None where none
    is held or its pattern misses."""
    for key, pattern in PATTERNS_356:
        if key in raw:
            text = raw.replace("\n", "_")
            found = re.search(pattern, text)
            return (key, text, found) if found else None
    return None


def _command(commands, index, options) -> Iterator[Part]:
    command = commands[index]
    raw = command["parameters"][0]
    own = options.values["CUSTOM_356"]
    # A command no handler reads reads as nothing at once.
    if not own and not _KEYS_356.search(raw.replace("\n", "_")):
        return
    if left_alone(command, options):
        return
    part = _captured("CODE356", own, raw, "", options, options.sources.param(command, 0))
    if part is not None:
        yield part
        return
    if named(command) is not None:
        return
    row = _row(raw)
    if row is not None:
        key, text, found = row
        yield _handled(key, text, found)
    text = raw.replace("\n", "_")
    key, pattern = POPUP_356
    if key in text and (found := re.search(pattern, text)):
        yield _handled(key, text, found)


def _handled(key, text, found) -> Part:
    # A built-in handler's text, read and sent as _spaced says.
    return Part("CODE356", key, ("parameters", 0), text, _spaced(found.group(1)), found.span(1))


def _spaced(text):
    """A built-in 356 handler's text as it is sent and read: its
    underscores, which stand for spaces in a plugin command's text, as
    spaces."""
    return text.replace("_", " ")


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
    have replaced it: the same piece of the value, else the whole value,
    a built-in 356 handler's read as it is sent (_spaced)."""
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
        return plugin_text(value)
    if part.span is not None:
        start, end = part.span
        before, after = part.value[:start], part.value[end:]
        if (
            value.startswith(before)
            and value.endswith(after)
            and len(value) >= len(before) + len(after)
        ):
            value = value[len(before) : len(value) - len(after)]
        return _spaced(value) if part.family == "CODE356" and not part.own else value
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
