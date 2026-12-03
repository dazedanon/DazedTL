"""Durable project-owned runs and bounded worker lifecycle.

`Jobs` is the one place that says whether work holds a project, and it has
two questions. Whoever is about to start or change something asks `running`;
whoever only watches, as a screen or work nobody asked for does, asks `busy`.

A launch check's look (launch_check), and a screen proof's begin and look
(screen_proof), are work of their own kind: such a look never holds
a project against anything the user or the assistant starts (the user,
2026-11-29: "we should not block the user just because it is not checked").
`running` stops it first, waits until its worker has closed the game it
started and ended, and only then answers, so the starter's work never meets
the game's open files and is never refused for a look. `busy` stops nothing.
"""

import marshal
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dazedtl import system
from dazedtl.diagnostics import FOLDER, worker_failure
from dazedtl.freshness import Digests
from dazedtl.projects import location
from dazedtl.settings.providers import TEST_ENDPOINTS
from dazedtl.storage import WorkspaceError, WorkspaceLock, write_bytes, write_json

from . import approval, launch_check, launch_gate, plan_file
from .files import MARKER_LIMIT, digest, read_json
from .project import MANUAL, MANUAL_UNITS
from .results import Results

REPLACED = "Replaced by a newer estimate; no requests were sent."
# A request's states while its provider may still answer it: being sent,
# queued at the provider, or sent with an outcome nobody knows.
IN_FLIGHT = frozenset({"sending", "queued", "uncertain"})
# A failed request's flag when its provider answered but the answer failed
# validation, a refusal included (runner accept), so the run tells it apart
# from a provider failure (unsaved_message).
FAILED_VALIDATION = "failed_validation"
# What a look that gives way gets to close its game and end, which takes a
# stopped look a few seconds (game_launch), before its worker is ended for
# it, and what the ended worker then gets to be gone.
GIVE_WAY_SECONDS = 10
ENDED_SECONDS = 2


def now():
    return datetime.now(UTC).isoformat()


def stored(plan):
    """The plan as a run saves it: without its game's folder, which the
    project list keeps, so a moved game keeps its runs (RunStore.load)."""
    return {key: value for key, value in plan.items() if key != "source"}


def declined_units(job):
    return sum(
        count
        for identity, count in job["unit_counts"].items()
        if job["states"][identity]["state"] == "declined"
    )


def finished_message(job):
    """What a run says once every request has a saved translation: the
    assistant injects them next, while a Manual project's own tools write
    them once they are exported, unless a request's line kept its source
    text (runner.kept_message), which then has no translation yet."""
    if job.get("method") == MANUAL:
        if any(
            row["state"] == "accepted" and row["message"]
            for row in job["states"].values()
        ):
            return (
                "Translations saved, but some lines kept their source text, so "
                "they have no translation yet. Estimate again to retry them."
            )
        return "Every line is translated. Export the translations for your tools to write into the game."
    return "Translations saved. Injection and runtime QA remain separate."


def unsaved_message(job, canceled=False, collecting=False):
    """What a run says once it ends, or a Batch run stops sending after a
    chunk with requests not saved, which Resume then sends: the assistant
    reviews them with its project helper, while a Manual project's user is
    told why and what to do next, from Progress. An assistant's run whose
    only unsaved requests got answers that failed validation (FAILED_VALIDATION)
    says so, apart from a provider failure, since quoting them again in the
    same mode costs what the run did, and Live about twice a Batch. While it
    is *collecting* the chunks it sent, it says only what is not saved yet,
    since what to do next waits for them."""
    states = job["states"].values()
    # A Batch run still collecting holds requests at the provider.
    rows = [
        row for row in states if row["state"] in {"failed", "declined", "uncertain"}
    ]
    later = (
        # An estimate of their lines waits for it (RunStore.owed).
        ["Later batches have not been submitted. Resume sends them."]
        if not canceled
        and not collecting
        and any(row["state"] == "pending" for row in states)
        else []
    )
    if job.get("method") != MANUAL:
        if canceled:
            return "Canceled. Completed results are saved; review unresolved requests before continuing."
        if not rows or not all(row.get(FAILED_VALIDATION) for row in rows):
            return " ".join(["Review unresolved requests before continuing.", *later])
        one = len(rows) == 1
        saved = sum(row["state"] == "accepted" for row in states)
        return " ".join(
            [
                f"{len(rows):,} {'request' if one else 'requests'} failed validation, "
                f"so {'its' if one else 'their'} lines were not saved"
                + (
                    f"; {saved:,} {'other is' if saved == 1 else 'others are'} saved."
                    if saved
                    else "."
                ),
                *later,
                f"Estimate {'its' if one else 'their'} lines again in the same mode.",
            ][: 1 if collecting else None]
        )
    unsure = sum(row["state"] == "uncertain" for row in rows)
    if unsure:
        return (
            f"The app can't tell whether {unsure} {'request' if unsure == 1 else 'requests'} "
            f"reached the provider. Check {'it' if unsure == 1 else 'them'} under History "
            "on the Project page, then estimate again."
        )
    if canceled:
        return "Canceled. Completed results are saved; estimate again to translate the rest."
    reasons = list(dict.fromkeys(row["message"] for row in rows if row["message"]))
    return " ".join(
        [
            f"{len(rows)} {'request was' if len(rows) == 1 else 'requests were'} not saved.",
            *reasons[:1],
            *(
                ["History on the Project page lists the other reasons."]
                if len(reasons) > 1
                else []
            ),
            *later,
            *(
                []
                if collecting
                else [
                    f"Estimate again to retry {'its' if len(rows) == 1 else 'their'} lines."
                ]
            ),
        ]
    )


def declined_message(job):
    lines = declined_units(job)
    return f"{lines} declined {'line needs' if lines == 1 else 'lines need'} another translator."


def scratch(identity):
    """A run worker's temporary files, beside the system's own rather than in
    the run folder, so Windows paths stay short. A killed worker cannot clean
    up, and Set up restores a whole game copy here, so the app removes this
    folder whenever it sees the worker gone."""
    return Path(tempfile.gettempdir()) / ("dazedtl-run-" + identity[:16])


def remove_scratch(identity):
    folder = scratch(identity)
    if folder.is_symlink():
        system.unlink(folder)
        return

    def retry(function, path, _error):
        # Windows refuses to delete the read-only files Git and backups leave.
        try:
            if os.name == "nt" and not os.path.islink(path):
                os.chmod(path, stat.S_IWRITE)
            function(path)
        except OSError:
            pass  # Still in use; the next start removes it.

    if folder.exists():
        # Raw on purpose: a poll runs this when it sees the worker gone, so it
        # skips held files at once instead of waiting as remove_tree does.
        shutil.rmtree(folder, onexc=retry)  # noqa: TID251


def failed_run(job):
    """What a failed translation run hands to ``Jobs.run_failed``: the
    settings it froze, with the message it ended with and when; else None."""
    if (
        job["status"] != "failed"
        or job["kind"] != "translation"
        or not isinstance(job.get("configuration"), dict)
    ):
        return None
    return {
        **job["configuration"],
        "message": job["message"],
        "ended": job.get("updated"),
    }


def withdraw(job, message, keep=()):
    """Fails the run's unsent requests with *message*, all but those in
    *keep*, and cancels its chunks not sent, so no Resume sends them and no
    run owes their lines any more (RunStore.owed)."""
    for chunk in job["batches"]:
        if not chunk["id"] and chunk["state"] in {"pending", "queued"}:
            chunk["state"] = "canceled"
    for identity, row in job["states"].items():
        if row["state"] == "pending" and identity not in keep:
            job["states"][identity] = {"state": "failed", "message": message}


# A request the run was not sure it sent, once the user reviewed it
# (TranslationService.resolve_uncertain): it never came back.
REVIEWED = "Uncertain outcome reviewed. A new remaining-work quote is required before another attempt."


def never_sent(row):
    """Whether a failed request was failed without being sent: withdrawn
    (withdraw, RunStore.discard and give_up), or asking the payload of a
    request that got no translation (runner.Runner.save)."""
    return row["state"] == "failed" and row.get("message", "").startswith(
        ("Not sent", "Canceled before submission")
    )


def held_back(job):
    """Whether the run stopped sending with requests it has not sent, which
    Resume sends, and none at the provider, so canceling it sends nothing
    (RunStore.give_up); a run set aside (RunStore.retire) sends nothing more."""
    states = [row["state"] for row in job["states"].values()]
    return (
        job["status"] not in {"running", "waiting", "complete", "canceled"}
        and not job.get("superseded")
        and "pending" in states
        and IN_FLIGHT.isdisjoint(states)
    )


class RunStore:
    def __init__(self, workspace, owner_alive=lambda: True):
        self.workspace = Path(workspace)
        self.root = self.workspace / "translation/runs"
        self.owner_alive = owner_alive
        self.warnings = []
        self.kept = {}
        # Each run's checked record, by its file's signature (record).
        self.records = Digests()
        # Each run's request lines, by its plan (lines).
        self.held = {}

    def folder(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity):
            raise ValueError("Choose a saved run.")
        path = self.root / identity
        if path.is_symlink() or not path.is_dir():
            raise ValueError("The saved run is unavailable.")
        return path

    def record(self, identity, project_id=None):
        """The run's saved record, checked; each caller gets its own copy to
        change."""
        folder = self.folder(identity)
        try:
            info = os.lstat(folder / "job.json")
        except OSError:
            info = None
        job = self._record(identity, folder, info)
        if project_id is not None and job.get("project_id") != project_id:
            raise ValueError("This run belongs to another project.")
        return job

    def _record(self, identity, folder, info):
        """The record in *folder*, whose job.json's lstat is *info* (None
        when it could not be read). Every poll reads every run's record, so
        one whose file is unchanged since it was read and checked is not read
        again (freshness). It is kept as marshal's bytes, which give each
        caller its own copy faster than a deep copy, in about the file's
        size."""
        if info is None:
            return self._read(identity, folder)
        return marshal.loads(
            self.records.remember(
                str(folder / "job.json"),
                info,
                lambda: marshal.dumps(self._read(identity, folder)),
            )
        )

    def _read(self, identity, folder):
        job = read_json(folder / "job.json")
        if not isinstance(job, dict) or job.get("version") != 1:
            raise ValueError("Unsupported saved run record.")
        if job.get("id") != identity:
            raise ValueError("This run belongs to another project.")
        if (
            not isinstance(job.get("states"), dict)
            or not isinstance(job.get("unit_counts"), dict)
            or not isinstance(job.get("fingerprints"), dict)
        ):
            raise ValueError("The saved run index is incomplete.")
        if set(job["states"]) != set(job["unit_counts"]) or set(job["states"]) != set(
            job["fingerprints"]
        ):
            raise ValueError(
                "The saved run index no longer matches its request states."
            )
        # The run's views price its usage at this frozen value; a corrupt one
        # leaves only this run out (list's warning), not every run's view.
        from util.provider_costs import valid_read_multiple

        rates = (job.get("configuration") or {}).get("rates") or {}
        if "cache_read_multiple" in rates and not valid_read_multiple(
            rates["cache_read_multiple"]
        ):
            raise ValueError("The saved run's model options are invalid.")
        if job["kind"] == "operation" and "action" not in job:
            try:
                plan = self.plan(folder, job)
            except ValueError:
                raise ValueError("The saved operation plan changed.") from None
            job["action"] = plan.get("action")
            # Enrich older indexes once, retaining their original timestamps and plan.
            write_json(folder / "job.json", job)
        return job

    def plan(self, folder, job):
        """The frozen plan the run's record names."""
        path = folder / "plan.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError("The saved request plan is unavailable.")
        # A large game's run holds thousands of requests, so a plan of any
        # size is read; see plan_file for how they share their guidance.
        plan = plan_file.read(path, job["plan_sha256"])
        if not isinstance(plan, dict) or plan.get("version") != 1:
            raise ValueError(plan_file.CHANGED)
        return plan

    def load(self, identity, project_id=None, *, reuse=False):
        """The run's record and frozen plan, with `source` naming where its
        project's game is now. With reuse, the plan this store read last
        comes back again while the record still names it: a worker polling a
        Batch rereads the record every few seconds, and a large game's plan
        costs far more to read. Whoever reuses a plan must not change it."""
        job = self.record(identity, project_id)
        kept = self.kept.get(identity)
        if reuse and kept and kept[0] == job["plan_sha256"]:
            plan = kept[1]
        else:
            plan = self.plan(self.folder(identity), job)
            if reuse:
                self.kept = {identity: (job["plan_sha256"], plan)}
        # Plans saved before then name the game where it was then; the
        # bytes stay as approved.
        return job, {**plan, "source": self.source(job["project_id"])}

    def source(self, project_id):
        """The run's project's game folder, from the project list."""
        return location.registered(self.workspace, project_id)

    def save(self, job):
        job["updated"] = now()
        # Records before then named the game's folder.
        job.pop("source", None)
        write_json(self.folder(job["id"]) / "job.json", job)

    def create(self, project_id, plan, quote=None):
        identity = uuid.uuid4().hex
        folder = self.root / identity
        folder.mkdir(parents=True)
        saved = plan_file.encode(stored(plan))
        write_bytes(folder / "plan.json", saved)
        states = {}
        if plan["kind"] == "translation":
            results = Results(plan["source"])
            for request in plan["requests"]:
                states[request["id"]] = {
                    "state": "accepted" if results.get(request) else "pending",
                    "message": "",
                }
        job = {
            "version": 1,
            "id": identity,
            "project_id": project_id,
            "kind": plan["kind"],
            "label": plan.get("label", "Translation"),
            "created": now(),
            "updated": now(),
            "status": "ready",
            "message": "Ready",
            "plan_sha256": digest(saved),
            "configuration_sha256": digest(plan["configuration"])
            if "configuration" in plan
            else None,
            # Kept beside the plan, which a poll never reads, so a snapshot
            # can tell what changed since the quote.
            "configuration": plan.get("configuration"),
            "states": states,
            "mode": plan.get("configuration", {}).get("mode"),
            "action": plan.get("action") if plan["kind"] == "operation" else None,
            "target": (plan.get("arguments") or {}).get("commit")
            if plan["kind"] == "operation"
            else None,
            "finishes": plan.get("finishes"),
            # A Manual run's or its estimate's, whose user's own tools write
            # its translations, with the loaded units it was estimated from.
            "method": plan.get("method") or (plan.get("compile") or {}).get("method"),
            "units_sha256": (plan.get("evidence") or {}).get(MANUAL_UNITS)
            if plan.get("method") == MANUAL
            else None,
            "unit_counts": {
                row["id"]: len(row["sources"]) for row in plan.get("requests", [])
            },
            "fingerprints": {
                row["id"]: row["fingerprint"] for row in plan.get("requests", [])
            },
            "qa_requests": [
                {
                    "id": row["id"],
                    "index": index,
                    "notes": len(row["context"].get("qa_notes", {})),
                }
                for index, row in enumerate(plan.get("requests", []))
                if row["context"].get("qa_notes")
            ],
            # What a run whose requests go to workers claims them by
            # (claims), beside the plan, which a claim never reads.
            **({"hand_out": plan["hand_out"]} if plan.get("hand_out") else {}),
            "quote": quote,
            "approval_token": uuid.uuid4().hex if quote is not None else "",
            "approved": False,
            "batches": [],
            "result": None,
            "usage": {},
        }
        # A translation run of no request has every line translated already.
        if (states or plan["kind"] == "translation") and all(
            item["state"] == "accepted" for item in states.values()
        ):
            job.update(
                status="complete",
                message="All requested translations are already saved.",
            )
        self.save(job)
        return job

    def replan(self, job, plan, quote):
        """Saves a waiting run's plan frozen again with other settings, and
        their quote, under a new approval token. Nothing has been sent, so no
        receipt, checkpoint or result names the plan it replaces."""
        if job["status"] != "ready" or self.authorized(job):
            raise ValueError("Only a run waiting for approval can be priced again.")
        saved = plan_file.encode(stored(plan))
        write_bytes(self.folder(job["id"]) / "plan.json", saved)
        job.update(
            plan_sha256=digest(saved),
            configuration_sha256=digest(plan["configuration"]),
            configuration=plan["configuration"],
            mode=plan["configuration"]["mode"],
            quote=quote,
            approval_token=uuid.uuid4().hex,
        )
        self.save(job)
        return job

    def authorize(self, job):
        if job["quote"] is None:
            raise ValueError("API authorization requires a concrete quote.")
        receipt = approval.sealed(
            self.workspace,
            {
                "run_id": job["id"],
                "project_id": job["project_id"],
                "plan_sha256": job["plan_sha256"],
                "quote_sha256": digest(job["quote"]),
                "approved_at": now(),
            },
        )
        write_json(self.folder(job["id"]) / "authorization.json", receipt)
        # Only the app approves; the assistant learns of it when it next
        # reaches the project, so Progress reminds the user until then.
        job["app_approved_at"] = receipt["approved_at"]
        job["approved"] = True
        self.save(job)

    def authorized(self, job):
        path = self.folder(job["id"]) / "authorization.json"
        if not path.is_file():
            return False
        receipt = approval.opened(self.workspace, read_json(path, limit=MARKER_LIMIT))
        return receipt is not None and receipt == {
            "run_id": job["id"],
            "project_id": job["project_id"],
            "plan_sha256": job["plan_sha256"],
            "quote_sha256": digest(job["quote"]),
            "approved_at": receipt.get("approved_at"),
        }

    def discard(
        self, job, message="Canceled before submission; no requests were sent."
    ):
        """Cancels the estimate *job*, which nobody approved, so it sent
        nothing: its requests read as canceled before submission and it can
        no longer be approved."""
        withdraw(job, "Canceled before submission.")
        job.update(status="canceled", message=message)
        self.save(job)

    def give_up(self, job):
        """Cancels the approved run *job* that holds back requests it never
        sent (held_back), here, as nothing of it is at the provider: Resume
        then sends nothing, and an estimate may quote their lines (owed)."""
        withdraw(job, "Canceled before submission; no request was sent.")
        job.update(status="canceled", message=unsaved_message(job, canceled=True))
        self.save(job)

    def check_settled(self, project_id):
        """Refuses a change to the project's translations outside a run, such
        as an imported file, while an API run's provider may still answer a
        request it sent, whose reply would then replace the changed lines:
        one sending, queued at the provider or of uncertain outcome."""
        for job in self.list(project_id):
            if job["kind"] == "translation" and any(
                row["state"] in IN_FLIGHT for row in job["states"].values()
            ):
                raise ValueError(
                    "A translation run's requests may still be answered by the provider, "
                    "and its replies would replace these lines. Resume that run, or "
                    "check it under History on the Project page, first."
                )

    def retire(self, project_id):
        """Ends the API runs that would send lines again once the project's
        translations changed outside a run (check_settled): estimates
        waiting for approval are discarded, and approved runs that stopped
        before finishing are retired, so no approval or Resume pays for
        those lines again or replaces them. Assistant only runs stay: the
        assistant's later receipt replaces a line on purpose, as any newer
        receipt does (unit_results.current)."""
        for job in self.list(project_id):
            if job["kind"] != "translation" or job["mode"] == "agent":
                continue
            approved = self.authorized(job)
            if not approved:
                if job["status"] == "ready" and job["quote"] is not None:
                    self.discard(
                        job,
                        "Your translations changed after this estimate; no requests were sent.",
                    )
            elif job["status"] not in {
                "complete",
                "running",
                "waiting",
            } and not job.get("superseded"):
                job.update(
                    status="failed",
                    superseded=True,
                    message="Your translations changed after this run stopped, so it "
                    "sends nothing more. A new estimate translates the rest.",
                )
                self.save(job)

    def list(self, project_id):
        """Every saved run's record, newest first, or only *project_id*'s;
        one that can't be read is left out with a warning. One listing of
        the runs folder answers which folders hold a record, as a poll lists
        them all twice: a run folder or record that is a link is skipped."""
        result = []
        self.warnings = []
        try:
            with os.scandir(self.root) as listing:
                folders = [
                    entry
                    for entry in listing
                    if not entry.name.startswith(".")
                    and entry.is_dir(follow_symlinks=False)
                ]
        except FileNotFoundError:
            folders = []
        for entry in folders:
            folder = Path(entry.path)
            try:
                info = os.lstat(folder / "job.json")
            except FileNotFoundError:
                continue
            except OSError:
                info = None
            if info is not None and stat.S_ISLNK(info.st_mode):
                continue
            try:
                if not re.fullmatch(r"[0-9a-f]{32}", entry.name):
                    raise ValueError("Choose a saved run.")
                value = self._record(entry.name, folder, info)
            except ValueError, OSError, KeyError, TypeError:
                self.warnings.append(
                    "Saved run "
                    + entry.name
                    + " could not be read; its files were retained."
                )
                continue
            if project_id is None or value.get("project_id") == project_id:
                result.append(value)
        return sorted(result, key=lambda value: value["created"], reverse=True)

    def stopped(self, identity):
        return not self.owner_alive() or (self.folder(identity) / "stop.json").exists()

    def cancel_requested(self, identity):
        return (self.folder(identity) / "cancel.json").exists()

    def stop_reason(self, identity):
        """Why a stopped run was stopped, one of launch_gate.STOPPED: what
        its stop names, or the app closing, which stops a run without one."""
        try:
            asked = read_json(self.folder(identity) / "stop.json", limit=MARKER_LIMIT)
        except ValueError, OSError:
            return "closed"
        why = asked.get("why") if isinstance(asked, dict) else None
        return why if why in launch_gate.STOPPED else "asked"

    def stop(self, identity, project_id, why="asked"):
        """Asks the run's worker to stop: at the user's ask, or as *why*
        names. A run stopped twice keeps the first reason, the one that
        stopped it."""
        self.record(identity, project_id)
        path = self.folder(identity) / "stop.json"
        if not path.exists():
            write_json(path, {"requested": now(), "why": why})

    def settled(self, job):
        """The run with any declined request another run has since translated
        read as accepted, by the one acceptance rule (`Results.accepted`), so
        a saved result that holds a refusal note keeps it declined. Only a
        declined request's result file is read, and its plan only while that
        verdict is unknown, so state polls stay cheap."""
        declined = [
            identity
            for identity, row in job["states"].items()
            if row["state"] == "declined"
        ]
        if not declined:
            return job
        source = self.source(job["project_id"])
        results = Results(source)
        plan = {}

        def request(identity):
            if not plan:
                plan.update(
                    (row["id"], row)
                    for row in self.plan(self.folder(job["id"]), job)["requests"]
                )
            return plan[identity]

        done = [
            identity
            for identity in declined
            if results.accepted(
                job["fingerprints"][identity],
                lambda identity=identity: request(identity),
            )
        ]
        if not done:
            return job
        value = {
            **job,
            "states": {
                **job["states"],
                **{identity: {"state": "accepted", "message": ""} for identity in done},
            },
        }
        if all(row["state"] == "accepted" for row in value["states"].values()):
            value.update(status="complete", message=finished_message(value))
        else:
            value["message"] = declined_message(value)
        return value

    def declined_sources(self, project_id):
        """The source text of each line the project's Assistant only runs
        still hold declined (settled), for another model to translate; a run
        whose plan can't be read declines nothing here."""
        sources = []
        for job in self.list(project_id):
            if job["kind"] != "translation" or job["mode"] != "agent":
                continue
            try:
                declined = {
                    identity
                    for identity, row in self.settled(job)["states"].items()
                    if row["state"] == "declined"
                }
                if declined:
                    sources += [
                        text
                        for row in self.plan(self.folder(job["id"]), job)["requests"]
                        if row["id"] in declined
                        for text in row["sources"].values()
                    ]
            except ValueError, OSError, KeyError, TypeError:
                continue
        return sources

    def newest_estimate(self, project_id):
        """When the project's newest API run was compiled. An estimate from
        before it can no longer be approved, so each approval sends one
        estimate's requests and an older quote for them never lingers."""
        return max(
            (
                job["created"]
                for job in self.list(project_id)
                if job["kind"] == "translation" and job["quote"] is not None
            ),
            default="",
        )

    def view(self, job, newest=""):
        """The run as pages and the helper read it; ``newest`` is when the
        project's newest API run was compiled, which replaces any estimate
        still waiting from before it."""
        job = self.settled(job)
        counts = {
            state: sum(row["state"] == state for row in job["states"].values())
            for state in (
                "pending",
                "sending",
                "queued",
                "accepted",
                "declined",
                "failed",
                "uncertain",
            )
        }
        view = {
            key: job[key]
            for key in (
                "id",
                "project_id",
                "kind",
                "label",
                "status",
                "message",
                "created",
                "updated",
                "quote",
                "approval_token",
                "approved",
                "result",
                "usage",
            )
        } | {
            "superseded": bool(job.get("superseded")),
            # Retired terminal labels do not alter stored receipts or retry guards.
            "status": job["status"]
            if job["status"]
            in {
                "ready",
                "running",
                "waiting",
                "complete",
                "failed",
                "uncertain",
                "stopped",
                "interrupted",
                "canceled",
            }
            else "failed",
            "mode": job["mode"],
            "action": job.get("action"),
            "target": job.get("target"),
            "counts": counts,
            "approved": (approved := self.authorized(job)),
            # Cancel gives up what it holds back (give_up).
            "held_back": approved and held_back(job),
            "app_approved_at": job.get("app_approved_at"),
            "units": sum(job["unit_counts"].values()),
            "accepted_units": sum(
                count
                for identity, count in job["unit_counts"].items()
                if job["states"][identity]["state"] == "accepted"
            ),
            "declined_units": declined_units(job),
            "finishes": job.get("finishes"),
            "requests": len(job["states"]),
            "batches": [
                {
                    key: chunk[key]
                    for key in ("id", "state", "api_status", "counts", "cancel_error")
                    if key in chunk
                }
                | {"requests": len(chunk.get("items", []))}
                for chunk in job["batches"]
            ],
            "qa_requests": job.get("qa_requests", []),
            "stop_requested": self.stopped(job["id"]),
            "can_cancel_provider": (job.get("quote") or {}).get("provider")
            != "openrouter",
            "cancel_requested": self.cancel_requested(job["id"]),
            # States keep the plan's request order, so the position is the
            # index translation_request reads.
            "issues": [
                {
                    "id": key,
                    "index": index,
                    "state": value["state"],
                    "message": value["message"],
                }
                for index, (key, value) in enumerate(job["states"].items())
                if value["state"] in {"failed", "uncertain"}
            ],
        }
        if (
            view["status"] == "ready"
            and job["quote"] is not None
            and not view["approved"]
            and job["created"] < newest
        ):
            view.update(status="canceled", message=REPLACED)
        return view

    def lines(self, job):
        """Each request's lines in the run's frozen plan, by request ID, or
        None when the plan can't be read. They are kept while the record
        names that plan: every organize and Resume asks for those of each
        run that owes work (overlapping), and a large game's plan costs far
        more to read."""
        kept = self.held.get(job["id"])
        if kept and kept[0] == job["plan_sha256"]:
            return kept[1]
        try:
            plan = self.plan(self.folder(job["id"]), job)
        except OSError, ValueError:
            return None
        value = {
            request["id"]: frozenset(request["sources"].items())
            for request in plan["requests"]
        }
        self.held[job["id"]] = (job["plan_sha256"], value)
        return value

    def owed(self, job):
        """The requests whose lines the run still owes, which no other run may
        quote or send (overlapping): those its provider may still answer
        (IN_FLIGHT), and, in an API run the user approved, those not sent
        yet, which the run sends as it goes on or Resume sends: a later chunk
        a failed or stopped run holds back, or a request asking the payload
        of one still out (askers). An estimate nobody approved, an Assistant
        only run, and a run that can no longer be resumed, canceled or set
        aside (retire), owe only what is in flight."""
        owed = {
            identity
            for identity, row in job["states"].items()
            if row["state"] in IN_FLIGHT
        }
        unsent = {
            identity
            for identity, row in job["states"].items()
            if row["state"] == "pending"
        }
        if (
            unsent
            and job["mode"] != "agent"
            and job["status"] not in {"complete", "canceled"}
            and not job.get("superseded")
            and self.authorized(job)
        ):
            owed |= unsent
        return owed

    def overlapping(self, project_id, requests, exclude=None):
        """Refuses requests that would send again what another run still owes
        (owed): a request it holds, or any of its lines, by unit ID and source
        text, as organize keeps a line's translation by them (unit_results).
        An edited glossary or a regrouped scene gives every request a new
        fingerprint, so its lines were quoted again while their Batch was
        still at the provider; and the quote of a failed run's failed
        requests took the lines of the chunks it held back, which Resume
        then paid for again."""
        fingerprints = {row["fingerprint"] for row in requests}
        lines = {line for row in requests for line in row["sources"].items()}

        def holds(job, owed):
            # Only a run that owes work has its plan read; one that can't be
            # read may hold any line.
            held = self.lines(job)
            return held is None or any(
                not lines.isdisjoint(held.get(identity, ())) for identity in owed
            )

        for job in self.list(project_id):
            if job["id"] == exclude or job["kind"] != "translation":
                continue
            owed = self.owed(job)
            if not owed or (
                fingerprints.isdisjoint(
                    job["fingerprints"][identity] for identity in owed
                )
                and not holds(job, owed)
            ):
                continue
            if held_back(job):
                # Its message says "Later batches have not been submitted"
                # (unsaved_message).
                raise ValueError(
                    "Run "
                    + job["id"]
                    + " has not sent some of these lines yet. Resume that run "
                    "under History on the Project page first, or cancel its unsent "
                    "requests there, then estimate again what it could not save."
                )
            raise ValueError(
                "Matching work is still in flight or uncertain in run "
                + job["id"]
                + ". Reconcile that run first."
            )
        if self.warnings:
            raise ValueError(
                "An unreadable saved run must be recovered before submitting more work."
            )


class Progress:
    """What an operation says it is doing, kept in its record for the screens
    that show it: call it with each message, and `close` it before saving
    how the operation ended.

    The record is rewritten at most once in *seconds* however fast messages
    come, and never keeps an old one: a message that comes too soon after a
    save is saved once that time is up, unless a newer one took its place.
    An operation says which file it starts and may say nothing more until
    that file is done, so without that later save a ZIP build that passed
    thirty small files in a moment showed one of them for the minute it
    spent on the big file after them.
    """

    def __init__(self, store, job, seconds=0.5):
        self._store, self._job, self._seconds = store, job, seconds
        self._saved = -seconds
        # The newest message no save has taken yet.
        self._waiting = None
        self._closed = False
        # Whether a late save's unexpected error was recorded already.
        self._odd = False
        self._change = threading.Condition()
        self._late = threading.Thread(target=self._save_late, daemon=True)
        self._late.start()

    def __call__(self, message):
        with self._change:
            if self._closed:
                return
            self._waiting = str(message)[:1000]
            if time.monotonic() - self._saved >= self._seconds:
                self._save()
            else:
                self._change.notify()

    def close(self):
        """Ends the saving, dropping a message still waiting: nothing is
        saved from here on, so the record keeps what its worker saves next."""
        with self._change:
            self._closed = True
            self._change.notify()
        self._late.join()

    def _save(self):
        try:
            self._job["message"] = self._waiting
            self._store.save(self._job)
            self._waiting = None
        finally:
            self._saved = time.monotonic()

    def _save_late(self):
        with self._change:
            while not self._closed:
                if self._waiting is None:
                    self._change.wait()
                    continue
                wait = self._saved + self._seconds - time.monotonic()
                if wait > 0:
                    self._change.wait(wait)
                    continue
                try:
                    self._save()
                except Exception as exc:  # noqa: BLE001
                    # The message waits for the next save, here or with the
                    # worker's next message, which reports a record that
                    # can't be written as it always did. No error ends the
                    # late saves; one a save should never raise is recorded.
                    if not isinstance(exc, OSError | ValueError) and not self._odd:
                        self._odd = True
                        worker_failure(exc, "progress")


def _look(job):
    """Whether *job* is a look at the game: a launch check's, or a screen
    proof's begin or look (launch_check LOOKS)."""
    return job["kind"] == "operation" and job.get("action") in launch_check.LOOKS


class Jobs:
    def __init__(self, workspace, allow_providers):
        self.store = RunStore(workspace)
        self.allow_providers = allow_providers
        self.processes = {}
        # Called with what a failed translation run froze, the message it
        # ended with and when, once its worker exits (settings/store
        # refused_in_run).
        self.run_failed: Callable[[dict[str, Any]], None] | None = None
        # Runs that may have failed while no app was running to report them,
        # reported on the next reconcile: what a failed one hands to
        # run_failed, or None while a previous app's worker may still be
        # ending it.
        self.unreported: dict[str, dict[str, Any] | None] = {}
        self.owner_token = uuid.uuid4().hex
        self.owner_path = Path(workspace) / "translation/owner.json"
        write_json(self.owner_path, {"pid": os.getpid(), "token": self.owner_token})
        # The app owns workers. A previous process must not be restarted implicitly.
        for value in self.store.list(None):
            report = failed_run(value)
            if report is not None:
                self.unreported[value["id"]] = report
            if value["status"] in {"running", "waiting"}:
                if value["kind"] == "translation":
                    self.unreported[value["id"]] = None
                value.update(
                    status="interrupted",
                    message="The app closed. Resume to reconcile saved work.",
                )
                if _look(value):
                    # Nothing of a look is resumed. One whose worker is
                    # still closing its game stays at work until it has,
                    # and then says so itself.
                    working = self._working(value["id"])
                    self._stopped(value, "closed")
                    if working:
                        value["status"] = "interrupted"
                self.store.save(value)
            if scratch(value["id"]).exists():
                try:
                    lock = WorkspaceLock(self.store.folder(value["id"]))
                except WorkspaceError:
                    continue  # The previous app's worker is still finishing.
                try:
                    remove_scratch(value["id"])
                finally:
                    lock.close()

    def running(self, project_id=None, kind=None):
        """Whether a run or operation, or only one of the given kind, holds
        the project against whoever asks, who is about to start or change
        something. A launch check's look never does: one at work is stopped
        first, and this answers once the game it started is closed. Asked
        for no project, as the app-wide gates ask, every project's look
        gives way."""
        jobs = list(self._at_work(project_id))
        looks = [job for job in jobs if _look(job)]
        if looks and kind != "translation":
            self._give_way(looks)
        return any(
            not _look(job) and (kind is None or job["kind"] == kind) for job in jobs
        )

    def busy(self, project_id=None, kind=None, *, looks=False):
        """Whether a run or operation, or only one of the given kind, is at
        work in the project, for whoever only watches: nothing is stopped.
        A launch check's look is none, so no screen shows the project busy
        for it; with *looks* it counts, as for work nobody asked for, which
        waits for a look instead of stopping it."""
        return any(
            (looks or not _look(job)) and (kind is None or job["kind"] == kind)
            for job in self._at_work(project_id)
        )

    def _at_work(self, project_id):
        """Each of the project's jobs at work, as its record: those with a
        worker of this app, then those a previous app's worker still
        finishes."""
        self.reconcile()
        for identity in list(self.processes):
            record = self.store.record(identity)
            if project_id is None or record["project_id"] == project_id:
                yield record
        for job in self.store.list(project_id):
            if (
                job["status"] in {"running", "waiting", "interrupted"}
                and job["id"] not in self.processes
                and self._working(job["id"])
            ):
                yield job

    def at_work(self, project_id):
        """The IDs of the project's runs and operations at work."""
        return {job["id"] for job in self._at_work(project_id)}

    def _working(self, identity):
        """Whether a worker still holds the run: this app's, or one a
        previous app left."""
        process = self.processes.get(identity)
        if process is not None:
            return process.poll() is None
        try:
            lock = WorkspaceLock(self.store.folder(identity))
        except WorkspaceError:
            return True
        lock.close()
        return False

    def _give_way(self, looks):
        """Stops the *looks* and waits until each one's worker is gone, which
        it is only once the game it started is closed (game_launch). One
        still there after GIVE_WAY_SECONDS is ended with its whole tree, so
        whoever asked goes ahead and is never refused; its record then says
        that its game may still be open. A previous app's worker cannot be
        ended from here, so its look is waited for this once and then read
        as stopped."""
        for job in looks:
            self.store.stop(job["id"], job["project_id"], "yielded")

        def gone(seconds):
            deadline = time.monotonic() + seconds
            while any(self._working(job["id"]) for job in looks):
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
            return True

        if not gone(GIVE_WAY_SECONDS):
            for job in looks:
                process = self.processes.get(job["id"])
                if process is not None and process.poll() is None:
                    system.stop_tree(process)
            gone(ENDED_SECONDS)
        self.reconcile()
        for job in looks:
            if job["id"] not in self.processes and self._working(job["id"]):
                held = self.store.record(job["id"])
                self._stopped(held, self.store.stop_reason(job["id"]))
                self.store.save(held)

    def _stopped(self, job, why):
        """Marks a look whose worker did not say how it ended as stopped for
        *why*: it saw nothing, and nobody saw its game close."""

        def said(step):
            return launch_gate.stopped(
                self.store.workspace, job["project_id"], step, why, closed=False
            )

        try:
            plan = self.store.plan(self.store.folder(job["id"]), job)
            if plan.get("action") == launch_check.SCREEN_PROOF:
                from . import screen_proof

                # Its copies go too, once its worker is gone.
                kept = screen_proof.stopped(
                    self.store.workspace,
                    job["project_id"],
                    location.registered(self.store.workspace, job["project_id"]),
                    why,
                    (plan.get("arguments") or {}).get("step"),
                )
            else:
                kept = said((plan.get("arguments") or {}).get("step"))
        except ValueError, OSError:
            # Its plan or its step's record can't be read or written: the
            # look still ends, with no note beside its step.
            kept = said(None)
        job.update(status="stopped", message=kept["summary"], result=kept)

    def reconcile(self):
        for identity, process in list(self.processes.items()):
            if process.poll() is None:
                continue
            self.processes.pop(identity)
            self.unreported.pop(identity, None)
            remove_scratch(identity)
            job = self.store.record(identity)
            if job["status"] in {"running", "waiting"}:
                job.update(
                    status="interrupted",
                    # Only a translation run has provider receipts to reconcile.
                    message="The worker exited before completion. Resume to reconcile receipts before sending more work."
                    if job["kind"] == "translation"
                    else "The worker exited before completion. Run it again to continue.",
                )
                if _look(job) and self.store.stopped(identity):
                    # A stopped look that ended, or was ended, without a word.
                    self._stopped(job, self.store.stop_reason(identity))
                self.store.save(job)
            elif self.run_failed and (report := failed_run(job)) is not None:
                self.run_failed(report)
        if not self.run_failed:
            return
        for identity, report in list(self.unreported.items()):
            if identity in self.processes:
                continue  # Resumed: reported once its worker exits, above.
            if report is None:
                try:
                    lock = WorkspaceLock(self.store.folder(identity))
                except WorkspaceError:
                    continue  # The previous app's worker is still ending it.
                except ValueError, OSError:
                    lock = None  # Gone or unreadable: nothing to report.
                if lock is not None:
                    lock.close()
                    try:
                        report = failed_run(self.store.record(identity))
                    except ValueError, OSError, KeyError, TypeError:
                        pass  # Unreadable now; Runs reports its file.
            self.unreported.pop(identity, None)
            if report is not None:
                self.run_failed(report)

    def start(self, identity, project_id):
        self.reconcile()
        job, plan = self.store.load(identity, project_id)
        if identity in self.processes or job["status"] == "complete":
            return self.store.view(job)
        if self.running(project_id):
            raise ValueError(
                "Wait for this project's current operation to reach a checkpoint."
            )
        try:
            lock = WorkspaceLock(self.store.folder(identity))
        except WorkspaceError as exc:
            raise ValueError(
                "A previous worker is still finishing this run. Wait for its saved checkpoint."
            ) from exc
        else:
            lock.close()
        if plan["kind"] == "translation":
            if plan["configuration"]["mode"] == "agent":
                raise ValueError(
                    "Use the starting prompt and import the agent's saved results."
                )
            if not self.allow_providers:
                raise ValueError("Provider execution is disabled in this app session.")
            if not self.store.authorized(job):
                raise ValueError(
                    "Review and approve this run's exact estimate before execution."
                )
            # Only what it may still send: what it sent is collected whatever
            # another run owes, and a cancel sends nothing.
            if not self.store.cancel_requested(identity):
                self.store.overlapping(
                    project_id,
                    [
                        request
                        for request in plan["requests"]
                        if job["states"][request["id"]]["state"] == "pending"
                    ],
                    exclude=identity,
                )
        if job["status"] == "uncertain":
            raise ValueError(
                "Reconcile the uncertain provider submission before resuming."
            )
        stop = self.store.folder(identity) / "stop.json"
        system.unlink(stop, missing_ok=True)
        job.update(
            status="running",
            message="Starting…"
            if job["status"] == "ready"
            else "Resuming from saved checkpoints.",
        )
        self.store.save(job)
        # The launch check starts the game on the user's desktop, so its
        # worker keeps the session's whole environment, display, bus and
        # temporary folder included. It sends nothing to a provider, and
        # hands the game no key or token (game_launch `environment`).
        desktop = plan.get("action") in launch_check.LOOKS
        environment = (
            dict(os.environ)
            if desktop
            else {
                key: value
                for key, value in os.environ.items()
                if key
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "WINDIR",
                    "TEMP",
                    "TMP",
                    "TMPDIR",
                    "LANG",
                    "LC_ALL",
                    "LD_LIBRARY_PATH",
                    "DYLD_LIBRARY_PATH",
                    "LOCALAPPDATA",
                    "HOME",
                    "USERPROFILE",
                    "GIT_CONFIG_GLOBAL",
                    "GIT_CONFIG_NOSYSTEM",
                    "GIT_ATTR_NOSYSTEM",
                    # A test scenario's stand-ins for the presets
                    # (settings/providers.TEST_ENDPOINTS).
                    *TEST_ENDPOINTS,
                    FOLDER,
                }
            }
        )
        environment.update(
            PYTHON_DOTENV_DISABLED="1",
            PYTHONNOUSERSITE="1",
            PYTHONUTF8="1",
        )
        arguments = [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            str(Path(__file__).with_name("worker.py")),
            "--workspace",
            str(self.store.workspace),
            "--run",
            identity,
            "--owner-pid",
            str(os.getpid()),
            "--owner-token",
            self.owner_token,
        ]
        temporary = scratch(identity)
        # A stopped earlier attempt's files; no worker holds this run.
        remove_scratch(identity)
        try:
            temporary.mkdir(mode=0o700, exist_ok=True)
            if not desktop:
                environment.update(
                    TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary)
                )
            # Only structured job records cross into the UI; raw provider output is never logged.
            self.processes[identity] = system.popen(
                arguments,
                cwd=self.store.folder(identity),
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                group=True,
            )
        except OSError:
            remove_scratch(identity)
            job.update(
                status="failed",
                message="The worker could not start; no requests were submitted.",
            )
            self.store.save(job)
            raise
        return self.store.view(job)

    def close(self):
        system.unlink(self.owner_path, missing_ok=True)
        for identity in self.processes:
            job = self.store.record(identity)
            self.store.stop(identity, job["project_id"], "closed")
        self.wait(4)
        for process in self.processes.values():
            if process.poll() is None:
                # The whole tree, or a Git command the worker waits on outlives it.
                system.stop_tree(process)
        # Then their temporary files can go now rather than at the next start.
        self.wait(1)
        self.reconcile()

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and any(
            process.poll() is None for process in self.processes.values()
        ):
            time.sleep(0.05)
