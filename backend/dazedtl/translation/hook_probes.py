"""Reports whether a runtime hook shows English for every exported line of an
Assistant-led patch that carries one: DazedTL writes each line as the game
shows it, every placeholder the game fills filled with a value no line holds
(`hook-probes`); the game's own self-test looks each one up through the hook's
store and gate and writes what it would show; and `hook-probes --check` judges
those answers and binds them to the export and the plugin's files. What it
judged is a fact in the project's state (`view`) and in the patch's record
(`packaged`), which the assistant acts on and reports: no screen shows it and
nothing waits for it (user, 2026-11-29). Only `check` sets it: the record is
kept outside the game the assistant works in and signed as an approval is
(approval).

A launch check's look starts the game as its player does, so it is a start
the self-test answers on; the look reports whether the answers came, with
this module's reader (`answering`), and judges nothing.

A whole-string key a game fills before showing it, as Labyrinth City Asylum
filled `報酬{0}ゴールドをもらった。` with string.Format, misses once filled
while its unfilled lookup hits; the filled probe is what tells them apart.

A project translated before there were probes shows nothing of them until its
next new translations (`expected_from_now`), which reopen injection, QA and
the patch, or until they are checked.
"""

import json
import re
import unicodedata
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

from util.languages import UNTRANSLATED_TEXT

from dazedtl import system
from dazedtl.freshness import Digests
from dazedtl.storage import write_bytes, write_json

from . import approval
from .files import bound, digest, project_path, read_json, unchanged
from .project import WORK
from .results import EXPORT, exported_translations

# The probe list and the self-test's answers live in the game's own DazedTL
# work folder, which no patch carries and no player has, so the self-test
# runs only on the translator's computer. Each line is one flat JSON object,
# which a plugin reads with its translation files' reader.
PROBES = WORK + "/work/hook-probes.jsonl"
RESULTS = WORK + "/work/hook-results.jsonl"
# The project's records: the judged answers, and the mark that new
# translations reached the export since there were probes.
EVIDENCE = "hook-probes.json"
EXPECTED = "hook-probes-required.json"
# Raise when what makes an answer clean changes (problem), so answers judged
# by older rules are judged again.
VERSION = 1
# Where a patch's BepInEx plugins live; a patch carrying one looks the game's
# text up at run time.
PLUGINS = "bepinex/plugins/"
# What `check` found, one fact each; `clean` and `unclean` say how many lines
# (_words).
STATUS = {
    "not-run": "Not run",
    "outdated": "Out of date: the text or the plugin changed",
    "unjudged": "Could not be judged",
}
JUDGED = ("clean", "unclean")
# How many unclean lines the helper names, and the evidence keeps.
NAMED = 20
KEPT = 50

# A .NET composite format item, {index[,alignment][:format]}, which the code
# fills before the text reaches the screen; doubled braces are literal ones.
FORMAT_ITEM = re.compile(r"(?<!\{)\{(\d+)(?:,(-?\d+))?(?::([^{}]*))?\}(?!\})")
# Markup a text component reads as it is, never a value the code fills in:
# a rich-text tag such as <color=red> and a backslash code such as \C[2].
MARKUP = re.compile(r"<[^<>]+>|\\.*", re.DOTALL)
UNTRANSLATED = re.compile(UNTRANSLATED_TEXT)
DIGITS = re.compile(r"\d+", re.ASCII)
# The first value a placeholder takes: three digits, so no value holds
# another and a thousands separator stays out of most formats.
FIRST_VALUE = 101

# What an exported game's text index holds and the saved judgements, as polls
# read them, each while its file holds.
_parts = Digests(limit=64)
_records = Digests(limit=64)


class Unjudged(ValueError):
    """Why the self-test's answers could not be judged: the message is the
    assistant's next step; `reason` says it in the user's terms."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def covered(paths):
    """Whether a patch of runtime *paths* looks the game's English up at run
    time, which the self-test then answers for: it carries a BepInEx plugin."""
    return any(path.casefold().endswith(".dll") for path in looked_up(paths))


def looked_up(paths):
    """The files of a patch of runtime *paths* a hook's lookup reads, which
    are all this module asks of it."""
    return [path for path in paths if path.casefold().startswith(PLUGINS)]


def expected_from_now(workspace, project_id):
    """Marks that new translations reached the project's export, after which
    a covered patch whose probes were not run says so."""
    path = _record(workspace, project_id, EXPECTED)
    if not path.exists():
        write_json(path, {"version": 1})


def forget(workspace, project_id):
    """Drops what was judged and expected, as when the game goes back to its
    original."""
    for name in (EVIDENCE, EXPECTED):
        system.unlink(_record(workspace, project_id, name), missing_ok=True)


def write(source, paths, held):
    """Writes the probe list of the game at *source* from its current export
    (one probe per translated unit); *held* gives the compiled requests of
    fingerprints, which hold each unit's protected tokens."""
    _covering(paths)
    _units, probed, content = _current(source, held)
    if not probed:
        raise ValueError(
            "Export the translated units first: the probes are the export's lines as the game shows them."
        )
    write_bytes(project_path(source, PROBES, exists=False), content)
    return {
        "probes": PROBES,
        "lines": len(probed),
        "results": RESULTS,
        "next": "Start the game once with the plugin installed, as a launch-check "
        "look that starts it does, its report saying whether it answered: its "
        "self-test reads "
        + PROBES
        + " and writes what the game would show for each line to "
        + RESULTS
        + ". Then run hook-probes --check.",
    }


def answering(source, paths):
    """For a start of the game at *source*, as a launch check's look is one,
    with the patch of runtime *paths*: a function that, called once the start
    ended, returns whether the self-test wrote answers during it and for how
    many of the listed probes, with a sentence saying so. None for a patch no
    hook looks its text up for, or with no probe list written. It judges
    nothing and keeps nothing: only `check` does."""
    if not covered(paths):
        return None
    try:
        listed = project_path(source, PROBES, exists=False).read_bytes()
        results = project_path(source, RESULTS, exists=False)
    except OSError, ValueError:
        return None
    ids = set()
    for line in listed.decode("utf-8", "replace").splitlines():
        try:
            probe = json.loads(line)
        except ValueError:
            continue
        if isinstance(probe, dict) and isinstance(probe.get("id"), str):
            ids.add(probe["id"])
    before = _stamp(results)
    said = "The hook's self-test wrote"

    def answered():
        facts = {"listed": len(ids), "written": False, "answered": 0}
        if _stamp(results) in (None, before):
            return facts, f"{said} no answers during this start."
        facts["written"] = True
        try:
            probes, answers = _answers(results.read_bytes())
        except OSError, Unjudged:
            return (
                {**facts, "unread": True},
                f"{said} answers during this start that DazedTL could not read.",
            )
        if probes != digest(listed):
            return (
                {**facts, "earlier": True},
                f"{said} answers during this start to an earlier probe list.",
            )
        facts["answered"] = len(ids & set(answers))
        return facts, (
            f"{said} answers during this start for {facts['answered']:,} of the "
            f"{len(ids):,} listed probes."
        )

    return answered


def _stamp(path):
    """What tells one writing of *path* from another, None while it is
    missing."""
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size, info.st_ino)


def check(workspace, project_id, source, paths, held, keep=""):
    """Judges the self-test's answers to the current probe list and saves what
    it found, bound to the export and the plugin's files, for `view`. Answers
    it can't judge, such as ones to another probe list or older than a plugin
    file, are refused and saved as that, unless an earlier judgement stands
    for the same files. *keep* names the Japanese marks this game's English
    keeps on purpose, such as Labyrinth City Asylum's ＜＞ around telepathy:
    punctuation and symbols only, saved with the judgement and named in its
    answer."""
    _covering(paths)
    kept = _kept(keep)
    units, probed, content = _current(source, held)
    if not probed:
        raise ValueError(
            "Export the translated units first: the probes are the export's lines as the game shows them."
        )
    try:
        files, answers = _answered(source, paths, content)
    except Unjudged as refusal:
        if _state(_saved(workspace, project_id), source, paths) not in JUDGED:
            _save(
                workspace,
                project_id,
                files=bound(source, [*_export_files(source), *_plugin(source, paths)]),
                reason=refusal.reason,
            )
        raise
    unclean = [
        {
            "unit": units[identity]["source_id"],
            "source": units[identity]["source"],
            "problem": reason,
        }
        for identity, probe in probed.items()
        if (
            reason := (
                problem(probe, answers[identity], kept)
                if identity in answers
                else "the self-test gave no answer for it"
            )
        )
    ]
    _save(
        workspace,
        project_id,
        files=files,
        kept=kept,
        lines=len(probed),
        unclean=len(unclean),
        problems=unclean[:KEPT],
    )
    return {
        "lines": len(probed),
        "kept": kept,
        "unclean": len(unclean),
        "problems": unclean[:NAMED],
        "next": (
            "Fix these lines in the plugin's store, start the game again so its self-test answers, then run hook-probes --check. "
            "Nothing waits for it: report plainly any line you could not fix, and go on."
            if unclean
            else "Recorded: every line comes back as clean English, so go on."
        ),
    }


def view(workspace, project_id, source, paths):
    """What `check` last judged of the patch of runtime *paths*, for the
    assistant: one fact (its `state`), and what it says (`status`). None for a
    patch no hook looks text up for, and for one translated before there were
    probes that was never checked."""
    if not covered(paths) or not any(
        _record(workspace, project_id, name).exists() for name in (EVIDENCE, EXPECTED)
    ):
        return None
    saved = _saved(workspace, project_id)
    fact = _fact(saved, _state(saved, source, paths))
    standing = fact["state"] in JUDGED
    return {
        "state": fact["state"],
        "status": _words(fact),
        "reason": saved["reason"] if fact["state"] == "unjudged" else "",
        "checked_at": fact["at"],
        "kept": saved["kept"] if standing else "",
        "unclean": fact["unclean"],
        "problems": saved["problems"] if standing else [],
    }


def packaged(workspace, project_id, source, paths):
    """The fact `view` gives, as a patch's own record keeps it."""
    if view(workspace, project_id, source, paths) is None:
        return None
    saved = _saved(workspace, project_id)
    return _fact(saved, _state(saved, source, paths))


def delivered(fact):
    """What a patch's record says of its probes, as `packaged` wrote it; None
    for a patch that has none."""
    return {"status": _words(fact), "at": fact["at"]} if fact else None


def probes(units):
    """One probe per unit, by unit ID: its speaker, the text the game shows
    (`text`), each placeholder filled, and the values the English must hold
    (`values`). *units* are the export's rows, each with its `id`, `source`,
    `speaker`, optional `translation` and protected `tokens`. A placeholder is
    a format item of the source, or a token that is no markup; repeated, it
    takes the same value, and no unit's source or translation holds one."""
    units = list(units)
    # A value is digits, so only a run of digits can hold one; full-width
    # digits read as the ASCII ones they show.
    runs = [
        run
        for unit in units
        for key in ("source", "translation")
        if isinstance(unit.get(key), str)
        for run in DIGITS.findall(unicodedata.normalize("NFKC", unit[key]))
    ]
    free = _Free(runs)
    return {
        unit["id"]: {"speaker": unit.get("speaker"), **_filled(unit, free)}
        for unit in units
    }


def problem(probe, shown, kept=""):
    """Why the game's answer *shown* for *probe* is no clean English, in the
    assistant's terms, or None: no English (a miss), a carriage return, text
    still untranslated by the skill's class, other than the *kept* marks the
    game's English keeps on purpose, or a filled value it drops. A line
    holding no untranslated text needs no English of its own."""
    if shown is None and not UNTRANSLATED.search(probe["text"]):
        return None
    if shown is None or not shown.strip():
        return "the game finds no English for it"
    if "\r" in shown:
        return "its English holds a carriage return"
    if marks := [mark for mark in UNTRANSLATED.findall(shown) if mark not in kept]:
        return "its English still shows " + "".join(dict.fromkeys(marks))
    if lost := [
        value
        for value in probe["values"]
        if not re.search(rf"(?<!\d){re.escape(value)}(?!\d)", shown)
    ]:
        return "its English drops the value the game fills in (" + ", ".join(lost) + ")"
    return None


class _Free:
    """The values no run of digits in *runs* holds, from FIRST_VALUE up,
    found as a probe first needs them."""

    def __init__(self, runs):
        self.runs = set(runs)
        self.held = {}
        self.values = []
        self.candidates = map(str, count(FIRST_VALUE))

    def __getitem__(self, index):
        while len(self.values) <= index:
            value = next(self.candidates)
            if value not in self._held(len(value)):
                self.values.append(value)
        return self.values[index]

    def _held(self, length):
        """Every run of *length* digits the runs hold."""
        if length not in self.held:
            self.held[length] = {
                run[start : start + length]
                for run in self.runs
                for start in range(len(run) - length + 1)
            }
        return self.held[length]


def _filled(unit, free):
    values = {}
    shown = []

    def value(key):
        if key not in values:
            values[key] = free[len(values)]
        return values[key]

    def item(match):
        index, alignment, spec = match.groups()
        text = _formatted(value(("item", index)), spec)
        shown.append(text)
        width = int(alignment or 0)
        return text.rjust(width) if width > 0 else text.ljust(-width)

    text = FORMAT_ITEM.sub(item, unit["source"])
    if shown:
        # string.Format shows a doubled brace as one.
        text = text.replace("{{", "{").replace("}}", "}")
    for token in dict.fromkeys(unit.get("tokens") or ()):
        if FORMAT_ITEM.fullmatch(token) or MARKUP.fullmatch(token) or token not in text:
            continue
        shown.append(value(("token", token)))
        text = text.replace(token, shown[-1])
    return {"text": text, "values": list(dict.fromkeys(shown))}


def _formatted(value, spec):
    """*value*, a whole number's digits, as .NET shows it by a standard
    numeric format *spec* (D, F, N or X, with an optional precision); any
    other spec shows the digits as they are."""
    kind, digits = (spec[0].upper(), spec[1:]) if spec else ("", "")
    if not digits.isdigit() and digits:
        return value
    number = int(value)
    if kind == "D":
        return value.zfill(int(digits or 0))
    if kind == "F":
        return f"{number:.{int(digits or 2)}f}"
    if kind == "N":
        return f"{number:,.{int(digits or 2)}f}"
    if kind == "X":
        return format(number, spec[0]).zfill(int(digits or 0))
    return value


def _saved(workspace, project_id):
    """What `check` saved by these rules, empty before it did; a record it
    didn't, such as a damaged one or one an earlier DazedTL left unsigned,
    reads as answers that could not be judged."""
    path = _record(workspace, project_id, EVIDENCE)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}

    def read():
        try:
            receipt = approval.opened(workspace, read_json(path))
        except OSError, ValueError:
            receipt = None
        if (
            receipt is None
            or receipt.get("kind") != EVIDENCE
            or receipt.get("version") != VERSION
            or receipt.get("project_id") != project_id
        ):
            return {"reason": "Its saved result can't be read.", "at": None}
        return receipt

    return _records.remember(str(path), info, read)


def _save(workspace, project_id, **judged):
    write_json(
        _record(workspace, project_id, EVIDENCE),
        approval.sealed(
            workspace,
            {
                "kind": EVIDENCE,
                "version": VERSION,
                "project_id": project_id,
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
                **judged,
            },
        ),
    )


def _state(saved, source, paths):
    """The one fact *saved* is at, for the export and the plugin as they are."""
    if not saved:
        return "not-run"
    if "files" in saved:
        try:
            current = {*_export_files(source), *_plugin(source, paths)}
            if current != set(saved["files"]) or not unchanged(source, saved["files"]):
                return "outdated"
        except OSError, ValueError:
            return "outdated"
    if "lines" not in saved:
        return "unjudged"
    return "unclean" if saved["unclean"] else "clean"


def _fact(saved, state):
    """What a patch's record keeps of *saved*. A judgement that says nothing
    of what is there now keeps only that it is out of date."""
    standing = state in JUDGED
    return {
        "state": state,
        "at": saved["at"] if standing or state == "unjudged" else None,
        "lines": saved["lines"] if standing else 0,
        "unclean": saved["unclean"] if standing else 0,
        "example": saved["problems"][0]["source"] if state == "unclean" else "",
    }


def _words(fact):
    """What a fact says."""
    total, unclean = fact["lines"], fact["unclean"]
    if fact["state"] == "clean":
        lines = "The one line" if total == 1 else f"All {total:,} lines"
        return f"{lines} translated cleanly"
    if fact["state"] == "unclean":
        lines = "line" if total == 1 else "lines"
        return (
            f"{unclean:,} of {total:,} {lines} not translated cleanly, such as "
            + _quoted(fact["example"])
        )
    return STATUS[fact["state"]]


def _kept(keep):
    """The marks of *keep* the class holds, once each, refusing any that is
    no punctuation mark or symbol, such as kana or kanji, which an English
    line never keeps. A mark the class already leaves out, such as ～ or ―,
    has nothing to keep."""
    marks = "".join(dict.fromkeys(keep or ""))
    if wrong := [mark for mark in marks if unicodedata.category(mark)[0] not in "PS"]:
        raise ValueError(
            "--keep takes only the Japanese punctuation and symbols this game's English keeps on purpose, "
            "such as ＜＞, never kana, kanji or other letters: "
            + "".join(wrong)
            + " is not one."
        )
    return "".join(mark for mark in marks if UNTRANSLATED.fullmatch(mark))


def _covering(paths):
    if not covered(paths):
        raise ValueError(
            "The patch carries no BepInEx plugin, so nothing looks its text up at run time and there is nothing to probe."
        )


def _current(source, held):
    """The export's translated rows and their probes, by row ID, and the
    probe list's bytes."""
    rows = exported_translations(source)
    requests = held({row["request_sha256"] for row in rows if "request_sha256" in row})
    units = {}
    for row in rows:
        request = requests.get(row.get("request_sha256")) or {}
        rule = request.get("constraints", {}).get(row["source_id"], {})
        units[row["id"]] = {**row, "tokens": rule.get("tokens", [])}
    probed = probes(units.values())
    lines = [
        json.dumps(
            {
                "id": identity,
                "unit": units[identity]["source_id"],
                **({"speaker": probe["speaker"]} if probe["speaker"] else {}),
                "text": probe["text"],
            },
            ensure_ascii=False,
        )
        for identity, probe in probed.items()
    ]
    return units, probed, "".join(line + "\n" for line in lines).encode("utf-8")


def _answered(source, paths, content):
    """The self-test's answers to the probe list *content* (_answers), and the
    files they stand for; refuses answers that can't be judged."""
    listed = project_path(source, PROBES, exists=False)
    if not listed.is_file() or listed.read_bytes() != content:
        raise Unjudged(
            "The probe list is missing or was written for an earlier export. "
            "Run hook-probes, then start the game once so its self-test answers it.",
            "The game has not answered for the current text.",
        )
    path = project_path(source, RESULTS, exists=False)
    if not path.is_file():
        raise Unjudged(
            "No self-test answers yet: start the game once with the plugin installed, so its self-test writes "
            + RESULTS
            + ", then run hook-probes --check.",
            "The game has not answered yet.",
        )
    written = path.stat()
    answered, answers = _answers(path.read_bytes())
    if answered != digest(content):
        raise Unjudged(
            "The self-test answered an earlier probe list. Start the game again so it answers this one.",
            "The game has not answered for the current text.",
        )
    plugin = _plugin(source, paths)
    files = bound(source, [*_export_files(source), *plugin])
    if any(files[relative][1] > written.st_mtime_ns for relative in plugin):
        raise Unjudged(
            "The plugin's files changed after the self-test ran. Start the game again so it answers with them.",
            "The plugin changed after the game answered.",
        )
    return files, answers


def _answers(content):
    """The probe list's SHA-256 the self-test answered and what it would
    show for each probe it answered, None for a miss."""
    try:
        lines = [
            json.loads(line)
            for line in content.decode("utf-8-sig").splitlines()
            if line.strip()
        ]
    except ValueError as error:
        raise Unjudged(
            "The self-test's answers can't be read; start the game again so it writes them anew.",
            "The game's answers can't be read.",
        ) from error
    if (
        not lines
        or not isinstance(lines[0], dict)
        or not isinstance(lines[0].get("probes"), str)
    ):
        raise Unjudged(
            "The self-test's answers name no probe list; start the game again with a current plugin.",
            "The game's answers can't be read.",
        )
    answers = {}
    for line in lines[1:]:
        if not isinstance(line, dict) or not isinstance(line.get("id"), str):
            continue
        shown = line.get("shown")
        answers[line["id"]] = shown if isinstance(shown, str) else None
    return lines[0]["probes"], answers


def _export_files(source):
    """The game's text export, its index and the parts that names."""
    index = project_path(source, EXPORT)

    def parts():
        value = read_json(index)
        named = value.get("parts") if isinstance(value, dict) else None
        named = named if isinstance(named, list) else []
        return [part for part in named if isinstance(part, str)]

    return [EXPORT, *_parts.remember(str(index), index.lstat(), parts)]


def _plugin(source, paths):
    """The patch's files in its BepInEx plugins folder, which a lookup reads."""
    return [
        relative
        for relative in looked_up(paths)
        if project_path(source, relative, exists=False).is_file()
    ]


def _record(workspace, project_id, name):
    return Path(workspace) / "translation/projects" / project_id / name


def _quoted(text):
    line = re.sub(r"\r\n|\r|\n", " ", text)
    return "“" + (line if len(line) <= 30 else line[:30] + "…") + "”"
