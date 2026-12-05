"""Why each line of a Guided file is not translated (left_reason), from the
line record of the file's last run (compatibility/line_record).

A file's last run is the newest run that translated it as its task does, a
Translate run or a Batch of the file's own phase, or of Other event text
(`advanced`) for its code lines (file_lines `code`), of the file as the game
has it now: a run of an earlier game version, whose file was retired, says
nothing of today's lines, and an estimate or a Batch nobody approved sent
none. While that run is still at work, or its Batch is still being watched
at the provider, every line of its files it has not translated is in it.

A record names a line by its place in the run's frozen input file. Lines
names it by its place in the game's original file (guided_lines), which is
the same place until a translation wrote a message over other rows, so a
record of a copy that holds translations is mapped through the copy's own
originals first.
"""

from __future__ import annotations

from dazedtl import system
from dazedtl.compatibility import line_record, process_view
from dazedtl.compatibility.observations import process_stamp
from dazedtl.compatibility.preparations import temporary
from dazedtl.compatibility.process_view import RUN_ENDED

from . import left_reason
from .files import decode_json
from .left_reason import ERRORED, FAILED, REFUSED, STOPPED, UNSURE, WORKING, Reason


def _path(document, pointer):
    """A JSON pointer's parts as a path into *document*, a list's as its
    index; None where the document holds no such place."""
    node, found = document, []
    for part in pointer.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        try:
            if isinstance(node, list):
                part = int(part)
            node = node[part]
        except IndexError, KeyError, TypeError, ValueError:
            return None
        found.append(part)
    return tuple(found)


class FileRuns:
    """The last run of each of a Guided project's files, and what it left
    of the file's lines. One is made for each read of Lines, so a search
    across a game's files finds its runs and stamps each one's folder once."""

    def __init__(self, guided, native, files, inputs):
        self.guided, self.native = guided, native
        self.files, self.inputs = files, inputs
        self._runs: list | None = None
        self._versions: dict | None = None
        self._built: dict = {}
        self._active: dict = {}

    def _translating(self):
        """The project's runs that sent lines, newest first, each as its
        ID, record and plan."""
        if self._runs is None:
            jobs = self.guided.backend.manual.jobs
            found = []
            with self.guided.observations.read():
                for identity in self.guided.owned_runs(self.native):
                    job = jobs.get(identity)
                    if (
                        not job
                        or job.get("mode") not in {"batch", "translate"}
                        or temporary(job)
                    ):
                        continue
                    try:
                        plan = self.guided.run_configuration(identity)
                    except OSError, ValueError, KeyError:
                        continue
                    found.append((identity, job, plan))
            found.sort(
                key=lambda run: run[1].get("updated") or run[1].get("created") or "",
                reverse=True,
            )
            self._runs = found
        return self._runs

    def last(self, name, phase=None):
        """The last run of the file *name* by the task of *phase*, its own
        task's by default, as (ID, record, plan), or None."""
        phase = phase or self.files[name]
        versions = self._versions
        if versions is None:
            versions = self._versions = self.inputs.record().get("file_versions", {})
        for identity, job, plan in self._translating():
            if (
                name in job.get("files", [])
                and (plan.get("workflow") or {}).get("phase") == phase
                and versions.get(name, "")
                == plan.get("dazedtl_source_versions", {}).get(name, "")
            ):
                return identity, job, plan
        return None

    def writing(self, name):
        """Whether a run that writes the file *name* still works (`active`):
        the last run of any task that holds the file, as each run writes
        every file it holds, such as an Update comparisons run the maps."""
        phases = {
            (plan.get("workflow") or {}).get("phase")
            for _identity, job, plan in self._translating()
            if name in job.get("files", [])
        }
        for phase in phases - {None}:
            run = self.last(name, phase)
            if run is not None and self.active(run[0], run[1]):
                return True
        return False

    def active(self, identity, job):
        """Whether the run still works: its worker, or the monitor of the
        Batch it left at the provider."""
        if identity not in self._active:
            working = job["status"] not in RUN_ENDED or self.guided.inspection.working(
                identity
            )
            if not working:
                watched = self.guided.batch_monitor.view(identity)
                working = bool(
                    watched and watched.get("state") in {"monitoring", "collecting"}
                )
            self._active[identity] = working
        return self._active[identity]

    def _signature(self, identity, root, job, plan):
        """What the run's kept Batch record must be built from, None for a
        run whose evidence a poll does not stamp."""
        if identity not in self._built:
            built = None
            if not plan.get("batch_link"):
                try:
                    built = line_record.signature(process_stamp(root), job)
                except OSError, ValueError:
                    built = None
            self._built[identity] = built
        return self._built[identity]

    def key(self, name, phase=None):
        """What of(name, phase) answers from, for whoever keeps its answer."""
        run = self.last(name, phase)
        if run is None:
            return None
        identity, job, plan = run
        if self.active(identity, job):
            return (identity, "active")
        root = self.guided.backend.manual.folder(identity)
        if job.get("mode") == "translate":
            try:
                stamp = process_view.ledger_stamp(root)
            except OSError, ValueError:
                stamp = None
        else:
            stamp = self._signature(identity, root, job, plan)
            if stamp is None:
                # Nothing says whether such a run's evidence changed.
                return (identity, object())
        return (
            identity,
            job.get("status"),
            job.get("updated"),
            stamp,
            name in job.get("completed", []),
            (job.get("errors") or {}).get(name),
        )

    def of(self, name, phase=None):
        """What the file's last run by the task of *phase* (last()) left of
        its lines: None without one, else {"active": True} while it works,
        or line_record's `of` with the places as Lines names them and
        `rest`, the Reason of a line the run named nowhere, or None where
        nothing it did left such a line."""
        run = self.last(name, phase)
        if run is None:
            return None
        identity, job, plan = run
        if self.active(identity, job):
            return {"active": True}
        root = self.guided.backend.manual.folder(identity)
        try:
            if job.get("mode") == "translate":
                found = line_record.live(root, job, name)
            else:
                built = self._signature(identity, root, job, plan)
                found = line_record.read(root, built, name)
                if found is None:
                    record = process_view.request_view(root, job)["lines"]
                    if built is not None:
                        line_record.keep(root, built, record)
                    found = line_record.of(record, name)
            found["places"] = self._mapped(root, name, found["places"])
        except OSError, ValueError, KeyError, TypeError:
            # Evidence that can't be read says nothing of a line.
            return None
        # A request that fails ends its file, or in a run that goes on its
        # event page (the engine's searchCodes): the run sends none of the
        # later lines and writes none of the earlier replies, so a line it
        # names nowhere was left by that failure.
        ended = [
            reason
            for reason in (*found["places"].values(), *found["texts"].values())
            if reason.kind in {FAILED, UNSURE}
        ]
        error = (job.get("errors") or {}).get(name)
        rest = None
        if job["status"] == "complete" or name in job.get("completed", []) or error:
            if ended:
                rest = left_reason.first(ended)._replace(whole=True)
            elif error and name not in job.get("completed", []):
                rest = Reason(ERRORED, str(error))
        else:
            rest = Reason(STOPPED)
        return {**found, "active": False, "rest": rest}

    def _mapped(self, root, name, places):
        """The record's *places*, which are into the run's frozen copy of
        the file, as places in the game's original file."""
        if not places:
            return places
        path = root / "files" / name
        if path.is_symlink() or not path.is_file():
            return places
        raw = system.read_bytes(path)
        if b'"_original"' not in raw:
            return places
        from . import file_lines
        from .guided_lines import _pointer

        document = decode_json(raw)
        mapper = file_lines.Copy(document, lambda: self.inputs.original_document(name))
        mapped = {}
        for place, reason in places.items():
            path_ = _path(document, place)
            mapped[_pointer(mapper.place(path_)) if path_ else place] = reason
        return mapped


def of_row(facts, noted, units):
    """Why a line that is not translated is not: *facts* is FileRuns.of for
    its file, *noted* whether it holds a refusal note, and *units* its texts
    that have no translation, each as (place, source). A text the record
    names by no place, as a speaker's name, is told by its source."""
    if noted:
        return Reason(REFUSED)
    if facts is None:
        return left_reason.NOT_SENT
    if facts["active"]:
        return Reason(WORKING)
    found = [
        reason
        for place, source in units
        if (
            reason := facts["places"].get(place)
            or facts["texts"].get(source)
            or facts["names"].get(source)
        )
    ]
    if found:
        return left_reason.first(found)
    if facts["whole"]:
        return left_reason.first(facts["whole"])
    return facts["rest"] or left_reason.NOT_SENT
