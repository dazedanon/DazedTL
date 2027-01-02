"""The release playtest in the game's Guided workspace: the action that
plays the game, the report it keeps, and the observations it hands to text
QA so a deep reviewer corrects what the playtest found in translated text."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

from dazedtl import system
from dazedtl.storage import write_json
from dazedtl.translation.files import digest, project_path, read_json

POINTER = "playtest.json"
STORAGE = "playtest"
# Reports kept beside the latest, for comparing runs.
KEEP = 3
# The game's original files a playtest stages for its never-translated list.
ORIGINALS = ".playtest-originals-"


def binding(guard):
    """What a report describes: the game's data, plugin list and plugins,
    as moving the game leaves them."""
    from desktop.backend.workflow_actions import portable

    return portable(
        {key: guard.get(key) for key in ("layout", "data", "plugins", "plugin_files")}
    )


def describes(saved, guard):
    """Whether a saved report describes the game as guard finds it; one
    from before then names the game's folder."""
    from desktop.backend.workflow_actions import portable

    return portable(saved["binding"]) == binding(guard)


def run_playtest(plan, log):
    from desktop.backend.workflow_actions import validate_plan
    from util.playtest.run import run

    from dazedtl.plugins.service import kept_literals, kept_settings
    from dazedtl.translation import originals

    validate_plan(plan)
    folder = Path(plan["folder"])
    storage = folder / STORAGE
    storage.mkdir(exist_ok=True)
    try:
        before = latest(folder)
    except ValueError, OSError, KeyError, TypeError:
        before = None
    name = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    root, data = plan["project"]["source"], plan["project"]["data"]
    with originals.staged(root, data, folder, ORIGINALS) as staged:
        report = run(
            root,
            data,
            storage / name,
            stops=plan["options"]["stops"],
            log=log,
            stopped=getattr(log, "stopped", lambda: False),
            previous=before[1] if before else None,
            kept=kept_settings(root),
            literals=kept_literals(root),
            originals=staged,
        )
    write_json(
        folder / POINTER,
        {
            "report": name,
            "binding": binding(plan["guard"]),
            "finished_at": datetime.now(UTC).isoformat(),
        },
    )
    _prune(storage, name)
    observed = observe(folder, plan["options"]["focus"], report)
    if observed:
        log(f"Handed {observed} finding(s) to text QA's review")
    return {
        "problems": len(report["problems"]),
        "observed": observed,
        "seconds": report["seconds"],
    }


# A fix check keeps its report apart until its fixes go into the game; then
# it is the playtest's latest, since it played the game as it now is.
FIX_POINTER = "playtest-fix.json"
FIX_STORAGE = "playtest-fix"
# The assistant's working copy of the game's fixes plugin.
FIXES = ".dazedtl/playtest/DazedTL_Fixes.js"


def fixes_copy(root, web):
    """The working copy of the fixes plugin, made from the game's own, or an
    empty plugin before the game has one."""
    from util.playtest import fixes

    path = project_path(root, FIXES, exists=False)
    if not path.exists():
        current = web / fixes.PLUGIN
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            current.read_bytes()
            if current.is_file()
            else fixes.TEMPLATE.encode("utf-8")
        )
    return path


def run_fixes(plan, log):
    """Plays the game with the assistant's fixes in place of the game's files;
    once nothing new breaks and something the last playtest found is gone,
    writes them as one batch Checkpoints can undo, and the play becomes the
    playtest's latest report."""
    from desktop.backend.workflow_actions import action_guard, validate_plan
    from util import rpgmaker_window
    from util.playtest import fixes
    from util.playtest.run import run

    from dazedtl.plugins.service import kept_literals, kept_settings
    from dazedtl.translation import originals, publication

    validate_plan(plan)
    folder = Path(plan["folder"])
    root = Path(plan["project"]["source"])
    data = Path(plan["project"]["data"])
    found = latest(folder)
    if not found or not describes(found[0], plan["guard"]):
        raise ValueError(
            "Run the playtest first: fixes are checked against a playtest of the "
            "game as it is now."
        )
    raw = project_path(root, FIXES).read_bytes()
    if digest(raw) != plan["options"]["fixes"]:
        raise ValueError("The fixes changed after the check started. Check them again.")
    fixes.check(raw)
    web = rpgmaker_window.web_root(data)
    prefix = web.relative_to(root.resolve()).as_posix()
    names = {
        key: (key if prefix == "." else f"{prefix}/{key}")
        for key in (fixes.PLUGIN, fixes.MAIN)
    }
    plugin = web / fixes.PLUGIN
    # Fixes main.js no longer loads, as a game update can leave it, go in
    # again with the line that loads them.
    if (
        plugin.is_file()
        and plugin.read_bytes() == raw
        and fixes.loads_fixes((web / fixes.MAIN).read_bytes())
    ):
        raise ValueError("The game already has these fixes.")
    storage = folder / FIX_STORAGE
    storage.mkdir(exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    out = storage / name
    served = fixes.served(web, raw, out)
    log("Playing the game with the fixes in place")
    with originals.staged(root, data, folder, ORIGINALS) as staged:
        report = run(
            root,
            data,
            out,
            stops=plan["options"]["stops"],
            log=log,
            stopped=getattr(log, "stopped", lambda: False),
            previous=found[1],
            kept=kept_settings(root),
            literals=kept_literals(root),
            overlay=served,
            originals=staged,
        )
    reason = fixes.refusal(found[1], report)
    record = {
        "report": name,
        "finished_at": datetime.now(UTC).isoformat(),
        "fixes": digest(raw),
        "since": report.get("since") or {},
        "reason": reason,
    }
    if not reason:
        try:
            validate_plan(plan)
        except ValueError:
            record["reason"] = reason = (
                "The game changed while the fixes were played. Check them again."
            )
    if not reason:
        candidates = {names[fixes.PLUGIN]: raw}
        main = served[fixes.MAIN].read_bytes()
        if main != (web / fixes.MAIN).read_bytes():
            candidates[names[fixes.MAIN]] = main
        frozen = publication.freeze(
            folder, root, candidates, "playtest_fix", created={names[fixes.PLUGIN]}
        )
        log("Writing the fixes into the game; Checkpoints can undo them")
        record["publication"] = publication.publish(folder, root, frozen, log)[
            "publication"
        ]
        # The play matched the game as it now is, so it is the latest report.
        system.remove_tree(out / "served", ignore_errors=True)
        system.replace(out, folder / STORAGE / name)
        write_json(
            folder / POINTER,
            {
                "report": name,
                "binding": binding(action_guard(plan["project"], folder)),
                "finished_at": record["finished_at"],
            },
        )
        _prune(folder / STORAGE, name)
        observe(folder, plan["options"]["focus"], report)
    write_json(folder / FIX_POINTER, record)
    _prune(storage, name)
    if reason:
        raise ValueError(reason)
    return {
        "publication": record["publication"],
        "fixed": record["since"].get("fixed", 0),
        "new": record["since"].get("new", 0),
        "problems": len(report["problems"]),
    }


def _prune(storage, keep):
    """Removes all but the newest reports, never `keep`."""
    for old in sorted(path for path in storage.iterdir() if path.is_dir())[:-KEEP]:
        if old.name != keep:
            system.remove_tree(old, ignore_errors=True)


def fixes_state(folder, root, web):
    """The working copy of the fixes plugin, whether the game has it as it
    is or runs other fixes, such as an older copy, and the latest check of
    it: a check of other fixes, such as those of an attempt started over, is
    not of this copy."""
    from util.playtest.fixes import MAIN, PLUGIN, loads_fixes

    copy = fixes_copy(root, web)
    raw = copy.read_bytes()
    game = web / PLUGIN
    main = web / MAIN
    loaded = game.is_file() and main.is_file() and loads_fixes(main.read_bytes())
    result = {"file": str(copy), "in_game": loaded and game.read_bytes() == raw}
    if loaded and not result["in_game"]:
        result["other_in_game"] = True
    pointer = Path(folder) / FIX_POINTER
    try:
        check = read_json(pointer) if pointer.exists() else None
    except OSError, ValueError:
        check = None
    if check and check.get("fixes") == digest(raw):
        result["check"] = {
            key: check[key]
            for key in ("finished_at", "reason", "publication")
            if check.get(key)
        } | {
            "fixed": check["since"].get("fixed", 0),
            "new": check["since"].get("new", 0),
        }
    return result


# A layout check keeps its own reports, so it never replaces the playtest's,
# and one record of what it proved of each text box (util/playtest/boxes).
LAYOUT_POINTER = "layout-check.json"
LAYOUT_STORAGE = "layout-check"
LAYOUT_RECORD = "layout-boxes.json"


def run_layout(plan, log):
    from desktop.backend.workflow_actions import validate_plan
    from util.playtest.run import layout

    validate_plan(plan)
    folder = Path(plan["folder"])
    storage = folder / LAYOUT_STORAGE
    storage.mkdir(exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    result = layout(
        plan["project"]["source"],
        plan["project"]["data"],
        storage / name,
        plan["options"]["widths"],
        log=log,
        stopped=getattr(log, "stopped", lambda: False),
        record=folder / LAYOUT_RECORD,
    )
    write_json(
        folder / LAYOUT_POINTER,
        {"report": name, "finished_at": datetime.now(UTC).isoformat()},
    )
    _prune(storage, name)
    return {
        "probes": len(result["probes"]),
        "fit": sum(probe["fits"] for probe in result["probes"]),
        "boxes": len(result.get("boxes", [])),
        "shown": result.get("shown", 0),
    }


def latest_layout(folder) -> dict | None:
    """The latest layout check, with its folder, or None."""
    pointer = Path(folder) / LAYOUT_POINTER
    if not pointer.exists():
        return None
    saved = read_json(pointer)
    path = project_path(Path(folder) / LAYOUT_STORAGE, saved["report"] + "/layout.json")
    return {
        **read_json(path),
        "finished_at": saved["finished_at"],
        "folder": str(path.parent),
    }


# A label check keeps its own reports too: the labels Plugin files shortens,
# on their screens captured with its working copies served in place of the
# game's files.
LABELS_POINTER = "label-check.json"
LABELS_STORAGE = "label-check"


def run_labels(plan, log):
    from desktop.backend.workflow_actions import validate_plan
    from util import rpgmaker_screens

    validate_plan(plan)
    folder = Path(plan["folder"])
    options = plan["options"]
    storage = folder / LABELS_STORAGE
    storage.mkdir(exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    out = storage / name
    source = Path(plan["project"]["source"])
    # The working copies are served as they were when the check started, so
    # its report shows the bytes it names.
    overlay = {}
    for row in options["files"]:
        raw = project_path(source, row["candidate"]).read_bytes()
        if digest(raw) != row["hash"]:
            raise ValueError(
                "A working copy changed after the label check started. Capture again."
            )
        served = out / "served" / row["serve"]
        served.parent.mkdir(parents=True, exist_ok=True)
        served.write_bytes(raw)
        overlay[row["serve"]] = served
    screens = sorted(
        {rpgmaker_screens.screen_of(label["capture"]) for label in options["labels"]}
    )
    try:
        listing = rpgmaker_screens.capture(
            plan["project"]["data"], out, overlay=overlay, screens=screens, progress=log
        )
        result = {
            "labels": rpgmaker_screens.label_fits(options["labels"], listing, out)
        }
    except rpgmaker_screens.WindowUnavailable as error:
        result = {"labels": [], "unavailable": str(error)}
    write_json(out / "labels.json", result)
    write_json(
        folder / LABELS_POINTER,
        {
            "report": name,
            "finished_at": datetime.now(UTC).isoformat(),
            "request": options["request"],
            "files": {row["path"]: row["hash"] for row in options["files"]},
        },
    )
    _prune(storage, name)
    return {
        "labels": len(result["labels"]),
        "fit": sum(row["fits"] for row in result["labels"]),
    }


def latest_labels(folder) -> dict | None:
    """The latest label check, with its folder, or None."""
    pointer = Path(folder) / LABELS_POINTER
    if not pointer.exists():
        return None
    saved = read_json(pointer)
    path = project_path(Path(folder) / LABELS_STORAGE, saved["report"] + "/labels.json")
    return {**read_json(path), **saved, "folder": str(path.parent)}


def clear(folder):
    """Forgets the playtest's reports and its checks of the assistant's
    fixes, so nothing they found carries over to text QA and the next play
    starts afresh; its saved stops and the fixes stay."""
    folder = Path(folder)
    for name in (POINTER, FIX_POINTER):
        system.unlink(folder / name, missing_ok=True)
    for name in (STORAGE, FIX_STORAGE):
        system.remove_tree(folder / name, missing_ok=True)


def latest(folder) -> tuple[dict, dict] | None:
    """The pointer to the latest report and the report, or None."""
    pointer = Path(folder) / POINTER
    if not pointer.exists():
        return None
    saved = read_json(pointer)
    path = project_path(Path(folder) / STORAGE, saved["report"] + "/report.json")
    return saved, read_json(path)


def seen_plugin_text(folder):
    """Japanese the latest playtest saw a plugin draw, each with where, for
    Plugin files to decide again: players see it."""
    try:
        found = latest(folder)
    except ValueError, OSError, KeyError, TypeError:
        return {"report": "", "texts": []}
    if not found:
        return {"report": "", "texts": []}
    saved, report = found
    base = Path(folder) / STORAGE / saved["report"]
    # Each capture's file as the report names it.
    files = {row["name"]: row["file"] for row in report.get("captures", [])}
    texts = {}

    def add(text, seen):
        text = str(text or "").strip()
        if text and text not in texts:
            texts[text] = {
                "text": text,
                "where": "Seen on "
                + (seen.get("scene") or seen.get("stop") or "screen")
                # A screen the tour opened itself, as players may never.
                + (
                    ", which the playtest opened on its own"
                    if str(seen.get("stop", "")).startswith("screen ")
                    else ""
                ),
                **(
                    {"capture": str(base / files[seen["capture"]])}
                    if seen.get("capture") in files
                    else {}
                ),
            }

    for problem in report.get("problems", []):
        if problem.get("fix") != "plugin-files" or problem["kind"] != "japanese":
            continue
        for row in problem.get("texts") or []:
            if row.get("seen"):
                add(row["text"], row["seen"])
        if problem.get("seen") and problem.get("text"):
            add(problem["text"], problem["seen"])
    return {"report": saved["report"], "texts": list(texts.values())}


def pending(folder, guard):
    """The latest playtest's findings in translated text, while the game is
    as it played it."""
    found = latest(folder)
    if not found or not describes(found[0], guard):
        return []
    return list(found[1].get("observations") or [])


class Review:
    """Where the focus's QA task stands on the lines the playtest names: each
    in its review, reviewed, waiting for QA's next round, or outside what QA
    can take."""

    def __init__(self, task, observed, judged, complete):
        self.task = task
        # Every name of the lines it observes, with the reasons it holds.
        self.observed = observed
        # Lines it left out when prepared, since an earlier review judged them
        # for the same text and reason.
        self.judged = judged
        self.complete = complete
        # Lines it can't take, which no one line of its inventory has the name
        # of, such as dialogue for a database focus: no round could take them.
        self.outside = set()
        # Lines whose English changed since the task read it, as when its
        # correction is in the game: its review is of other text.
        self.changed = set()
        # Lines a complete task corrected whose correction never reached the
        # game while other text did: QA's next task takes them back.
        self.corrected = {}

    def notes(self, name):
        """The reasons the task observes or judged a line for."""
        return self.observed.get(name, set()) | self.judged.get(name, set())

    def read(self, names, hashes):
        """Notes which of these lines it can't take, which it knows that
        changed since it read them, and which it corrected to no effect;
        *hashes* holds the game's data files'."""
        from util import rpgmaker_qa as qa

        names = set(names)
        known = {name for name in names if self.notes(name)}
        try:
            self.outside = names - known - qa.held_names(self.task, names - known)
            self.changed = (
                qa.changed_names(self.task, known, hashes) if known else set()
            )
            self.corrected = (
                qa.corrected_lines(self.task, hashes) if known and self.complete else {}
            )
        except ValueError, OSError, KeyError, TypeError:
            self.outside, self.changed, self.corrected = set(), set(), {}

    def state(self, name, note):
        """Where the task stands on a line the playtest names for the reason
        in *note*, as its observation words it: the task's review of the
        line for another reason leaves this one waiting for QA's next
        round."""
        if name in self.changed or note in self.corrected.get(name, ()):
            return "waiting"
        if note in self.observed.get(name, ()):
            return "reviewed" if self.complete else "reviewing"
        if note in self.judged.get(name, ()):
            return "reviewed"
        return "outside" if name in self.outside else "waiting"


def reviewing(folder, focus):
    """The focus's QA task as the playtest's problems read it, or None; a
    focus of None is a review that is off."""
    from util import rpgmaker_qa as qa

    from .text import adopt_answers

    if not focus:
        return None
    pointer = Path(folder) / ("text-qa-" + focus + ".json")
    if not pointer.exists():
        return None
    adopt_answers(folder)
    task = str(read_json(pointer)["task"])
    try:
        return Review(
            task,
            qa.observed_lines(task),
            qa.observed_lines(task, judged=True),
            qa.status(task).get("stage") == "complete",
        )
    except ValueError, OSError, KeyError, TypeError:
        return None


def observe(folder, focus, report):
    """Records the report's findings in translated text in the focus's QA
    task while it still reviews, each line once for each reason it lacks; a
    line the task does not hold stays in the report, outside the task, and a
    task already complete takes them when QA runs again."""
    from util import rpgmaker_qa as qa

    review = reviewing(folder, focus)
    if not report.get("observations") or not review or review.complete:
        return 0
    count = 0
    for row in report["observations"]:
        if row["note"] in review.notes(row["identity"]):
            continue
        try:
            qa.record_observation(
                review.task, "playtest", row["identity"], row["categories"], row["note"]
            )
        except qa.QAResultError:
            # The task's inventory does not hold this line.
            continue
        except ValueError:
            # QA completed meanwhile; its next run takes the rest.
            break
        review.observed.setdefault(row["identity"], set()).add(row["note"])
        count += 1
    return count


# What the app shows of each problem; the report keeps everything.
PROBLEM_KEYS = (
    "kind",
    "check",
    "file",
    "note",
    "fix",
    "pointer",
    "line",
    "plugin",
    "text",
    "original",
    "count",
    "reach",
    "evidence",
    "window",
    "rows",
    "codes",
    "reaches",
    "new",
)
# Strings a grouped problem shows; its count covers them all.
SHOWN_TEXTS = 20


def _seen(value):
    return {key: value[key] for key in ("stop", "scene", "capture") if value.get(key)}


def _problem(row, review, off=False):
    """What the app shows of a problem; with Text QA's review *off*, a
    problem in translated text waits for no QA round."""
    from util.playtest.run import observation

    problem = {key: row[key] for key in PROBLEM_KEYS if key in row}
    if observed := observation(row):
        problem["review"] = (
            "off"
            if off
            else review.state(observed["identity"], observed["note"])
            if review
            else "waiting"
        )
    if row.get("seen"):
        problem["seen"] = _seen(row["seen"])
    if row.get("texts"):
        problem["texts"] = [
            {
                key: text[key]
                for key in ("pointer", "line", "text", "reach", "evidence")
                if key in text
            }
            | ({"seen": _seen(text["seen"])} if text.get("seen") else {})
            for text in row["texts"][:SHOWN_TEXTS]
        ]
    return problem


def playtest_state(folder, guard, focus="release"):
    """The latest report, as the playtest's panel shows it, with where text
    QA stands on each problem it corrects; a focus of None is a review that
    is off."""
    try:
        found = latest(folder)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return {
            "current": False,
            "problems": [],
            "gaps": [],
            "unreadable": f"DazedTL can't read the last playtest's report: {exc}",
        }
    if not found:
        return {"current": False, "problems": [], "gaps": []}
    saved, report = found
    coverage = report.get("coverage") or {}
    review = reviewing(folder, focus)
    if review:
        review.read(
            {
                row["identity"]
                for row in report["problems"]
                if row.get("fix") == "text-qa" and row.get("identity")
            },
            guard.get("data") or {},
        )
    return {
        "report": saved["report"],
        "current": describes(saved, guard),
        "finished_at": saved["finished_at"],
        "seconds": report.get("seconds", 0),
        "played": bool(report.get("played")),
        "complete": bool(report.get("complete")),
        "problems": [_problem(row, review, not focus) for row in report["problems"]],
        **({"since": report["since"]} if report.get("since") else {}),
        **({"looks": len(report["looks"])} if report.get("looks") else {}),
        "gaps": list(report.get("gaps") or []),
        "coverage": {
            "stops": [
                {
                    key: stop[key]
                    for key in ("id", "title", "status", "note")
                    if stop.get(key) is not None
                }
                for stop in coverage.get("stops", [])
            ],
            "reached": coverage.get("reached", 0),
            "messages": coverage.get("messages", 0),
            "choices": coverage.get("choices", 0),
            "battle_lines": coverage.get("battle_lines", 0),
            "scenes": len(set(coverage.get("scenes", []))),
        },
    }


def capture(folder, name):
    """One capture of the latest report, as a data URL."""
    import base64
    import re

    found = latest(folder)
    row = next(
        (
            row
            for row in (found[1].get("captures", []) if found else [])
            if row["name"] == name
        ),
        None,
    )
    if not found or not row or not re.fullmatch(r"\d{3}-[a-z]+", str(name)):
        raise ValueError("That capture is not in the latest playtest.")
    path = project_path(Path(folder) / STORAGE, f"{found[0]['report']}/{row['file']}")
    kind = "png" if path.suffix == ".png" else "jpeg"
    return {
        "url": f"data:image/{kind};base64,"
        + base64.b64encode(path.read_bytes()).decode("ascii")
    }
