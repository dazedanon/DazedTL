"""The layout check's text boxes: every box an RPG Maker MV/MZ game draws
text in, each with its own width, as the hidden window finds them
(harness/page.js, "boxes"), and the record of what each one proved.

A text box is a window a screen draws text in, counted apart for each Line
widths entry its text is fitted to, since one game can have several of
different widths (the user, 2026-11-29: "some games can have multiple
windows with different max widths", meaning "message boxes (item
descriptions, dialogue windows, plugins, menus, etc etc)"). The check
reports facts and never a verdict: each box's place, its room in pixels and
in the characters Line widths count, its tightest translated line with the
room that leaves, and its capture; a box nothing could show reads not seen,
with why. Where several boxes take one entry, the narrowest is that entry's
budget, and a box narrower than the width its text was fitted to, or than
its widest line where nothing fits its text, is named with both numbers.

One record per box keeps what was proven (`Record`). Asked again while the
game's files, the widths and its language are as the record has them, the
check starts nothing and answers from it; otherwise it measures the boxes
again and shows only those that are new, whose room or font changed, or
whose tightest line changed (`due` in page.js), and says why it skipped
each other one. A check that stopped before every screen keeps what it
proved and answers no later ask. The user, 2026-11-28: "it needs to be
efficiently used as we don't want to bottleneck screenchecking every little
thing".
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from util import rpgmaker_blocks as blocks
from util import rpgmaker_rewrap as rewrap
from util import system
from util.freshness import Basis, compare
from util.game_settings import MIN_WRAP_WIDTH
from util.rpgmaker_screens import choice_sets

# The record's version: raise it when the same game would prove other boxes.
VERSION = 1
AREAS = ("width", "faceWidth", "listWidth", "noteWidth")
# Translated lines per kind of box the window measures, widest first as
# Line widths count them; it shows the one that draws widest.
CANDIDATES = 12
# Prose the window measures in each box's font, which turns its room into
# the characters Line widths count: the widest of as many lines as a probe
# shows, each as long as the box's entry, as the probes measure them, or
# this long for a box nothing fits.
SAMPLE_CELLS = 100
SAMPLE_LINES = 4
# The check's stops after its probes: the map's boxes, then every screen's.
STOPS = (
    {"id": "boxes-map", "title": "Message boxes"},
    {"id": "boxes-screens", "title": "Every screen's text boxes"},
)
_EVENT_FILES = ("CommonEvents.json", "Troops.json")
# Escape codes, as page.js `plain` removes them before it compares text.
_CODE = re.compile(r"[\x1b\\](?:[A-Za-z]+(?:\[[^\]]*\])?|.)")


def squash(text: str) -> str:
    """Text without its escape codes, spacing or case, as page.js `squash`
    compares what a window drew with the game's fitted lines."""
    return re.sub(r"\s+", "", _CODE.sub("", str(text))).lower()


def basis(data: Path, widths: dict[str, Any], target: str) -> Basis:
    """What a check proves boxes from: the game's code, fonts, pages and
    data, the widths asked about and the language shown."""
    web = Path(data).parent
    return Basis(
        VERSION,
        {
            "code": _digest(web, [web / "js", web / "fonts", web / "css", web / "index.html"]),
            "data": _digest(web, [Path(data)]),
        },
        {"widths": dict(sorted(widths.items())), "target": target},
    )


def _digest(root: Path, paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for top in paths:
        files = [top] if top.is_file() else sorted(top.rglob("*")) if top.is_dir() else []
        for path in files:
            if path.is_file():
                digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
                with system.open_read(path) as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def samples(widths: dict[str, int], lines) -> dict[str, dict[str, Any]]:
    """The prose each box's room is counted in, by its Line widths entry
    ("" for a box nothing fits): *lines(cells, count)* gives prose lines
    exactly that many cells long, as the probes show."""
    found = {"": {"cells": SAMPLE_CELLS, "lines": lines(SAMPLE_CELLS, SAMPLE_LINES)}}
    for area in AREAS:
        if widths.get(area):
            found[area] = {"cells": widths[area], "lines": lines(widths[area], SAMPLE_LINES)}
    return found


def plan(
    data: Path,
    target: str,
    rows: int,
    sample: dict[str, dict[str, Any]],
    record: Record,
) -> dict[str, Any]:
    """What the window shows and measures: the widest messages without and
    with a face, speakers' names and choice lists, each a few candidates it
    measures in the game's own windows, the game's fitted lines by their
    words, the prose its boxes' rooms are counted in (`samples`), and what
    the record proved, so it captures only boxes that changed."""
    messages: dict[str, list[tuple[int, dict]]] = {"width": [], "faceWidth": []}
    names: dict[str, tuple[int, dict]] = {}
    fitted: dict[str, str] = {}
    for path in sorted(Path(data).glob("*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        for area, line in rewrap.fitted_lines(document, path.name):
            fitted.setdefault(squash(line), area)
        if not (path.name in _EVENT_FILES or (path.name.startswith("Map") and path.stem[3:].isdigit())):
            continue
        for _parts, commands in blocks.command_lists(document):
            for block in blocks.blocks(commands):
                if block.kind == blocks.MESSAGE and block.head is not None and block.rows:
                    _message(commands, block, rows, target, messages, names)
    choices = sorted(
        (
            (_rank(choice["choices"], target), choice)
            for choice in choice_sets(data)
            if any(text.strip() for text in choice["choices"])
        ),
        key=lambda pair: -pair[0],
    )
    return {
        "messages": {area: _widest(found) for area, found in messages.items()},
        "names": [
            name for _width, name in sorted(names.values(), key=lambda pair: -pair[0])
        ][: CANDIDATES * 4],
        "choices": [choice for _width, choice in choices[:CANDIDATES]],
        "fitted": {line: area for line, area in fitted.items() if line},
        "sample": sample,
        "proven": record.proven(),
        # Which entries the game has text for, for the budgets; not the page's.
        "areas": sorted(
            {area for area, found in messages.items() if found}
            | {area for area in fitted.values() if area in AREAS},
            key=AREAS.index,
        ),
    }


def _translated(text: str, target: str) -> bool:
    return bool(str(text).strip()) and not rewrap.untranslated(text, None, target)


# Translated text ranks above any untranslated: a game not translated yet
# still shows its boxes, in its own language.
_TRANSLATED = 10_000


def _rank(texts: Iterable[str], target: str) -> int:
    """How wide the widest of *texts* is, as Line widths count it, its
    translated texts first."""
    texts = [text for text in texts if str(text).strip()]
    translated = [text for text in texts if _translated(text, target)]
    return max(map(rewrap.visible_width, translated or texts), default=0) + (
        _TRANSLATED if translated else 0
    )


def _message(commands, block, rows, target, messages, names) -> None:
    """A message as its Show Text shows it, by the widest row it holds, and
    the names its speaker and name codes give."""
    head = commands[block.head].get("parameters") or []
    lines = "\n".join(blocks.text(commands[at]) for at in block.rows).split("\n")
    if not lines or rewrap.marked(lines[0]):
        return
    speaker = head[4] if len(head) > 4 and isinstance(head[4], str) else ""
    if speaker.strip():
        names.setdefault(speaker, (_rank([speaker], target), {"speaker": speaker}))
    for line in lines:
        for code in rewrap.name_codes(line):
            name = code[code.index("<") + 1 : -1]
            names.setdefault(code, (_rank([name], target), {"code": code, "name": name}))
    # The page of the message that holds its widest row, translated rows
    # first, as a window shows one page at a time.
    translated = [at for at, line in enumerate(lines) if _translated(line, target)]
    held = translated or [at for at, line in enumerate(lines) if line.strip()]
    if not held:
        return
    widest = max(held, key=lambda at: rewrap.visible_width(lines[at]))
    start = widest // max(1, rows) * max(1, rows)
    messages["faceWidth" if block.face else "width"].append((
        _rank([lines[at] for at in held], target),
        {
            "rows": lines[start : start + max(1, rows)],
            "face": [head[0], head[1]] if block.face and len(head) > 1 else None,
            "background": head[2] if len(head) > 2 else 0,
            "position": head[3] if len(head) > 3 else 2,
            "speaker": speaker,
        },
    ))


def _widest(found: list[tuple[int, dict]]) -> list[dict]:
    kept, seen = [], set()
    for _width, candidate in sorted(found, key=lambda pair: -pair[0]):
        key = (tuple(candidate["rows"]), str(candidate["face"]))
        if key not in seen:
            seen.add(key)
            kept.append(candidate)
        if len(kept) == CANDIDATES:
            break
    return kept


def relative(path: Path, out: Path) -> str:
    """A capture's file relative to the report's folder *out*, which the
    helper reads it against, so a moved workspace keeps it."""
    try:
        return Path(os.path.relpath(path, out)).as_posix()
    except ValueError:
        # Another drive, on Windows.
        return str(path)


def characters(pixels: int | float | None, sample: int | float | None, cells: int) -> int | None:
    """Pixels as the characters Line widths count, at the width the box's
    font draws its sample prose, *cells* long."""
    if pixels is None or not sample:
        return None
    return math.floor(pixels * cells / sample)


def report(
    runtime: dict[str, Any],
    plan: dict[str, Any],
    widths: dict[str, int],
    record: Record,
    headroom: int,
    files: dict[str, Path],
    out: Path,
    probes: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Each box with its facts and capture file, relative to the report's
    folder *out*, the budget of each Line widths entry the game has text
    for, the boxes shown again and skipped, and, when a stop of the survey
    did not finish, what it left unseen (`unfinished`), so its record
    answers no later ask. *widths* are the ones the boxes' text is fitted
    to, the ones asked about over the game's saved ones, *files* this
    check's captures by name, and *probes* its probes, as `run.layout_fit`
    measures them."""
    proven = record.boxes()
    rows: list[dict[str, Any]] = []
    reached = {stop["id"]: stop for stop in runtime.get("stops", [])}
    for found in runtime.get("boxes", []):
        if found.get("seen") is False:
            rows.append({key: found[key] for key in ("id", "scene", "why") if key in found} | {"seen": False})
            continue
        row = _facts(found, plan.get("sample") or {})
        if not found.get("shown"):
            kept = proven.get(found["id"], {})
            row["shown"] = False
            row["why"] = f"Its room and tightest line are as the check proved on {record.proven_at(found['id'])}."
            if kept.get("capture"):
                row["capture"] = record.lend(kept["capture"], out)
        else:
            row["shown"] = True
            row["why"] = _WHY.get(found.get("why", ""), found.get("why", ""))
            if found.get("capture") in files:
                row["capture"] = relative(files[found["capture"]], out)
        narrower = _narrower(row, widths)
        if narrower:
            row["narrower"] = narrower
        rows.append(row)
    names = {row["id"] for row in rows}
    unfinished = []
    # Screens that stopped the game, and stops the check did not finish.
    for stop in STOPS:
        held = reached.get(stop["id"]) or {}
        crash = next(
            (row["note"] for row in runtime.get("crashes", []) if row.get("stop") == stop["id"]),
            held.get("note") or "The check did not reach it.",
        )
        for scene in held.get("stopped") or []:
            if scene not in names:
                rows.append({"id": scene, "scene": scene, "seen": False, "why": crash})
                names.add(scene)
        if held.get("status") == "done" or runtime.get("unavailable"):
            continue
        why = f"{stop['title']}: {held.get('note') or crash}"
        unfinished.append(why)
        # What it did not reach is unknown: it lists none of it.
        rows.append({
            "id": stop["id"],
            "scene": "",
            "seen": False,
            "why": f"{why} The boxes it did not reach are not listed, and the budgets "
            "count only the boxes above.",
        })
        for box_id in proven:
            if box_id not in names and _stop_of(box_id) == stop["id"]:
                rows.append({"id": box_id, "scene": box_id.split("/")[0], "seen": False, "why": why})
                names.add(box_id)
    names = {row["id"] for row in rows}
    for box_id in proven:
        if box_id not in names and not runtime.get("unavailable"):
            rows.append({
                "id": box_id,
                "scene": box_id.split("/")[0],
                "seen": False,
                "why": f"The check found it on {record.proven_at(box_id)}, and not this time.",
            })
    _expected(rows, plan)
    found = budgets(
        rows,
        plan.get("areas", []),
        headroom,
        runtime.get("unavailable") or " ".join(unfinished) or None,
        {PROBES[row["stop"]]: row["suggested"] for row in probes if row.get("stop") in PROBES and "suggested" in row},
    )
    return {
        "boxes": rows,
        "budgets": found,
        "shown": sum(bool(row.get("shown")) for row in rows),
        "skipped": sum(row.get("shown") is False for row in rows),
        **({"unfinished": " ".join(unfinished)} if unfinished else {}),
    }


_WHY = {
    "new": "The record holds no proof of it.",
    "room": "Its room changed since the record proved it.",
    "font": "Its font changed since the record proved it.",
    "tighter line": "It shows a tighter line than the one the record proved.",
    "line": "Its tightest line changed since the record proved it.",
}
# The box each of the check's probes shows its prose in.
PROBES = {
    "layout-width": "Scene_Map/Window_Message/width",
    "layout-faceWidth": "Scene_Map/Window_Message/faceWidth",
    "layout-listWidth": "Scene_Item/Window_Help/listWidth",
}


def _stop_of(box_id: str) -> str:
    return "boxes-map" if box_id.startswith("Scene_Map/") else "boxes-screens"


def _facts(found: dict[str, Any], sample: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A box the window measured, its room and line also in characters."""
    drawn = found.get("sample")
    cells = (sample.get(found.get("area") or "") or sample.get("") or {}).get("cells", SAMPLE_CELLS)
    row = {
        key: found[key]
        for key in ("id", "scene", "window", "area", "plugin", "room", "font", "lines")
        if found.get(key) not in (None, "")
    }
    row["characters"] = characters(found.get("room"), drawn, cells)
    if found.get("line"):
        line = dict(found["line"])
        line["spareCharacters"] = characters(line["spare"], drawn, cells)
        row["line"] = line
    else:
        row["line"] = None
    return row


def _narrower(row: dict[str, Any], widths: dict[str, int]) -> dict[str, Any] | None:
    """How a box is narrower than its text: than the width its text was
    fitted to, in characters, or for text nothing fits, than its widest
    line, in pixels."""
    area, line = row.get("area"), row.get("line")
    width = widths.get(area) if area else None
    if width and row.get("characters") is not None and row["characters"] < width:
        return {
            "characters": row["characters"],
            "width": width,
            "note": f"It holds {row['characters']} characters; its text is fitted to {area} {width}.",
        }
    if not area and line and line["spare"] < 0:
        return {
            "room": row["room"],
            "pixels": line["pixels"],
            "note": f"It holds {row['room']} pixels; its widest line takes {line['pixels']}.",
        }
    return None


def _expected(rows: list[dict[str, Any]], plan: dict[str, Any]) -> None:
    """The boxes the game's text needs that nothing showed: a name box for
    the speakers its messages name, a choice list for its choices."""
    seen = [row for row in rows if row.get("seen") is not False]
    for needed, pattern, what in (
        ("names", re.compile(r"NameBox", re.IGNORECASE), "The game's messages name speakers, and the check found no name box that shows them."),
        ("choices", re.compile(r"Choice", re.IGNORECASE), "The game shows choices, and the check found no choice list that shows them."),
    ):
        if plan.get(needed) and not any(
            row.get("scene") == "Scene_Map" and pattern.search(row.get("window", "")) for row in seen
        ):
            rows.append({"id": f"Scene_Map/{needed}", "scene": "Scene_Map", "seen": False, "why": what})


def budgets(
    rows: list[dict[str, Any]],
    areas: Iterable[str],
    headroom: int,
    partial: str | None = None,
    probes: dict[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """For each Line widths entry the game has text for, the narrowest box
    whose text is fitted to it and the most characters that keep the
    check's headroom spare there; or why no box showed it. *partial* says
    why the check saw only some boxes; *probes* are the `suggested` widths
    of the probes by the box each shows its prose in, which counts the room
    within the window's padding, so a probe's own box takes the smaller."""
    found = {}
    for area in areas:
        held = [
            row for row in rows
            if row.get("area") == area and row.get("seen") is not False and row.get("characters") is not None
        ]
        if not held:
            found[area] = {
                "seen": False,
                "why": partial or "No box the check reached draws text fitted to it.",
            }
            continue
        narrowest = min(held, key=lambda row: row["characters"])
        suggested = min(
            narrowest["characters"] - headroom,
            (probes or {}).get(narrowest["id"], narrowest["characters"]),
        )
        budget = {
            "box": narrowest["id"],
            "characters": narrowest["characters"],
            "suggested": suggested,
            "boxes": len(held),
        }
        notes = []
        if suggested < MIN_WRAP_WIDTH:
            notes.append(
                f"Line widths start at {MIN_WRAP_WIDTH} characters, more than this box keeps "
                "with the headroom spare."
            )
        if partial:
            notes.append(f"The check did not finish: {partial}")
        if notes:
            budget["note"] = " ".join(notes)
        found[area] = budget
    return found


class Record:
    """What the layout check proved of each box and probe, saved at *path*,
    with copies of their captures in the folder beside it."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.saved: dict[str, Any] = {}
        if self.path and self.path.is_file():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
            if isinstance(saved, dict) and saved.get("version") == VERSION:
                self.saved = saved

    @property
    def folder(self) -> Path | None:
        return self.path.with_suffix("") if self.path else None

    def boxes(self) -> dict[str, dict[str, Any]]:
        return self.saved.get("boxes") or {}

    def probes(self) -> dict[str, dict[str, Any]]:
        return self.saved.get("probes") or {}

    def finished_at(self) -> str:
        return self.saved.get("finished_at", "")

    def proven_at(self, box_id: str) -> str:
        """When the record proved a box."""
        return self.boxes().get(box_id, {}).get("proven_at") or self.finished_at()

    def stands(self, current: Basis) -> bool:
        """Whether the record proves the game as *current* finds it: one
        whose check did not finish proves nothing about what it missed."""
        saved = Basis.read(self.saved.get("basis"))
        return bool(self.saved.get("boxes")) and saved is not None and compare(saved, current) is None

    def proven(self) -> dict[str, dict[str, Any]]:
        """What the window compares a box or probe with before it captures
        it again."""
        return {
            **{
                key: {field: value[field] for field in ("room", "font", "line") if field in value}
                for key, value in self.boxes().items()
            },
            **{
                key: {field: value[field] for field in ("characters", "room", "rows", "widest") if field in value}
                for key, value in self.probes().items()
            },
        }

    def capture(self, name: str) -> Path:
        """A capture the record keeps, as a file path."""
        assert self.folder is not None
        return self.folder / name

    def lend(self, name: str, out: Path) -> str:
        """A copy of a capture the record keeps in the report's folder
        *out*, relative to it, so the report keeps its captures after a
        later check replaces the record's."""
        source = self.capture(name)
        copy = out / "captures" / f"proven-{name}"
        if source.is_file() and not copy.is_file():
            copy.parent.mkdir(parents=True, exist_ok=True)
            system.write_bytes(copy, system.read_bytes(source))
        return relative(copy, out)

    def answer(self, widths: dict[str, int], headroom: int, out: Path) -> dict[str, Any]:
        """The record's boxes as a check that started nothing reports them:
        each as proven, with its capture, relative to the report's folder
        *out*, the ones not seen then, and what the check found past its
        windows' edges and could not show."""
        unseen = self.saved.get("unseen") or []
        # A box the last check did not find is no longer listed as proven.
        held = {
            box_id: kept
            for box_id, kept in self.boxes().items()
            if box_id not in {row["id"] for row in unseen}
        }
        rows = []
        for box_id, kept in held.items():
            row = {"id": box_id} | {
                key: kept[key]
                for key in ("scene", "window", "area", "plugin", "room", "characters", "font", "lines", "line")
                if key in kept
            }
            row["shown"] = False
            row["why"] = f"Nothing changed since the check proved it on {self.proven_at(box_id)}."
            if kept.get("capture"):
                row["capture"] = self.lend(kept["capture"], out)
            narrower = _narrower(row, widths)
            if narrower:
                row["narrower"] = narrower
            rows.append(row)
        rows += unseen
        return {
            "boxes": rows,
            "budgets": budgets(
                rows,
                self.saved.get("areas") or [],
                headroom,
                probes={
                    PROBES[key]: probe["suggested"]
                    for key, probe in self.probes().items()
                    if key in PROBES and "suggested" in probe
                },
            ),
            "shown": 0,
            "skipped": len(held),
            "answered": self.finished_at(),
            "overflow": self.saved.get("overflow") or [],
            "missing": self.saved.get("missing") or [],
        }

    def held_probe(self, row: dict[str, Any], captures: list[dict[str, Any]], out: Path) -> None:
        """Gives a probe the record proved as it measures now the record's
        capture, by a name *captures* lists, relative to the report's
        folder *out*."""
        kept = self.probes().get(row.get("stop", ""), {})
        if kept.get("capture"):
            row["capture"] = f"proven-{row['stop']}"
            captures.append({"name": row["capture"], "file": self.lend(kept["capture"], out)})

    def save(
        self,
        current: Basis,
        result: dict[str, Any],
        probes: list[dict[str, Any]],
        files: dict[str, Path],
        areas: list[str],
        out: Path,
    ) -> None:
        """Keeps what a check reported in *result*, the layout report of
        the folder *out*: each box and probe it showed, with a copy of its
        capture, the earlier proof of each one it skipped, and the boxes it
        could not see and what ran past its windows' edges, which an answer
        from the record repeats. A check that did not finish keeps what it
        proved and answers no later ask."""
        if not self.path or self.folder is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        boxes, kept_probes = dict(self.boxes()), dict(self.probes())
        now = datetime.now(UTC).isoformat(timespec="seconds")
        rows = result["boxes"]
        for row in rows:
            if not row.get("shown"):
                continue
            boxes[row["id"]] = {
                key: row[key]
                for key in ("room", "characters", "font", "area", "scene", "window", "plugin", "lines", "line")
                if key in row
            } | {
                "proven_at": now,
                "capture": self._keep(out / row["capture"] if row.get("capture") else None),
            }
        for probe in probes:
            kept = kept_probes.get(probe["stop"], {})
            shot = files.get(probe.get("capture") or "")
            kept_probes[probe["stop"]] = {
                key: value for key, value in probe.items() if key not in {"glyphs", "capture", "shown"}
            } | {"capture": self._keep(shot) if shot else kept.get("capture")}
        self.saved = {
            "version": VERSION,
            "basis": None if result.get("unfinished") else current.record(),
            "finished_at": now,
            "boxes": boxes,
            "probes": kept_probes,
            "fallback": result.get("fallback") or {},
            "areas": areas,
            "unseen": [row for row in rows if row.get("seen") is False],
            "overflow": result.get("overflow") or [],
            "missing": result.get("missing") or [],
        }
        system.write_json(self.path, self.saved)
        # Captures no box or probe holds any more.
        held = {value.get("capture") for value in (*boxes.values(), *kept_probes.values())}
        for path in self.folder.iterdir():
            if path.is_file() and path.name not in held:
                system.unlink(path, ignore_errors=True)

    def _keep(self, capture: str | Path | None) -> str | None:
        """A copy of a capture of this check in the record's folder, by its
        name there."""
        source = Path(os.path.normpath(capture)) if capture else None
        if not source or not source.is_file() or self.folder is None:
            return None
        if source.parent == self.folder:
            return source.name
        content = system.read_bytes(source)
        copy = self.folder / f"{hashlib.sha256(content).hexdigest()[:16]}{source.suffix}"
        if not copy.is_file():
            system.write_bytes(copy, content)
        return copy.name
