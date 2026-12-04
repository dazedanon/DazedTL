"""Why each unit of an Assistant-led or Manual project is not translated
(left_reason), from its runs' records: a run's record holds each request's
state and its plan the request's lines by unit ID, so they are the line
record of these methods.

A unit says what the newest run that has something to say of it left: a
request it failed, declined or is not sure it sent, a line an accepted
reply kept in its source text, or a request an approved run has not sent
yet (UnitRuns). Only such a run's plan is read (RunStore.lines), since a
large game's costs far more than its record.
"""

from __future__ import annotations

from .jobs import FAILED_VALIDATION, IN_FLIGHT, REVIEWED, never_sent
from .left_reason import (
    DECLINED,
    FAILED,
    REFUSED,
    STOPPED,
    UNKEPT,
    UNSURE,
    WORKING,
    Reason,
)
from .refusals import MESSAGE as REFUSAL
from .results import finding
from .runner import asked, kept_lines

# Where the user settles a request these methods are not sure they sent.
_SETTLES = "History on the Project page"


def _request(job, row, working):
    """What became of a request's lines as a Reason, or None when the run
    says nothing of them."""
    state = row["state"]
    if state == "declined":
        return Reason(DECLINED)
    if state == "uncertain":
        return Reason(UNSURE, _SETTLES)
    if state == "failed":
        if never_sent(row):
            return None
        if row.get("message") == REFUSAL:
            return Reason(REFUSED)
        if row.get("message") == REVIEWED:
            return Reason(STOPPED)
        if not row.get(FAILED_VALIDATION):
            return Reason(FAILED, row.get("message", ""))
        refused, found = finding(row.get("message", ""))
        return Reason(REFUSED) if refused else Reason(UNKEPT, found)
    if state == "accepted":
        return None
    if working:
        return Reason(WORKING)
    if state == "sending":
        return Reason(UNSURE, _SETTLES)
    if state == "queued":
        return Reason(STOPPED)
    # Not sent yet: only a run that was started and can still go on holds
    # it back (jobs.held_back); an estimate nobody approved sent nothing.
    if (
        state == "pending"
        and job["status"] not in {"ready", "complete", "canceled"}
        and not job.get("superseded")
    ):
        return Reason(STOPPED)
    return None


def _left(job, working, lines):
    """What the run left of each unit it has something to say of; *lines*
    reads its requests' units (RunStore.lines), None without its plan."""
    states = job["states"]
    # A request never sent because it asks what another asked, which got no
    # translation, was left as that one was.
    told = {
        identity: (row, _request(job, states.get(asked(row), row), working))
        for identity, row in states.items()
    }
    # An accepted reply names the lines it kept in their source text.
    told = {
        identity: (row, reason)
        for identity, (row, reason) in told.items()
        if reason or (row["state"] == "accepted" and row.get("message"))
    }
    held = lines() if told else None
    if held is None:
        return
    for identity, (row, reason) in told.items():
        units = dict(held.get(identity, ()))
        if reason is None:
            for unit, why in kept_lines(row["message"], units).items():
                yield unit, units[unit], Reason(UNKEPT, why)
        else:
            for unit, source in units.items():
                yield unit, source, reason


# What the runs of the project last read said (UnitRuns), kept while their
# records and their work are as they were then: a large game's runs hold
# tens of thousands of requests, and a search asks for every group's units.
_KEPT: dict[str, tuple[list, dict]] = {}


class UnitRuns:
    """What a project's runs left of its units; *at_work* gives the IDs of
    its runs at work now. One is made for each read of Lines, and reads
    the runs' records once, when a unit that holds no translation asks."""

    def __init__(self, store, project_id, at_work=lambda: ()):
        self.store, self.project_id, self.at_work = store, project_id, at_work
        self._told: dict | None = None

    def _runs(self):
        """Each unit's (source, Reason) of every run that says something of
        it, newest run first."""
        at_work = set(self.at_work())
        jobs = [
            (job, job["id"] in at_work or job["status"] in {"running", "waiting"})
            for job in self.store.list(self.project_id)
            if job["kind"] == "translation"
        ]
        key = [
            (job["id"], job["updated"], job["status"], job.get("superseded"), working)
            for job, working in jobs
        ]
        kept = _KEPT.get(self.project_id)
        if kept is None or kept[0] != key:
            told: dict[str, list] = {}
            for job, working in jobs:
                for unit, source, reason in _left(
                    job, working, lambda job=job: self.store.lines(job)
                ):
                    told.setdefault(unit, []).append((source, reason))
            _KEPT.clear()
            kept = _KEPT[self.project_id] = (key, told)
        return kept[1]

    def at_provider(self, identity, source):
        """Whether a request of any run holds the unit *identity* with its
        *source* while the provider may still answer it (jobs IN_FLIGHT: a
        Batch interrupted before collection included) or a run at work is
        about to send it: a hand edit of the unit waits for it to end
        (unit_edits), so no request holding an edited unit is sent after
        the edit. A stopped run's requests not sent yet don't count."""
        at_work = set(self.at_work())
        for job in self.store.list(self.project_id):
            if job["kind"] != "translation":
                continue
            working = job["id"] in at_work or job["status"] in {"running", "waiting"}
            owed = [
                request
                for request, row in job["states"].items()
                if row["state"] in IN_FLIGHT or (working and row["state"] == "pending")
            ]
            if not owed:
                continue
            held = self.store.lines(job) or {}
            if any((identity, source) in held.get(request, ()) for request in owed):
                return True
        return False

    def left(self, units):
        """The Reason of each of *units* (by ID) that a run of the project
        left untranslated, by unit ID: what the newest run that sent the
        unit as it reads now says. A unit no run says anything of is not
        in it."""
        if not units:
            return {}
        if self._told is None:
            self._told = self._runs()
        found: dict[str, Reason] = {}
        for identity, unit in units.items():
            for source, reason in self._told.get(identity, ()):
                if source == unit["source"]:
                    found[identity] = reason
                    break
        return found
