"""The phases of an Assistant-led translation, and who holds each.

The session a user pastes the starting prompt into is the orchestrator
(len_steps). The helper's `orchestrate` names the phase that comes next and,
for a phase a worker does, that worker's one-line prompt; the worker asks
for its brief by its name, which makes it the phase's holder, and ends with
an end report, `finish`, saying the phase is done or, with `--blocked`, what
it needs from the user. Translation and Text QA's review are the
orchestrator's to coordinate and have no holder: they are done when the
app's own records say so, the newest translation run and QA's task. With
Thorough investigation on, the orchestrator coordinates the investigation
itself and ends it with its own end report.

A phase has one holder at a time, and time alone never hands it to another
name: a worker writing an extractor or waiting on a playtest may be silent
for twenty minutes, and two workers writing the game's files at once is the
failure. The helper cannot tell a worker still at work from one that ended
in silence, so for a phase held with no report `orchestrate` tells the
orchestrator to release it unless it is a subagent it started that is still
running; a released worker's next brief or finish is told to stop.

A phase that does not finish is not started again without end, and never
stuck for good. Every release counts as a start that ended with no report,
and so does naming a phase again whose worker reported it done while its
work is missing, such as an extraction that organized no run; after
RESTARTS of them since the user last copied the prompt in DazedTL,
orchestrate names no worker for it and says to ask the user to copy the
prompt again. Only the user's own copy starts the count again, never an
assistant's call that builds the prompt (`copied`). A blocked report is not
counted: orchestrate says to ask the user what it needs, once, and names the
phase again after that, with the user's answer when the orchestrator gives
it. A stopped report, from a worker whose model won't or can't go on with
the work, such as text it refuses, stops the phase at once, as RESTARTS of
starts with no report do: orchestrate names no worker and says to tell the
user why, and Progress shows the stop with its reason (`stopped_at`) until
the user copies the prompt again, perhaps after switching the model.

Work that no longer covers a phase reopens it, as the progress report's
phases reopen (progress_report): an undo or a go back past its checkpoint,
a game update, new or corrected translations, and Text QA's apply, which the
checks follow (`reopened`). A job begun before the phases had end reports
has none: a phase with no end report is done when the progress report marks
its phase complete (len_steps.PROGRESS), so orchestrate goes on from the
first phase that is not.

The record lives in the project's records beside its progress report, out
of the game, and only this module reads or writes it.

A Guided task its copy hands to a worker is held by the same rules
(assistant_tasks): `hold`, `end`, `free`, `waiting`, `stopped` and `start`
work on the state of any piece of work one worker holds, a phase or such a
task, which a `Work` names for the replies.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from util import workers

from dazedtl import system
from dazedtl.storage import exclusive

from . import claims
from .files import read_json
from .len_steps import BRIEFED, PROGRESS
from .project import media, review_focus

VERSION = 1
# The phases in the order orchestrate names them.
ORDER = (
    "preparation",
    "investigation",
    "extraction",
    "translation",
    "images",
    "injection",
    "checks",
    "review",
    "patch",
)
# Starts that ended with no report before orchestrate stops naming a worker.
RESTARTS = 2
# What a stopped worker is told.
STOP = "Stop and end with one line."
# Why work stopped after RESTARTS of its starts ended with no report.
NO_REPORT = "its workers ended twice without a report"


@dataclass(frozen=True)
class Work:
    """A piece of work one worker holds, as its replies name it: its *name*,
    the *noun* for it, the helper arguments that print its *brief*, *finish*
    and *release* it and say what comes next (*again*), what the user
    *copies* again in DazedTL, and what the orchestrator does with a
    worker's question besides asking it (*asking*)."""

    name: str
    noun: str
    brief: str
    finish: str
    release: str
    again: str
    copies: str
    asking: str = ""


def phase_work(name):
    """The phase *name* as a piece of work."""
    return Work(
        name,
        "phase",
        f"brief --phase {name}",
        f"finish --phase {name}",
        f"release --phase {name}",
        "orchestrate",
        "prompt",
        ", and report it as the progress blocker with the answer you need as"
        " next_action",
    )


def scope(options, update):
    """The phases a job of *options* goes through, in order: an official
    update's task starts at extraction, the images phase only with the
    game's images or movies to do, and Text QA's review only as the options
    choose."""
    left_out = {
        *(("preparation", "investigation") if update else ()),
        *(() if media(options) else ("images",)),
        *(() if review_focus(options) else ("review",)),
    }
    return [phase for phase in ORDER if phase not in left_out]


def copied(workspace, project_id, update, *, by_user):
    """Records the prompt built for the project, for an official *update*
    or not, which says where its job starts; a copy *by_user* in DazedTL
    also starts the count of restarts again."""
    with _held(workspace, project_id) as record:
        record["update"] = update
        if by_user:
            record["copied"] = workers.now()


def reopened(workspace, project_id, names, *, unreported=False, chosen=False):
    """Reopens *names*, phases whose work no longer covers the game, so a
    worker does them again: only after a done report, which a later one
    then replaces. A phase before one whose worker is at work stays done,
    since that worker made the change and carries it through, unless the
    change is *chosen*: work an option the user turned on adds, which no
    worker carries. An *unreported* reopening is one the progress report
    does not mirror, such as an update's of images or Text QA's apply's of
    the checks, so only an end report ends it, even for a job begun before
    the end reports."""
    with _held(workspace, project_id) as record:
        phases = record["phases"]
        held = [name for name in ORDER if (phases.get(name) or {}).get("holder")]
        last = -1 if chosen else max((ORDER.index(name) for name in held), default=-1)
        for name in names:
            if ORDER.index(name) < last:
                continue
            state = phases.setdefault(name, {})
            state["reopened"] = workers.now()
            if unreported:
                state["unreported"] = True


def progress_reopened(workspace, project_id, names):
    """Reopens the phases that report under the progress report's phases
    *names*, which work no longer covers (progress_report); the
    investigation stays done, since its guidance outlives the game's
    files."""
    reopened(
        workspace,
        project_id,
        [
            phase
            for phase, name in PROGRESS.items()
            if name in names and phase != "investigation"
        ],
    )


def update_applied(workspace, project_id):
    """Reopens what an applied official update leaves to do: its text is
    extracted again, and the phases after it reopen, as the progress report
    shows them; and images, which that report leaves done, since the new
    version may bring images of its own."""
    reopened(
        workspace,
        project_id,
        [
            phase
            for phase in ORDER[ORDER.index("extraction") :]
            if phase in BRIEFED and phase != "images"
        ],
    )
    reopened(workspace, project_id, ["images"], unreported=True)


def preparing(workspace, project_id):
    """Whether the project's text is still being extracted: a worker, or the
    session alone, holds the extraction phase and may still change the units
    the newest estimate was organized from, which would fail a run approved
    meanwhile. The app offers no approval until then (Translation.start); a
    project with no record, as before the phases, never waits."""
    if not _path(workspace, project_id).is_file():
        return False
    with _held(workspace, project_id) as record:
        return bool((record["phases"].get("extraction") or {}).get("holder"))


def done_at(workspace, project_id, phase):
    """When *phase*'s last end report said done, a time workers.now() gave,
    or "" when its last report says otherwise or there is none: work saved
    before then that the phase carries into the game, such as a hand edit
    the assistant writes in (unit_edits), is in it. Read without waiting
    for the record's lock, for the Lines page."""
    try:
        found: Any = read_json(_path(workspace, project_id))
        ends = found["phases"][phase].get("ends") or []
        last = ends[-1] if ends else {}
        return str(last.get("at") or "") if last.get("state") == "done" else ""
    except OSError, ValueError, KeyError, TypeError, AttributeError:
        return ""


def update(workspace, project_id):
    """The official update whose task the prompt last built was, or None."""
    with _held(workspace, project_id) as record:
        return record.get("update")


def forget(workspace, project_id):
    """Ends every phase record, whose work Start over set aside; a worker
    still at work is then told it holds nothing."""
    system.unlink(_path(workspace, project_id), missing_ok=True)


def take(workspace, project_id, phase, options, *, worker=None, alone=None):
    """Records who does *phase*: the worker named *worker*, which becomes its
    one holder; the session itself, *alone* for the reason given; or with
    neither, the orchestrator coordinating a thorough investigation. Returns
    the question the phase last stopped on with the user's answer, which its
    brief carries."""
    with _held(workspace, project_id) as record:
        if phase not in BRIEFED or phase not in scope(options, record.get("update")):
            raise ValueError(
                f"Choose a phase a worker does for this project: {', '.join(p for p in scope(options, record.get('update')) if p in BRIEFED)}."
            )
        state = record["phases"].setdefault(phase, {})
        thorough = phase == "investigation" and options["thorough_investigation"]
        if worker is None and alone is None:
            if not thorough:
                raise ValueError("Name the worker the brief is for.")
            if state.get("holder"):
                raise ValueError(
                    f"{phase} is held by {state['holder']}; release it first."
                )
            return _answered(state)
        if alone is None and thorough:
            raise ValueError(
                "With Thorough investigation on, the orchestrator coordinates the"
                f" investigation itself and no worker takes it. {STOP}"
            )
        return hold(
            state,
            record.setdefault("workers", {}),
            phase_work(phase),
            worker=worker,
            alone=alone,
        )


def finish(
    workspace, project_id, phase, options, *, worker=None, blocked=None, stopped=None
):
    """Records *phase*'s end report from its holder: done, *blocked* on
    what it needs from the user, or *stopped* for why it can't go on, in one
    line. Without *worker* it is the session's own end of a phase it does
    alone, or of the thorough investigation it coordinates."""
    if phase not in BRIEFED:
        raise ValueError("Choose a phase a worker does.")
    with _held(workspace, project_id) as record:
        line = end(
            record["phases"].setdefault(phase, {}),
            phase_work(phase),
            worker=worker,
            blocked=blocked,
            stopped=stopped,
            unheld=phase == "investigation" and options["thorough_investigation"],
        )
    return {
        "role": "worker" if worker is not None else "orchestrator",
        "phase": phase,
        "next": (
            "Stopped: end with that line; the orchestrator tells the user."
            if stopped is not None
            else "Stopped: end with that line; the orchestrator asks the user."
            if line
            else "Finished: end with one line saying what you saved."
        )
        if worker is not None
        else "Run orchestrate and do what it says.",
    }


def release(workspace, project_id, phase):
    """Frees *phase* from its holder at once; the start counts as one that
    ended with no report, and the worker's next brief or finish is told to
    stop."""
    if phase not in BRIEFED:
        raise ValueError("Choose a phase a worker does.")
    with _held(workspace, project_id) as record:
        holder = free(record["phases"].setdefault(phase, {}), phase_work(phase))
    return {
        "role": "orchestrator",
        "phase": phase,
        "released": holder,
        "next": "Run orchestrate for the line of the worker that does it now.",
    }


def hold(state, found, work, *, worker=None, alone=None):
    """Makes the worker named *worker* the one holder of *work*, whose
    *state* this is, registered among the workers *found*; or with *alone*,
    the session itself, for the reason given. Returns the question the work
    last stopped on with the user's answer, which its brief carries."""
    holder = state.get("holder")
    if alone is not None:
        reason = claims.one_line(alone, "Say why you work alone")
        if holder and not state.get("alone"):
            raise ValueError(
                f"{work.name} is held by {holder} since {_when(state['since'])}:"
                f" release it with {work.release} first."
            )
        state.update(holder=_SESSION, since=workers.now(), alone=reason)
        return _answered(state)
    name = claims.worker_name(worker)
    _usable(state, name)
    if holder and holder != name:
        raise ValueError(
            f"{work.name} is held by {_named(state)} since {_when(state['since'])}. {STOP}"
        )
    if any(end.get("worker") == name for end in state.get("ends", [])):
        raise ValueError(f"Worker {name} already finished {work.name}. {STOP}")
    if holder != name:
        workers.register(found, name, None)
        workers.start_run(found, name)
        state.update(holder=name, since=workers.now())
        state.pop("alone", None)
    return _answered(state)


def end(state, work, *, worker=None, blocked=None, stopped=None, unheld=False):
    """Records the end report of *work*, whose *state* this is, from its
    holder named *worker*: done, *blocked* on what it needs from the user,
    or *stopped* for why it can't go on, in one line, which it returns.
    Without *worker* it is the session's own end of work it does alone, or,
    *unheld*, of work it coordinates itself."""
    if blocked is not None and stopped is not None:
        raise ValueError("End with --blocked or --stopped, not both.")
    line = (
        claims.one_line(stopped, "Say why the work can't go on")
        if stopped is not None
        else None
        if blocked is None
        else claims.one_line(blocked, "Say what you need")
    )
    holder = state.get("holder")
    if worker is not None:
        name = claims.worker_name(worker)
        _usable(state, name)
        if holder != name:
            raise ValueError(
                f"{work.name} is not yours: "
                + (f"{_named(state)} holds it." if holder else "no worker holds it.")
                + f" {STOP}"
            )
    elif holder and holder != _SESSION:
        raise ValueError(f"{work.name} is held by {holder}, which finishes it itself.")
    elif not holder and not unheld:
        raise ValueError(f"Name the worker that finishes {work.name}.")
    report = {
        "worker": None if holder == _SESSION else holder,
        "at": workers.now(),
        "state": "stopped" if stopped is not None else "blocked" if line else "done",
    }
    if line:
        report["line"] = line
    if state.get("alone"):
        # Why the session did it itself, which the record keeps.
        report["alone"] = state["alone"]
    state.setdefault("ends", []).append(report)
    for key in ("holder", "since", "alone", "unreported"):
        state.pop(key, None)
    return line


def free(state, work):
    """Frees *work*, whose *state* this is, from its holder at once, which
    it returns, None for the session itself; a worker's start counts as one
    that ended with no report, and its next command is told to stop."""
    holder = state.get("holder")
    if not holder:
        raise ValueError(f"No worker holds {work.name}.")
    if holder != _SESSION:
        state.setdefault("released", []).append({"worker": holder, "at": workers.now()})
    for key in ("holder", "since", "alone"):
        state.pop(key, None)
    return None if holder == _SESSION else holder


def waiting(state, work, command, since=""):
    """What the orchestrator does while *work*, whose *state* this is, is
    held, by a worker or by the session alone, or stopped on a question for
    the user it has not asked yet, after *since*, when the user last copied
    it in DazedTL, which starts it afresh; None otherwise."""
    holder = state.get("holder")
    if holder == _SESSION:
        return {
            "next": f"You do {work.name} yourself, alone: do it as `{command}"
            f" {work.brief} --alone` printed it, and end it with `{command}"
            f" {work.finish}`."
        }
    if holder:
        return {
            "holder": holder,
            "since": state["since"],
            "next": f"{work.name} is held by {holder} since {_when(state['since'])}."
            f" If {holder} is not a subagent you started that is still running,"
            f" release it with `{command} {work.release}` and start it again.",
        }
    ends = state.get("ends") or []
    if (
        ends
        and ends[-1]["state"] == "blocked"
        and not ends[-1].get("asked")
        and ends[-1]["at"] > since
    ):
        ends[-1]["asked"] = workers.now()
        return {
            "blocked": ends[-1]["line"],
            "next": f"{work.name} stopped: its worker needs this from the user:"
            f" {ends[-1]['line']} Ask the user exactly that{work.asking}. When they"
            f' answer, run `{command} {work.again} --answer "<their answer, in one'
            f' line>"`, which starts the {work.noun} again with the answer in its'
            " brief.",
        }
    return None


def halted(state, since):
    """Why the work whose *state* this is stopped after *since*, when the
    user last copied it in DazedTL, in one line: its worker's stopped
    report, or RESTARTS of its starts that ended with no report while no
    done report came after them; None while it goes on."""
    ends = state.get("ends") or []
    if ends and ends[-1]["state"] == "stopped" and ends[-1]["at"] > since:
        return ends[-1]["line"]
    if _restarts(since, state) >= RESTARTS:
        last = max(row["at"] for row in state["released"])
        if not any(end["state"] == "done" and end["at"] > last for end in ends):
            return NO_REPORT
    return None


def stopped(state, work, since):
    """The reply for *work*, whose *state* this is, once it stopped after
    *since*, when the user last copied it in DazedTL (`halted`); None
    before."""
    why = halted(state, since)
    if why is None:
        return None
    if why == NO_REPORT:
        return {
            "next": f"{work.name} ended twice without a report: ask the user to copy"
            f" the {work.copies} again in DazedTL"
        }
    return {
        "stopped": why,
        "next": f"{work.name} stopped: its worker can't go on:"
        f" {why if why[-1] in '.!?' else why + '.'} Tell the user"
        " exactly that, and that they can switch the model in their coding"
        f" assistant and copy the {work.copies} again in DazedTL, which picks up"
        " the saved work; then end",
    }


def stopped_at(workspace, project_id):
    """Where the project's phases stopped since the user last copied the
    prompt in DazedTL, as Progress shows it: the first such phase's
    progress report phase and why (`halted`), or None. Read without waiting
    for the record's lock, for the observer."""
    try:
        record: Any = read_json(_path(workspace, project_id))
        since = record.get("copied") or ""
        for name in ORDER:
            why = halted(record["phases"].get(name) or {}, since)
            if why is not None:
                return {"phase": PROGRESS.get(name, name), "reason": why}
    except OSError, ValueError, KeyError, TypeError, AttributeError:
        pass
    return None


def start(state, found, work, prefix, command):
    """The one-line prompt of a worker to start for *work*, whose *state*
    this is, named *prefix* and a number no worker *found* or in its record
    has: {"worker", "prompt"}."""
    seen = {
        *(end.get("worker") for end in state.get("ends") or []),
        *(row.get("worker") for row in state.get("released") or []),
        *found,
    }
    number = 1
    while f"{prefix}-{number}" in seen:
        number += 1
    name = f"{prefix}-{number}"
    return {
        "worker": name,
        "prompt": claims.prompt_line(command, name, f"{work.brief} --worker {name}"),
    }


def answer(state, text):
    """Keeps the user's *text* as the answer to the question *state*'s work
    last stopped on and its orchestrator asked, which its next brief
    carries; False when it waits for none."""
    ends = state.get("ends") or []
    if (
        ends
        and ends[-1]["state"] == "blocked"
        and ends[-1].get("asked")
        and not ends[-1].get("answer")
    ):
        ends[-1]["answer"] = text
        return True
    return False


def next_move(workspace, project_id, facts, command, answer=None):
    """The helper's `orchestrate`: the phase that comes next and what the
    orchestrator does, with the one-line prompt of each worker to start.
    *facts* holds what the app's own records say of the job (Facts);
    *answer* is the user's answer to the question a phase stopped on."""
    with _held(workspace, project_id) as record:
        if answer is not None:
            _answer(record, claims.one_line(answer, "Give the user's answer"))
        phases = scope(facts.options, record.get("update"))
        for phase in phases:
            if not _done(record, phase, facts):
                return _move(record, phase, phases, facts, command)
    return {
        "role": "orchestrator",
        "phase": None,
        "next": "Every phase is done: the patch is packaged and the tool feedback"
        " given. Tell the user the translation is delivered, with what its last"
        " worker said.",
    }


class Facts:
    """What the app's own records say of a job, which orchestrate reads:
    the project's *options*, the phases its *progress* report marks, its
    newest *translation* run (Translation.translation_facts) and a function
    giving Text QA's *review* step, asked only once the phases before it are
    done."""

    def __init__(self, options, progress, translation, review):
        self.options = options
        self.progress = progress or {}
        self.translation = translation
        self._review = review
        self._step = None

    def review(self):
        if self._step is None:
            self._step = self._review() or {"step": "done"}
        return self._step


# The holder of a phase the pasted session does alone.
_SESSION = "(the session)"


def _path(workspace, project_id):
    return Path(workspace) / "translation/projects" / project_id / "phases.json"


@contextmanager
def _held(workspace, project_id) -> Iterator[dict[str, Any]]:
    """The project's phase record, read again and saved once the block
    ends, unless it refused; one change at a time, from any process."""
    path = _path(workspace, project_id)
    with exclusive(path.with_suffix(".lock")):
        try:
            record: Any = read_json(path)
        except ValueError, OSError:
            record = None
        if not isinstance(record, dict) or record.get("version") != VERSION:
            record = {"version": VERSION}
        record.setdefault("phases", {})
        before = repr(record)
        yield record
        if repr(record) != before:
            system.write_json(path, record)


def _done(record, phase, facts):
    """Whether *phase* needs nothing more: the app's records for
    translation and the review, else its last end report, done and newer
    than what reopened it; a phase with no end report, of a job begun
    before them, by the progress report."""
    if phase == "translation":
        return facts.translation["state"] == "done"
    if phase == "review":
        return facts.review()["step"] == "done"
    state = record["phases"].get(phase) or {}
    if state.get("holder"):
        return False
    ends = state.get("ends") or []
    reopened = state.get("reopened") or ""
    if phase == "extraction" and facts.translation["state"] in {"missing", "stale"}:
        # It organizes the run translation needs, again when a session
        # before the orchestrator's prompt, or another mode, organized it.
        return False
    if ends:
        last = ends[-1]
        return last["state"] == "done" and last["at"] > reopened
    # Done by a session before the end reports, as its progress report
    # says, unless reopened where that report does not show it: an update
    # reopens images, and Text QA's apply the checks, which it leaves done.
    progress = facts.progress.get(PROGRESS[phase])
    if progress in {"complete", "out_of_scope"} and not state.get("unreported"):
        return True
    # An investigation an older prompt's session finished, which reported
    # it as part of extraction, before organizing a run.
    return phase == "investigation" and facts.translation["state"] != "missing"


def _move(record, phase, phases, facts, command):
    """What the orchestrator does for *phase*, the first not done."""
    reply = {"role": "orchestrator", "phase": phase}
    if phase == "translation":
        return reply | _translation(record, phases, facts, command)
    if phase == "review":
        return reply | _review(facts, command)
    state = record["phases"].setdefault(phase, {})
    held = waiting(state, phase_work(phase), command)
    if held:
        return reply | held
    ends = state.get("ends") or []
    if (
        ends
        and ends[-1]["state"] == "done"
        and ends[-1]["at"] > (state.get("reopened") or "")
    ):
        # Reported done, but its work is missing. A start that saved nothing,
        # an extraction that organized no run, counts as a restart; a run
        # that only needs organizing again, in the project's mode or for its
        # workers, starts the phase again freely, as a reopened phase does.
        if facts.translation["state"] == "missing":
            state.setdefault("released", []).append(
                {"worker": ends[-1]["worker"], "at": workers.now(), "unsaved": True}
            )
        state["reopened"] = workers.now()
    capped = stopped(state, phase_work(phase), record.get("copied") or "")
    if capped:
        return reply | capped
    if phase == "investigation" and facts.options["thorough_investigation"]:
        return reply | {
            "next": "With Thorough investigation on, you coordinate the investigation"
            f" yourself: run `{command} brief --phase investigation` and follow what"
            f" it prints, then run `{command} finish --phase investigation` and"
            f" `{command} orchestrate`."
        }
    return reply | _started([(phase, state)], record, command)


def _translation(record, phases, facts, command):
    found = facts.translation
    run = found.get("run")
    if found["mode"] == "agent":
        reply = {
            "run_id": run,
            "next": f"Translation is yours to coordinate: run `{command} run --run"
            f" {run}` and do what it says, starting the workers it names, until it says"
            " every request is saved; then run orchestrate again.",
        }
    else:
        reply = {
            "run_id": run,
            "next": f"Translation goes through the user's API connection: inspect run"
            f" {run} with `{command} run --run {run}` and follow your prompt's rules"
            " for API runs, then wait with run --wait until it is complete and run"
            " orchestrate again.",
        }
    # Images may run beside the translation.
    state = record["phases"].setdefault("images", {})
    ends = state.get("ends") or []
    if (
        "images" in phases
        and not _done(record, "images", facts)
        and not state.get("holder")
        and not (ends and ends[-1]["state"] == "blocked")
        and not stopped(state, phase_work("images"), record.get("copied") or "")
    ):
        started = _started([("images", state)], record, command)
        reply["start"] = started["start"]
        reply["next"] += " Beside it, start the images worker: " + started["next"]
    return reply


def _review(facts, command):
    step = facts.review()
    apply = (
        f"run `{command} qa --apply --wait 60`, which applies QA's findings once the"
        " user has answered its open questions in DazedTL"
    )
    if step["step"] != "apply":
        task = (
            f"run `{command} qa --prepare` and follow the README of the task it names"
            if step["step"] == "prepare"
            else f"follow the README of the task `{command} qa --status` names"
        )
        apply = (
            f"{task}, its Coordinator section, as its coordinator, starting its"
            f" reviewers, until `{command} qa --status` reports the task complete; then"
            f" {apply}"
        )
    return {
        "next": f"Text QA's review is yours to coordinate: {apply}. Leave the rest of"
        " what qa's next names to the workers orchestrate names, and run orchestrate"
        " again."
    }


def _started(chosen, record, command):
    """The workers to start for the phases *chosen*, each with a name the
    phase has not seen."""
    return {
        "start": [
            {"phase": phase}
            | start(state, record.get("workers", {}), phase_work(phase), phase, command)
            for phase, state in chosen
        ],
        "next": starting(command, "orchestrate"),
    }


def starting(command, again):
    """What the orchestrator does with the worker a reply's start names, and
    the helper arguments *again* it then runs."""
    return (
        "Start 1 worker now, a subagent of its own, and give it only its line"
        " from start, as written. Do none of its work yourself. When it ends, run"
        f" `{command} {again}` again and do what it says."
    )


def _restarts(since, state):
    """The starts of a piece of work that ended with no report since the
    user last copied it in DazedTL, at *since*."""
    return sum(row["at"] > since for row in state.get("released") or [])


def _answer(record, text):
    """Keeps the user's *text* as the answer to the question a phase last
    stopped on, which its next brief carries."""
    if not any(answer(state, text) for state in record["phases"].values()):
        raise ValueError("No phase waits for the user's answer.")


def _answered(state):
    """The question *state*'s phase last stopped on, with the user's answer."""
    ends = state.get("ends") or []
    if ends and ends[-1]["state"] == "blocked" and ends[-1].get("answer"):
        return {"line": ends[-1]["line"], "answer": ends[-1]["answer"]}
    return None


def _usable(state, name):
    """Refuses a worker that was released from the work whose *state* this
    is and holds it no longer."""
    if state.get("holder") == name:
        return
    if any(row.get("worker") == name for row in state.get("released") or []):
        raise ValueError(f"You were released. {STOP}")


def _named(state):
    return (
        "the session that started you, which works alone"
        if state.get("holder") == _SESSION
        else state.get("holder")
    )


def _when(stamp):
    """A record's time as the orchestrator reads it."""
    try:
        return datetime.fromisoformat(stamp).strftime("%Y-%m-%d %H:%M UTC")
    except TypeError, ValueError:
        return str(stamp)
