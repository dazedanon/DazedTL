"""Tasks handed to a coding assistant, listed the same way across stages.

Each feature's copy reply says what it handed out: its kind, request id and
the result files it expects back. One record per kind keeps when it was
copied, so the app can say what is still waiting without asking each
feature, and whether anything came back since. A task that keeps working
after its first results also names the file it saves last, so it does not
read finished early, and one whose assistant validates its results after
saving them names the validator's report, so it reads finished only once a
passing report follows them. The features keep their own requests, reports
and validation. A path in the game folder is kept relative to it, so a
moved game's tasks still find their results.

The session the user pastes a copied task into is the task's orchestrator:
what the user's own Copy hands out is a few lines, the same for every task,
that start one worker, a subagent, which asks the project helper's `task`
for the task's full text. That text is saved for the project and kind when
the task is copied, outside the game, and the worker holding it is the
task's one holder by the phases' rules (phases): a second name is refused
until its holder finishes or the orchestrator releases it, a released
worker is told to stop, and after RESTARTS starts with no report since the
user last copied the task, the orchestrator is told to ask the user to copy
it again. Two tasks are pasted whole as before, since their own text makes
the pasted session the coordinator of their subagents: Text QA, and Names &
glossary with Thorough investigation on (the copy says so, `coordinator`).
An assistant's helper call that records a copy, such as the final check's
`plugins --task`, gets the task's text as before, releases no holder and
starts no count again.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from util import workers

from dazedtl import system
from dazedtl.storage import write_json

from . import claims, phases
from .files import RECORD_LIMIT, read_json
from .helper_command import LOOPBACK_NOTE, helper_command
from .len_steps import STOPPING

KINDS = (
    "names",
    "line_widths",
    "event_text",
    "plugins",
    "image_discovery",
    "image_editing",
    "qa",
    "walkthrough",
    # Every method's: the lines the user hands over on Lines (line_tasks).
    "lines",
)
# What the helper's replies call each kind, as its panel does.
TITLES = {
    "names": "Names & glossary",
    "line_widths": "Line widths",
    "event_text": "Event text sources",
    "plugins": "Plugin files",
    "image_discovery": "Image investigation",
    "image_editing": "Image translation",
    "qa": "Text QA",
    "walkthrough": "Player walkthrough",
    "lines": "Lines for your assistant",
}
# What a record keeps of who holds the task, across copies (phases).
HOLDING = (
    "brief",
    "named",
    "proposed",
    "counted",
    "holder",
    "since",
    "alone",
    "ends",
    "released",
    "reopened",
    "workers",
)


def _time(seconds=None):
    moment = (
        datetime.now(UTC) if seconds is None else datetime.fromtimestamp(seconds, UTC)
    )
    return moment.isoformat(timespec="milliseconds")


# What a record names its files by.
PATHS = ("expects", "finish", "validation")


def _in_game(path, root):
    from util.paths import in_game

    return in_game(path, root)


def _from_game(path, root):
    from util.paths import from_game

    return from_game(path, root)


def _rebased(record, change):
    """record with change applied to each file it names."""
    return {
        key: (
            [change(path) for path in value]
            if key == "expects"
            else change(value)
            if key in PATHS
            else value
        )
        for key, value in record.items()
    }


class AssistantTasks:
    def __init__(self, workspace, game=lambda _project_id: None):
        """game names a project's game folder, where relative paths are."""
        self.workspace = Path(workspace)
        self.root = self.workspace / "assistant-tasks"
        self.game = game
        self.lock = threading.Lock()
        # Validation reports by path, read again only when they change.
        self.reports = {}

    def _path(self, project_id):
        if not isinstance(project_id, str) or not re.fullmatch(
            r"[0-9a-f]{32}", project_id
        ):
            raise ValueError("Choose an open project.")
        return self.root / (project_id + ".json")

    def _load(self, project_id):
        path = self._path(project_id)
        if not path.exists():
            return {}
        value = read_json(path, limit=RECORD_LIMIT)
        tasks = value.get("tasks") if isinstance(value, dict) else None
        if not isinstance(tasks, dict):
            raise ValueError("Saved assistant tasks are invalid.")
        return {
            kind: tasks[kind] for kind in KINDS if isinstance(tasks.get(kind), dict)
        }

    def _save(self, project_id, tasks):
        write_json(self._path(project_id), {"version": 1, "tasks": tasks})

    def copied(self, project_id, handoff, text, *, by_user):
        """Records a copied task, replacing an earlier one of its kind, and
        returns what the copy hands out. The user's own Copy (*by_user*) of a
        task a worker does saves its *text* and hands out the orchestrator's
        lines; it also releases the task's holder and starts its count of
        restarts again. Any other copy hands out *text* and keeps who holds
        the task."""
        kind = handoff.get("kind")
        if kind not in KINDS:
            raise ValueError("Unknown assistant task.")
        with self.lock:
            tasks = self._load(project_id)
            game = self.game(project_id)
            record = {
                "requestId": str(handoff.get("requestId") or ""),
                "copiedAt": _time(),
                "expects": [str(path) for path in handoff.get("expects", [])],
                **({"finish": str(handoff["finish"])} if handoff.get("finish") else {}),
                **(
                    {"validation": str(handoff["validation"])}
                    if handoff.get("validation")
                    else {}
                ),
            }
            state = {
                key: value
                for key, value in tasks.get(kind, {}).items()
                if key in HOLDING
            }
            handed = text
            if by_user:
                # The holder, and every worker an earlier copy or reply named
                # that never asked for the text, is told the user copied the
                # task again when it next asks: this copy names another.
                if state.get("holder") and phases.free(state, _work(kind)):
                    state["released"][-1]["copied"] = True
                for named in state.pop("named", None) or []:
                    if not any(
                        row.get("worker") == named
                        for row in (state.get("ends") or [])
                        + (state.get("released") or [])
                    ):
                        state.setdefault("released", []).append(
                            {"worker": named, "at": workers.now(), "copied": True}
                        )
                state["counted"] = workers.now()
                state.pop("brief", None)
                state.pop("proposed", None)
                if not handoff.get("coordinator"):
                    path = self.root / project_id / (kind + ".txt")
                    system.write_text(path, text)
                    state["brief"] = str(path)
                    handed = self._lines(project_id, kind, state)
            elif not state.get("holder"):
                # The assistant that asked does what is left itself, from the
                # text it got: no worker takes the user's older copy now.
                state.pop("brief", None)
            tasks[kind] = (
                _rebased(record, lambda path: _in_game(path, game)) if game else record
            ) | state
            self._save(project_id, tasks)
        return handed

    def _lines(self, project_id, kind, state):
        """What the user's Copy of a task a worker does hands out: the
        orchestrator's lines, which start its first worker."""
        command = helper_command(self.workspace, project_id)
        task = f"{command} task --kind {kind}"
        worker = _named(state, kind, command)
        game = self.game(project_id)
        return (
            "This is one user-requested DazedTL"
            + (" task" if kind == "lines" else " Guided Workflow task")
            + f", {TITLES[kind]}"
            + (
                f", for the game {json.dumps(str(game), ensure_ascii=False)}"
                if game
                else ""
            )
            + ". You are its orchestrator: a worker, a subagent you start, does the"
            " task. Do none of its work and read none of its instructions yourself.\n\n"
            "Start one subagent now and give it only this line, as written, changing"
            f" nothing:\n\n{worker['prompt']}\n\n"
            f"When it ends, run `{task}` and do what its next says. Then pass the"
            " subagent's own report on to the user in full, since it holds what"
            " changed and what needs their review. If it ends saying the user copied"
            " the task again, stop and tell the user so: the session they pasted"
            " the newer copy into does the task.\n\n"
            "The user's instructions decide whether other agents take part: when the"
            " user tells you to work alone, or you can't start subagents at all, run"
            f" `{task} --alone \"<the user's words, or why you can't>\"` instead, do"
            " the task yourself as it prints and tell the user what changed and what"
            " needs their review.\n\n"
            f"{LOOPBACK_NOTE} If permission is denied or unavailable, tell the user"
            " that restriction.\n"
        )

    def task(
        self,
        project_id,
        kind,
        outdated=lambda: "",
        *,
        worker=None,
        alone=None,
        finish=False,
        blocked=None,
        stopped=None,
        release=False,
        answer=None,
    ):
        """The helper's `task --kind`: the task's full text for the worker
        named *worker*, which becomes its holder, or for the session that
        does it *alone*; with *finish*, its holder's end report, *blocked*
        on what it needs from the user or *stopped* for why it can't go on;
        with *release*, its holder freed;
        else where it stands, after keeping the user's *answer* to what its
        worker needed. *outdated* gives what the task's feature says when
        its saved results no longer match the game, else ""."""
        if kind not in KINDS:
            raise ValueError("Choose a copied Guided task: " + ", ".join(KINDS) + ".")
        brief = worker is not None or alone is not None
        if (
            (worker is not None and alone is not None)
            or (finish and (release or alone is not None))
            or (release and brief)
            or ((blocked is not None or stopped is not None) and not finish)
            or (answer is not None and (brief or finish or release))
        ):
            raise ValueError(
                "Give the task's worker, --alone, --finish, --release or --answer,"
                " as the helper's help says."
            )
        work = _work(kind)
        command = helper_command(self.workspace, project_id)
        task = f"task --kind {kind}"
        with self.lock:
            tasks = self._load(project_id)
            record = tasks.get(kind, {})
            before = repr(record)
            reply: dict[str, Any] = {"role": "orchestrator", "kind": kind}
            if worker is not None and any(
                row.get("worker") == worker and row.get("copied")
                for row in record.get("released") or []
            ):
                # Its orchestrator's lines say to stop on this, since the
                # session the newer copy went to does the task.
                raise ValueError(
                    f"You were released. {phases.STOP[:-1]} saying the user copied"
                    " the task again."
                )
            if release:
                reply["released"] = phases.free(record, work)
                reply["next"] = (
                    f"Run `{command} {task}` for the line of the worker that does it now."
                )
            elif finish:
                line = phases.end(
                    record, work, worker=worker, blocked=blocked, stopped=stopped
                )
                reply["next"] = (
                    f"Run `{command} {task}` to see where the task stands, and tell"
                    " the user what changed and what needs their review."
                )
                if worker is not None:
                    reply.update(
                        role="worker",
                        next="Stopped: end with that line; the orchestrator tells the user."
                        if stopped is not None
                        else "Stopped: end with that line; the orchestrator asks the user."
                        if line
                        else "Finished: end with your report of what changed and what"
                        " needs the user's review; the orchestrator passes it on to"
                        " them in full.",
                    )
            elif worker is not None or alone is not None:
                reply |= self._brief(
                    record, work, command, task, worker=worker, alone=alone
                )
            else:
                if answer is not None and not phases.answer(
                    record, claims.one_line(answer, "Give the user's answer")
                ):
                    raise ValueError(
                        f"No question of {work.name} waits for the user's answer."
                    )
                row = next(
                    (
                        row
                        for row in self._rows(project_id, tasks)
                        if row["kind"] == kind
                    ),
                    None,
                )
                reply |= _standing(record, row, work, command, task, outdated)
            if kind in tasks and repr(record) != before:
                self._save(project_id, tasks)
        return reply

    def _brief(self, record, work, command, task, *, worker=None, alone=None):
        """The task's saved text for its holder, with the user's answer to
        what it last stopped on."""
        if not record.get("brief"):
            raise ValueError(
                f"{work.name} is not copied for a worker: the user copies it in"
                " DazedTL, or its copy was pasted whole into a session, which does"
                f" it itself. {phases.STOP}"
            )
        if (
            worker is not None
            and record.get("holder") != worker
            and not any(
                row.get("worker") == worker for row in record.get("released") or []
            )
        ):
            capped = phases.stopped(record, work, record.get("counted") or "")
            if capped:
                raise ValueError(f"{capped['next']}. {phases.STOP}")
        try:
            text = system.read_text(record["brief"])
        except OSError as exc:
            raise ValueError(
                f"The text of {work.name} is gone from DazedTL's workspace: ask the"
                f" user to copy the task again in DazedTL. {phases.STOP}"
            ) from exc
        asked = phases.hold(
            record, record.setdefault("workers", {}), work, worker=worker, alone=alone
        )
        if asked:
            text += (
                f"\n\nThis task stopped before on what it needed from the user:"
                f" {asked['line']} The user answered: {asked['answer']}\n"
            )
        if worker is None:
            return {
                "brief": text,
                "next": f"Do the task yourself as the brief says, then run `{command}"
                f" {task} --finish`.",
            }
        return {
            "role": "worker",
            "worker": worker,
            "brief": text,
            "next": f"Do the task as the brief says. You are DazedTL worker {worker}:"
            " the session that started you is the task's orchestrator. Do this task"
            " and none other, and start no workers or subagents of your own. You"
            " can't ask or tell the user anything yourself. When its work is saved,"
            f" run `{command} {task} --worker {worker} --finish` as your last command,"
            " then end with the report the brief asks for, of what changed and what"
            " needs the user's review: the orchestrator passes it on to the user in"
            " full. When the work cannot continue without the user, finish all"
            ' independent work first, then run it with --blocked "<exactly what you'
            ' need from the user, in one line>" and end with that line: the'
            " orchestrator asks the user. "
            + STOPPING
            + " When a reply tells you to stop, stop and end with one line.",
        }

    def released(self, project_id, kind, worker):
        """Whether the user's newer copy of the task *kind* released the
        worker *worker*, which its next helper call is told to stop on."""
        with self.lock:
            record = self._load(project_id).get(kind, {})
        return any(
            row.get("worker") == worker and row.get("copied")
            for row in record.get("released") or []
        )

    def relocate(self, project_id, before):
        """A record from before then names files in a moved game by their
        old paths, which become relative to the game folder."""
        with self.lock:
            tasks = self._load(project_id)
            moved = {
                kind: _rebased(record, lambda path: _in_game(path, before))
                for kind, record in tasks.items()
            }
            if moved != tasks:
                self._save(project_id, moved)

    def dismiss(self, project_id, kind):
        """Marks a task abandoned; its saved results stay with its feature."""
        if kind not in KINDS:
            raise ValueError("Unknown assistant task.")
        with self.lock:
            tasks = self._load(project_id)
            # A task copied before records existed has none yet.
            tasks[kind] = {
                **tasks.get(kind, {"requestId": "", "copiedAt": "", "expects": []}),
                "dismissed": True,
            }
            self._save(project_id, tasks)
        return {"kind": kind}

    def view(self, project_id):
        """Every record, with the newest time a result it expects was saved.

        Only file times are read, so the observer can afford it; a
        validation report is read again only when its time or size changes.
        """
        return self._rows(project_id, self._load(project_id))

    def _rows(self, project_id, tasks):
        rows = []
        game = self.game(project_id)
        for kind, stored in tasks.items():
            record = (
                _rebased(stored, lambda path: _from_game(path, game))
                if game
                else stored
            )
            saved = [
                time
                for path in record.get("expects", [])
                if (time := _saved(path)) is not None
            ]
            row = {
                "kind": kind,
                "requestId": record.get("requestId", ""),
                "copiedAt": record.get("copiedAt", ""),
                "resultAt": _time(max(saved)) if saved else None,
                "dismissed": bool(record.get("dismissed")),
            }
            if record.get("finish"):
                finished = _saved(record["finish"])
                row["finishedAt"] = None if finished is None else _time(finished)
            if record.get("validation"):
                row["validation"] = self._report(record["validation"])
            row["unfinished"] = _unfinished(row)
            row["stopped"] = phases.halted(record, record.get("counted") or "")
            rows.append(row)
        return sorted(rows, key=lambda row: row["copiedAt"])

    def _report(self, path):
        """A validation report's outcome; None while none is readable, such as
        one still being written."""
        try:
            info = Path(path).stat()
        except OSError:
            return None
        key = (info.st_mtime_ns, info.st_size)
        cached = self.reports.get(path)
        if cached and cached[0] == key:
            return cached[1]
        outcome = None
        try:
            report = read_json(path)
        except OSError, ValueError:
            report = None
        if isinstance(report, dict) and report.get("status") in {"passed", "failed"}:
            summary = report.get("summary")
            errors = summary.get("errors") if isinstance(summary, dict) else None
            outcome = {
                "savedAt": _time(info.st_mtime),
                "passed": report["status"] == "passed",
                "errors": errors if type(errors) is int and errors > 0 else 0,
            }
        self.reports[path] = (key, outcome)
        return outcome


def _saved(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def _unfinished(row):
    """Whether the copy *row* views is still with its assistant: nothing it
    expects came back since the copy, the result it saves last has not, or,
    for a task whose assistant validates its results, no passing validation
    followed the last one. The task list and each task's panel read it, and
    the helper's `task`."""
    saved = row["resultAt"]
    if not saved or saved < row["copiedAt"]:
        return True
    if "validation" in row:
        report = row["validation"]
        if not (report and report["savedAt"] >= saved and report["passed"]):
            return True
    if "finishedAt" in row:
        return not (row["finishedAt"] and row["finishedAt"] >= row["copiedAt"])
    return False


def _named(record, kind, command):
    """The line of a worker to start for the task *kind*, whose *record*
    this is, with a name no worker has had and no copy or reply has given
    out, so two sessions never start workers of one name; the user's next
    Copy tells it to stop if it never asked for the text."""
    taken = {**record.get("workers", {}), **dict.fromkeys(record.get("named") or [])}
    line = phases.start(record, taken, _work(kind), kind, command)
    record.setdefault("named", []).append(line["worker"])
    return line


def _proposed(record, kind, command):
    """The line of the worker a status reply tells the orchestrator to start
    for the task *kind*: the one the last reply named, while it has not asked
    for the text, so asking again names no new worker; else a new name."""
    name = record.get("proposed")
    if (
        name
        and name not in record.get("workers", {})
        and not any(
            row.get("worker") == name
            for row in (record.get("ends") or []) + (record.get("released") or [])
        )
    ):
        return {
            "worker": name,
            "prompt": claims.prompt_line(
                command, name, f"{_work(kind).brief} --worker {name}"
            ),
        }
    line = _named(record, kind, command)
    record["proposed"] = line["worker"]
    return line


def _work(kind):
    """The task *kind* as a piece of work one worker holds (phases)."""
    task = f"task --kind {kind}"
    return phases.Work(
        TITLES[kind],
        "task",
        task,
        f"{task} --finish",
        f"{task} --release",
        task,
        "task",
    )


def _later(stamp, *others):
    """Whether the time *stamp* is after each of *others*, times in any of
    the records' ISO forms; an empty one is before all."""

    def moment(value):
        return (
            datetime.fromisoformat(value) if value else datetime.min.replace(tzinfo=UTC)
        )

    return all(moment(stamp) > moment(other) for other in others)


def _standing(record, row, work, command, task, outdated):
    """Where the task whose *record* and view *row* these are stands, as its
    panel in DazedTL reads it, and what its orchestrator does next;
    *outdated* gives what its feature says when its saved results no longer
    match the game."""
    if not row or row["dismissed"]:
        return {
            "state": "not_copied",
            "next": f"{work.name} is not copied: ask the user to copy it in DazedTL.",
        }
    facts = {
        "copied_at": row["copiedAt"],
        "results_at": row["resultAt"],
        **({"finished_at": row["finishedAt"]} if "finishedAt" in row else {}),
        **({"validation": row["validation"]} if "validation" in row else {}),
    }
    # What the orchestrator passes on once its worker ended; a session that
    # did a task pasted whole reports on it itself.
    report = (
        " Pass the worker's own report on to the user in full: it holds what"
        " changed and what needs their review."
        if record.get("brief")
        else " Tell the user what changed and what needs their review."
    )
    holder = record.get("holder")
    if holder and not row["unfinished"] and not record.get("alone"):
        # Every result is saved while its worker has not ended: it has only
        # its report left.
        return {
            "state": "done",
            **facts,
            "holder": holder,
            "since": record["since"],
            "next": f"{work.name} is done: its results are saved. When {holder}"
            f" ends, pass its own report on to the user in full: it holds what"
            " changed and what needs their review.",
        }
    held = phases.waiting(record, work, command, record.get("counted") or "")
    if held:
        return {"state": "with_assistant", **facts, **held}
    stale = outdated()
    if stale:
        return {
            "state": "outdated",
            **facts,
            "next": f"DazedTL reads {work.name} outdated: {stale}{report} Tell them"
            " to copy the task again in DazedTL to have it done again.",
        }
    if not row["unfinished"]:
        return {
            "state": "done",
            **facts,
            "next": f"{work.name} is done: its results are saved.{report}",
        }
    standing = {
        "state": "results_saved"
        if row["resultAt"] and row["resultAt"] >= row["copiedAt"]
        else "with_assistant",
        **facts,
    }
    if not record.get("brief"):
        return standing | {
            "next": f"This copy of {work.name} was pasted whole into a session, which"
            " does the task itself: no worker takes it."
        }
    ends = record.get("ends") or []
    missing = ""
    if (
        ends
        and ends[-1]["state"] == "done"
        and _later(ends[-1]["at"], record.get("reopened", ""), row["copiedAt"])
    ):
        # Its worker reported it done after the copy, and its results are
        # missing: a start that saved nothing counts as a restart.
        record.setdefault("released", []).append(
            {"worker": ends[-1]["worker"], "at": workers.now(), "unsaved": True}
        )
        record["reopened"] = workers.now()
        missing = (
            f"Its worker reported {work.name} done, but DazedTL has not seen all"
            " its results. "
        )
    capped = phases.stopped(record, work, record.get("counted") or "")
    if capped:
        return standing | capped
    line = _proposed(record, row["kind"], command)
    return standing | {
        "start": [{"kind": row["kind"]} | line],
        "next": missing + phases.starting(command, task),
    }
