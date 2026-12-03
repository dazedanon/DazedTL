"""Preserved fitting and QA validators, with app-owned runtime publication."""

import difflib
import json
import shutil
import traceback
from datetime import datetime
from pathlib import Path

from dazedtl import system
from dazedtl.freshness import Basis, compare
from dazedtl.projects import location
from dazedtl.storage import exclusive, write_json
from dazedtl.translation import publication
from dazedtl.translation.files import (
    decode_json,
    digest,
    live_path,
    project_path,
    read_json,
)


def _task_game(native, task_dir, task):
    """A QA task reviews its project's game where it is now: the task sits
    in its Guided workspace, which the project list links to the game."""
    return location.workflow_game(task_dir) or native(task_dir, task)


def install_locations():
    """QA tasks follow a moved game, in the app and its workers."""
    from util.qa import storage

    storage.game_folder.layer("dazedtl-locations", _task_game)


# Where each QA stage stands for the page's activity line.
ACTIVITY_STAGES = ("screen", "deep", "sweep", "editorial")


def _finding_kind(row):
    """How a finding came to be, for the audit log's grouping."""
    if row.get("kind") == "show-text" or row.get("source_fix"):
        return "source"
    if row.get("kind") == "scene":
        return "scene"
    if row.get("lint_only"):
        # A glossary term reads as the glossary's, not as a mechanical fix.
        if "lint:glossary-term" in (row.get("lint_families") or []):
            return "glossary"
        return "lint"
    if row.get("sweep_families"):
        return "sweep"
    return "review"


# The form of a prepared task's binding, the record of the game text it is
# current with. 2 binds the text the task reviewed and, for each set of its
# own corrections in the game, the text the game then holds, so QA's own
# Apply or Undo is no change to the game; the record before, unnumbered, bound
# the whole game folder (see _bound_texts).
BINDING_VERSION = 2


def binding(plan, text):
    """A new task's binding: the text_digest of its inventory, the game's text
    before any of its corrections is in it."""
    return {
        "version": BINDING_VERSION,
        "project": plan["project_id"],
        "texts": [{"applied": [], "text": text}],
    }


def _texts(saved):
    """The game text a saved binding expects, by the sorted corrections of
    its task that are in the game."""
    return {tuple(row["applied"]): row["text"] for row in saved["binding"]["texts"]}


def _bind(plan, task, texts):
    """Saves the game text *task* is current with, by the corrections of it
    in the game, beside what its binding holds; preparing again since, which
    replaced the task, leaves the new one's as it is."""
    pointer = _pointer(plan)
    with _pointer_lock(pointer):
        saved = read_json(pointer)
        if _task_folder(plan, saved).resolve() != Path(task).resolve():
            return
        held = (
            _texts(saved) if saved["binding"].get("version") == BINDING_VERSION else {}
        )
        held.update(texts)
        write_json(
            pointer,
            {
                **saved,
                "binding": {
                    "version": BINDING_VERSION,
                    "project": saved["binding"].get("project", plan["project_id"]),
                    "texts": [
                        {"applied": list(applied), "text": text}
                        for applied, text in sorted(held.items())
                    ],
                },
            },
        )


def _pointer_lock(pointer):
    """Held while a focus's record is written, so preparing QA again and
    saving the text of a correction never write over each other."""
    return exclusive(pointer.with_name(pointer.name + ".lock"))


def _bound_texts(plan, saved, root, task, in_game):
    """The game text a saved task's binding expects (see _texts), saving a
    binding of an earlier form as BINDING_VERSION. One saved before bound the
    whole game folder, which the task's own Apply changed; it reads as
    current with the text of the task's inventory and, once some of its
    corrections are in the game, with the text the game holds now, since QA
    could not tell its own changes from others then."""
    from util import rpgmaker_qa as qa

    if saved["binding"].get("version") == BINDING_VERSION:
        return _texts(saved)
    texts = {(): qa.text_digest(read_json(root / "inventory.json"))}
    if in_game:
        texts[in_game] = qa.game_text(
            plan["project"]["data"], _focus(plan), rules=qa.task_rules(task)
        )
    _bind(plan, root, texts)
    return texts


def _in_game(findings, questions):
    """The corrections of a task that are in the game, sorted: its findings
    and chosen proposals applied and not undone since."""
    return tuple(
        sorted(
            row["id"] for row in findings + questions if row.get("state") == "applied"
        )
    )


def qa_handoff(task, helper="project.py qa"):
    """The text a coding assistant receives for one prepared QA task, from
    the QA policy that also makes its README."""
    from util import rpgmaker_qa as qa

    return qa.handoff_text(task, helper)


def qa_selection(state, action, options):
    """The findings and chosen proposals an apply or undo names, each in the
    state that step needs: applied for an undo, and for an apply not in the
    game, whether never applied, such as a follow-up round's, or undone."""
    chosen = options.get("findings", [])
    proposals = options.get("proposals", [])
    if (
        not isinstance(chosen, list)
        or not isinstance(proposals, list)
        or not chosen + proposals
        or len(set(chosen + proposals)) != len(chosen + proposals)
        or any(not isinstance(value, str) for value in chosen + proposals)
    ):
        raise ValueError("Choose the corrections to apply or undo.")
    states = {row["id"]: row.get("state", "") for row in state["findings"]}
    # A proposal the user chose applies and undoes like a finding.
    states.update(
        (row["id"], row.get("state", ""))
        for row in state["questions"]
        if row.get("choice") == "use"
    )
    found = [states.get(value, "missing") for value in chosen + proposals]
    if "missing" in found:
        raise ValueError("The chosen QA corrections changed. Refresh findings.")
    if action == "qa_undo" and any(value != "applied" for value in found):
        raise ValueError("Only applied corrections can be undone.")
    if action == "qa_apply" and "applied" in found:
        raise ValueError("Those QA corrections are already applied.")
    return chosen, proposals


def _focus(plan):
    """The QA focus a plan reads."""
    return plan["options"].get("focus", "release")


def _pointer(plan):
    """The record naming the focus's prepared task."""
    return Path(plan["folder"]) / ("text-qa-" + _focus(plan) + ".json")


def _task_folder(plan, saved):
    """The task folder a pointer names, inside QA's storage."""
    return _stored_task(plan["folder"], saved["task"])


def _stored_task(folder, task):
    """A task folder inside the game workspace's QA storage, by its path."""
    storage = Path(folder) / "text-qa"
    relative = Path(task).relative_to(storage)
    return project_path(storage, relative.as_posix(), exists=False)


def _storage_key(plan):
    """The folder of the workspace's QA storage that holds the project's
    tasks and baselines, named for the project so a renamed game keeps them.
    Versions up to 2.34.3 named it for the game folder: the one holding a
    task a focus's record names goes on, else the one named for the game
    folder now."""
    from util.qa.storage import game_tasks

    # Preparing names tasks by their resolved paths.
    storage = (Path(plan["folder"]) / "text-qa").resolve()
    game = Path(plan["project"]["source"]).resolve()
    for pointer in [_pointer(plan), *qa_pointers(plan["folder"])]:
        try:
            task = Path(read_json(pointer)["task"]).resolve()
            key = task.relative_to(storage).parts[0]
            if game_tasks(storage, game, key).is_dir():
                return key
        except ValueError, OSError, KeyError, TypeError, IndexError:
            continue
    legacy = game_tasks(storage, game)
    return legacy.name if legacy.is_dir() else plan["project_id"]


# Where 2.24.0 and earlier kept the user's answers to QA's questions, by task.
EARLIER_ANSWERS = "text-qa-choices.json"


def adopt_answers(folder):
    """Copies the answers 2.24.0 and earlier kept in the game workspace into
    their tasks, whose ledgers read them there, so a line the user kept reads
    reviewed. The file stays, since going back to 2.24.0 reads it, and an
    answer the task already holds, given since, wins over it."""
    from util import rpgmaker_qa as qa

    try:
        earlier = read_json(Path(folder) / EARLIER_ANSWERS)
    except ValueError, OSError:
        return
    for task, choices in earlier.items() if isinstance(earlier, dict) else ():
        try:
            root = _stored_task(folder, task)
            if not root.is_dir():
                continue
            saved = qa.answers(root)
            for question, choice in choices.items():
                if question not in saved and choice in qa.ANSWERS:
                    qa.answer(root, question, choice)
        # A task gone, broken or out of reach now holds no review to build on.
        except ValueError, OSError, AttributeError:
            continue


def _failure(error):
    """An error as raised, such as "PermissionError: [Errno 13] ..."."""
    return "".join(traceback.format_exception_only(error)).strip()


def qa_unreadable(plan, error):
    """A prepared task the app can't use, which reads as blocked: why, in the
    user's words, and for the helper where and what failed."""
    try:
        path = str(_task_folder(plan, read_json(_pointer(plan))))
    except ValueError, OSError, KeyError, TypeError:
        path = str(_pointer(plan))
    return {
        "current": False,
        "applied": False,
        "status": {},
        "findings": [],
        "questions": [],
        "unreadable": {"path": path, "error": _failure(error)},
        "message": "DazedTL isn't allowed to read this QA task's files."
        if isinstance(error, PermissionError)
        else "This QA task's files are missing."
        if isinstance(error, FileNotFoundError)
        else "This QA task's files are damaged or were changed outside DazedTL.",
    }


def _prepared(plan):
    """The task the pointer names, its checkpoint and its saved findings,
    once its evidence checks out; raises when the app can't read or trust it."""
    from util import rpgmaker_qa as qa

    saved = read_json(_pointer(plan))
    task_path = _task_folder(plan, saved)
    immutable = saved.get("immutable", {})
    if set(immutable) != {
        "task.json",
        "inventory.json",
        "context.json",
        "screen-index.json",
    } or any(
        digest((task_path / name).read_bytes()) != expected
        for name, expected in immutable.items()
    ):
        raise ValueError(
            "The immutable QA task evidence changed. Prepare current QA before using these reports."
        )
    # A task from before an update still shows what it found and applies it;
    # only one in review under an older rules version stops.
    root, task, checkpoint = qa.read_task(task_path)
    if (
        task["game_root"] != plan["project"]["source"]
        or task["data_root"] != plan["project"]["data"]
    ):
        raise ValueError("The QA task belongs to another project.")
    document = (
        read_json(root / "findings.json") if (root / "findings.json").exists() else {}
    )
    if document and (
        document.get("schema") != qa.FINDINGS_SCHEMA
        or document.get("task_sha256") != qa.task_sha256(task)
    ):
        raise ValueError("Saved findings belong to another QA task.")
    return saved, root, task, checkpoint, document


def _set_aside(plan, log):
    """Moves a prepared task the app can't use beside the others, so
    preparing again makes a fresh task instead of returning that one."""
    if not _pointer(plan).exists():
        return
    try:
        _prepared(plan)
        return
    except (ValueError, OSError, KeyError, TypeError) as error:
        failure = _failure(error)
    try:
        folder = _task_folder(plan, read_json(_pointer(plan)))
    except ValueError, OSError, KeyError, TypeError:
        # Preparing replaces a pointer that can't be read.
        return
    if not folder.is_dir():
        return
    number, target = 1, folder.with_name(folder.name + "-unreadable")
    while target.exists():
        number += 1
        target = folder.with_name(f"{folder.name}-unreadable-{number}")
    try:
        system.rename(folder, target)
    except OSError as error:
        raise ValueError(
            "Couldn't set the unreadable QA task aside. Close programs using its "
            "files, then try again."
        ) from error
    log(f"Set aside {folder} as {target.name}: {failure}")


def qa_start_over(plan):
    """Starts the focus's QA over: its task goes aside with its review notes
    (rpgmaker_qa.start_over), and its record with it, so QA reads as not
    started and the next task prepared reviews every line. A record that
    can't name its task goes too."""
    from util import rpgmaker_qa as qa

    pointer = _pointer(plan)
    with _pointer_lock(pointer):
        if not pointer.exists():
            raise ValueError("No QA task is prepared to start over.")
        try:
            task = _task_folder(plan, read_json(pointer))
        except ValueError, OSError, KeyError, TypeError:
            task = None
        if task is not None:
            qa.start_over(task, plan["project"]["source"])
        system.unlink(pointer)


def qa_none(focus):
    """Text QA's state of a *focus* with no task prepared, as the Text QA
    page and the helper read it; a *focus* of None is a review that is off."""
    return {
        "current": False,
        "applied": False,
        "status": {},
        "findings": [],
        "questions": [],
        "message": "No QA task prepared for this focus."
        if focus
        else "Text QA's review is off in Options; only its checks run.",
    }


def qa_state(plan, reader=None):
    """The focus's prepared task as the Text QA page and the helper read it.
    For a task of an Assistant-led game's units, *reader* (translation/units_qa
    `Lines`) gives, by the task's rules version, the text_digest of the text
    the game holds now (`text`), its applies and undos (`history`) and its
    findings as the game gets them (`written`), in place of the game's data
    folder and its publications."""
    from util import rpgmaker_qa as qa

    from dazedtl.plugins.service import kept_settings

    if not _pointer(plan).exists():
        return qa_none(_focus(plan))
    adopt_answers(plan["folder"])
    saved, root, task, checkpoint, document = _prepared(plan)
    if document:
        from util.qa.records import typed_findings

        # Each correction as apply writes it.
        document = typed_findings(document)
    if reader is not None:
        document = reader.written(document)
    # A finished task stays current through any update.
    rules_changed = qa.rules_changed(task, checkpoint)
    engine_status = qa.status(root)
    stage = engine_status.get("stage", "")
    # Batches applied or undone from this task, oldest first; a restored one
    # counts for neither. Records saved before batches named their task count
    # when made after it was prepared.
    prepared = datetime.fromisoformat(task["created_at"]).timestamp()
    rows = [
        row
        for row in (
            publication.history(plan["folder"]) if reader is None else reader.history()
        )
        if row["kind"] in {"qa_apply", "qa_undo"}
        and row["state"] == "complete"
        and (row["task"] == str(root) if "task" in row else row["created"] >= prepared)
    ]
    every = [row["id"] for row in document.get("findings", [])]
    applied_ids, undone_ids = set(), set()
    # What the last step that chose a correction left as it was, and why: a
    # units task's correction the receipt check refuses (units_qa.correct).
    left: dict[str, tuple[str, str]] = {}
    for row in sorted(rows, key=lambda row: row["created"]):
        # A batch saved before batches named their findings applied them all;
        # one that left out every correction it chose names none.
        named = set(row.get("findings") or ([] if row.get("left_out") else every))
        if row["kind"] == "qa_apply":
            applied_ids |= named
            undone_ids -= named
        else:
            undone_ids |= named
        for identity in named:
            left.pop(identity, None)
        for entry in row.get("left_out") or []:
            left[entry["id"]] = (row["kind"], entry["reason"])

    def finding_state(identity):
        return (
            "undone"
            if identity in undone_ids
            else "applied"
            if identity in applied_ids
            else "left-out"
            if identity in left
            else ""
        )

    def finding_reason(row):
        """A finding's reason, after why its last step left it as it was."""
        if row["id"] not in left:
            return reason(row)
        kind, why = left[row["id"]]
        # The row names its one line itself.
        targets = row.get("target_identities") or []
        if len(targets) == 1:
            why = why.removeprefix(targets[0] + ": ")
        step = (
            "Apply left this correction out"
            if kind == "qa_apply"
            else ("Undo left this correction in the game")
        )
        return f"{step}: {why} {reason(row)}"

    def shown(row, key):
        """A finding's text as the page shows it: a text variable's as it
        reads rather than as its script holds it."""
        return (row.get("shown") or {}).get(key, row.get(key, ""))

    findings = []
    for row in document.get("findings", []):
        targets = row.get("target_identities") or []
        files = sorted(
            {identity.split("#", 1)[0] for identity in targets}
            or ({row["file"]} if row.get("file") else set())
        )
        # A scene correction's lines, which apply and undo together.
        lines = [
            {key: line[key] for key in ("source", "current", "correction")}
            for line in row.get("lines") or []
        ]
        findings.append(
            {
                "id": row["id"],
                **{
                    key: "\n".join(line[key] for line in lines)
                    if lines
                    else shown(row, key)
                    for key in ("source", "current", "correction")
                },
                "category": row["category"],
                "severity": row["severity"],
                "family": row.get("family_key") or "",
                "kind": _finding_kind(row),
                "places": max(1, len(targets)),
                "files": files,
                "reason": finding_reason(row),
                **({"lines": lines} if lines else {}),
                **(
                    {"state": finding_state(row["id"])}
                    if finding_state(row["id"])
                    else {}
                ),
            }
        )
    choices = qa.answers(root)
    questions = [
        {
            "id": row["id"],
            "source": shown(row, "source"),
            "current": shown(row, "current"),
            "reason": finding_reason(row),
            "places": int(row.get("places") or 1),
            "proposal": shown(row, "correction"),
            **({"choice": choices[row["id"]]} if row["id"] in choices else {}),
            **({"state": finding_state(row["id"])} if finding_state(row["id"]) else {}),
        }
        # A question without a proposal, which older tasks made, could only
        # be kept: QA reports it as not corrected instead.
        for row in document.get("uncertain_playtests", [])
        if row.get("correction")
    ]
    # The task is current while the game holds the text it reviewed with its
    # own corrections in place, whatever else changed, such as plugins. A
    # finished task stays current through an update of QA's rules.
    in_game = _in_game(findings, questions)
    expected = _bound_texts(plan, saved, root, task, in_game).get(in_game)
    current = not rules_changed and not compare(
        Basis(BINDING_VERSION, {"text": expected}) if expected else None,
        Basis(
            BINDING_VERSION,
            {
                "text": qa.game_text(
                    plan["project"]["data"], _focus(plan), rules=qa.task_rules(task)
                )
                if reader is None
                else reader.text(qa.task_rules(task))
            },
        ),
    )
    if current and reader is None:
        # Plugin files decides what it keeps in Japanese without changing the
        # game's files; the never-translated report follows its decisions.
        qa.refresh_kept(root, kept_settings(plan["project"]["source"]))
    # Its corrections are in the game once one was applied and nothing QA
    # made since, such as a follow-up round's finding, waits to be.
    applied = (
        any(row["kind"] == "qa_apply" for row in rows)
        and stage == "complete"
        and all(row.get("state") for row in findings)
        and all(row.get("choice") == "keep" or row.get("state") for row in questions)
    )
    activity = {}
    if stage in ACTIVITY_STAGES:
        counts = engine_status[stage]
        done = counts["accepted"]
        total = (
            max(counts["total"], counts.get("projected", 0))
            if stage == "deep"
            else counts["total"]
        )
        if stage == "screen":
            # Second screens of accepted lines are screening work too.
            checks = counts.get("checks") or {}
            done += checks.get("accepted", 0)
            total += checks.get("projected", 0)
        lint = engine_status["screen"]["lint"]
        if stage == "screen" and lint["accepted"] + lint["declined"] < lint["total"]:
            # Lint families lead the screen bundles; the line names them
            # until every proposal is reviewed or declined.
            stage, done, total = "lint", lint["accepted"], lint["total"]
        estimate = engine_status["estimate"]
        # A round prepared only for observed lines has nothing to screen
        # until its first bundle moves it on: no "Screening 0 of 0".
        activity = (
            {}
            if not total
            else {
                "stage": stage,
                "done": done,
                "total": total,
                **(
                    {"eta_seconds": int(estimate["eta_seconds"])}
                    if estimate["eta_seconds"] is not None
                    else {}
                ),
                **({"one_at_a_time": True} if estimate["one_at_a_time"] else {}),
            }
        )
    return {
        "current": current,
        "applied": applied,
        "task": str(root),
        "status": engine_status,
        "findings": findings,
        "questions": questions,
        **(
            {
                "left_out": [
                    {"id": row["id"], "reason": left[row["id"]][1]}
                    for row in sorted(findings + questions, key=lambda row: row["id"])
                    if row["id"] in left
                ]
            }
            if left.keys() & {row["id"] for row in findings + questions}
            else {}
        ),
        **(
            {
                "coverage": {
                    "lines": int((task.get("counts") or {}).get("records", 0)),
                    "not_reviewed": len(document.get("not_reviewed", [])),
                }
            }
            if document
            else {}
        ),
        **({"activity": activity} if activity else {}),
        **({"rules_changed": True} if rules_changed else {}),
        "prepared_at": task["created_at"],
        **(
            {"updated_at": checkpoint["updated_at"]}
            if checkpoint.get("updated_at")
            else {}
        ),
        "message": "Saved results match current project text."
        if current
        else "An update changed QA's rules while this task was in review."
        if rules_changed
        else "The game text changed since this QA task was prepared.",
    }


# Beside a qa_apply batch's receipt, the corrections it writes into the game,
# with its task's rules version, so a later write keeps them (qa_corrections).
CORRECTIONS_FILE = "corrections.json"
CORRECTIONS_VERSION = 1


def _keep_corrections(folder, identity, rules, operations):
    """Saves beside the qa_apply batch *identity* the correction operations
    it writes (util/qa/apply `correction_map`), read by its task's *rules*."""
    write_json(
        project_path(folder, f"text-publications/{identity}", exists=False)
        / CORRECTIONS_FILE,
        {"version": CORRECTIONS_VERSION, "rules": rules, "operations": operations},
    )


def _batch_corrections(folder, row):
    """The correction operations a qa_apply batch wrote, each with its task's
    rules version: as the batch saved them, or for a batch made before
    batches did, as its task gives them, saved then, which a task set aside
    or unreadable gives none of."""
    from util import rpgmaker_qa as qa

    path = (
        project_path(folder, f"text-publications/{row['id']}", exists=False)
        / CORRECTIONS_FILE
    )
    try:
        saved = read_json(path)
    except OSError, ValueError:
        saved = None
    if not (
        isinstance(saved, dict)
        and saved.get("version") == CORRECTIONS_VERSION
        and type(saved.get("rules")) is int
        and isinstance(saved.get("operations"), list)
    ):
        try:
            root, task, _checkpoint = qa.read_task(row["task"])
            document = read_json(root / "findings.json")
            asked = {item["id"] for item in document.get("uncertain_playtests") or []}
            # A batch saved before batches named their findings applied them
            # all.
            named = row.get("findings") or [
                item["id"] for item in document.get("findings") or []
            ]
            operations = qa.correction_map(
                root,
                [value for value in named if value not in asked],
                [value for value in named if value in asked],
            )["operations"]
        except OSError, ValueError, KeyError, TypeError:
            # Nor can QA apply them now, as from a task in another round.
            return []
        _keep_corrections(folder, row["id"], qa.task_rules(task), operations)
        saved = read_json(path)
    return [{**operation, "rules": saved["rules"]} for operation in saved["operations"]]


def qa_corrections(folder):
    """Every correction Text QA's applies wrote into the game whose Guided
    workspace is *folder*, by data file, oldest first: what a later write of
    the game's translation keeps where the game holds it (util/qa/apply
    `carry`). None for a game with no workspace."""
    if folder is None or not Path(folder).is_dir():
        return {}
    rows = sorted(
        (
            row
            for row in publication.history(folder)
            if row["kind"] == "qa_apply" and row["state"] == "complete"
        ),
        key=lambda row: row["created"],
    )
    found = {}
    for row in rows:
        for operation in _batch_corrections(folder, row):
            found.setdefault(operation["file"], []).append(operation)
    return found


def qa_pointers(folder):
    """Each focus's record of its prepared QA task in a game's workspace."""
    from util.rpgmaker_qa_manifest import FOCUSES

    return [Path(folder) / ("text-qa-" + focus + ".json") for focus in sorted(FOCUSES)]


def qa_pointed_task(folder, pointer):
    """The task folder a focus's record names, inside QA's storage."""
    return _task_folder({"folder": str(folder)}, read_json(pointer))


def qa_capture_outdated(task, data):
    """Whether the game's plugins changed since the prepared QA task in
    *task* captured its screens, so preparing it again captures them again
    and keeps its review; a capture record or plugin files it can't read
    count as unchanged."""
    from util import rpgmaker_qa as qa

    try:
        return qa.capture_outdated(task, data)
    except OSError, ValueError:
        return False


def qa_capture(task):
    """A prepared QA task's latest capture of the game's screens: its round,
    which a capture taken again counts up, and its listing; None for a task
    prepared without one."""
    from util import rpgmaker_qa as qa

    captured = qa.interface_capture(task)
    if not captured:
        return None
    return {"round": captured["round"], "listing": captured["folder"] / "screens.json"}


def qa_outside(task):
    """Text the prepared QA task in *task* found squeezed or cut off on a
    captured screen that its inventory holds no line of, such as a plugin's
    menu command: each label's text, screen title, capture and how short of
    room it is. A task that captured nothing has none."""
    from util import rpgmaker_qa as qa

    root = Path(task)
    captured = qa.interface_capture(root)
    if not captured or not (captured["folder"] / "screens.json").is_file():
        return []
    _places, outside = qa.interface_places(
        captured["folder"], read_json(root / "inventory.json")
    )
    return outside


def reason(row):
    """What is wrong with a reviewed line, as the page shows it: the
    reviewer's one plain sentence, or for a task made before reviewers wrote
    one, their full evidence, which the page shortens."""
    return row.get("summary") or row.get("evidence") or ""


def review_notes(document):
    """Each correction's and question's full review, for the History
    inspector; the page shows only its plain sentence."""
    return [
        {
            "id": row["id"],
            "current": (row.get("shown") or {}).get(
                "current",
                row.get("current")
                or "\n".join(line["current"] for line in row.get("lines") or []),
            ),
            "evidence": row.get("evidence") or "",
            **(
                {"editorial": row["editorial"]["note"]}
                if (row.get("editorial") or {}).get("note")
                else {}
            ),
        }
        for row in [
            *document.get("findings", []),
            *(
                row
                for row in document.get("uncertain_playtests", [])
                if row.get("correction")
            ),
        ]
        # Lint fixes' evidence is their plain sentence, which the page shows.
        if row.get("evidence") not in (None, "", row.get("summary"))
        or (row.get("editorial") or {}).get("note")
    ]


def not_corrected(document):
    """The defects reviewers found but could not correct, as the page shows
    them: a text variable's as it reads. Older tasks asked a question without
    a proposal for these."""
    return [
        {
            "id": row["id"],
            "file": row["id"].split("#", 1)[0],
            "source": (row.get("shown") or {}).get("source", row["source"]),
            "current": (row.get("shown") or {}).get("current", row["current"]),
            "reason": reason(row),
            **(
                {"evidence": row["evidence"]}
                if row.get("summary")
                and row.get("evidence") not in (None, "", row["summary"])
                else {}
            ),
            "places": int(row.get("places") or 1),
        }
        for row in [
            *document.get("not_corrected", []),
            *(
                row
                for row in document.get("uncertain_playtests", [])
                if not row.get("correction")
            ),
        ]
    ]


def qa_report(plan, state=None):
    """What QA could not cover, for the History inspector: lines no reviewer
    judged, defects no correction could fix, Japanese never translated, by
    file and plugin, and text the game squeezes or cuts off that QA holds no
    line of. *state* is the task's qa_state where its caller read it."""
    from util.rpgmaker_qa_preflight import read_sources

    state = qa_state(plan) if state is None else state
    if not state.get("task"):
        raise ValueError("Prepare text QA first.")
    root = Path(state["task"])
    document = (
        read_json(root / "findings.json") if (root / "findings.json").exists() else {}
    )
    outside = qa_outside(root)
    interface = state["status"].get("interface") or {}
    return {
        "not_reviewed": document.get("not_reviewed", []),
        "not_corrected": not_corrected(document),
        "notes": review_notes(document),
        "not_translated": read_sources(read_json(root / "preflight.json")),
        "interface_outside": [
            {"text": row["text"], "title": row["title"]} for row in outside
        ],
        **({"interface_error": interface["error"]} if "error" in interface else {}),
    }


def qa_prepared(plan, task, text):
    """Saves the focus's record of the task preparing QA made or resumed: its
    folder, the digests of its evidence, which must not change, and its
    binding to *text*, the text_digest of the inventory it reviews."""
    immutable = {
        name: digest(project_path(task, name).read_bytes())
        for name in (
            "task.json",
            "inventory.json",
            "context.json",
            "screen-index.json",
        )
    }
    pointer = _pointer(plan)
    with _pointer_lock(pointer):
        write_json(
            pointer,
            {
                "task": str(task),
                "binding": binding(plan, text),
                "immutable": immutable,
            },
        )


def run_qa(plan, log):
    from desktop.backend.workflow_actions import validate_plan
    from util import rpgmaker_qa as qa

    from dazedtl.plugins.service import kept_settings
    from dazedtl.translation import originals

    validate_plan(plan)
    folder = Path(plan["folder"])
    if plan["action"] == "qa_prepare":
        _set_aside(plan, log)
        # A new task builds on the earlier ones, with the lines the user kept.
        adopt_answers(folder)
        # What the release playtest found in the same text goes to review; a
        # task prepared again keeps its own and takes the ones it lacks.
        from .playtest import pending

        focus = plan["options"]["focus"]
        observations = pending(folder, plan["guard"])
        with originals.staged(
            plan["project"]["source"],
            plan["project"]["data"],
            folder,
            ".text-qa-originals-",
        ) as staged:
            task, _state = qa.prepare_task(
                plan["project"]["source"],
                plan["project"]["data"],
                focus,
                folder / "text-qa",
                fit=plan["options"].get("fit"),
                interface=True,
                progress=log,
                observations=observations,
                kept=kept_settings(plan["project"]["source"]),
                since=plan["options"].get("since") or None,
                earlier=not plan["options"].get("everything"),
                storage_key=_storage_key(plan),
                originals=staged,
            )
        if observations:
            log(f"QA reviews {len(observations)} line(s) the playtest found")
        manifest = qa.build_manifest(plan["project"]["data"], focus)
        if not qa.inventory_matches(task, manifest):
            raise ValueError(
                "The cached QA inventory changed. Retain it for investigation and prepare a fresh task."
            )
        qa_prepared(plan, task, qa.text_digest(manifest))
        handoff = qa_handoff(task)
    else:
        handoff = None
    result = qa_state(plan)
    if handoff:
        result["handoff"] = handoff
    log(result["message"])
    return result


# Only a restore's review shows its files' text changes: Apply lists the files
# it overwrites, fitting lists its own changes and QA applies without a review.
COMPARED = {"runtime_restore"}


# The characters of each file's diff and text a review shows, and the equal
# lines around each change.
SHOWN = 16000
CONTEXT = 2
# The lines difflib matches at a time, growing up to the largest window while
# no equal line starts in a window's first three quarters.
WINDOW = 200
LARGEST_WINDOW = 16000


def comparison(raw, candidate):
    """A file's current and replacement text for its review, with the start
    of their unified diff."""
    before = raw.decode("utf-8-sig")
    after = candidate.decode("utf-8-sig")
    diff, truncated = _diff_start(before.splitlines(), after.splitlines())
    return {
        "diff": diff,
        "truncated": truncated,
        "before_text": before[:SHOWN],
        "after_text": after[:SHOWN],
    }


def _opcodes(before, after):
    """difflib opcodes that turn before into after, until their changed lines
    fill the review.

    difflib's match of two whole files grows with the square of their changed
    lines, so a large game's common events took minutes. Equal lines are
    skipped one by one instead, and difflib matches only a window after each
    difference, kept up to an equal line well inside it, where the window's
    end cannot have shifted the match.
    """
    codes, shown, i, j = [], 0, 0, 0

    def add(tag, i1, i2, j1, j2):
        nonlocal shown
        if tag == "equal" and codes and codes[-1][0] == "equal":
            i1, j1 = codes.pop()[1::2]
        elif tag != "equal":
            shown += sum(len(line) + 2 for line in before[i1:i2])
            shown += sum(len(line) + 2 for line in after[j1:j2])
        codes.append((tag, i1, i2, j1, j2))

    while True:
        start = i
        while i < len(before) and j < len(after) and before[i] == after[j]:
            i, j = i + 1, j + 1
        if i > start:
            add("equal", start, i, start + j - i, j)
        if (i, j) == (len(before), len(after)) or shown > SHOWN:
            return codes
        window = WINDOW
        while True:
            # Junk heuristics make repeated lines such as map tiles unmatched.
            found = difflib.SequenceMatcher(
                None, before[i : i + window], after[j : j + window], autojunk=False
            ).get_opcodes()
            if i + window >= len(before) and j + window >= len(after):
                kept = found
                break
            inside = window * 3 // 4
            last = next(
                (
                    index
                    for index in range(len(found) - 1, -1, -1)
                    if found[index][0] == "equal"
                    and max(found[index][1], found[index][3]) < inside
                ),
                None,
            )
            if last is not None:
                tag, i1, i2, j1, j2 = found[last]
                length = min(i2 - i1, inside - max(i1, j1))
                kept = [*found[:last], (tag, i1, i1 + length, j1, j1 + length)]
                break
            if window == LARGEST_WINDOW:
                # However it matched, it turns the window's lines into each other.
                kept = found
                break
            window = min(window * 4, LARGEST_WINDOW)
        for tag, i1, i2, j1, j2 in kept:
            add(tag, i + i1, i + i2, j + j1, j + j2)
        i, j = codes[-1][2], codes[-1][4]


def _hunks(codes):
    """The opcodes grouped into unified diff hunks, as difflib groups them."""
    if not codes:
        return
    codes = list(codes)
    if codes[0][0] == "equal":
        tag, i1, i2, j1, j2 = codes[0]
        codes[0] = tag, max(i1, i2 - CONTEXT), i2, max(j1, j2 - CONTEXT), j2
    if codes[-1][0] == "equal":
        tag, i1, i2, j1, j2 = codes[-1]
        codes[-1] = tag, i1, min(i2, i1 + CONTEXT), j1, min(j2, j1 + CONTEXT)
    group = []
    for tag, i1, i2, j1, j2 in codes:
        if tag == "equal" and i2 - i1 > 2 * CONTEXT:
            group.append((tag, i1, i1 + CONTEXT, j1, j1 + CONTEXT))
            yield group
            group = []
            i1, j1 = i2 - CONTEXT, j2 - CONTEXT
        group.append((tag, i1, i2, j1, j2))
    if group and not (len(group) == 1 and group[0][0] == "equal"):
        yield group


def _span(start, stop):
    """A hunk's line range, as difflib writes it."""
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"


def _diff_start(before, after):
    """The first SHOWN characters of the lines' unified diff, and whether
    more was cut."""
    lines, length = [], 0
    for group in _hunks(_opcodes(before, after)):
        if not lines:
            lines = ["--- Current runtime", "+++ Reviewed replacement"]
            length = sum(len(line) + 1 for line in lines)
        first, last = group[0], group[-1]
        hunk = [f"@@ -{_span(first[1], last[2])} +{_span(first[3], last[4])} @@"]
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                hunk += [" " + line for line in before[i1:i2]]
                continue
            hunk += ["-" + line for line in before[i1:i2]]
            hunk += ["+" + line for line in after[j1:j2]]
        for line in hunk:
            length += len(line) + 1
            if length > SHOWN:
                return "\n".join(lines), True
            lines.append(line)
    return "\n".join(lines), False


def fitting_layout(plan):
    """The Line widths an RPG Maker game's applied text is fitted to, or None
    for a game DazedTL does not fit."""
    from util.rpgmaker_rewrap import Layout

    project = plan["project"]
    if project.get("engine") not in {"MVMZ", "ACE"}:
        return None
    return Layout.of_game(project["source"], project.get("widths") or {})


def fitting_reading(plan):
    """How the engine reads the messages of a project's game, by its speaker
    settings (util.rpgmaker_blocks.Reading): fitting lays out each text the
    engine sends on its own."""
    from util.rpgmaker_blocks import Reading

    return Reading.of(plan["project"].get("engine_options"))


def fit_output(
    document, name, layout, areas=None, *, newline=False, resized=False, reading=None
):
    """A translated file's bytes with every translated line that does not
    fit the Line widths wrapped again, and how many values that changed; no
    bytes when nothing needs it. *resized* says the text was fitted to other
    widths, and *reading* reads a message's texts (see
    util.rpgmaker_rewrap.fit_document)."""
    from util.rpgmaker_rewrap import fit_document

    changes = len(
        fit_document(
            document, name, layout, areas=areas, resized=resized, reading=reading
        ).changes
    )
    if not changes:
        return None, 0
    return engine_json(document, newline=newline), changes


def engine_json(document, *, newline=False):
    """*document*'s bytes in the engine's own formatting, so only the values
    DazedTL changed differ from the file it saved."""
    text = json.dumps(document, ensure_ascii=False, indent=4)
    return (text + "\n" if newline else text).encode("utf-8")


def imported_document(before, staged, name, target):
    """*staged*, a copy of the working copy *before* with a translation
    file's lines set in place, as Guided's own output keeps it: each changed
    value's source in `_original` and each message written with Guided's
    full stops and spacing for *target*, as Assistant-led's writer writes
    them (util/len_originals). Apply fits it to the Line widths."""
    from util.len_originals import preserve_originals, write_messages

    result = preserve_originals(before, staged, filename=name, language=target)
    write_messages(before, result, target)
    return result


def unfitted(document, name, layout, reading=None):
    """The translated values in *document* that do not fit the Line widths
    even wrapped again, such as help that needs more rows than its window
    shows; fits *document* in place, a message's texts read by *reading*."""
    from util.rpgmaker_rewrap import fit_document

    return fit_document(document, name, layout, reading=reading).misfits


def applied_receipt(folder):
    """The applied-output receipt of a Guided workspace *folder*, which names
    each file's output the last Apply put in (`files`) and that output as
    fitted to the Line widths (`written`), or none before an Apply."""
    path = Path(folder) / "applied-outputs.json"
    return read_json(path) if path.exists() else {}


def as_applied(receipt, name, value):
    """Whether a game file's hash *value* is what the last Apply in *receipt*
    wrote: its output, or that output fitted to the Line widths."""
    return value is not None and value in {
        receipt.get("files", {}).get(name),
        receipt.get("written", {}).get(name),
    }


def _kept_with_conditions(root, relative, output, receipt, places):
    """The game's copy of a file whose saved *output*, which lacks choice
    conditions an earlier translation file import left out, an Apply already
    put in and which was edited since, such as by Text QA, with those
    conditions put back (rpgmaker_blocks `restore_conditions`), so Apply
    keeps the edits; None for a copy that lacks none, which Apply overwrites
    as ever."""
    from util.rpgmaker_blocks import restore_conditions

    name = relative.name
    if receipt.get("files", {}).get(name) != output:
        return None
    raw = project_path(root, relative.as_posix()).read_bytes()
    if as_applied(receipt, name, digest(raw)):
        return None
    try:
        document = decode_json(raw)
    except ValueError:
        # A copy an edit broke is put back whole.
        return None
    if not restore_conditions(document, places):
        return None
    return engine_json(document, newline=raw.endswith(b"\n"))


def prepare_publication(plan):
    from desktop.backend.workflow_actions import validate_plan

    validate_plan(plan)
    return _frozen(plan)


def frozen_edit(plan, name):
    """Freezes the publication of the file *name* for a save of one of its
    lines (translation/hand_edits), whose working copy holds the edit: the
    file as an Apply writes it, None where the game holds it so already.
    Nobody reviews it, so it replaces only the bytes it froze."""
    from dazedtl.translation import hand_edits

    edit = {**plan, "action": hand_edits.ACTION, "options": {"files": [name]}}
    rows = _frozen(edit)["publication"]
    if all(row["before"] == row["after"] for row in rows):
        publication.discard(plan["folder"], edit["publication"])
        return None
    return edit["publication"]


def edited_outside(plan, name):
    """Whether the game's copy of the file *name* holds edits made outside
    DazedTL since its last Apply, which that file's next publication
    replaces: an Apply's review asks about them first, and a write nobody
    reviews, such as a save of a line (translation/hand_edits), is refused
    instead. Text QA's corrections there are DazedTL's own."""
    from dazedtl.translation import hand_edits

    root, folder = Path(plan["project"]["source"]), Path(plan["folder"])
    receipt = applied_receipt(folder)
    relative = (Path(plan["project"]["data"]).relative_to(root) / name).as_posix()
    game = project_path(root, relative, exists=False)
    if name not in receipt.get("files", {}) or not game.exists():
        return False
    if as_applied(receipt, name, digest(game.read_bytes())):
        return False
    if not qa_corrections(folder).get(name):
        return True
    # What an Apply of the file as it is would ask about.
    probe = {**plan, "action": hand_edits.ACTION, "options": {"files": [name]}}
    rows = _frozen(probe)["publication"]
    publication.discard(folder, probe["publication"])
    return any(row["later_edits"] for row in rows)


def _frozen(plan):
    """Freezes the batch *plan* publishes and returns its review; the plan
    gains the frozen batch (`publication`)."""
    from dazedtl.translation import hand_edits

    root, data, folder = (
        Path(plan["project"]["source"]),
        Path(plan["project"]["data"]),
        Path(plan["folder"]),
    )
    action, options = plan["action"], plan["options"]
    if action == "runtime_undo":
        # Undoing goes through the game's checkpoints in one click, so it
        # freezes nothing; its run checks the batch again.
        rows = [
            {
                "path": row["path"],
                "destination": str(root / row["path"]),
                "before": row["after"],
                "after": row["before"],
                "size": row["size"],
                "later_edits": False,
            }
            for row in publication.undo_files(folder, root, options["publication"])
        ]
        return {
            "publication": rows,
            "paths": [row["path"] for row in rows],
            "files": len(rows),
        }
    prefix = data.relative_to(root)
    candidates, outputs, restored, sources, written = {}, {}, None, {}, {}
    # The corrections a Text QA batch applies or undoes, and the ones an
    # apply leaves as they were, each with why.
    corrected, left_out = None, []
    # Files whose game copy, edits and all, Apply keeps.
    kept_edits = set()
    # Each file's hash without the Text QA corrections an Apply keeps in it,
    # so those alone read as no later edit.
    qa_only = {}
    # An Apply, and a save of a line, which publishes its file as one does.
    applies = action in {"export_selected", hand_edits.ACTION}
    if applies:
        from util.qa.apply import _render_json_like, carry
        from util.qa.records import _set_pointer
        from util.rpgmaker_blocks import restore_conditions
        from util.rpgmaker_locale import write_locale

        saved = plan.get("run_output")
        output_folder = Path(saved["folder"]) if saved else folder
        layout = fitting_layout(plan)
        reading = fitting_reading(plan)
        receipt = applied_receipt(folder)
        corrections = qa_corrections(folder)
        for name in options["files"]:
            path = live_path(output_folder, "translated/" + name)
            output = path.read_bytes()
            if saved and digest(output) != saved["outputs"].get(name):
                raise ValueError("Saved Batch output changed. Review this Batch again.")
            # Parse the same bytes that will be frozen for publication.
            document = decode_json(output)
            outputs[name] = digest(output)
            # Translation fitted the output to the widths of its run, which
            # may be narrower than the game's now, and left System.json the
            # game's locale, which Assistant-led's writer sets as this does.
            fitted = None
            if layout:
                # A translation file import once wrote choices without their
                # plugin conditions, which read as translated, so no import or
                # run writes them again; Apply puts them back.
                repaired = restore_conditions(document)
                kept = (
                    _kept_with_conditions(
                        root, prefix / name, outputs[name], receipt, repaired
                    )
                    if repaired and not saved and action == "export_selected"
                    else None
                )
                if kept is not None:
                    # Only the conditions go in, keeping the game's later edits.
                    candidates[(prefix / name).as_posix()] = kept
                    kept_edits.add(name)
                    continue
                localized = write_locale(document, name, layout.target)
                fitted = fit_output(
                    document,
                    name,
                    layout,
                    resized=True,
                    reading=reading,
                )[0]
                if fitted is None and (localized or repaired):
                    fitted = engine_json(document)
            # Text QA's corrections the game holds stay on the lines this
            # output gives as QA corrected them, laid out as QA wrote them.
            if corrections.get(name):
                game = project_path(root, (prefix / name).as_posix(), exists=False)
                raw = game.read_bytes() if game.exists() else None
                kept = carry(
                    document,
                    None if raw is None else decode_json(raw),
                    corrections[name],
                )
                if kept and raw is not None:
                    fitted = (
                        engine_json(document)
                        if fitted is not None
                        else _render_json_like(output, document)
                    )
                    # The game's copy with those lines as this output gives
                    # them, which is the last Apply's when no other edit was
                    # made there since.
                    held = decode_json(raw)
                    for line in kept:
                        for pointer, value in line.items():
                            _set_pointer(held, pointer, value)
                    qa_only[name] = digest(_render_json_like(raw, held))
            # The lines the user edited by hand keep their text.
            if hand_edits.hold(plan, name, document, layout):
                fitted = (
                    engine_json(document)
                    if fitted is not None
                    else _render_json_like(output, document)
                )
            if fitted is not None:
                candidates[(prefix / name).as_posix()] = fitted
                written[name] = digest(fitted)
                continue
            candidates[(prefix / name).as_posix()] = output
            # Apply publishes the saved output itself, checked by hash.
            sources[(prefix / name).as_posix()] = path
    elif action == "runtime_restore":
        candidates, restored = publication.restore_candidates(
            folder, root, options["publication"]
        )
    elif action == "fit_text":
        # New Line widths: the translated text of the files DazedTL applied,
        # in the areas the widths changed, wherever a line no longer fits.
        # Files it never applied, such as ones translated by hand, stay.
        from util.len_originals import LISTED_MISFITS

        layout = fitting_layout(plan)
        reading = fitting_reading(plan)
        plan["fitted_lines"] = 0
        plan["misfits"], plan["misfit_count"] = [], 0
        receipt = applied_receipt(folder)
        applied = receipt.get("files", {})
        # Only files an Apply published: one whose bytes merely equal a run's
        # output, such as a map with nothing to translate, is the game's own.
        for name in sorted(set(options["files"]) & set(applied), key=str.casefold):
            relative = (prefix / name).as_posix()
            raw = project_path(root, relative).read_bytes()
            document = decode_json(raw)
            fitted, changes = fit_output(
                document,
                name,
                layout,
                set(options["areas"]),
                newline=raw.endswith(b"\n"),
                resized=True,
                reading=reading,
            )
            # A line edited by hand keeps the rows it was typed with in a
            # window as wide as before.
            if hand_edits.hold(plan, name, document, layout):
                fitted = engine_json(document, newline=raw.endswith(b"\n"))
                if fitted == raw:
                    fitted = None
            # What no wrap fits at these widths, in every area, as the game
            # will hold it once this fit is written.
            misfits = unfitted(document, name, layout, reading)
            plan["misfits"] += misfits[: LISTED_MISFITS - len(plan["misfits"])]
            plan["misfit_count"] += len(misfits)
            if fitted is None:
                continue
            candidates[relative] = fitted
            plan["fitted_lines"] += changes
            # A file as the last Apply wrote it is still that Apply's, now
            # fitted to the new widths, so the next Apply reads no edits.
            if as_applied(receipt, name, digest(raw)):
                written[name] = digest(fitted)
        if not candidates:
            return {"publication": [], "paths": [], "files": 0}
    elif action in {"qa_apply", "qa_undo"}:
        from util import rpgmaker_qa as qa

        state = qa_state(plan)
        if options.get("task") != state["task"]:
            raise ValueError(
                "The QA task changed. Choose corrections from the current findings."
            )
        chosen, proposals = qa_selection(state, action, options)
        # Applying an undone correction again checks each of its lines against
        # the text QA reviewed, as Undo does, so edits elsewhere since the
        # first apply do not stop it.
        undone = {
            row["id"]
            for row in state["findings"] + state["questions"]
            if row.get("state") == "undone"
        }
        again = action == "qa_apply" and set(chosen + proposals) <= undone
        if action == "qa_apply" and not again and not state["current"]:
            raise ValueError(state["message"])
        task_root, task, _checkpoint = qa.read_task(state["task"])
        try:
            selected = qa.correction_map(
                task_root, chosen, proposals, undo=action == "qa_undo"
            )
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        # A line the user edited by hand keeps their text: its correction
        # is left out, with why, and the others apply.
        mine = (
            hand_edits.kept_from(plan, selected["operations"])
            if action == "qa_apply"
            else {}
        )
        if mine:
            left_out = [
                {
                    "id": identity,
                    "reason": f"You edited \u201c{' '.join(mine[identity].split())}"
                    "\u201d by hand on Lines, and a line you edited keeps your "
                    "text.",
                }
                for identity in sorted(mine)
            ]
            # A batch that leaves every correction out still names their
            # files, as the game holds them.
            for name in {
                row["file"]
                for row in selected["operations"]
                if row["finding_id"] in mine
            }:
                candidates[(prefix / name).as_posix()] = project_path(
                    root, (prefix / name).as_posix()
                ).read_bytes()
            chosen = [value for value in chosen if value not in mine]
            proposals = [value for value in proposals if value not in mine]
            selected = qa.correction_map(task_root, chosen, proposals)
        corrected = chosen + proposals
        with system.staging_folder(folder, "qa-candidates-") as staging:
            scratch = staging / "data"
            scratch.mkdir()
            for path in data.glob("*.json"):
                shutil.copyfile(
                    project_path(root, path.relative_to(root).as_posix()),
                    scratch / path.name,
                )
            write_json(
                staging / "inventory.json", read_json(task_root / "inventory.json")
            )
            scratch_task = {**task, "data_root": str(scratch)}
            try:
                qa.apply_loaded_correction_map(
                    staging,
                    scratch_task,
                    selected,
                    read_json(task_root / "inventory.json"),
                    dry_run_name="dry-run.json",
                    regression_name="regression.json",
                )
            except qa.RegressionError as exc:
                # Each correction by the sentence the page shows for it.
                raise ValueError(
                    exc.describe(
                        {
                            row["id"]: row["reason"]
                            for row in state["findings"] + state["questions"]
                        }
                    )
                ) from exc
            except ValueError as exc:
                if action == "qa_undo" and "Expected" in str(exc):
                    raise ValueError(
                        "A line changed in the game since QA corrected it, so the "
                        "correction can't be undone here. Use History or edit it."
                    ) from exc
                if again and "Expected" in str(exc):
                    raise ValueError(
                        "A line changed in the game since QA reviewed it, so the "
                        "correction can't be applied again. Run QA again to check it."
                    ) from exc
                raise
            changed = {row["file"] for row in selected["operations"]}
            for name in changed:
                candidates[(prefix / name).as_posix()] = project_path(
                    scratch, name
                ).read_bytes()
            if state["current"]:
                # The game's text with this batch in it is the task's own, so
                # its Apply or Undo leaves the task current; a batch on text
                # changed since leaves it as it was.
                named = set(corrected)
                in_game = set(_in_game(state["findings"], state["questions"]))
                after = in_game | named if action == "qa_apply" else in_game - named
                text = qa.game_text(
                    data,
                    _focus(plan),
                    {name: scratch / name for name in changed},
                    rules=qa.task_rules(task),
                )
                _bind(plan, state["task"], {tuple(sorted(after)): text})
    else:
        raise ValueError("Unknown text publication.")
    frozen = publication.freeze(
        folder,
        root,
        candidates,
        action,
        outputs=outputs,
        restore=restored,
        # An Apply replaces what the game holds as it writes, as its
        # review said it would.
        overwrite=action == "export_selected",
        sources=sources,
        written=written,
        run=(plan.get("run_output") or {}).get("run_id")
        if action == "export_selected"
        else None,
        runs=plan.get("output_runs") if action == "export_selected" else None,
        task=options["task"] if action in {"qa_apply", "qa_undo"} else None,
        findings=corrected,
        left_out=left_out,
    )
    if action == "qa_apply":
        _keep_corrections(
            folder, frozen["id"], qa.task_rules(task), selected["operations"]
        )
    if action == "export_selected":
        plan["overwrite_runtime"] = True
    plan["publication"] = frozen
    receipt = applied_receipt(folder)
    previous = receipt.get("files", {})
    rows = []
    for row in frozen["files"]:
        name = Path(row["path"]).name
        # The frozen row's index and mode stay internal to publication.
        change = {
            **{key: row[key] for key in ("path", "before", "after", "size")},
            "destination": str(root / row["path"]),
            # An Apply that leaves a file as the game holds it replaces none
            # of its edits, and the Text QA corrections it keeps are none.
            "later_edits": applies
            and name in previous
            and name not in kept_edits
            and row["before"] != row["after"]
            and not as_applied(receipt, name, row["before"])
            and not as_applied(receipt, name, qa_only.get(name)),
        }
        if action in COMPARED:
            # A file a batch added compares with none.
            current = project_path(root, row["path"], exists=False)
            change.update(
                comparison(
                    current.read_bytes() if current.exists() else b"",
                    candidates[row["path"]] or b"",
                )
            )
        rows.append(change)
    return {
        "publication": rows,
        "paths": [row["path"] for row in rows],
        "files": len(rows),
    }


def run_fit(plan, log):
    """Fit the game's translated text to new Line widths in one backed-up
    publication."""
    log(plan["label"])
    files = prepare_publication(plan)["files"]
    # The text the widths leave too long, which Guided lists while the
    # game holds this fit's text.
    unfit = {
        "misfits": plan["misfits"],
        "misfit_count": plan["misfit_count"],
        "widths": plan["project"]["widths"],
    }
    if not files:
        message = (
            "No lines needed rewrapping."
            if unfit["misfit_count"]
            else "Every line already fits the new Line widths."
        )
        return {"files": 0, "lines": 0, "message": message, **unfit}
    lines = plan["fitted_lines"]
    counted = f"{lines:,} {'line' if lines == 1 else 'lines'}"
    log(f"Fitting {counted}.")
    return {
        **run_publication(plan, log),
        "lines": lines,
        # Wider widths join lines as well as break them.
        "message": f"Fitted {counted} to the new Line widths.",
        **unfit,
    }


def run_undo(plan, log):
    """Takes a text batch out of the game through its checkpoint."""
    from desktop.backend.workflow_actions import validate_plan

    from dazedtl.translation import originals
    from dazedtl.translation.checkpoint_records import Records

    validate_plan(plan)
    saved = plan.get("original") or {}
    root = Path(plan["project"]["source"])
    original = (
        originals.saved(saved["workspace"], saved["project_id"], root)
        if saved
        else None
    )
    records = Records(
        root,
        Path(saved["workspace"]) if saved else None,
        saved.get("project_id"),
        Path(plan["folder"]),
    )
    return publication.undo(
        plan["folder"],
        root,
        plan["options"]["publication"],
        records,
        original=original,
        log=log,
    )


def run_publication(plan, log):
    validate_publication(plan)
    return publication.publish(
        plan["folder"], plan["project"]["source"], plan["publication"], log
    )


def validate_publication(plan):
    from desktop.backend.workflow_actions import action_guard, validate_plan

    if plan.get("overwrite_runtime") and plan.get("action") == "export_selected":
        current = action_guard(plan["project"], plan["folder"])
        if {key: value for key, value in current.items() if key != "data"} != {
            key: value for key, value in plan["guard"].items() if key != "data"
        }:
            raise ValueError(
                "The saved output, destination or settings changed. Review Apply again."
            )
    else:
        validate_plan(plan)
