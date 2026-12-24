"""Bounded display caches; execution and inspection keep their fresh readers."""

import marshal
import os
import sqlite3
import stat
import threading
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from dazedtl.freshness import Digests
from dazedtl.languages import SOURCE_ENV
from dazedtl.translation.files import ObservedFiles, digest

from . import line_record, process_view
from .batch_continuation import APPROVAL


def own(value):
    """A copy the caller may change: deepcopy, several times faster for the
    plain data a poll hands out for every saved run."""
    try:
        return marshal.loads(marshal.dumps(value))
    except ValueError:
        return deepcopy(value)


def stamp(path):
    try:
        value = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(value.st_mode):
        raise ValueError("Observed run artifacts cannot be symbolic links.")
    return (
        value.st_mode,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def process_stamp(root):
    """Track additions/deletions as well as in-place and atomic worker writes.

    These are the local inputs of process_view.summary, including validation
    logs, queue fragments, clarification receipts and SQLite WAL/journal files.
    Imported Batch roots use the uncached reader instead.
    """
    rows = [(str(root), stamp(root))]
    for name in ("plan.json", "job.json", "log", "files", "translated"):
        path = root / name
        signature = stamp(path)
        rows.append((str(path), signature))
        if signature and stat.S_ISDIR(signature[0]):
            _stamp_folder(os.fspath(path), rows)
    return tuple(rows)


def _stamp_folder(folder, rows):
    # Every poll stamps every saved run's files; a listing carries their
    # stats, where a separate lstat for each file took seconds on Windows.
    with os.scandir(folder) as entries:
        listed = sorted(entries, key=lambda entry: entry.name)
    for entry in listed:
        value = entry.stat(follow_symlinks=False)
        if stat.S_ISLNK(value.st_mode):
            raise ValueError("Observed run artifacts cannot be symbolic links.")
        rows.append(
            (
                entry.path,
                (
                    value.st_mode,
                    value.st_ino,
                    value.st_size,
                    value.st_mtime_ns,
                    value.st_ctime_ns,
                ),
            )
        )
        if len(rows) > 4096:
            raise ValueError("Run observation exceeds the display cache limit.")
        if stat.S_ISDIR(value.st_mode):
            _stamp_folder(entry.path, rows)


# A poll reads every saved run's plan header and process summary, so these keep
# a whole history; request views are only read on a miss and stay bounded.
RUN_SUMMARIES = 4096
# How many ended runs one poll compares with their folders again (run_reads).
RECHECKS = 8


class RunReads:
    """What a poll reads from one run's own folder.

    `read` returns what *compute* reads there. For an ended run it keeps the
    answer and gives it again while *given*, what the answer was computed
    from besides the folder, stays equal; RunObservations.run_reads decides
    how long the folder itself is taken as unchanged. Only answers are kept:
    a read that raises is read again by the next poll. A kept answer is
    shared, so a caller that changes it copies it first.
    """

    def __init__(self, kept=None):
        self.kept = kept

    def read(self, name, compute, given=None):
        if self.kept is None:
            return compute()
        entry = self.kept.get(name)
        if entry is None or entry[0] != given:
            self.kept.pop(name, None)
            entry = (deepcopy(given), compute())
            self.kept[name] = entry
        return entry[1]


class RunObservations:
    def __init__(self):
        # Each thread has its own observation, so a background thread never
        # answers from the interface's poll.
        self.local = threading.local()
        self.plans = OrderedDict()
        self.processes = OrderedDict()
        # Ended runs' kept reads by run folder: (job, stamp, kept, checked).
        self.ended = OrderedDict()
        self.polls = 0
        # Request views are shared read-only; callers must not modify them.
        self.views = OrderedDict()
        self.request_rows = 0
        self.digests = Digests()

    @property
    def session(self):
        return getattr(self.local, "session", None)

    @session.setter
    def session(self, value):
        self.local.session = value

    @contextmanager
    def read(self, *, poll=True):
        """One observation, reusing the one already open on this thread. A
        new one counts as a poll, which paces run_reads' rechecks, unless
        *poll* is False, as for a read between polls that a poll repeats:
        that one leaves the rechecks to the polls."""
        previous = self.session
        if previous is not None:
            self.session = previous
        else:
            self.session = {} if poll else {("run rechecks",): [RECHECKS]}
        if previous is None and poll:
            self.polls += 1
        try:
            yield
        finally:
            self.session = previous

    def once(self, key, read):
        if self.session is None:
            return read()
        if key not in self.session:
            self.session[key] = read()
        return self.session[key]

    def files(self):
        """This observation's look at project files, or None outside one."""
        if self.session is None:
            return None
        return self.once(("files",), lambda: ObservedFiles(self.digests))

    def configuration(self, backend, identity):
        if self.session is None:
            return backend.saved_run_configuration(identity)

        def read():
            path = backend.manual.folder(identity) / "plan.json"
            signature = (stamp(path), backend.manual.jobs[identity].get("plan_hash"))
            cached = self.plans.get(path)
            if cached and cached[0] == signature:
                self.plans.move_to_end(path)
                return cached[1]
            plan = backend.saved_run_configuration(identity)
            # Do not retain source text, prompts or continuation payloads just
            # to display ownership and file status.
            value = {
                key: plan[key]
                for key in (
                    "workflow",
                    "files",
                    "selected",
                    "mode",
                    "dazedtl_source_versions",
                    "batch_link",
                    # The connection it resumes on (Settings.resume_unavailable).
                    "key_name",
                )
                if key in plan
            }
            # The run's language pair (settings/language_pair).
            settings = plan.get("settings", {})
            value["settings"] = {"language": settings.get("language")}
            if SOURCE_ENV in settings:
                value["settings"][SOURCE_ENV] = settings[SOURCE_ENV]
            if signature[0] == stamp(path):
                self.plans[path] = (signature, value)
                self.plans.move_to_end(path)
                while len(self.plans) > RUN_SUMMARIES:
                    self.plans.popitem(last=False)
            return value

        return self.once(("plan", identity), read)

    def run_reads(self, root, job, *, ended, watched=False):
        """The RunReads of the run saved in *root* for this poll.

        A run that is still working, and any run outside a poll, is read
        from its folder every time. An *ended* run's answers are kept while
        its job record stays equal, since only a worker or the Batch monitor
        writes into a run's folder and a worker starts by changing the
        record. The kept answers are still compared with the folder
        (process_stamp): on the poll after they were read, which also rules
        out a file that changed while it was read; every poll while the
        Batch monitor may still write there (*watched*); and RECHECKS runs a
        poll in turn after that, so a change nobody announced is seen within
        a few polls instead of never. A poll therefore reads only a few
        ended runs' folders however many there are.
        """
        if self.session is None or not ended:
            return RunReads()
        root = Path(root)
        cached = self.ended.get(root)
        if cached and cached[0] == job:
            _, stamp, kept, checked = cached
            checks = self.session.setdefault(("run rechecks",), [0])
            due = checked is None or self.polls - checked >= max(
                1, -(-len(self.ended) // RECHECKS)
            )
            # A watched run is compared once in every look, polls and the
            # looks between them alike.
            compared = self.session.setdefault(("watched runs compared",), set())
            watched = watched and root not in compared
            if (checked == self.polls and not watched) or not (
                watched or checked is None or (due and checks[0] < RECHECKS)
            ):
                return RunReads(kept)
            if watched:
                compared.add(root)
            if checked is not None and not watched:
                checks[0] += 1
            try:
                unchanged = stamp == process_stamp(root)
            except OSError, ValueError:
                unchanged = False
            if unchanged:
                self.ended[root] = (cached[0], stamp, kept, self.polls)
                return RunReads(kept)
        self.ended.pop(root, None)
        try:
            stamp = process_stamp(root)
        except OSError, ValueError:
            return RunReads()
        kept = {}
        self.ended[root] = (deepcopy(job), stamp, kept, None)
        while len(self.ended) > RUN_SUMMARIES:
            self.ended.popitem(last=False)
        return RunReads(kept)

    def process(self, root, job, plan):
        """A run's process summary; its request rows stay in `requests`."""
        if self.session is None or not plan or plan.get("batch_link"):
            return process_view.summary(root, job)
        root = Path(root)
        try:
            stamp = process_stamp(root)
        except OSError, ValueError:
            return process_view.summary(root, job)
        signature = (digest(job), stamp)
        cached = self.processes.get(root)
        if cached and cached[0] == signature:
            self.processes.move_to_end(root)
            return deepcopy(cached[1])
        # The summary shares parts of the cached request view, so callers
        # always receive their own copy.
        value = process_view.summary(root, job, self.view(root, job, stamp))
        self.processes.pop(root, None)
        if self.unchanged(root, stamp):
            self.processes[root] = (signature, value)
            while len(self.processes) > RUN_SUMMARIES:
                self.processes.popitem(last=False)
        return deepcopy(value)

    def view(self, root, job, stamp):
        # Only these job fields change a request's displayed state.
        signature = (
            stamp,
            job.get("mode"),
            job.get("status"),
            bool(job.get("dazedtl_submission_intent")),
            digest(job.get(APPROVAL)),
            # Making the record's folder can leave the stamp as it was, as
            # Windows' coarse file clock does within one tick.
            line_record.ready(root),
        )
        cached = self.views.get(root)
        if cached and cached[0] == signature:
            self.views.move_to_end(root)
            return cached[1]
        value = process_view.request_view(root, job)
        # An ended Batch's line record is kept as its requests are read, so
        # opening a file in Lines never loads its queue; the view itself
        # holds none of it.
        lines = value.pop("lines", None)
        if lines is not None and line_record.ready(root):
            try:
                line_record.keep(root, line_record.signature(stamp, job), lines)
            except OSError, ValueError, sqlite3.Error:
                pass
        previous = self.views.pop(root, None)
        if previous:
            self.request_rows -= len(previous[1]["rows"])
        if self.unchanged(root, stamp) and len(value["rows"]) <= 20_000:
            self.views[root] = (signature, value)
            self.request_rows += len(value["rows"])
            while len(self.views) > 128 or self.request_rows > 20_000:
                _, removed = self.views.popitem(last=False)
                self.request_rows -= len(removed[1]["rows"])
        return value

    @staticmethod
    def unchanged(root, stamp):
        # Files changing during a read are not cached.
        try:
            return stamp == process_stamp(root)
        except OSError, ValueError:
            return False
