"""The release playtest's static checks for an RPG Maker MV/MZ game.

They read the game's files the way it ships them and run none of its code:
whether it starts, source text players can read, battle messages and event
pages that lost a name or code their original shows, descriptions longer than
the help window, and source text in plugin code with the evidence for whether
it can show. Source text is in the game's source language (util/languages),
which the playtest reads in (run.py). Each problem names the task that fixes it; nothing here
changes the game.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from util import languages
from util.original_values import Originals
from util import rpgmaker_blocks as blocks
from util.rpgmaker_markers import PluginList, comment_markers, lists_mz
from util.rpgmaker_plugin_registry import PluginRegistryError, loaded_entries
from util.rpgmaker_variable_names import data_drawn
from util.rpgmaker_qa_checks import BATTLE_MESSAGES, battler_name_note, runtime
from util.rpgmaker_qa_preflight import (
    STANDARD_FILES,
    pointer,
    preflight,
    read_sources,
    visible_texts,
)
from util.rpgmaker_qa_reach import Reach, event_commands, scripts
from util.runtime_text import without_control_codes
from util.source_text import holds_source, words_left
from util.translation_update_check.installer import is_game_plugin
from util import system

SCHEMA = "rpgmaker-playtest-static-v1"
TEXT_LIMIT = 160
# Texts a grouped problem lists; its count covers them all.
GROUP_TEXT_LIMIT = 20
# Lines the standard help window shows, in MV and MZ.
HELP_ROWS = 2
DESCRIBED_FILES = ("Items.json", "Weapons.json", "Armors.json", "Skills.json")
# Plain-text data files a plugin may read and draw from, such as a CSV of
# song titles, and what separates their cells.
DATA_TEXT_SUFFIXES = (".csv", ".tsv", ".txt")
_CELL_RE = re.compile(r"[,\t]")
# Event commands that give the party an entry, with the file and the parameter
# holding its ID: Change Items, Weapons, Armors and Skill.
_GIVING_COMMANDS = {
    126: ("Items.json", 0),
    127: ("Weapons.json", 0),
    128: ("Armors.json", 0),
    318: ("Skills.json", 3),
}
# A shop's goods and an enemy's drops by type: item, weapon, armor.
_GOODS = ("Items.json", "Weapons.json", "Armors.json")
# The Add Skill trait and the Learn Skill effect.
_ADD_SKILL = 43
_DATA_RE = re.compile(r"\$data(Items|Weapons|Armors|Skills)\s*\[([^\]]*)\]")
_LEARN_RE = re.compile(r"\blearnSkill\s*\(([^)]*)\)")
# gainItem given something other than a $data entry, such as a variable.
_GAIN_RE = re.compile(r"\bgainItem\s*\(\s*(?!\$data)")
# Glyphs Japanese text uses for a hidden word, as in "Day ◯/30".
_PLACEHOLDER_RE = re.compile(r"[◯〇]|○○")
# Codes that put something on screen: a variable's value, an actor's or party
# member's name, an icon and the currency unit.
_SHOWN_CODE_RE = re.compile(r"\\([VNPI])\[(\d+)\]|\\(G)(?![A-Za-z\[])", re.IGNORECASE)
_PLACEHOLDER_NUMBER_RE = re.compile(r"%\d")
_MAP_RE = re.compile(r"Map\d+\.json")
# Event commands whose text the page check reads; the 101 nameplate is its
# fifth parameter.
_PAGE_TEXT = {101: 4, 401: 0, 405: 0, 320: 1, 324: 1, 325: 1}
CODE_SCRIPT = Path(__file__).with_name("code.cjs")
# A plugin string's reach, from most to least likely to show.
LITERAL_REACH = ("drawn", "may-show", "disabled", "uncalled")
# Characters of a plugin string code.cjs reports, as its TEXT_LIMIT.
LITERAL_LIMIT = 160


def reading() -> dict[str, Any]:
    """What the tour and the plugin code check read as source text left, for
    the active source: its words, as a JavaScript pattern, whether only
    phrases count in plugin code, and whether placeholder glyphs such as the ◯ of "Day ◯/30" count, which Japanese text
    uses for a hidden word and a translation from it into another script
    shows as a missing character. A target that shares the source's kanji,
    Chinese, reads only kana as Japanese left (util/source_text)."""
    japanese = languages.active_source() == languages.JAPANESE
    return {
        "pattern": languages.KANA.pattern
        if languages.shares_kanji()
        else languages.source_pattern("playtest"),
        "placeholders": japanese,
        # A Latin source's identifiers fill plugin code, so a string there
        # counts only when it reads as words: two, or one ending a sentence.
        "phrases": not japanese,
    }


def _excerpt(text: Any) -> str:
    text = str(text)
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + "…"


def _problem(kind: str, check: str, file: str, note: str, fix: str, **detail) -> dict:
    return {"kind": kind, "check": check, "file": file, "note": note, "fix": fix} | {
        key: value for key, value in detail.items() if value not in (None, "")
    }


def _shown_codes(text: Any) -> Counter:
    if not isinstance(text, str):
        return Counter()
    return Counter(
        ("\\G" if match.group(3) else f"\\{match.group(1).upper()}[{match.group(2)}]")
        for match in _SHOWN_CODE_RE.finditer(text)
    )


def _original(entry: Any, *keys: Any) -> Any:
    """The `_original` an entry keeps for a field, read through the string keys
    it uses for list indices, or None."""
    value = entry.get("_original") if isinstance(entry, dict) else None
    for key in keys:
        if isinstance(value, dict):
            value = value.get(str(key))
        elif isinstance(value, list) and isinstance(key, int) and key < len(value):
            value = value[key]
        else:
            return None
    return value


class _Given:
    """The described entries something in the game's events or database gives
    the party: Change Items, Weapons, Armors, Skill or Equipment, a shop, an
    enemy's drop, an actor's starting equipment, a class's skills, an Add
    Skill trait, a Learn Skill effect, or an event script naming one. A script
    that picks one by a value may give any entry of its file, and with a data
    file that did not parse any entry may be given. Plugins are not read, so
    what only a plugin gives counts as given by nothing."""

    def __init__(self, documents: dict[str, Any], unread: bool):
        self.documents = documents
        self.ids: dict[str, set[int]] = {name: set() for name in DESCRIBED_FILES}
        self.any: set[str] = set(DESCRIBED_FILES) if unread else set()
        self._database()
        for name, document in documents.items():
            if blocks.EVENT_FILE.fullmatch(name):
                for command in event_commands(document):
                    self._command(command["code"], command["parameters"])
                    for script in scripts(command):
                        if isinstance(script, str):
                            self._script(script)

    def __call__(self, name: str, index: int) -> bool:
        return name in self.any or index in self.ids[name]

    def _give(self, name: str, index: Any) -> None:
        if type(index) is int and index > 0:
            self.ids[name].add(index)

    def _rows(self, name: str):
        rows = self.documents.get(name)
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict):
                yield row

    @staticmethod
    def _each(row: dict[str, Any], key: str):
        values = row.get(key)
        for value in values if isinstance(values, list) else ():
            if isinstance(value, dict):
                yield value

    def _database(self) -> None:
        for actor in self._rows("Actors.json"):
            equips = actor.get("equips")
            for slot, index in enumerate(equips if isinstance(equips, list) else ()):
                # The first slot holds a weapon, and so does a dual wielder's second.
                if slot < 2:
                    self._give("Weapons.json", index)
                if slot > 0:
                    self._give("Armors.json", index)
        for row in self._rows("Classes.json"):
            for learning in self._each(row, "learnings"):
                self._give("Skills.json", learning.get("skillId"))
        for name in ("Actors.json", "Classes.json", "Weapons.json", "Armors.json", "States.json"):
            for row in self._rows(name):
                for trait in self._each(row, "traits"):
                    if trait.get("code") == _ADD_SKILL:
                        self._give("Skills.json", trait.get("dataId"))
        for name in ("Items.json", "Skills.json"):
            for row in self._rows(name):
                for effect in self._each(row, "effects"):
                    if effect.get("code") == _ADD_SKILL:
                        self._give("Skills.json", effect.get("dataId"))
        for enemy in self._rows("Enemies.json"):
            for drop in self._each(enemy, "dropItems"):
                kind = drop.get("kind")
                if type(kind) is int and 1 <= kind <= len(_GOODS):
                    self._give(_GOODS[kind - 1], drop.get("dataId"))

    def _command(self, code: int, parameters: list) -> None:
        if code in _GIVING_COMMANDS:
            name, at = _GIVING_COMMANDS[code]
            if len(parameters) > at:
                self._give(name, parameters[at])
        elif code in (302, 605) and len(parameters) > 1:
            kind = parameters[0]
            if type(kind) is int and 0 <= kind < len(_GOODS):
                self._give(_GOODS[kind], parameters[1])
        elif code == 319 and len(parameters) > 2:
            # Change Equipment by equipment type: 1 is the weapon slot, and a
            # dual wielder's 2 holds a weapon too.
            if parameters[1] in (1, 2):
                self._give("Weapons.json", parameters[2])
            if parameters[1] != 1:
                self._give("Armors.json", parameters[2])

    def _script(self, script: str) -> None:
        named = [(kind + ".json", index) for kind, index in _DATA_RE.findall(script)]
        named += [("Skills.json", index) for index in _LEARN_RE.findall(script)]
        for name, index in named:
            if index.strip().isdigit():
                self._give(name, int(index))
            else:
                self.any.add(name)
        if _GAIN_RE.search(script):
            self.any.update(_GOODS)


class _Checks:
    def __init__(self, game: Path, data: Path):
        self.game = game
        self.data = data
        self.prefix = data.relative_to(game).as_posix()
        self.engine = runtime(data)
        self.problems: list[dict[str, Any]] = []
        self.gaps: list[str] = []
        self.documents: dict[str, Any] = {}

    def path(self, name: str) -> str:
        return f"{self.prefix}/{name}" if self.prefix != "." else name

    def add(self, *args, **detail) -> None:
        self.problems.append(_problem(*args, **detail))

    def starts(self) -> PluginList:
        """Data files that parse, and every plugin js/plugins.js lists."""
        for path in sorted(self.data.glob("*.json"), key=lambda item: item.name):
            try:
                self.documents[path.name] = json.loads(path.read_text(encoding="utf-8-sig"))
            except UnicodeDecodeError:
                self.add(
                    "crash", "json", self.path(path.name),
                    "The game can't read this data file: it is not UTF-8 text.", "game",
                )
            except ValueError as exc:
                self.add(
                    "crash", "json", self.path(path.name),
                    f"The game can't load this data file: {exc.msg} at line "
                    f"{exc.lineno}, column {exc.colno}.", "game", line=exc.lineno,
                    column=exc.colno,
                )
            except OSError as exc:
                self.gaps.append(f"{self.path(path.name)} could not be read: {exc.strerror}.")
        registry = self.data.parent / "js" / "plugins.js"
        if not registry.is_file():
            return PluginList()
        try:
            entries = loaded_entries(registry.read_text(encoding="utf-8-sig"))
        except (PluginRegistryError, ValueError, UnicodeDecodeError) as exc:
            self.add(
                "crash", "plugin-list", self._js("plugins.js"),
                f"The game can't read its plugin list: {exc}", "game",
            )
            return PluginList()
        return PluginList(
            (
                entry for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            ),
            lists_mz(registry),
        )

    def _js(self, name: str) -> str:
        js = (self.data.parent / "js").relative_to(self.game).as_posix()
        return f"{js}/{name}" if js != "." else name

    def japanese(self, entries: PluginList) -> None:
        """Source text left in translated text players read, and placeholder
        glyphs; text never translated comes from preflight. The problem kind
        keeps its saved name, japanese, for every source."""
        markers = comment_markers(entries)
        variables = data_drawn(self.data)
        source = languages.active_source()
        placeholders = reading()["placeholders"]
        for name, document in self.documents.items():
            if name not in STANDARD_FILES and not _MAP_RE.fullmatch(name):
                continue
            for parts, value, kind, translated, original in visible_texts(
                name, document, markers, variables
            ):
                if not isinstance(value, str) or not translated:
                    continue
                location = pointer(parts)
                # A code's argument, such as the font of \fn[和風], is not
                # drawn (util/source_text); a name window's <名前> is. Text
                # left reads against the source, as the engine sends it, and
                # without a Latin source's abbreviations, such as HP.
                shown = without_control_codes(value)
                if words_left(value, original):
                    note = f"{source} is left in this translated text."
                    check = "visible-text"
                elif placeholders and _PLACEHOLDER_RE.search(shown):
                    note = (
                        "A Japanese placeholder glyph is left in this English text; "
                        "English readers take it for a missing character."
                    )
                    check = "placeholder-glyph"
                else:
                    continue
                self.add(
                    "japanese", check, self.path(name), note, "text-qa",
                    pointer=location, text=_excerpt(value), place=kind,
                    identity=f"{name}#{location}",
                )

    def untranslated(
        self, kept: Iterable[dict[str, Any]], originals: Originals | None
    ) -> None:
        """Text never translated, by file or plugin, with its reach, but for
        plugin settings the plugin task keeps in Japanese on purpose; text
        that keeps no source reads against the game's *originals*, as Text
        QA's list does."""
        found = preflight(self.data, {"records": []}, kept, originals)
        for source in read_sources(found):
            kind = source["kind"]
            file = (
                self._js("plugins.js") if kind == "plugin" else self.path(source["file"])
            )
            self.add(
                "japanese", "untranslated", file,
                "This text was never translated."
                if kind == "data"
                else "A plugin shows this text, which was never translated."
                if kind == "plugin"
                else "A plugin reads this data file, whose text was never translated.",
                "translate" if kind == "data" else "plugin-files",
                plugin=source.get("plugin"), count=source["count"],
                reach=source.get("reach"), evidence=source.get("evidence"),
                texts=[
                    {"pointer": row["pointer"], "text": row["text"]}
                    for row in source["texts"][:GROUP_TEXT_LIMIT]
                ],
            )

    def codes(self) -> None:
        """Battle messages and terms that lost a %n or their battler's name,
        and event pages that lost a code their original shows."""
        for name, fields in BATTLE_MESSAGES.get(self.engine, {}).items():
            for index, entry in enumerate(self.documents.get(name) or []):
                if not isinstance(entry, dict):
                    continue
                for field in fields:
                    live = entry.get(field)
                    if not isinstance(live, str):
                        continue
                    source = _original(entry, field)
                    source = source if isinstance(source, str) else live
                    note = battler_name_note(self.engine, live, source)
                    if note:
                        # Text QA's review decides the fix; the reader needs
                        # only what goes wrong.
                        note = note.split("; a battler-name source fix", 1)[0]
                        note = note if note.endswith(".") else note + "."
                        self._code(name, (index, field), live, source, note, "battler-name")
        for name, fields in (
            ("Skills.json", ("message1", "message2")),
            ("States.json", ("message1", "message2", "message3", "message4")),
        ):
            for index, entry in enumerate(self.documents.get(name) or []):
                if isinstance(entry, dict):
                    for field in fields:
                        self._placeholders(name, (index, field), entry.get(field), _original(entry, field))
        system = self.documents.get("System.json")
        messages = (system or {}).get("terms", {}).get("messages") if isinstance(system, dict) else None
        if isinstance(messages, dict):
            for key, live in messages.items():
                self._placeholders(
                    "System.json", ("terms", "messages", key), live,
                    _original(system, "terms", "messages", key),
                )
        for name, document in self.documents.items():
            if blocks.EVENT_FILE.fullmatch(name):
                for path, commands in blocks.command_lists(document):
                    self._page(name, path, commands)

    def _code(self, name, parts, live, source, note, check) -> None:
        location = pointer(parts)
        self.add(
            "codes", check, self.path(name), note, "text-qa", pointer=location,
            text=_excerpt(live), original=_excerpt(source), identity=f"{name}#{location}",
        )

    def _placeholders(self, name, parts, live, source) -> None:
        if not isinstance(live, str) or not isinstance(source, str):
            return
        lost = Counter(_PLACEHOLDER_NUMBER_RE.findall(source)) - Counter(
            _PLACEHOLDER_NUMBER_RE.findall(live)
        )
        if lost:
            codes = " and ".join(sorted(lost))
            self._code(
                name, parts, live, source,
                f"The original shows {codes} here, and this text does not, so "
                "that value never shows.", "placeholder",
            )

    def _page(self, name: str, path: tuple, commands: list) -> None:
        """Codes an event page's original shows and its text lost, counted
        over the page so a code a rewrap moved to another line is not lost."""
        before: Counter = Counter()
        after: Counter = Counter()
        first: dict[str, int] = {}
        for index, command in enumerate(commands):
            if not isinstance(command, dict):
                continue
            code, parameters = blocks.code(command), command.get("parameters")
            if not isinstance(parameters, list):
                continue
            if code == 102 and parameters and isinstance(parameters[0], list):
                texts = parameters[0]
                originals = command.get("_original")
                originals = originals if isinstance(originals, list) else None
            elif code in _PAGE_TEXT and len(parameters) > _PAGE_TEXT[code]:
                texts = [parameters[_PAGE_TEXT[code]]]
                originals = [command["_original"]] if "_original" in command else None
            else:
                continue
            for at, text in enumerate(texts):
                shown = _shown_codes(text)
                after += shown
                if originals is not None and at < len(originals):
                    original = _shown_codes(originals[at])
                elif holds_source(text):
                    # Never translated: it is its own original.
                    original = shown
                else:
                    # English the engine added beside a translated line.
                    original = Counter()
                before += original
                for value in original:
                    first.setdefault(value, index)
        lost = before - after
        if not lost:
            return
        codes = sorted(lost)
        command = min(first[value] for value in codes)
        location = pointer(path + (command,))
        self.add(
            "codes", "event-codes", self.path(name),
            f"The original of this page shows {' and '.join(codes)}, which its "
            "English dropped, so that name, value or icon never shows.",
            "text-qa", pointer=location, codes=codes,
            text=_excerpt(_page_text(commands[command])),
            identity=f"{name}#{location}",
        )

    def descriptions(self) -> None:
        """Descriptions with more lines than the standard help window shows,
        for the tour to look at: a plugin may draw the help its own way or
        give the window more lines. One nothing in the game's events or
        database gives is marked, as players may never see it."""
        unread = {path.name for path in self.data.glob("*.json")} - self.documents.keys()
        given = _Given(self.documents, bool(unread))
        for name in DESCRIBED_FILES:
            for index, entry in enumerate(self.documents.get(name) or []):
                text = entry.get("description") if isinstance(entry, dict) else None
                if not isinstance(text, str) or not text.strip():
                    continue
                rows = len(text.rstrip("\n").split("\n"))
                if rows > HELP_ROWS:
                    location = pointer((index, "description"))
                    self.add(
                        "fit", "help-rows", self.path(name),
                        f"This description has {rows} lines, and the standard help "
                        f"window shows {HELP_ROWS}, so the rest is cut off.",
                        "text-qa", pointer=location, text=_excerpt(text), rows=rows,
                        identity=f"{name}#{location}",
                        given=None if given(name, index) else False,
                    )

    def data_text(self) -> dict[str, list[str]]:
        """The cells holding source text of each plain-text file under the
        data folder, by its path, for the tour to tie what a plugin draws
        from one to its file."""
        found: dict[str, list[str]] = {}
        for path in sorted(self.data.rglob("*")):
            if path.suffix.lower() not in DATA_TEXT_SUFFIXES or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            cells = {
                cell.strip().strip('"').strip()
                for line in text.splitlines()
                for cell in _CELL_RE.split(line)
            }
            held = sorted(cell for cell in cells if holds_source(cell))
            if held:
                found[self.path(path.relative_to(self.data).as_posix())] = held
        return found

    def plugin_code(
        self,
        plugins: list[dict[str, Any]],
        reach: Reach,
        kept: Iterable[dict[str, Any]] = (),
    ) -> None:
        """Plugins that do not compile, and source text in their code but for
        those *kept* names. DazedTL's own update check is no game text."""
        plugins = [entry for entry in plugins if is_game_plugin(entry["name"])]
        if not plugins:
            return
        node = shutil.which("node")
        acorn = _acorn()
        if not node or not acorn:
            self.gaps.append(
                "Plugin code was not checked: it needs the app's Node runtime "
                "and Acorn parser."
            )
            return
        js = self.data.parent / "js"
        core = sorted(js.glob("rmmz_*.js")) or sorted(js.glob("rpg_*.js"))
        request = {
            "acorn": str(acorn),
            "core": [str(path) for path in core],
            "tokens": sorted(reach.script_names()),
            "source": reading(),
            "plugins": [
                {
                    "name": entry["name"],
                    "file": str(js / "plugins" / f"{entry['name']}.js"),
                    "parameters": entry.get("parameters") or {},
                    "commands": sorted(reach.commands(entry["name"])),
                }
                for entry in plugins
            ],
        }
        try:
            response = system.run(
                [node, str(CODE_SCRIPT)],
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                timeout=120 + 5 * len(plugins),
                check=False,
            )
            results = json.loads(response.stdout) if not response.returncode else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            results = None
        if not isinstance(results, list):
            self.gaps.append("Plugin code was not checked: the code reader failed.")
            return
        settled = {
            (literal["file"], literal["line"], _shown_literal(literal)) for literal in kept
        }
        for result in results:
            name = result["name"]
            file = self._js(f"plugins/{name}.js")
            if "missing" in result:
                self.add(
                    "crash", "plugin-missing", file,
                    f"The plugin list turns on {name}, whose file is missing, so the "
                    "game stops at its error screen when it starts.", "game",
                    plugin=name,
                )
            elif "issue" in result:
                issue = result["issue"]
                self.add(
                    "crash", "plugin-syntax", file,
                    f"This plugin does not compile: {issue['message']}. The game "
                    "stops at its error screen when it loads it.", "game",
                    plugin=name, line=issue["line"], column=issue["column"],
                    text=issue["code"],
                )
            elif "unreadable" in result:
                self.gaps.append(
                    f"{file} compiles, but its {languages.active_source()} strings were not read: "
                    f"{result['unreadable']}."
                )
            else:
                literals = [
                    literal
                    for literal in result["literals"]
                    if (file, literal["line"], literal["text"]) not in settled
                ]
                if literals:
                    self._literals(name, file, literals, reach)

    def _literals(self, name, file, literals, reach: Reach) -> None:
        """One problem a plugin for its source text strings and one for its
        placeholder glyphs, each listing its strings with their reach."""
        state, evidence = reach.plugin(name)
        groups: dict[bool, list[dict[str, Any]]] = {}
        for literal in literals:
            # A plugin nothing runs shows none of its strings.
            if state == "uncalled":
                literal = {**literal, "reach": "uncalled", "evidence": evidence}
            groups.setdefault(bool(literal.pop("glyph", False)), []).append(literal)
        for glyph, texts in sorted(groups.items()):
            reaches = Counter(text["reach"] for text in texts)
            self.add(
                "japanese", "placeholder-glyph" if glyph else "plugin-text", file,
                "A Japanese placeholder glyph is left in this plugin's English text."
                if glyph else f"{languages.active_source()} is left in this plugin's code.",
                "plugin-files", plugin=name, count=len(texts),
                reach=next(value for value in LITERAL_REACH if reaches[value]),
                reaches=dict(reaches), texts=texts,
            )


def _page_text(command: dict[str, Any]) -> str:
    parameters = command.get("parameters") or []
    code = blocks.code(command)
    if code == 102 and parameters and isinstance(parameters[0], list):
        return " / ".join(str(value) for value in parameters[0])
    position = _PAGE_TEXT.get(code, 0)
    return str(parameters[position]) if len(parameters) > position else ""


def _shown_literal(literal: dict[str, Any]) -> str:
    """A string Plugin files found as code.cjs reports it: a template's
    expressions as "…", and cut short at its limit."""
    value = literal["value"]
    if literal.get("kind") == "template":
        parts, depth, at = [], 0, 0
        while at < len(value):
            if depth:
                depth += {"{": 1, "}": -1}.get(value[at], 0)
                at += 1
            elif value.startswith("${", at):
                parts.append("…")
                depth, at = 1, at + 2
            else:
                parts.append(value[at])
                at += 1
        value = "".join(parts)
    return value if len(value) <= LITERAL_LIMIT else value[:LITERAL_LIMIT] + "…"


def _acorn() -> Path | None:
    """The app's Acorn package, beside the engine in DazedTL's checkout."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "app" / "node_modules" / "acorn"
        if (candidate / "package.json").is_file():
            return candidate
    return None


def static_checks(
    game_root: str | Path,
    data_root: str | Path,
    kept: Iterable[dict[str, Any]] = (),
    literals: Iterable[dict[str, Any]] = (),
    originals: Originals | None = None,
) -> dict[str, Any]:
    """Every static problem in a game, with what the checks could not read.
    File paths are relative to the game folder; *kept* names the plugin
    settings and *literals* the strings in plugin code, each as its file,
    line, kind and value, that the plugin task keeps in Japanese on purpose.
    *originals*, the game's original files where the app recorded them, give
    text that keeps no source its source (util/original_values)."""
    game = Path(game_root).expanduser().resolve()
    data = Path(data_root).expanduser().resolve()
    if game not in data.parents:
        raise ValueError("The data folder must be inside the game folder.")
    checks = _Checks(game, data)
    entries = checks.starts()
    reach = Reach(data, entries)
    for name, document in checks.documents.items():
        reach.scan(name, document)
    checks.japanese(entries)
    checks.untranslated(kept, originals)
    checks.codes()
    checks.descriptions()
    checks.plugin_code(list(entries.loaded()), reach, literals)
    return {
        "schema": SCHEMA,
        "engine": checks.engine,
        "problems": checks.problems,
        "gaps": checks.gaps,
        "data_text": checks.data_text(),
    }
