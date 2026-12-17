"""An Assistant only run's requests, handed to workers.

The session a user pastes DazedTL's prompt into is the run's orchestrator:
`run` tells it how many workers to start, each a subagent of its own, and
prints each one's one-line prompt; it starts them and translates nothing.
A worker asks for its brief by its name, which prints the worker's rules,
what every request of the run shares, once, and the first request it holds;
`accept --worker --next` saves a receipt and hands it the next. Only the
worker holding a request saves its first translation, while a correction
comes from anyone, as before.

Text QA's worker rules decide who a worker is and the AI helper it runs on,
the run its brief starts and its budget, when a request whose worker went
quiet goes to the next one, and which helpers may take a request one of
them declined ([util.workers]). This module adds what a translation run
needs: a worker keeps one group of requests in play order, a name gets one
run, which also ends at DECLINES_IN_A_ROW declines since its last save, at
most AT_ONCE work at once, and a newer run, or Start over, ends an
older run's claims. A worker on another AI helper than the orchestrator's,
as the declined-requests prompt starts one, takes only what the
orchestrator's workers declined, and with no orchestrator of its own to
start a fresh one, its run has no budget and no end at declines: one paste of that prompt
translates the declined requests, as before the hand-out.

A run is handed out only when organize froze POLICY in it, from one input,
`organize --hand-out` (organize_command), which only the prompts that name
the session the orchestrator give. A session holding an older prompt never
passes it, so its runs, and every run saved before, are the session's as
they always were; a user's instruction to work alone, or an assistant that
can't start subagents, hands a run to the session with `brief --alone`.

What a claim needs is kept in the run's record beside the plan, which a
claim never reads: the sizes the run was organized under, each request's
group and source characters (`hand_out`), the workers (`workers`, each
with when it declined, `declined_at`), and on
each request's state its holder (`assigned_to`, `assigned_at`) and the
helpers that declined it. Nothing is keyed on a worker and no older record
is rewritten. Every change to them goes through `_held`, one run at a time,
on top of the dispatch the helper's requests share.
"""

import re
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from util import workers
from util.prompt_pair import delivered_block

from dazedtl import system
from dazedtl.settings.language_pair import run_source

from .files import MARKER_LIMIT, read_json
from .helper_command import translator_opening
from .jobs import declined_message
from .organize import AGENT_CHARACTERS, delivered, holders
from .project import WORK
from .requests import (
    assistant_guidance,
    assistant_view,
    source_language,
    target_language,
)
from .results import Results

# A run organized with this input hands its requests to workers; organize
# freezes it in the run's compile record, so a run organized without it,
# by an older prompt or before DazedTL had it, stays the session's.
POLICY = "worker-runs-v1"

# The sizes, chosen and not measured (the plan's section 5); the run's
# record keeps the ones it was organized under.
#
# A worker's run ends once the requests it saved hold this many source
# characters, three full Assistant only requests: Text QA ends a run after
# six bundles to keep a reviewer's context small, a translation request is
# several times a bundle, and a 200,000-token context holds about four.
RUN_CHARACTERS = 3 * AGENT_CHARACTERS
# At most this many workers at once, Text QA's number, and no more than
# there are groups with waiting requests, since a group goes to one worker
# at a time.
AT_ONCE = 4
# A worker's run also ends once it declined this many requests since it
# last saved one: a model that won't translate a scene seldom translates
# the next, and every request it reads costs as much as one it saves, so a
# worker whose model refuses the game's content stops early instead of
# reading every request left. A fresh worker takes other requests, and
# none its helper declined.
DECLINES_IN_A_ROW = 2

# What a worker's reply tells it at its end.
STOP = "stop now and end with one line saying how many requests you saved and declined"
# A worker's name, which also names its receipt file.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
REASON_LIMIT = 300

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_LOCK = threading.Lock()


def organize_command(*, complete=False):
    """The organize command every prompt and brief that names the session
    the orchestrator prints, whose input hands the run out."""
    return (
        "organize --input <project-relative units file>"
        + (" --complete" if complete else "")
        + f" --hand-out {POLICY}"
    )


def frozen(mode, given):
    """What organize's compile record freezes for the hand-out *given* to
    it, in a run of *mode*: the policy for an Assistant only run, nothing
    for an API run, whose requests DazedTL sends itself."""
    if given is not None and given != POLICY:
        raise ValueError(f"Choose the hand-out {POLICY}, or leave it out.")
    return {"hand_out": POLICY} if given and mode == "agent" else {}


def planned(compile_record, units, plan, preceding):
    """What a run organized under the policy keeps in its plan: the sizes
    and each request's group and source characters, which its record copies
    (jobs RunStore.create), and the earlier lines each request quotes, whose
    saved English a worker reads with it (organize.delivered). None for a
    run organized without the policy."""
    if (
        compile_record.get("hand_out") != POLICY
        or compile_record["configuration"]["mode"] != "agent"
    ):
        return None
    group = {unit["id"]: unit["group"] for unit in units}
    return {
        "hand_out": {
            "policy": POLICY,
            "run_characters": RUN_CHARACTERS,
            "at_once": AT_ONCE,
            "groups": {batch["id"]: group[batch["id"]] for batch in plan["batches"]},
            "characters": {
                batch["id"]: sum(len(text) for text in batch["sources"].values())
                for batch in plan["batches"]
            },
        },
        "preceding": preceding,
    }


def organized(workspace, project_id, run):
    """Records *run*, just created, as the project's newest translation run,
    which replaces an older run's claims (ended). A run that finishes
    another's declined requests replaces nothing."""
    if run.get("finishes"):
        return
    system.write_json(
        _newest(workspace, project_id), {"run": run["id"], "created": run["created"]}
    )


def started_over(workspace, project_id):
    """Ends the claims of every run of the project, whose work Start over
    set aside (ended)."""
    system.write_json(
        _newest(workspace, project_id), {"run": None, "created": workers.now()}
    )


def handed(job):
    """Whether *job* is an Assistant only run handed to workers."""
    return (
        job["kind"] == "translation"
        and job["mode"] == "agent"
        and (job.get("hand_out") or {}).get("policy") == POLICY
    )


def report(store, job, command) -> dict[str, Any]:
    """What the helper's `run` adds for an Assistant only run: who the caller
    is and its next move, and for the orchestrator of a handed-out run its
    workers and the ones to start."""
    if job["kind"] != "translation" or job["mode"] != "agent":
        return {}
    # A declined request another run translated since reads as saved.
    job = store.settled(job)
    run = job["id"]
    states = job["states"]
    if job.get("alone"):
        # A request a worker still holds is its to save, so the session
        # reads past it while another waits, and then translates it too:
        # the first receipt saved counts.
        after = _stall_after(job)
        pending = [
            (n, row)
            for n, row in enumerate(states.values())
            if row["state"] == "pending"
        ]
        index = next(
            (n for n, row in pending if not _holder(job, row, after=after)),
            pending[0][0] if pending else None,
        )
        return {
            "role": "translator",
            "next": f"Every request of run {run} has been translated or declined."
            if index is None
            else f"You translate run {run} yourself, as your brief says: read"
            f" `{command} request --run {run} --index {index}` next.",
        }
    if not handed(job):
        return {
            "role": "translator",
            "next": (
                f"Run {run} was organized without handing its requests to workers."
                " If your prompt names you the orchestrator, organize your units"
                f" again with `{command} {organize_command()}`, adding --complete as"
                " before: lines already translated keep their translation, and the"
                " rest go to workers. Otherwise translate its requests as your"
                " prompt says."
            ),
        }
    why = ended(store, job, command)
    if why:
        return {"role": "orchestrator", "next": why[1]}
    view = _workers(job)
    if all(row["state"] == "accepted" for row in states.values()):
        return {
            "role": "orchestrator",
            "workers": view,
            "next": f"Every request of run {run} is saved; go on with your prompt's"
            " next step.",
        }
    holding = _holding(job)
    free = _free_groups(job)
    names = _names(job, min(_at_once(job) - holding, len(free)))
    if names:
        return {
            "role": "orchestrator",
            "workers": view,
            "start": [
                {"worker": name, "prompt": worker_prompt(command, run, name)}
                for name in names
            ],
            "next": (
                "Start 1 worker now, a subagent of its own, and give it only its"
                " line from start, as written."
                if len(names) == 1
                else f"Start {len(names)} workers now, each a subagent of its own"
                " running beside the others, and give each only its line from"
                " start, as written."
            )
            + " Translate nothing yourself. When a worker ends, run"
            f" `{command} run --run {run}` again and do what it says.",
        }
    if holding or any(row["state"] == "pending" for row in states.values()):
        return {
            "role": "orchestrator",
            "workers": view,
            "next": (
                f"{holding} {'worker holds' if holding == 1 else 'workers hold'}"
                f" requests of run {run}; start no more. When one ends, run"
                f" `{command} run --run {run}` again and do what it says. If a"
                " worker you started has ended while it still holds a request,"
                f" release that request with `{command} release --run {run}"
                " --batch <request ID>`."
            ),
        }
    return {
        "role": "orchestrator",
        "workers": view,
        "next": (
            f"Only declined requests of run {run} remain: don't report them as a"
            " blocker, since Progress shows them to the user, who has them"
            " translated another way. Report next_action as waiting for the"
            " declined lines, finish all independent work, then wait with"
            f" `{command} run --run {run} --wait <minutes>` until they are saved."
        ),
    }


def worker_prompt(command, run, name, helper=""):
    """A translation worker's one-line prompt, which the orchestrator gives
    it as written; *helper* names an AI helper other than the
    orchestrator's."""
    label = f" --helper {helper}" if helper else ""
    return prompt_line(command, name, f"brief --run {run} --worker {name}{label}")


def prompt_line(command, name, arguments):
    """The one-line prompt of the worker *name*, a run's translator or a
    phase's worker, whose brief the helper's *arguments* print."""
    return (
        f"{system.shell_note()}You are DazedTL worker {name}. Run"
        f" `{command} {arguments}` and follow what it prints."
    )


def translator(store, job):
    """The name a copy of the declined-requests prompt gives its worker,
    which is also its AI helper's label, kept in the run's record so the
    next copy names another: what one copy's worker declined goes to the
    next."""
    with _held(store, job) as current:
        name = _names(current, 1, "translator")[0]
        workers.register(current.setdefault("workers", {}), name, name)
    return name


def brief(store, job, plan_of, command, *, worker=None, helper=None, alone=None):
    """The helper's `brief --run`: a worker's rules, what every request of the
    run shares and the first request it now holds; or with *alone*, the
    reason the session translates the run itself, which the record keeps,
    and the rules it translates by."""
    if (worker is None) == (alone is None):
        raise ValueError("Name the worker the brief is for.")
    if job["kind"] != "translation" or job["mode"] != "agent":
        raise ValueError("Only Assistant only runs are translated by workers.")
    run = job["id"]
    if alone is not None:
        if helper is not None:
            raise ValueError("A helper goes with a worker's name.")
        reason = one_line(alone, "Say why you work alone")
        with _held(store, job) as current:
            current["alone"] = {"reason": reason, "at": workers.now()}
        return {
            "run_id": run,
            "role": "translator",
            "brief": _rules(command, plan_of(), run),
            "next": report(store, current, command)["next"],
        }
    name = worker_name(worker)
    if not handed(job):
        raise ValueError(
            f"Run {run} was organized without handing its requests to workers."
            " Stop and end with one line; the session that started you organizes"
            " it again."
        )
    with _held(store, job) as current:
        _usable(store, current)
        found = current.setdefault("workers", {})
        if found.get(name, {}).get("run_started") and not _unbudgeted(found, name):
            raise ValueError(
                f"Worker {name} already had its run in run {run}, and a name gets"
                f" one run: {STOP}."
            )
        trial = {**found, name: dict(found.get(name) or {})}
        label = workers.register(trial, name, helper)
        # The orchestrator's workers at once; one on another helper takes
        # only declined requests, beside them.
        holding = _holding(current, name)
        if not _unbudgeted(trial, name) and holding >= _at_once(current):
            raise ValueError(
                f"{holding} workers hold requests of run {run}, as many as it takes"
                f" at once: {STOP}."
            )
        chosen = _choose(current, name, label)
        if chosen is None:
            raise ValueError(f"No request of run {run} waits for a new worker: {STOP}.")
        current["workers"] = trial
        if not trial[name].get("run_started"):
            workers.start_run(trial, name)
        _assign(current, chosen, name)
    plan = plan_of()
    return {
        "run_id": run,
        "role": "worker",
        "worker": name,
        "brief": _rules(
            command, plan, run, name, _unbudgeted(current["workers"], name)
        ),
        "guidance": assistant_guidance(_context(plan, chosen)[1]),
        **_printed(current, plan, chosen, command, name),
    }


def claim(store, job, plan_of, command, worker):
    """The helper's `next --run --worker`: the request the worker holds, or
    the next one it may take, without what the brief printed once."""
    name = worker_name(worker)
    with _held(store, job) as current:
        chosen = _next(store, current, name)
    if chosen is None:
        return _stopped(
            job["id"], name, f"No request of run {job['id']} waits for you: {STOP}."
        )
    return {
        "run_id": job["id"],
        "role": "worker",
        "worker": name,
        **_printed(current, plan_of(), chosen, command, name),
    }


def saving(store, job, request_id, worker, first):
    """Who saves a receipt of *request_id* (accept), checked before it is
    saved: in a handed-out run a *first* translation comes only from the
    worker holding the request, or the one that held it before, or from the
    session that works alone; a correction from anyone but a worker of a run
    its session translates alone, which saves nothing more. Returns what the
    receipt's provenance adds."""
    if not handed(job):
        if worker is not None:
            raise ValueError(f"Run {job['id']} is not handed to workers.")
        return {}
    name = None if worker is None else worker_name(worker)
    added = (
        {"worker": name, "helper": workers.helper_of(job.get("workers") or {}, name)}
        if name
        else {}
    )
    if name and job.get("alone"):
        # The user's word to work alone wins: what its workers still hold
        # is the session's to translate.
        _usable(store, job)
    if not first:
        return added
    run = job["id"]
    why = ended(store, job, "")
    if why:
        raise ValueError(why[0] if name else why[1])
    row = job["states"][request_id]
    if name is None:
        if job.get("alone"):
            return added
        raise ValueError(
            f"Request {request_id} is a worker's in this run. You are the"
            f" orchestrator: start a worker with the prompt `run --run {run}`"
            " prints. If you cannot, your prompt says what to do instead."
        )
    if name not in (row.get("assigned_to"), row.get("reassigned_from")):
        holder = row.get("assigned_to")
        raise ValueError(
            f"Request {request_id} is not yours: "
            + (f"{holder} holds it." if holder else "no worker holds it.")
            + f" Run `next --run {run} --worker {name}` for a request of your own."
        )
    return added


def saved(job, request_id, worker):
    """The state of *request_id* once accept saved its receipt: a worker's
    first translation names the worker, and counts toward its run; a
    correction keeps who translated it first."""
    row = job["states"][request_id]
    if row["state"] == "accepted" or not handed(job) or not worker:
        return {"state": "accepted", "message": ""} | {
            key: row[key]
            for key in ("assigned_to", "assigned_at", "accepted_at")
            if row["state"] == "accepted" and key in row
        }
    name = worker_name(worker)
    workers.register(job.setdefault("workers", {}), name, None)
    return {
        "state": "accepted",
        "message": "",
        "assigned_to": name,
        "assigned_at": row.get("assigned_at") or workers.now(),
        "accepted_at": workers.now(),
    }


def after_saving(store, job, plan_of, command, request_id, worker, then_next):
    """A worker's reply once accept saved *request_id*: the stop line at its
    run's budget, else with *then_next* its next request."""
    name = worker_name(worker)
    spent = _spent(job, name)
    if spent is not None:
        return _stopped(
            job["id"],
            name,
            f"Saved {request_id}. Your run has saved {spent:,} source characters,"
            f" its budget: {STOP}; a fresh worker continues.",
            saved=request_id,
        )
    if not then_next:
        return {
            "run_id": job["id"],
            "role": "worker",
            "worker": name,
            "saved": request_id,
            "next": f"Saved {request_id}. Run `{command} next --run {job['id']}"
            f" --worker {name}` for your next request.",
        }
    try:
        reply = claim(store, job, plan_of, command, name)
    except ValueError as refused:
        # Saved all the same: a run replaced, or handed to the session, since.
        return _stopped(
            job["id"], name, f"Saved {request_id}. {refused}", saved=request_id
        )
    reply["saved"] = request_id
    reply["next"] = f"Saved {request_id}. " + reply["next"]
    return reply


def decline(store, job, command, request_id, worker, reason):
    """Sets aside the request a worker holds, or with no *worker*, one no
    worker holds, as the orchestrator's decline; a declined request goes
    only to a worker on another AI helper. Returns the worker's reply, or
    None for the orchestrator's."""
    name = None if worker is None else worker_name(worker)
    with _held(store, job) as current:
        row = current["states"][request_id]
        holder = _holder(current, row)
        if name is not None:
            _usable(store, current)
            if holder != name:
                raise ValueError(
                    f"Request {request_id} is not yours: "
                    + (f"{holder} holds it." if holder else "no worker holds it.")
                )
        elif holder:
            raise ValueError(
                f"{holder} holds request {request_id} and declines it itself."
            )
        decliner = name or "orchestrator"
        found = current.setdefault("workers", {})
        label = workers.register(found, name, None) if name else workers.DEFAULT_HELPER
        if name:
            found[name].setdefault("declined_at", []).append(workers.now())
        current["states"][request_id] = {
            "state": "declined",
            "message": reason,
            **workers.declined(row, decliner, label, {"reason": reason}),
        }
        current["message"] = declined_message(current)
    if name is None:
        return None
    declined = _declined_in_a_row(current, name)
    if declined is not None:
        return _stopped(
            job["id"],
            name,
            f"Declined {request_id}. Your run has declined {declined} requests"
            f" in a row, so it ends: {STOP}, and why you declined them; a fresh"
            " worker continues with other requests.",
        )
    return {
        "run_id": job["id"],
        "role": "worker",
        "worker": name,
        "next": f"Declined. Run `{command} next --run {job['id']} --worker {name}`"
        " for your next request.",
    }


def release(store, job, request_id):
    """Hands the request a worker holds back to the run's queue at once, as
    the stall time would."""
    if not handed(job):
        raise ValueError(f"Run {job['id']} is not handed to workers.")
    with _held(store, job) as current:
        row = current["states"].get(request_id)
        if row is None:
            raise ValueError("Unknown request ID.")
        holder = _holder(current, row, stalled=True)
        if not holder:
            raise ValueError(f"No worker holds request {request_id}.")
        for key in ("assigned_to", "assigned_at"):
            row.pop(key, None)
        row["reassigned_from"] = holder


def feedback(store, project_id):
    """What the tool feedback's instruction says of how the project's
    Assistant only runs were shared out: how many workers each started and
    any reason given for working alone, without IDs."""
    lines = []
    # A run organized after every line was translated holds no request.
    runs = [
        job
        for job in reversed(store.list(project_id))
        if job["kind"] == "translation" and job["mode"] == "agent" and job["states"]
    ]
    for number, job in enumerate(runs, 1):
        started = sum(
            bool(record.get("run_started"))
            for record in (job.get("workers") or {}).values()
        )
        alone = (job.get("alone") or {}).get("reason")
        workers_told = f"handed to {started} {'worker' if started == 1 else 'workers'}"
        if alone:
            told = (
                f"{workers_told}, then " if started else ""
            ) + f'translated by the session itself, which gave as its reason "{alone}"'
        elif handed(job):
            told = workers_told
        elif any(row["state"] == "accepted" for row in job["states"].values()):
            told = "organized without handing requests to workers"
        else:
            continue
        lines.append(f"Translation run {number} of {len(runs)}: {told}.")
    return lines


def ended(store, job, command):
    """Why *job*'s claims ended, as what its worker is told and what the
    session is told, given the helper's *command*; None while they stand. A
    newer translation run of the project replaces them, as organizing again,
    an update's organize or a switch to an API mode makes one, and so does
    Start over, which set the run's work aside."""
    try:
        newest = read_json(
            _newest(store.workspace, job["project_id"]), limit=MARKER_LIMIT
        )
    except ValueError, OSError:
        return None
    if (
        not isinstance(newest, dict)
        or newest.get("run") == job["id"]
        or str(newest.get("created") or "") < job["created"]
    ):
        return None
    run, newer = job["id"], newest.get("run")
    stop = "Stop and end with your one-line report."
    if not newer:
        return (
            f"The project was started over after run {run} began. {stop}",
            (
                f"The project was started over after run {run} began: begin again"
                " as your prompt says."
            ),
        )
    prefix = f"{command} " if command else ""
    return (
        f"Run {run} was replaced by run {newer}. {stop}",
        (
            f"Run {run} was replaced by run {newer}: run `{prefix}run --run {newer}`"
            " and do what it says."
        ),
    )


def _newest(workspace, project_id):
    return Path(workspace) / "translation/projects" / project_id / "newest-run.json"


@contextmanager
def locked(run):
    """Holds the run's record for one change: no other caller of this
    process changes it meanwhile, as accept's saves and the claims here
    read and write it whole. The helper's requests share one dispatch too,
    which this does not rely on."""
    with _LOCKS_LOCK:
        lock = _LOCKS.setdefault(run, threading.RLock())
    with lock:
        yield


@contextmanager
def _held(store, job):
    """The run's record, read again and saved once the block ends, unless it
    refused (locked); a declined request another run translated since reads
    as saved (RunStore.settled), so no worker takes it."""
    with locked(job["id"]):
        current = store.settled(store.record(job["id"], job["project_id"]))
        yield current
        store.save(current)


def _usable(store, job):
    """Refuses a worker's command on a run it may no longer work in."""
    why = ended(store, job, "")
    if why:
        raise ValueError(why[0])
    if job.get("alone"):
        raise ValueError(
            f"Run {job['id']} is translated by the session that started it: {STOP}."
        )


def _next(store, job, name):
    """The request *name* holds or takes next, saved as held; None when
    none waits for it."""
    _usable(store, job)
    found = job.setdefault("workers", {})
    if not found.get(name, {}).get("run_started"):
        raise ValueError(
            f"Worker {name} has no run in run {job['id']}: start with its brief."
        )
    if _run_over(job, name):
        raise ValueError(f"Worker {name}'s run is over: {STOP}.")
    label = workers.register(found, name, None)
    chosen = _choose(job, name, label)
    if chosen is not None:
        _assign(job, chosen, name)
    return chosen


def _choose(job, name, label):
    """The request a worker on *label* gets: the one it holds; else a
    declined one its helper may take; else, for a worker on the
    orchestrator's helper, the next waiting request of the group it last
    saved in, so a conversation stays with one worker in play order, or the
    first waiting request of a group no other worker holds. A request whose
    holder went quiet waits again (util.workers)."""
    groups = job["hand_out"].get("groups") or {}
    after = _stall_after(job)
    taken = set()
    for identity, row in job["states"].items():
        holder = _holder(job, row, after=after)
        if holder == name:
            return identity
        if holder and row["state"] == "pending":
            taken.add(groups.get(identity))
    last = max(
        (
            (row.get("accepted_at") or "", groups.get(identity))
            for identity, row in job["states"].items()
            if row["state"] == "accepted" and row.get("assigned_to") == name
        ),
        default=("", None),
    )[1]
    waiting = [
        (identity, row)
        for identity, row in job["states"].items()
        if row["state"] in {"pending", "declined"}
        and not _holder(job, row, after=after)
        and workers.may_take(row, label)
    ]
    for identity, row in waiting:
        if row["state"] == "declined":
            return identity
    if label != workers.DEFAULT_HELPER:
        # A worker on another helper translates what was declined, nothing
        # the orchestrator's workers take.
        return None
    pending = [identity for identity, row in waiting if row["state"] == "pending"]
    for group in ([last] if last is not None and last not in taken else []) + [None]:
        for identity in pending:
            if groups.get(identity) not in taken and group in (
                None,
                groups.get(identity),
            ):
                return identity
    return None


def _assign(job, identity, name):
    row = job["states"][identity]
    before = _holder(job, row, stalled=True)
    if before and before != name:
        # Its worker stopped answering; the first receipt saved counts.
        row["reassigned_from"] = before
    if before != name:
        row["assigned_to"] = name
        row["assigned_at"] = workers.now()


def _holder(job, row, *, after=None, stalled=False):
    """The worker holding *row*'s request, or None; a holder that went quiet
    holds it no longer unless *stalled* says to count it."""
    holder = row.get("assigned_to")
    if not holder or row["state"] not in {"pending", "declined"}:
        return None
    if stalled:
        return holder
    if workers.stalled(
        row, job.get("workers") or {}, _stall_after(job) if after is None else after
    ):
        return None
    return holder


def _holding(job, besides=None):
    """How many of the orchestrator's workers, other than *besides*, hold a
    request now: those AT_ONCE counts. A worker on another helper works
    beside them, and one that went quiet holds nothing."""
    found = job.get("workers") or {}
    after = _stall_after(job)
    return len(
        {
            holder
            for row in job["states"].values()
            if (holder := _holder(job, row, after=after))
            and holder != besides
            and not _unbudgeted(found, holder)
        }
    )


def _stall_after(job):
    return workers.stall_after(
        [
            (
                datetime.fromisoformat(row["accepted_at"])
                - datetime.fromisoformat(row["assigned_at"])
            ).total_seconds()
            for row in job["states"].values()
            if row["state"] == "accepted"
            and row.get("assigned_at")
            and row.get("accepted_at")
        ]
    )


def _unbudgeted(found, name):
    """Whether the worker *name* of the run's *found* workers runs with no
    budget: a worker on another AI helper than the orchestrator's, which
    takes only declined requests and has no orchestrator to start a fresh
    one."""
    return workers.helper_of(found, name) != workers.DEFAULT_HELPER


def _spent(job, name):
    """The source characters *name*'s run saved, once at its budget; None
    for a worker that runs with none (_unbudgeted)."""
    if _unbudgeted(job.get("workers") or {}, name):
        return None
    record = (job.get("workers") or {}).get(name) or {}
    characters = job["hand_out"].get("characters") or {}
    spent = workers.run_spent(
        record,
        (
            (row.get("accepted_at"), characters.get(identity, 0))
            for identity, row in job["states"].items()
            if row["state"] == "accepted" and row.get("assigned_to") == name
        ),
        job["hand_out"].get("run_characters", RUN_CHARACTERS),
    )
    return None if spent is None else int(spent)


def _declined_in_a_row(job, name):
    """How many requests *name*'s run declined since it last saved one, once
    that reaches DECLINES_IN_A_ROW; None before, and always for a worker
    that runs with no budget (_unbudgeted)."""
    found = job.get("workers") or {}
    if _unbudgeted(found, name):
        return None
    record = found.get(name) or {}
    since = max(
        [str(record.get("run_started") or "")]
        + [
            str(row.get("accepted_at") or "")
            for row in job["states"].values()
            if row["state"] == "accepted" and row.get("assigned_to") == name
        ]
    )
    if not since:
        return None
    declined = sum(1 for at in record.get("declined_at") or [] if str(at) >= since)
    return declined if declined >= DECLINES_IN_A_ROW else None


def _run_over(job, name):
    """Whether *name*'s run is over: at its budget (_spent) or after its
    declines in a row (_declined_in_a_row)."""
    return _spent(job, name) is not None or _declined_in_a_row(job, name) is not None


def _at_once(job):
    return int(job["hand_out"].get("at_once", AT_ONCE))


def _free_groups(job):
    """The groups with a request a worker on the orchestrator's helper may
    take now, which no worker holds."""
    groups = job["hand_out"].get("groups") or {}
    after = _stall_after(job)
    taken = {
        groups.get(identity)
        for identity, row in job["states"].items()
        if row["state"] == "pending" and _holder(job, row, after=after)
    }
    return {
        groups.get(identity)
        for identity, row in job["states"].items()
        if row["state"] == "pending"
        and not _holder(job, row, after=after)
        and groups.get(identity) not in taken
    }


def _names(job, count, stem="worker"):
    """*count* worker names the run has not seen."""
    seen = set(job.get("workers") or {})
    names, number = [], 0
    while len(names) < count:
        number += 1
        if f"{stem}-{number}" not in seen:
            names.append(f"{stem}-{number}")
    return names


def _workers(job):
    """The run's workers as `run` reports them: each one's helper, the
    request it holds and since when, and what its run saved."""
    after = _stall_after(job)
    characters = job["hand_out"].get("characters") or {}
    view = []
    for name, record in (job.get("workers") or {}).items():
        if not record.get("run_started"):
            # A name a copy of the declined-requests prompt kept, whose
            # assistant has not asked for its brief.
            continue
        held = next(
            (
                (identity, row)
                for identity, row in job["states"].items()
                if row["state"] in {"pending", "declined"}
                and row.get("assigned_to") == name
            ),
            None,
        )
        saved = [
            identity
            for identity, row in job["states"].items()
            if row["state"] == "accepted" and row.get("assigned_to") == name
        ]
        view.append(
            {
                "worker": name,
                "helper": workers.helper_of(job.get("workers") or {}, name),
                "holds": held[0] if held else None,
                "since": held[1].get("assigned_at") if held else None,
                "stalled": bool(held) and _holder(job, held[1], after=after) is None,
                "saved": len(saved),
                "characters": sum(characters.get(identity, 0) for identity in saved),
                "run_over": _run_over(job, name),
            }
        )
    return view


def _stopped(run, name, text, **extra):
    return {"run_id": run, "role": "worker", "worker": name, **extra, "next": text}


def worker_name(worker):
    """*worker* as a worker's name, which also names its receipt file."""
    name = str(worker or "")
    if not NAME.fullmatch(name):
        raise ValueError(
            "Name the worker with up to 40 letters, digits, dots, dashes or"
            " underscores, starting with a letter or digit."
        )
    return name


def one_line(text, problem):
    """*text* as one line of at most REASON_LIMIT characters, or refused
    with *problem*."""
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > REASON_LIMIT
        or any(char in text for char in "\r\n\0")
    ):
        raise ValueError(f"{problem} in one line of at most {REASON_LIMIT} characters.")
    return text.strip()


def _context(plan, identity):
    """The request *identity* of *plan* with its index, and what every
    request of the plan shares: each context field whose value is the same
    in all of them."""
    requests = plan["requests"]
    index = next(n for n, row in enumerate(requests) if row["id"] == identity)
    first = requests[0]["context"]
    shared = {
        key: value
        for key, value in first.items()
        if all(
            key in row["context"]
            and (row["context"][key] is value or row["context"][key] == value)
            for row in requests[1:]
        )
    }
    return index, shared


def _printed(job, plan, identity, command, name):
    """A held request as a worker reads it after its brief: without what
    the brief printed once, with the English saved for the earlier lines it
    quotes, and the commands that save or decline it."""
    run = job["id"]
    index, shared = _context(plan, identity)
    request = plan["requests"][index]
    lines = delivered(
        plan.get("preceding", {}).get(identity) or [],
        holders(plan["requests"]),
        job["states"],
        {row["id"]: row for row in plan["requests"]},
        Results(plan["source"]),
    )
    receipt = f"{WORK}/work/receipts/{name}.json"
    return {
        "request": {
            "index": index,
            "total": len(plan["requests"]),
            "id": request["id"],
            "fingerprint": request["fingerprint"],
            **assistant_view(request, shared),
        },
        **(
            {
                "delivered": delivered_block(
                    lines,
                    source_language(request["context"]),
                    target_language(request["context"]),
                )
            }
            if lines
            else {}
        ),
        "next": (
            f"Translate request {identity}, save its receipt to {receipt}, and run"
            f" `{command} accept --run {run} --batch {identity} --input {receipt}"
            f" --worker {name} --next`, which saves it and prints your next request."
            " If you won't translate it, run"
            f' `{command} decline --run {run} --batch {identity} --reason "<one'
            f' line without game text>" --worker {name}` instead.'
        ),
    }


def _rules(command, plan, run, name=None, declined_only=False):
    """What a worker, or the session that works alone, translates by."""
    source = run_source(plan["configuration"])
    target = plan["configuration"]["language"]
    translate = (
        f"Translate every line into {target} using every context field, keeping"
        " each ID, protected token and layout bound, and perform the"
        " source-checked dialogue pass. Use the speakers and earlier lines for"
        " voice and who is addressed; never inherit the previous speaker or"
        " infer identity or gender from speech style. Translate faithfully:"
        " never soften, shorten or leave out a line."
    )
    receipt = (
        "A receipt is JSON with request_sha256 set to the request's fingerprint"
        " and translations mapping every line ID to its translation. Accept"
        " refuses a line that changes its source's control codes, or a note in"
        " place of a line; fix what it names and accept again."
    )
    declining = (
        "Decline a request you won't translate instead of softening, shortening"
        " or leaving out lines: declining is the only way not to translate"
        " something, and its lines stay in scope for a translator on another AI"
        " helper."
    )
    if name is None:
        return (
            f"{translator_opening(source, target)}You translate run {run} of this game's"
            " Assistant only translation yourself, in this session. Read each"
            f" request with `{command} request --run {run} --index <n>`: it holds"
            f" the {source} lines by ID with their full context.\n\n{translate}\n\n"
            f"{receipt} Save each one under {WORK}/work/receipts/ and accept it"
            f" with `{command} accept --run {run} --batch <request ID> --input"
            " <the receipt's path relative to the game>`.\n\n"
            f"{declining} Run `{command} decline --run {run} --batch <request ID>"
            ' --reason "<one line without game text>"` and go on with the'
            f" next. `{command} run --run {run}` names the next request to read.\n"
        )
    return (
        f"{translator_opening(source, target)}You are DazedTL worker {name}, translating"
        + (
            f" the requests of run {run} that workers on another AI helper"
            " declined, in this game's Assistant only translation. You"
            if declined_only
            else f" requests of run {run} of this game's Assistant only"
            " translation. The session that started you translates nothing: you"
        )
        + " translate the requests DazedTL hands you, one at a time, and nothing"
        " else. Change"
        " nothing else in the project, and read no other request or game file."
        "\n\n`guidance` holds what every request of this run shares, printed"
        " once: the instructions, glossary, references and the rest of the"
        " context every request carries, and `lines_note`, how to read a"
        f" request's `lines`: its {source} lines by ID, each once with its"
        " speaker, kind and bounds. Its `context` adds the lines played just"
        " before them and the rest of its own. When a request has `delivered`, it holds"
        f" the {target} already saved for the earlier lines it quotes: continue"
        f" the scene from it.\n\n{translate}\n\n{receipt} Save each receipt at"
        " the path `next` names and run the accept command it gives, which"
        f" saves it and prints your next request.\n\n{declining} `next` gives"
        " the command;"
        f" then run `{command} next --run {run} --worker {name}` for your next"
        " request.\n\nGive this name with every command and never another."
        " When a reply's `next` says to stop, stop, and end with one line saying"
        f" how many requests you saved and declined, quoting no {source} or"
        " translated game text.\n"
    )
