"""The game's Japanese text, found by the tool itself, so what the assistant
extracts can be checked against everything the game holds.

Readers know file formats, never content. Each string the game holds becomes
an entry with its file, exact location, a kind from a fixed vocabulary and a
field: the location with every index and data-named key wildcarded, which is
what scope rules match, so no rule can single out one map, event or scene.
Coverage compares Japanese runs, so an extractor may split lines, join them
with separators or mask control codes without losing track of a line. Lines
holding Japanese punctuation but no letters are listed apart (unsent): a
translation writes them in its own form without a request.
"""

from __future__ import annotations

import json
import re
import struct
import uuid
import zlib
from collections import Counter
from functools import cache, lru_cache
from itertools import pairwise
from pathlib import PurePosixPath

from dazedtl.languages import (
    ENGLISH_RUN,
    JAPANESE,
    LATIN_LETTERS,
    MARKUP,
    source_pattern,
)

# Raised whenever the census counts text it did not before, so a saved
# census reads out of date and is counted again (operations.census_stale).
# 2: comment lines a game's plugins show players, such as choice help.
# 3: only the plugins the game loads, without DazedTL's own Set up files, and
#    the comment markers a plugin's settings list set aside.
# 4: lines of Japanese punctuation without letters, listed apart (unsent).
# 5: the variable names a game's plugins draw, as players read them.
# 6: the name changes of an actor whose name the game tests, set aside.
VERSION = 6

_RUN = re.compile(source_pattern("census_run", JAPANESE))
_WORD = re.compile(source_pattern("census_word", JAPANESE))
_ENGLISH_RUN = re.compile(ENGLISH_RUN)
_LATIN = re.compile(f"[{LATIN_LETTERS}]")
_CODES = re.compile(MARKUP)
# A punctuation mark of a census run: not the ideographic space, which only
# pads, nor a full-width letter or digit.
_MARK = re.compile(r"[^\u3000\uff10-\uff19\uff21-\uff3a\uff41-\uff5a]")


def runs(text, language=JAPANESE):
    """Maximal runs of text in the source *language*: of Japanese characters
    that hold at least one kana or kanji, or of an English sentence's
    letters, digits, spaces and punctuation outside markup that hold a
    letter."""
    if not isinstance(text, str):
        return []
    if language != JAPANESE:
        return [
            match
            for match in _ENGLISH_RUN.findall(_CODES.sub("\n", text))
            if _LATIN.search(match)
        ]
    return [match for match in _RUN.findall(text) if _WORD.search(match)]


def marks(text, language=JAPANESE):
    """Runs of Japanese punctuation, such as 「……」 or ！？, on the lines of
    *text* that hold no Japanese word, each a census run with a mark
    (_MARK). Such a line is never sent: a translation writes it in its own
    form (util/target_text unsent_text). A line counts alone, so a unit
    that joins it to a message's other lines still holds it."""
    if language != JAPANESE or not isinstance(text, str):
        return []
    return [
        match
        for line in text.split("\n")
        if not runs(line)
        for match in _RUN.findall(line)
        if _MARK.search(match)
    ]


def counted_language(census):
    """The source language a saved census counted text in."""
    return census.get("language", JAPANESE)


# What the census reads directly, opens itself, decodes with WolfDawn, or
# needs the assistant's decoded dump for.
TEXT = {
    ".json", ".js", ".ks", ".tjs", ".rpy", ".html", ".htm", ".txt", ".csv",
    ".tsv", ".ini", ".xml", ".cfg", ".yaml", ".yml", ".asset", ".prefab",
    ".unity", ".rxdata", ".rvdata", ".rvdata2", ".yst",
}  # fmt: skip
OPENED = {".rgssad", ".rgss2a", ".rgss3a", ".asar", ".xp3"}
WOLF = {".mps", ".dat", ".project"}
WOLF_TEXT = {"basicdata", "mapdata", "data"}
# A Wolf Pro game may rename its archives to another of these extensions, and
# one with its own archive key keeps it beside them in a file by one of these
# names, as WolfDawn's wolf-archive crate lists them (ARCHIVE_EXTENSIONS and
# PRO_KEY_FILE_NAMES); util/wolfdawn holds the engine's copy.
WOLF_ARCHIVES = {
    ".wolf", ".data", ".pak", ".bin", ".assets", ".content", ".res", ".resource",
}  # fmt: skip
WOLF_KEYS = {"game", "list", "data2", "gamefile", "basicdata2"}
NEEDS_DUMP = {
    ".ybn", ".pck", ".utoc", ".ucas", ".assets", ".bundle", ".unity3d",
    ".dts", ".nsa", ".sar", ".dxa", ".pfs",
}  # fmt: skip
# Archives whose index the census reads: only those holding scripts or text
# need a decoded dump, so pictures, music and voices are never decoded.
INDEXED = {".ypf"}
NEEDS_DUMP_NAMES = {"data.win", "game.unx", "globalgamemanagers", "scene.pck"}
SKIPPED_DIRS = {".git", ".dazedtl", "save", "saves", "locales", "swiftshader"}
# Mod loaders and runtimes installed beside a game hold their own text, such
# as an AutoTranslator cache, never the game's.
TOOL_DIRS = {"bepinex", "melonloader", "monobleedingedge"}
# Files that hold no game text by their type: pictures, sound, video, fonts,
# programs and libraries, RPG Maker's encrypted pictures and sound, Unity's
# streamed textures and audio, and Effekseer effects. Any other file the
# census neither reads nor knows to need a dump is listed as unknown
# (`unknown`), since a game's own container, such as a Unity game's .aba,
# may hold its text.
NO_TEXT = {
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tga", ".dds", ".ktx",
    ".ktx2", ".psd", ".ico", ".icns", ".svg", ".cur", ".ani",
    ".ogg", ".wav", ".mp3", ".m4a", ".aac", ".flac", ".opus", ".wma", ".mid",
    ".midi", ".wem", ".bnk", ".acb", ".awb", ".fsb", ".bank",
    ".mp4", ".webm", ".ogv", ".avi", ".wmv", ".mkv", ".mov", ".mpg", ".mpeg",
    ".usm", ".bik", ".bk2",
    ".ttf", ".otf", ".ttc", ".woff", ".woff2", ".fnt", ".fon",
    ".exe", ".dll", ".so", ".dylib", ".pdb", ".mdb", ".node", ".wasm", ".lib",
    ".rpgmvp", ".rpgmvo", ".rpgmvm", ".png_", ".ogg_", ".m4a_",
    ".ress", ".resource", ".efk", ".efkefc", ".efkmat", ".efkmodel",
    ".log", ".lnk", ".url", ".css", ".sig", ".manifest",
}  # fmt: skip


def _beside_game(path):
    """Whether *path* lies in a folder the census never reads: saves, Git,
    DazedTL's own, browser runtimes' and mod loaders' (SKIPPED_DIRS,
    TOOL_DIRS) and Unity's burst debug information."""
    return any(
        part in SKIPPED_DIRS
        or part in TOOL_DIRS
        or part.endswith("_burstdebuginformation_donotship")
        for part in (part.casefold() for part in path.parts[:-1])
    )


def unknown(name):
    """Whether *name*, a game file the census neither reads nor hands to a
    dump (candidate None), is of a type it doesn't know, so it may hold
    text no count sees (NO_TEXT)."""
    path = PurePosixPath(name)
    return not _beside_game(path) and path.suffix.casefold() not in NO_TEXT


def candidate(name, head=None):
    """How the census treats a game file: 'read', 'open', 'index', 'wolf',
    'dump' or None. head(name, size) -> the file's first bytes tells a
    renamed Wolf archive from another engine's file of the same name."""
    path = PurePosixPath(name)
    folders = [part.casefold() for part in path.parts[:-1]]
    if _beside_game(path):
        return None
    suffix = path.suffix.casefold()
    if suffix in TEXT:
        return "read"
    if suffix in OPENED:
        return "open"
    if suffix in INDEXED:
        return "index"
    # Wolf keeps text in BasicData and MapData, or one Data archive; the
    # others hold pictures and sound, often gigabytes of them. An archive a
    # Wolf Pro game renamed starts with the DX archive magic.
    if suffix == ".wolf":
        return "wolf" if path.stem.casefold() in WOLF_TEXT else None
    if (
        suffix in WOLF_ARCHIVES
        and path.stem.casefold() in WOLF_TEXT
        and head is not None
        and head(name, 2) == b"DX"
    ):
        return "wolf"
    if suffix in WOLF and "data" in folders:
        return "wolf"
    if path.name.casefold() in NEEDS_DUMP_NAMES or suffix in NEEDS_DUMP:
        return "dump"
    # Unreal keeps its archives under Paks; NW.js and Electron ship Chromium's
    # own .pak resources, whose Japanese is the browser's, not the game's.
    if suffix == ".pak" and "paks" in folders:
        return "dump"
    return None


def decode_text(data):
    """Text in the encodings games use; None when it is not text."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\0" in data[:4096]:
        return None
    for encoding in ("utf-8", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


# --- Structure of JSON-like trees ---------------------------------------------

_DATABASE = {
    "Actors", "Armors", "Classes", "Enemies", "Items", "Skills", "States",
    "Weapons", "Animations", "Tilesets",
}  # fmt: skip


def rpgmaker_kind(name, prefix):
    """The kind of an RPG Maker data file: prefix 'rpgmaker' for MV/MZ JSON,
    'rgss' for XP, VX and Ace data."""
    stem = PurePosixPath(name).stem
    if re.fullmatch(r"Map\d+", stem):
        return prefix + ":map"
    named = {
        "MapInfos": "map_infos",
        "CommonEvents": "common_events",
        "Troops": "troops",
        "System": "system",
        "Scripts": "scripts",
    }
    if stem in named:
        return prefix + ":" + named[stem]
    if stem in _DATABASE:
        return prefix + ":database:" + stem
    return None


# The field segment of a comment line players read (see shown_comments).
HELP_SEGMENT = "*[code=408:help]"


def _segment(value, shown=frozenset()):
    """'*' for a list element; event commands keep their code, and plugin
    commands their plugin or keyword, which are identifiers. A comment line
    players read (see shown_comments) is HELP_SEGMENT."""
    from util import rpgmaker_blocks as blocks

    if isinstance(value, dict):
        code, parameters = blocks.code(value), value.get("parameters")
        if code is not None and isinstance(parameters, list):
            if code == 357 and parameters:
                return f"*[code=357:{parameters[0]}]"
            if code == 356 and parameters and isinstance(parameters[0], str):
                return f"*[code=356:{parameters[0].split(' ', 1)[0]}]"
            if code == 408 and id(value) in shown:
                return HELP_SEGMENT
            return f"*[code={code}]"
    return "*"


def shown_comments(document, markers):
    """The comment lines (408) of an MV/MZ data file that players read: those
    of a comment under a marker the game's plugins show, such as
    MPP_ChoiceEX's choice help, as util/rpgmaker_blocks reads its blocks.
    Their identities, which walk gives a field of their own."""
    from util import rpgmaker_blocks as blocks

    shown = set()
    for _path, commands in blocks.command_lists(document):
        for block in blocks.blocks(commands):
            if block.kind in (blocks.HELP, blocks.COMMENT) and block.shown(markers):
                shown.update(id(commands[row]) for row in block.rows)
    return frozenset(shown)


_KEY = re.compile(r"[A-Za-z_@$][A-Za-z0-9_@$.-]{0,63}")


def walk(value, location=(), field=(), positional=False, shown=frozenset()):
    """String leaves of a JSON-like tree as (location, field, text). Lists and
    objects keyed by data (numbers, non-ASCII names) become '*' in the field;
    an event command's parameters keep their positions, which mean different
    things (MZ's speaker name is parameter 4, the face file parameter 0).
    *shown* names the comment lines players read (see shown_comments)."""
    if isinstance(value, str):
        yield "/".join(location), "/".join(field), value
    elif isinstance(value, list):
        for index, child in enumerate(value):
            segment = str(index) if positional else _segment(child, shown)
            yield from walk(
                child, (*location, str(index)), (*field, segment), shown=shown
            )
    elif isinstance(value, dict):
        command = _segment(value) != "*"
        data = any(not _KEY.fullmatch(str(key)) for key in value)
        for key, child in value.items():
            segment = "*" if data else str(key)
            yield from walk(
                child,
                (*location, str(key)),
                (*field, segment),
                positional=command and key == "parameters",
                shown=shown,
            )


# --- Readers: each returns rows of (kind, location, field, text) ---------------


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _rpgmaker_data(name):
    """Whether read_json reads this file as MV/MZ data."""
    path = PurePosixPath(name)
    return (
        path.suffix.casefold() == ".json"
        and "data" in (part.casefold() for part in path.parts[:-1])
        and rpgmaker_kind(name, "rpgmaker") is not None
    )


# The field segment of a variable name the game's plugins draw
# (util/rpgmaker_variable_names); the other names are identifiers.
DRAWN_SEGMENT = "*[drawn]"
# The field segment of a name change (320) that engine util/rpgmaker_scope
# `kept_name` keeps, such as one of an actor whose name the game tests: the
# game's state, which players never read.
KEPT_NAME_SEGMENT = "*[code=320:kept]"


def read_json(
    name, text, markers=frozenset(), variables=frozenset(), tested=frozenset()
):
    """A JSON file's rows; in MV/MZ data, the comment lines players read
    under the game's comment *markers* (rpgmaker_markers.comment_markers),
    in System.json the names of the *variables* its plugins draw, and in an
    event file the name changes kept with the *tested* actors
    (KEPT_NAME_SEGMENT), have a field of their own."""
    document = _json(text)
    if document is None:
        return None
    kind = rpgmaker_kind(name, "rpgmaker") if _rpgmaker_data(name) else None
    shown = frozenset()
    if kind is None:
        kind = "json:package" if PurePosixPath(name).name == "package.json" else "json"
    # Only a file holding comment lines is read as blocks; their code is a
    # number, which JSON never escapes as it may escape a marker.
    elif markers and "408" in text:
        shown = shown_comments(document, markers)
    drawn = {f"variables/{index}" for index in variables}
    kept = (
        _kept_names(document, tested)
        if _rpgmaker_data(name) and "320" in text
        else set()
    )
    return [
        (kind, location, f"variables/{DRAWN_SEGMENT}", value)
        if location in drawn
        else (
            kind,
            location,
            field.replace("*[code=320]/", f"{KEPT_NAME_SEGMENT}/"),
            value,
        )
        if location in kept
        else (kind, location, field, value)
        for location, field, value in walk(document, shown=shown)
    ]


def _kept_names(document, tested):
    """The locations of the names an MV/MZ data file's name changes set that
    util/rpgmaker_scope `kept_name` keeps, with the *tested* actors."""
    from util import rpgmaker_blocks as blocks
    from util.rpgmaker_scope import kept_name

    found = set()
    for path, commands in blocks.command_lists(document):
        for index, command in enumerate(commands):
            parameters = (
                command.get("parameters") if isinstance(command, dict) else None
            )
            if (
                blocks.code(command) == 320
                and isinstance(parameters, list)
                and len(parameters) > 1
                and isinstance(parameters[1], str)
                and kept_name(parameters[0], parameters[1], tested)
            ):
                found.add("/".join(map(str, (*path, index, "parameters", 1))))
    return found


# The field segment of a plugin setting that lists the comment markers whose
# lines the plugin shows (rpgmaker_markers.MARKER_SETTINGS); the plugin finds
# the comments by them, so they stay as the game wrote them.
MARKER_SETTING = "[markers]"


def read_plugins(text, mz=False, own=frozenset()):
    """MV/MZ js/plugins.js: the entries of the $plugins array the game loads
    (rpgmaker_plugin_registry.loads; *mz* for MZ's rule), with struct
    parameters that are themselves JSON read in place. Entries of DazedTL's
    own plugins, named in *own* in lower case, hold no game text."""
    from util.rpgmaker_markers import MARKER_SETTINGS
    from util.rpgmaker_plugin_registry import loads

    start, end = text.find("["), text.rfind("]")
    plugins = _json(text[start : end + 1]) if 0 <= start < end else None
    if not isinstance(plugins, list):
        return None
    rows = []
    for index, (plugin, load) in enumerate(
        zip(plugins, loads(plugins, mz), strict=True)
    ):
        if not load or plugin["name"].casefold() in own:
            continue
        name = plugin["name"]
        if isinstance(plugin.get("description"), str):
            rows.append(
                (f"{index}/description", f"{name}/description", plugin["description"])
            )
        parameters = plugin.get("parameters")
        for key, raw in (parameters if isinstance(parameters, dict) else {}).items():
            if key in MARKER_SETTINGS:
                key = MARKER_SETTING
            elif not _KEY.fullmatch(key):
                key = "*"
            rows.extend(_parameter(raw, f"{index}/parameters/{key}", f"{name}/{key}"))
    return [("rpgmaker:plugins", *row) for row in rows]


def _parameter(raw, location, field):
    parsed = _json(raw) if isinstance(raw, str) and raw[:1] in "[{" else None
    if isinstance(parsed, (list, dict)):
        for child_location, child_field, text in walk(parsed):
            yield from _parameter(
                text, f"{location}/{child_location}", f"{field}/{child_field}"
            )
    elif isinstance(raw, str):
        yield location, field, raw


_REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "void"}


def lex_code(text, ruby=False, multiline=False):
    """Comments and string literals of JavaScript-like or Ruby code as
    (offset, field, text). Text past the point the lexer can't follow, such
    as KAG3's closing END_OF_TJS_SCRIPT, comes last as 'unparsed', which no
    rule sets aside."""
    out = []
    i, length, last, word = 0, len(text), "", ""
    while i < length:
        char = text[i]
        line_start = i == 0 or text[i - 1] == "\n"
        if ruby and line_start and text.startswith("=begin", i):
            end = text.find("\n=end", i)
            end = length if end < 0 else end + 5
            out.append((i, "comment", text[i:end]))
            i = end
            continue
        if ruby and char == "#" or not ruby and text.startswith("//", i):
            end = text.find("\n", i)
            end = length if end < 0 else end
            out.append((i, "comment", text[i:end]))
            i = end
            continue
        if not ruby and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                return out + [(i, "unparsed", text[i:])]
            out.append((i, "comment", text[i : end + 2]))
            i = end + 2
            continue
        if char in "'\"" or char == "`" and not ruby:
            j = i + 1
            while j < length and text[j] != char:
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n" and char != "`" and not ruby and not multiline:
                    return out + [(i, "unparsed", text[i:])]
                j += 1
            if j >= length:
                return out + [(i, "unparsed", text[i:])]
            out.append((i, "string", text[i + 1 : j]))
            i, last, word = j + 1, "x", ""
            continue
        if char == "/" and (last in _REGEX_BEFORE or not last or word in _REGEX_WORDS):
            j, inside = i + 1, False
            while j < length and (inside or text[j] != "/"):
                if text[j] == "\\":
                    j += 1
                elif text[j] in "[]":
                    inside = text[j] == "["
                elif text[j] == "\n":
                    return out + [(i, "unparsed", text[i:])]
                j += 1
            if j >= length:
                return out + [(i, "unparsed", text[i:])]
            out.append((i, "regex", text[i + 1 : j]))
            i, last, word = j + 1, "x", ""
            continue
        if not char.isspace():
            if char.isalnum() or char in "_$":
                word = word + char if last == "w" else char
                last = "w"
            else:
                last, word = char, ""
            if _WORD.match(char):
                end = i
                while end < length and _RUN.match(text[end]):
                    end += 1
                out.append((i, "code", text[i:end]))
                i = end
                continue
        i += 1
    return out


def read_code(kind, text, ruby=False, multiline=False):
    """Code's comments and strings; TJS strings, unlike JavaScript's, may
    span lines."""
    return [
        (kind, str(offset), field, value)
        for offset, field, value in lex_code(text, ruby, multiline)
    ]


def read_kag(text):
    """KiriKiri and TyranoScript scenarios: comments, labels and their save
    titles, speaker lines, tag attributes and body text; iscript blocks are
    read as code. Inline tags cut a line's body into pieces, and a piece of
    punctuation alone is listed only when no other piece of its line holds a
    word: beside one, such as the 「 before a line break tag, it is part of a
    line that is sent, which no unit holds as marks."""
    rows, script, start = [], None, 0
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if script is not None:
            if re.match(r"\[endscript\]|@endscript", stripped):
                rows += [
                    ("script:ks", f"{start}:{offset}", field, value)
                    for _kind, offset, field, value in read_code("script:ks", script)
                ]
                script = None
            else:
                script += line + "\n"
            continue
        if re.match(r"\[iscript\]|@iscript", stripped):
            script, start = "", number
        elif stripped.startswith(";"):
            rows.append(("script:ks", str(number), "comment", stripped))
        elif stripped.startswith("*"):
            label, _bar, title = stripped.partition("|")
            rows.append(("script:ks", str(number), "label", label))
            if title:
                rows.append(("script:ks", str(number), "label_title", title))
        elif stripped.startswith("#"):
            rows.append(("script:ks", str(number), "speaker", stripped[1:]))
        elif stripped.startswith("@"):
            rows += _tag(f"{number}:0", stripped[1:])
        else:
            position, pieces = 0, []
            for match in re.finditer(r"\[([^\]]*)\]", line):
                pieces.append((position, "body", line[position : match.start()]))
                pieces.append((match.start(), "tag", match.group(1)))
                position = match.end()
            pieces.append((position, "body", line[position:]))
            worded = any(
                field == "body" and runs(piece) for _at, field, piece in pieces
            )
            for at, field, piece in pieces:
                if field == "tag":
                    rows += _tag(f"{number}:{at}", piece)
                elif piece.strip() and (runs(piece) or not worded):
                    rows.append(("script:ks", f"{number}:{at}", "body", piece))
    return rows


def _tag(location, content):
    name, _space, attributes = content.strip().partition(" ")
    rows = [("script:ks", location, "tag", name)]
    for match in re.finditer(r"([\w.-]+)\s*=\s*(\"[^\"]*\"|'[^']*'|\S+)", attributes):
        attribute = match.group(1) if _KEY.fullmatch(match.group(1)) else "*"
        rows.append(
            (
                "script:ks",
                location,
                f"tag:{name}.{attribute}",
                match.group(2).strip("\"'"),
            )
        )
    return rows


def read_renpy(text):
    """Ren'Py scripts: say statements, other statements' strings and comments."""
    tokens = lex_code(text, ruby=True)
    rows = []
    for offset, field, value in tokens:
        if field == "string":
            before = text[text.rfind("\n", 0, offset) + 1 : offset].strip()
            if not before or re.fullmatch(r"[\w.]+", before):
                field = "say"
            else:
                head = re.match(r"[A-Za-z_$]+", before)
                field = "stmt:" + (head.group() if head else "expr")
        rows.append(("script:rpy", str(offset), field, value))
    return rows


def read_html(text):
    rows = []
    pattern = r"<title>(.*?)</title>|<!--(.*?)-->|<script[^>]*>(.*?)</script>|>([^<]+)<"
    for match in re.finditer(pattern, text, re.DOTALL | re.IGNORECASE):
        if match.group(1) is not None:
            rows.append(("html", str(match.start()), "title", match.group(1)))
        elif match.group(2) is not None:
            rows.append(("html", str(match.start()), "comment", match.group(2)))
        elif match.group(3) is not None:
            rows += [
                ("html", f"{match.start()}:{offset}", "script:" + field, value)
                for _kind, offset, field, value in read_code("html", match.group(3))
            ]
        else:
            rows.append(("html", str(match.start()), "text", match.group(4)))
    return rows


def read_lines(kind, text):
    return [
        (kind, f"{number}:0", "line", line)
        for number, line in enumerate(text.splitlines(), 1)
    ]


_KANA = re.compile("[ぁ-ゖァ-ヺｦ-ｯｱ-ﾝ]")
_HAN = re.compile("[㐀-䶿一-鿿豈-﫿]")
_MARKUP = re.compile(r"\{[^{}]*\}|<[^<>]*>|\[[^\[\]]*\]")
# Script code also separates with commas, inside quotes and brackets.
_NESTED = re.compile(r'"[^"]*"|\'[^\']*\'|\([^()]*\)|\[[^\[\]]*\]')
# Traditional and Simplified Chinese forms that Japanese text doesn't use.
_CHINESE = set(
    "們们这说从还让你嗎吗呢吧啊您妳麼體發戰獸擇對會說與讓從點變關國學氣實數萬當應兒經歡聽覺樂寫戲讀擊將傳處餘隨寶"
)


@lru_cache(maxsize=65536)
def _japanese_charset(character):
    try:
        character.encode("cp932")
    except UnicodeEncodeError:
        return False
    return True


def _language(cells):
    """'chinese' or 'latin' for a column translating Japanese into another
    language: kana, outside markup such as {name} placeholders, only in the
    odd cell a translator left untranslated, and Chinese only where its
    characters show it."""
    text = [_MARKUP.sub("", cell) for cell in cells if cell.strip()]
    if not text or sum(1 for cell in text if _KANA.search(cell)) > len(text) // 20:
        return None
    if any(_HAN.search(cell) for cell in text):
        chinese = any(
            character in _CHINESE
            or (_HAN.match(character) and not _japanese_charset(character))
            for cell in text
            for character in cell
        )
        return "chinese" if chinese else None
    latin = sum(1 for cell in text if re.search("[A-Za-z]", cell))
    return "latin" if len(text) >= 2 and latin >= 0.8 * len(text) else None


def read_table(kind, text, separator=None):
    """Lines of comma or tab separated cells, by column. A table translating
    its Japanese first column into another language names that column
    table:key, and a Chinese column other_language: Japanese runs can't tell
    its characters apart."""
    lines = text.splitlines()
    if separator is None:
        filled = [line for line in lines if line.strip()]
        separator = next(
            (
                mark
                for mark in ("\t", ",")
                if len(filled) >= 2
                and sum(mark in _NESTED.sub("", line) for line in filled)
                >= 0.6 * len(filled)
            ),
            None,
        )
        if separator is None:
            return read_lines(kind, text)
    rows = [line.split(separator) for line in lines]
    width = max(map(len, rows), default=0)
    languages = [None] + [
        _language([row[column] for row in rows if len(row) > column])
        for column in range(1, width)
    ]
    table = any(languages) and any(_KANA.search(row[0]) for row in rows)

    def field(column):
        if not table:
            return f"column:{column}"
        if column == 0:
            return "table:key"
        if languages[column] == "chinese":
            return "other_language"
        return f"table:column:{column}"

    return [
        (kind, f"{number}:{column}", field(column), cell)
        for number, row in enumerate(rows, 1)
        for column, cell in enumerate(row)
    ]


def read_yaml(kind, text):
    """Decoded dumps such as an AssetRipper export: each value keyed by the
    path of keys above it, with list items wildcarded."""
    rows, stack = [], []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"(\s*)(-\s+)?([^:'\"]+?):(?:\s+(.*))?$", line)
        if not match:
            path = "/".join(key for _indent, key in stack)
            rows.append((kind, str(number), path, line.strip()))
            continue
        indent = len(match.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if match.group(2):
            stack.append((indent, "*"))
            indent += len(match.group(2))
        key = match.group(3).strip()
        stack.append((indent, key if _KEY.fullmatch(key) else "*"))
        if match.group(4):
            rows.append(
                (kind, str(number), "/".join(k for _i, k in stack), match.group(4))
            )
    return rows


def marshal_tree(value):
    """A Ruby Marshal value from util.ace.ruby_marshal as plain data:
    objects become their instance variables without '@', so RPG Maker XP,
    VX and Ace read like MV/MZ JSON."""
    name = type(value).__name__
    if name == "RString":
        return (
            value.data
            if value.encoding is None
            else value.data.decode("utf-8", "replace")
        )
    if name == "RObject":
        return {
            key.lstrip("@"): marshal_tree(child) for key, child in value.ivars.items()
        }
    if name == "RHash":
        return {
            str(marshal_tree(key)): marshal_tree(child) for key, child in value.pairs
        }
    if name == "Symbol":
        return value.text
    if isinstance(value, list):
        return [marshal_tree(child) for child in value]
    return value if isinstance(value, (int, float, bool)) or value is None else None


def read_marshal(name, tree):
    kind = rpgmaker_kind(name, "rgss") or "rgss:data"
    if kind != "rgss:scripts":
        return [(kind, *row) for row in walk(tree)]
    rows = []
    for index, entry in enumerate(tree if isinstance(tree, list) else []):
        if isinstance(entry, list) and len(entry) >= 3 and isinstance(entry[2], bytes):
            try:
                code = zlib.decompress(entry[2]).decode("utf-8", "replace")
            except zlib.error:
                continue
            rows += [
                (kind, f"{index}:{offset}", field, text)
                for _kind, offset, field, text in read_code(kind, code, ruby=True)
            ]
    return rows


def read_wolf(document):
    """A WolfDawn strings-extract document: each line's source text, typed
    by WolfDawn as a message, choice, narration or UI string. WolfDawn
    already keeps only translatable strings."""
    if not isinstance(document, dict) or not isinstance(document.get("kind"), str):
        return None
    kind = "wolf:" + document["kind"]
    rows = []

    def lines(value, location):
        if isinstance(value, dict):
            if isinstance(value.get("source"), str):
                source = str(value.get("speaker_src") or "line")
                field = "message" if source.startswith("literal_line") else source
                rows.append((kind, location, field, value["source"]))
                return
            for key, child in value.items():
                lines(child, f"{location}/{key}" if location else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                lines(child, f"{location}/{index}")

    lines(document, "")
    return rows


def read(
    name,
    data,
    beside_game=True,
    markers=frozenset(),
    mz=False,
    own=frozenset(),
    variables=frozenset(),
    tested=frozenset(),
):
    """The rows of one readable game file, or None when it cannot be read;
    beside_game is False for a decoded dump, whose top files aren't readmes.
    markers are the comment markers of the game's plugins (plugin_markers),
    variables the ids of the variable names they draw, and tested the actors
    whose names the game tests (read_json); mz and own are
    read_plugins'."""
    from util.rpgmaker_markers import PLUGIN_LIST

    suffix = PurePosixPath(name).suffix.casefold()
    text = decode_text(data)
    if text is None:
        return None
    lowered = "/" + name.casefold()
    if lowered.endswith("/" + PLUGIN_LIST):
        return read_plugins(text, mz, own)
    if suffix == ".json":
        return read_json(name, text, markers, variables, tested)
    if suffix == ".js":
        return read_code("js:plugin" if "/plugins/" in lowered else "js", text)
    if suffix == ".tjs":
        return read_code("script:tjs", text, multiline=True)
    if suffix == ".ks":
        return read_kag(text)
    if suffix == ".rpy":
        return read_renpy(text)
    if suffix in {".html", ".htm"}:
        return read_html(text)
    if suffix in {".csv", ".tsv"}:
        return read_table("text" + suffix, text, "," if suffix == ".csv" else "\t")
    # Readmes, credits and version notes beside the game are never shown in
    # it; NScripter keeps its numbered scripts (0.txt) there, which count.
    if (
        beside_game
        and "/" not in name
        and suffix in {".txt", ".md"}
        and not PurePosixPath(name).stem.isdigit()
    ):
        return read_lines("document", text)
    if suffix in {".yaml", ".yml", ".asset", ".prefab", ".unity"}:
        return read_yaml("dump:yaml", text)
    if suffix == ".yst":
        return read_lines("script:yst", text)
    return read_table("text" + suffix, text)


# --- Containers the census opens itself -----------------------------------------


def asar_members(data):
    """(name, offset, size) of each file packed in an Electron ASAR archive."""
    header, base = _asar_index(data)
    return [
        (name, base + int(entry.get("offset", 0)), int(entry.get("size", 0)))
        for name, entry in _asar_files(header)
        if not entry.get("unpacked")
    ]


def asar_names(path):
    """The name of each file an Electron ASAR archive at *path* lists,
    packed or unpacked beside it, read from its index alone, so an archive
    of any size is cheap to look into."""
    with open(path, "rb") as archive:
        head = archive.read(16)
        if len(head) == 16:
            head += archive.read(struct.unpack_from("<I", head, 12)[0])
    header, _base = _asar_index(head)
    return [name for name, _entry in _asar_files(header)]


def _asar_index(data):
    """An ASAR archive's index and where its file bodies start, from the
    archive's first bytes."""
    if len(data) < 16 or struct.unpack_from("<I", data, 0)[0] != 4:
        raise ValueError("Not an ASAR archive.")
    header_size = struct.unpack_from("<I", data, 4)[0]
    json_size = struct.unpack_from("<I", data, 12)[0]
    if len(data) < 16 + json_size:
        raise ValueError("Not an ASAR archive.")
    header = json.loads(data[16 : 16 + json_size].rstrip(b"\0").decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError("Not an ASAR archive.")
    return header, 8 + header_size


def _asar_files(node, prefix=""):
    """(name, entry) of each file below an ASAR index *node*."""
    children = node.get("files") or {}
    if not isinstance(children, dict):
        raise ValueError("Not an ASAR archive.")
    for key, entry in children.items():
        if not isinstance(entry, dict):
            raise ValueError("Not an ASAR archive.")
        if "files" in entry:
            yield from _asar_files(entry, prefix + key + "/")
        else:
            yield prefix + key, entry


XP3_MAGIC = b"XP3\r\n \n\x1a\x8b\x67\x01"


def xp3_members(data):
    """(name, segments, adler32) of each file in a KiriKiri XP3 archive."""
    if not data.startswith(XP3_MAGIC):
        raise ValueError("Not an XP3 archive.")
    offset = struct.unpack_from("<Q", data, len(XP3_MAGIC))[0]
    if data[offset] & 0x80:
        first, after = struct.unpack_from("<QQ", data, offset + 1)
        offset = after or first
    method = data[offset] & 0x7F
    if method == 1:
        size = struct.unpack_from("<Q", data, offset + 1)[0]
        index = zlib.decompress(data[offset + 17 : offset + 17 + size])
    elif method == 0:
        size = struct.unpack_from("<Q", data, offset + 1)[0]
        index = data[offset + 9 : offset + 9 + size]
    else:
        raise ValueError("Unsupported XP3 index.")
    position, members = 0, []
    while position < len(index):
        size = struct.unpack_from("<Q", index, position + 4)[0]
        body = index[position + 12 : position + 12 + size]
        name, segments, adler, inner = None, [], None, 0
        while inner < len(body):
            tag = body[inner : inner + 4]
            length = struct.unpack_from("<Q", body, inner + 4)[0]
            chunk = body[inner + 12 : inner + 12 + length]
            if tag == b"info":
                count = struct.unpack_from("<H", chunk, 20)[0]
                name = chunk[22 : 22 + count * 2].decode("utf-16le")
            elif tag == b"segm":
                segments = [
                    struct.unpack_from("<IQQQ", chunk, at)
                    for at in range(0, len(chunk), 28)
                ]
            elif tag == b"adlr":
                adler = struct.unpack_from("<I", chunk, 0)[0]
            inner += 12 + length
        if name:
            members.append((name.replace("\\", "/"), segments, adler))
        position += 12 + size
    return members


def xp3_read(data, segments, adler):
    """One XP3 member's bytes; ValueError when its checksum shows encryption."""
    content = b"".join(
        zlib.decompress(data[start : start + stored])
        if flags & 7 == 1
        else data[start : start + stored]
        for flags, start, _original, stored in segments
    )
    if adler is not None and zlib.adler32(content) != adler:
        raise ValueError("The XP3 archive is encrypted.")
    return content


def _swapped(*pairs):
    table = list(range(256))
    for i, j in pairs:
        table[i], table[j] = table[j], table[i]
    return table


# YU-RIS stores each name's length through a byte permutation, which
# version 500 changed (after Len's yuris_decompiler).
_YPF_SWAPS = ((6, 53), (9, 11), (12, 16), (13, 19), (21, 27), (28, 30), (32, 35), (38, 41), (44, 47))  # fmt: skip
_YPF_LENGTHS = _swapped((3, 72), (17, 25), (46, 50), *_YPF_SWAPS)
_YPF_LENGTHS_500 = _swapped((3, 10), (17, 24), (20, 46), *_YPF_SWAPS)


def ypf_members(head):
    """The file names in a YU-RIS YPF archive's index, or None for another
    kind of file under that name, such as a video; head(size) reads the
    archive's first bytes, so the archive itself is never loaded."""
    first = head(16)
    if not first.startswith(b"YPF\0"):
        return None
    _magic, version, count, size = struct.unpack("<4sIII", first)
    end = size if version >= 300 else size + 32
    index = head(end)
    lengths = _YPF_LENGTHS_500 if version == 500 else _YPF_LENGTHS
    key = 0xFF ^ {290: 0x40, 500: 0x36}.get(version, 0)
    tail = 22 if version >= 470 else 18
    position, names = 32, []
    for _ in range(count):
        length = lengths[index[position + 4] ^ 0xFF]
        raw = bytes(byte ^ key for byte in index[position + 5 : position + 5 + length])
        names.append(raw.decode("cp932").replace("\\", "/"))
        position += 5 + length + tail
    if position != end:
        raise ValueError("Unsupported YPF index.")
    return names


# --- Scope rules ------------------------------------------------------------------

REASONS = {
    "asset_name", "identifier", "comment", "script_code", "not_displayed",
    "other_language",
}  # fmt: skip

_RM = ("rpgmaker", "rgss")
_ASSET_PARAMETERS = (
    "101/parameters/0", "231/parameters/1", "261/parameters/0", "283/parameters/*",
    "284/parameters/0", "322/parameters/*", "323/parameters/1",
    "241/parameters/0/name", "245/parameters/0/name", "249/parameters/0/name",
    "250/parameters/0/name",
)  # fmt: skip
_ASSET_KEYS = (
    "characterName", "faceName", "battlerName", "parallaxName", "battleback1Name",
    "battleback2Name", "title1Name", "title2Name", "tilesetNames", "windowskin",
    "character_name", "face_name", "battler_name", "parallax_name", "battleback1_name",
    "battleback2_name", "title1_name", "title2_name", "tileset_names", "animation1_name",
    "animation2_name", "panorama_name", "fog_name", "icon_name",
)  # fmt: skip


def _both(rules):
    return [(f"{prefix}:{kind}", *rest) for prefix in _RM for kind, *rest in rules]


# (kind pattern, field pattern, reason): what the tool sets aside itself,
# from Len's never-translate lists.
BUILT_IN = [
    *_both(
        [
            ("*", "**/*[code=118]/**", "identifier"),
            ("*", "**/*[code=119]/**", "identifier"),
            ("*", "**/*[code=111]/**", "script_code"),
            ("*", f"**/{KEPT_NAME_SEGMENT}/**", "identifier"),
            ("*", "**/*[code=108]/**", "comment"),
            ("*", "**/*[code=408]/**", "comment"),
            # A choice branch's label mirrors its 102 choice; the engine
            # branches on the index.
            ("*", "**/*[code=402]/parameters/1", "identifier"),
            *(
                ("*", "**/*[code={}]/{}".format(*path.split("/", 1)), "asset_name")
                for path in _ASSET_PARAMETERS
            ),
            *(("*", f"**/{key}", "asset_name") for key in _ASSET_KEYS),
            *(("*", f"**/{key}/*", "asset_name") for key in _ASSET_KEYS),
            *(
                ("*", f"**/{key}/name", "asset_name")
                for key in ("bgm", "bgs", "me", "se")
            ),
            ("*", "**/sounds/*/name", "asset_name"),
            ("*", "**/*Bgm/name", "asset_name"),
            ("*", "**/*Me/name", "asset_name"),
            ("*", "**/*_bgm/name", "asset_name"),
            ("*", "**/*_me/name", "asset_name"),
            ("*", "**/*_se/name", "asset_name"),
            ("system", "switches/*", "identifier"),
            ("system", "variables/*", "identifier"),
            ("map", "events/*/name", "identifier"),
            ("common_events", "*/name", "identifier"),
            ("troops", "*/name", "identifier"),
            ("database:Animations", "*/name", "identifier"),
            ("database:Tilesets", "*/name", "identifier"),
            ("map_infos", "*/name", "identifier"),
        ]
    ),
    ("rpgmaker:plugins", "*/description", "not_displayed"),
    ("rpgmaker:plugins", f"*/{MARKER_SETTING}/**", "identifier"),
    ("document", "line", "not_displayed"),
    ("*", "other_language", "other_language"),
    # Unity Addressables' catalog lists asset addresses.
    ("json", "m_InternalIds/*", "identifier"),
    ("*", "comment", "comment"),
    ("*", "script:comment", "comment"),
    ("*", "label", "identifier"),
    ("script:ks", "tag", "identifier"),
    *(
        ("script:ks", f"tag:*.{attribute}", "asset_name")
        for attribute in ("storage", "graphic", "file", "folder", "src")
    ),
    ("script:ks", "tag:*.target", "identifier"),
]

# Text the player reads, which no rule sets aside.
PROTECTED = [
    *_both(
        [
            ("*", "**/*[code=401]/**"),
            ("*", "**/*[code=405]/**"),
            ("*", "**/*[code=102]/**"),
            ("*", "**/*[code=101]/parameters/4"),
            # Comment lines a plugin shows, such as choice help.
            ("*", f"**/{HELP_SEGMENT}/**"),
            ("*", "**/*[code=320]/**"),
            ("*", "**/*[code=324]/**"),
            ("*", "**/*[code=325]/**"),
            # Animation and tileset names are editor labels, set aside above.
            *(
                (f"database:{name}", "*/name")
                for name in sorted(_DATABASE - {"Animations", "Tilesets"})
            ),
            ("database:*", "*/description"),
            ("database:*", "*/message*"),
            ("database:*", "*/nickname"),
            ("database:*", "*/profile"),
            ("map", "displayName"),
            ("map", "display_name"),
            ("system", "gameTitle"),
            ("system", "game_title"),
            ("system", "currencyUnit"),
            ("system", "currency_unit"),
            ("system", f"variables/{DRAWN_SEGMENT}"),
            ("system", "terms/**"),
            ("system", "words/**"),
        ]
    ),
    ("wolf:*", "**"),
    ("script:ks", "body"),
    ("script:ks", "speaker"),
    ("script:ks", "label_title"),
    ("script:rpy", "say"),
    ("html", "title"),
    ("*", "unparsed"),
]


@lru_cache(maxsize=4096)
def _glob(pattern):
    return re.compile(".*".join(re.escape(part) for part in pattern.split("*")))


def _kind(pattern, kind):
    return _glob(pattern).fullmatch(kind) is not None


def matches(pattern, field):
    """Field patterns compare whole segments: '**' spans any number of them,
    '*' alone any one, and '*' inside a segment any characters, so
    '*[code=357:*]' is every plugin command."""
    want, have = pattern.split("/"), field.split("/")

    @cache
    def at(i, j):
        if i == len(want):
            return j == len(have)
        if want[i] == "**":
            return any(at(i + 1, k) for k in range(j, len(have) + 1))
        if j == len(have):
            return False
        part = want[i]
        if part == "*" or part == have[j]:
            return at(i + 1, j + 1)
        if "*" in part and _glob(part).fullmatch(have[j]):
            return at(i + 1, j + 1)
        return False

    return at(0, 0)


@lru_cache(maxsize=65536)
def protected(kind, field):
    return any(_kind(k, kind) and matches(f, field) for k, f in PROTECTED)


def rules_input(value, fields, files=None, language=JAPANESE):
    """The assistant's scope rules, given the census's {kind: fields} and
    {kind: files}. A rule sets aside a field across the game, optionally only
    in files matching a path pattern or only exact runs (values), and is
    refused when its field holds text the player reads in a format DazedTL
    knows."""
    if value is None:
        return []
    if not isinstance(value, dict) or set(value) != {"version", "rules"}:
        raise ValueError("Scope rules are an object with version 1 and rules.")
    if value["version"] != 1 or not isinstance(value["rules"], list):
        raise ValueError("Scope rules require version 1 and a list of rules.")
    result = []
    for index, rule in enumerate(value["rules"], 1):
        if not isinstance(rule, dict) or set(rule) - {
            "kind",
            "field",
            "reason",
            "file",
            "values",
        }:
            raise ValueError(
                f"Scope rule {index} accepts kind, field, reason, file and values."
            )
        kind, field, reason = rule.get("kind"), rule.get("field"), rule.get("reason")
        if kind not in fields:
            raise ValueError(
                f"Scope rule {index} names a kind the census did not find."
            )
        if not isinstance(field, str) or not any(
            matches(field, have) for have in fields[kind]
        ):
            raise ValueError(
                f"Scope rule {index} needs a field pattern that matches a census field of its kind."
            )
        if reason not in REASONS:
            raise ValueError(
                f"Scope rule {index} needs a reason: {', '.join(sorted(REASONS))}."
            )
        if "file" in rule and (
            not isinstance(rule["file"], str)
            or not any(
                matches(rule["file"], have) for have in (files or {}).get(kind, ())
            )
        ):
            raise ValueError(
                f"Scope rule {index} needs a file pattern that matches a census file of its kind."
            )
        if "values" in rule and (
            not isinstance(rule["values"], list)
            or not rule["values"]
            or any(runs(item, language) != [item] for item in rule["values"])
        ):
            raise ValueError(
                f"Scope rule {index} needs values that are each one {language} run as the census counts it."
            )
        if any(protected(kind, have) and matches(field, have) for have in fields[kind]):
            raise ValueError(
                f"Scope rule {index} covers text the player reads, which is always translated."
            )
        result.append(
            {
                key: rule[key]
                for key in ("kind", "field", "reason", "file", "values")
                if key in rule
            }
        )
    return result


# --- Census entries and coverage ------------------------------------------------


def entries(rows, name, source, language=JAPANESE, read=runs):
    """Census entries for one file's rows: only strings that hold text in
    the source *language*, or with *read* marks, its unsent lines."""
    result = []
    for kind, location, field, text in rows or []:
        found = read(text, language)
        if found:
            result.append(
                {
                    "file": name,
                    "location": location,
                    "kind": kind,
                    "field": field,
                    "runs": found,
                    "source": source,
                }
            )
    return result


def _every(census):
    """The census's entries and its unsent lines, which scope rules match
    alike."""
    return [*census["entries"], *census.get("unsent", ())]


def fields(census):
    result = {}
    for entry in _every(census):
        result.setdefault(entry["kind"], set()).add(entry["field"])
    return result


def files(census):
    result = {}
    for entry in _every(census):
        result.setdefault(entry["kind"], set()).add(entry["file"])
    return result


class Scope:
    """The tool's built-in rules and the assistant's *rules* (rules_input) as
    one list, and which of them sets a census entry's run aside; protected
    text never is."""

    def __init__(self, rules):
        self.rules = [
            *(
                {"kind": k, "field": f, "reason": r, "by": "tool"}
                for k, f, r in BUILT_IN
            ),
            *(
                {**rule, "by": "assistant", "values": frozenset(rule["values"])}
                if "values" in rule
                else {**rule, "by": "assistant"}
                for rule in rules
            ),
        ]
        self.chosen = {}

    def rule(self, entry, run):
        """The index of the rule that sets *run* of *entry* aside, or None."""
        key = (entry["kind"], entry["field"], entry["file"])
        if key not in self.chosen:
            self.chosen[key] = (
                []
                if protected(entry["kind"], entry["field"])
                else [
                    index
                    for index, rule in enumerate(self.rules)
                    if _kind(rule["kind"], entry["kind"])
                    and matches(rule.get("file", entry["file"]), entry["file"])
                    and matches(rule["field"], entry["field"])
                ]
            )
        for index in self.chosen[key]:
            if run in self.rules[index].get("values", (run,)):
                return index
        return None


def in_scope(census, rules):
    """The census's runs no rule sets aside, by each entry's kind and file:
    the text the assistant translates."""
    scope = Scope(rules)
    result = {}
    for entry in census["entries"]:
        kept = {run for run in entry["runs"] if scope.rule(entry, run) is None}
        if kept:
            result.setdefault((entry["kind"], entry["file"]), set()).update(kept)
    return result


def coverage(census, sources, glossary, rules):
    """The census's runs as extracted (in a unit or the glossary), set aside
    by a built-in or assistant rule, or uncovered; protected text is never
    set aside."""
    # Occurrences count: a line extracted once doesn't cover the same words
    # in another map, so each census run takes one matching unit run. Units
    # hold the game's text exactly, so their runs match the census's.
    language = counted_language(census)
    available = Counter(run for text in sources for run in runs(text, language))
    unit_runs = set(available)
    terms = {run for term in glossary for run in runs(term, language)}

    def extracted(run):
        if run in terms:
            return True
        if available[run] > 0:
            available[run] -= 1
            return True
        return False

    scope = Scope(rules)
    every = scope.rules
    counts, aside, uncovered, traced = Counter(), Counter(), [], set()
    for entry in census["entries"]:
        traced.update(entry["runs"])
        missing = []
        # Rules first: an identifier a rule sets aside must not use up the
        # unit that covers the same words where the player reads them.
        for run in entry["runs"]:
            if (index := scope.rule(entry, run)) is not None:
                counts["set_aside"] += 1
                aside[index] += 1
            elif extracted(run):
                counts["extracted"] += 1
            else:
                missing.append(run)
        counts["runs"] += len(entry["runs"])
        if missing:
            counts["uncovered"] += len(missing)
            uncovered.append({**entry, "runs": missing})
    return {
        "runs": counts["runs"],
        "extracted": counts["extracted"],
        "set_aside": counts["set_aside"],
        "uncovered": counts["uncovered"],
        # Units holding Japanese the census never saw: a container it can't
        # read, whose text needs the assistant's decoded dump.
        "untraced": len(unit_runs - traced),
        "unit_runs": len(unit_runs),
        "rules": [
            {
                "by": every[index]["by"],
                "kind": every[index]["kind"],
                "field": every[index]["field"],
                "reason": every[index]["reason"],
                **({"file": every[index]["file"]} if "file" in every[index] else {}),
                **(
                    {"values": len(every[index]["values"])}
                    if "values" in every[index]
                    else {}
                ),
                "runs": count,
            }
            for index, count in sorted(aside.items())
        ],
    }, uncovered


def unsent(census, sources, rules):
    """How many runs of the census's unsent lines no rule sets aside, how
    many of them units hold, and the entries of the others. Apart from
    coverage: a line nobody extracts ships as the game wrote it, but no
    words are missing from the translation."""
    available = Counter(run for text in sources for run in marks(text))
    scope = Scope(rules)
    counts, missing = Counter(), []
    for entry in census.get("unsent", ()):
        left = []
        for run in entry["runs"]:
            if scope.rule(entry, run) is not None:
                continue
            counts["runs"] += 1
            if available[run] > 0:
                available[run] -= 1
                counts["extracted"] += 1
            else:
                left.append(run)
        if left:
            missing.append({**entry, "runs": left})
    return {"runs": counts["runs"], "extracted": counts["extracted"]}, missing


def summary(uncovered, limit=20):
    """Uncovered runs counted by kind and field, never by text."""
    counts = Counter()
    for entry in uncovered:
        counts[(entry["kind"], entry["field"])] += len(entry["runs"])
    return [
        {"kind": kind, "field": field, "runs": count}
        for (kind, field), count in counts.most_common(limit)
    ]


# One stored line of an RPG Maker message: a 401 or 405 command's text.
_MESSAGE_LINE = re.compile(r"(.+/list)/(\d+)/parameters/0")
_MESSAGE_FIELDS = ("*[code=401]/parameters/0", "*[code=405]/parameters/0")


def split_messages(census, sources):
    """(split, judged) RPG Maker messages of three or more lines, each a run
    of consecutive 401 or 405 commands, that units hold one line per unit.
    A message is judged once its lines after the first are extracted, and is
    split when two of them are units of their own that no unit joins. The
    first line is left out because an extractor may keep a nameplate line
    as its unit's speaker."""
    lines = {}
    for entry in census["entries"]:
        if entry["kind"].split(":", 1)[0] in _RM and entry["field"].endswith(
            _MESSAGE_FIELDS
        ):
            match = _MESSAGE_LINE.fullmatch(entry["location"])
            if match:
                lines.setdefault((entry["file"], match[1], entry["field"]), []).append(
                    (int(match[2]), tuple(entry["runs"]))
                )
    alone, joined, extracted = set(), set(), set()
    for text in sources:
        found = runs(text, counted_language(census))
        alone.add(tuple(found))
        joined.update(pairwise(found))
        extracted.update(found)
    split = judged = 0
    for rows in lines.values():
        rows.sort()
        messages = [[rows[0]]]
        for row in rows[1:]:
            if row[0] == messages[-1][-1][0] + 1:
                messages[-1].append(row)
            else:
                messages.append([row])
        for message in messages:
            body = [found for _index, found in message[1:]]
            if len(body) < 2 or not all(
                run in extracted for found in body for run in found
            ):
                continue
            judged += 1
            split += any(
                first in alone
                and second in alone
                and (first[-1], second[0]) not in joined
                for first, second in pairwise(body)
            )
    return split, judged


# --- The scan -------------------------------------------------------------------


def wanted(names, head=None):
    """The game files a census reads, opens or hands to WolfDawn, with the key
    file a Wolf Pro game keeps beside its archives, which WolfDawn opens them
    with. head(name, size) -> a file's first bytes, as for candidate."""
    chosen = [
        name for name in names if candidate(name, head) in {"read", "open", "wolf"}
    ]
    folders = {
        PurePosixPath(name).parent
        for name in chosen
        if PurePosixPath(name).suffix.casefold() in WOLF_ARCHIVES
    }
    keys = [
        name
        for name in names
        if (path := PurePosixPath(name)).parent in folders
        and path.stem.casefold() in WOLF_KEYS
        and path.suffix.casefold() in WOLF_ARCHIVES
        and not (head is not None and head(name, 2) == b"DX")
    ]
    return chosen + keys


def scan(
    names,
    load,
    decoders,
    decoded=None,
    progress=lambda _message: None,
    peek=None,
    language=JAPANESE,
    own=(),
):
    """The census of a game's files.

    names: every file in the untranslated game; load(name) -> bytes for the
    wanted ones, and peek(name, size) -> the first bytes of an indexed
    archive. decoders: marshal(data) -> Marshal value, rgssad(data) ->
    [(name, data)] and wolf(names) -> [(name, document)] for WolfDawn files.
    decoded: (name, data) pairs of the assistant's decoded dump, if any.
    own: DazedTL's own files Set up installed (len_patch_scope.setup_files),
    which hold no game text.
    """
    found, unsent, unreadable, opened, needs_dump, wolf = [], [], [], [], [], []
    unknown_files = []
    head = peek or (lambda name, size: load(name)[:size])
    from util.rpgmaker_markers import (
        MZ_CORE,
        PLUGIN_LIST,
        beside_data,
        comment_markers,
        read_plugin_list,
    )

    own = {name.casefold() for name in own}
    own_plugins = frozenset(
        PurePosixPath(name).stem
        for name in own
        if ("/" + name).rpartition("/")[0].endswith("/js/plugins")
    )
    names = [name for name in names if name.casefold() not in own]
    # Each MV/MZ plugin list by its name, every file name seen, and by plugin
    # list the comment markers its game shows and the plugins it lists and
    # loads.
    plugin_lists, known, games = {}, set(), {}

    def plugin_list(name, data):
        known.add(name.casefold())
        lowered = "/" + name.casefold()
        if lowered.endswith("/" + PLUGIN_LIST):
            plugin_lists[name.casefold()] = data
            games.pop(name.casefold(), None)
        elif lowered.endswith("/" + MZ_CORE):
            games.clear()

    def game(key):
        """What the plugin list *key* tells of its game: (comment markers,
        whether it is MZ, the plugins it lists, the plugins it loads, the
        list itself)."""
        if key not in games:
            data = plugin_lists.get(key)
            text = decode_text(data() if callable(data) else data) if data else None
            mz = key.removesuffix(PLUGIN_LIST) + MZ_CORE in known
            entries = read_plugin_list(text or "", mz)
            loaded = entries.loaded()
            games[key] = (
                comment_markers(entries),
                mz,
                {
                    entry["name"].casefold()
                    for entry in entries
                    if isinstance(entry.get("name"), str)
                },
                {entry["name"].casefold() for entry in loaded},
                entries,
            )
        return games[key]

    def markers_for(name):
        """The comment markers of the game an MV/MZ data file is in, from
        the plugin list beside its data folder."""
        if not _rpgmaker_data(name):
            return frozenset()
        return game(beside_data(PurePosixPath(name).parent).as_posix().casefold())[0]

    def never_loaded(name):
        """Whether *name* is the file of a plugin its game's plugin list names
        but never loads, as Plugin files leaves it out."""
        lowered = "/" + name.casefold()
        at = lowered.rfind("/js/plugins/")
        key = lowered[1 : at + 1] + PLUGIN_LIST
        if at < 0 or not lowered.endswith(".js") or key not in plugin_lists:
            return False
        plugin = lowered[at + len("/js/plugins/") : -len(".js")]
        _markers, _mz, listed, loaded, _entries = game(key)
        return plugin in listed and plugin not in loaded

    tested_games = {}

    def tested_for(name):
        """The actors whose names the game an MV/MZ event file is in tests
        (util/rpgmaker_scope `tested_actors`), from the event files beside
        it."""
        from util.rpgmaker_scope import event_file, tested_actors

        path = PurePosixPath(name)
        if not _rpgmaker_data(name) or not event_file(path.name):
            return frozenset()
        folder = path.parent
        if folder not in tested_games:
            tested_games[folder] = tested_actors(
                document
                for each in names
                if (other := PurePosixPath(each)).parent == folder
                and event_file(other.name)
                and (document := _json(decode_text(load(each)) or "")) is not None
            )
        return tested_games[folder]

    def variables_for(name, data):
        """The ids of the variable names an MV/MZ System.json's game draws
        (util/rpgmaker_variable_names), from the plugins and data files
        beside it."""
        from util.rpgmaker_variable_names import drawn, plugin, read_facts

        if not _rpgmaker_data(name) or PurePosixPath(name).name != "System.json":
            return frozenset()
        folder = PurePosixPath(name).parent
        plugins = beside_data(folder)
        entries = game(plugins.as_posix().casefold())[4]
        if not entries:
            return frozenset()
        files = {each.casefold(): each for each in names}

        def text(each):
            return decode_text(load(each)) if each else None

        system = _json(decode_text(data) or "")
        return drawn(
            entries,
            lambda name: plugin(
                text(
                    files.get(
                        (plugins.parent / "plugins" / f"{name}.js")
                        .as_posix()
                        .casefold()
                    )
                )
            ),
            lambda: (
                fact
                for each in names
                if (path := PurePosixPath(each)).parent == folder
                and path.suffix.casefold() == ".json"
                and path.name != "System.json"
                and (fact := read_facts(path.name, text(each))) is not None
            ),
            system,
        )

    def plugin_file(name):
        lowered = "/" + name.casefold()
        return lowered.endswith("/" + PLUGIN_LIST) or "/js/plugins/" in lowered

    for name in names:
        plugin_list(name, lambda name=name: load(name))

    def take(name, data, source):
        if never_loaded(name):
            return
        if PurePosixPath(name).suffix.casefold() in {".rxdata", ".rvdata", ".rvdata2"}:
            try:
                rows = read_marshal(name, marshal_tree(decoders.marshal(data)))
            except ValueError:
                rows = None
        elif ("/" + name.casefold()).endswith("/" + PLUGIN_LIST):
            _markers, mz, _listed, _loaded, _entries = game(name.casefold())
            rows = read(name, data, source == "tool", mz=mz, own=own_plugins)
        else:
            rows = read(
                name,
                data,
                source == "tool",
                markers_for(name),
                variables=variables_for(name, data),
                tested=tested_for(name),
            )
        if rows is None:
            unreadable.append(name)
        else:
            found.extend(entries(rows, name, source, language))
            unsent.extend(entries(rows, name, source, language, marks))

    for count, name in enumerate(names, 1):
        how = candidate(name, head)
        if count % 500 == 0:
            progress(f"Read {count:,} of {len(names):,} files")
        if how is None:
            if unknown(name):
                unknown_files.append(name)
        elif how == "dump":
            needs_dump.append(name)
        elif how == "index":
            try:
                members = ypf_members(lambda size, name=name: head(name, size))
            except ValueError, UnicodeDecodeError, struct.error, IndexError:
                needs_dump.append(name)
                continue
            # Scripts and text need the assistant's dump; an archive of only
            # pictures or sound holds no text.
            if members is None:
                continue
            if any(candidate(member) is not None for member in members):
                needs_dump.append(name)
            else:
                opened.append(name)
        elif how == "wolf":
            wolf.append(name)
        elif how == "read":
            take(name, load(name), "tool")
        elif how == "open":
            suffix = PurePosixPath(name).suffix.casefold()
            data = load(name)
            try:
                if suffix == ".asar":
                    members = [
                        (f"{name}/{member}", data[offset : offset + size])
                        for member, offset, size in asar_members(data)
                    ]
                elif suffix == ".xp3":
                    members = [
                        (f"{name}/{member}", xp3_read(data, segments, adler))
                        for member, segments, adler in xp3_members(data)
                        if candidate(member) == "read"
                    ]
                else:
                    members = [
                        (f"{name}/{member}", body)
                        for member, body in decoders.rgssad(data)
                    ]
            except ValueError, zlib.error, struct.error, KeyError, IndexError:
                needs_dump.append(name)
                continue
            opened.append(name)
            for member, body in members:
                plugin_list(member, body)
            for member, body in members:
                if candidate(member) == "read":
                    take(member, body, "tool")
    if wolf:
        progress("Reading Wolf data with WolfDawn")
        archives = [
            name
            for name in wolf
            if PurePosixPath(name).suffix.casefold() in WOLF_ARCHIVES
        ]
        try:
            documents = decoders.wolf(wolf)
        except ValueError:
            needs_dump += archives
            documents = []
        else:
            opened += archives
        for name, document in documents:
            rows = read_wolf(document)
            if rows is None:
                unreadable.append(name)
            else:
                found.extend(entries(rows, name, "tool", language))
                unsent.extend(entries(rows, name, "tool", language, marks))
    # A dump's MV/MZ data and plugins wait for their plugin list and MZ's
    # core script, which may come later.
    waiting = []
    for name, data in decoded or []:
        plugin_list(name, data)
        if candidate(name) != "read" or name.casefold() in own:
            continue
        if _rpgmaker_data(name) or plugin_file(name):
            waiting.append((name, data))
        else:
            take(name, data, "assistant_dump")
    for name, data in waiting:
        take(name, data, "assistant_dump")
    result = {
        "version": VERSION,
        # Each count's own ID, which work counted against it saves to name
        # it (operations.counted_census).
        "id": uuid.uuid4().hex,
        "entries": found,
        "unsent": unsent,
        "unreadable": sorted(unreadable),
        "opened": sorted(opened),
        "needs_dump": sorted(needs_dump),
        # Files of a type the census doesn't know, which a census before
        # there was this list lacks.
        "unknown": sorted(unknown_files),
        "decoded": decoded is not None,
    }
    # A Japanese census, as every census was before the source became a
    # setting, names no language.
    if language != JAPANESE:
        result["language"] = language
    return result
