"""What became of each line a Guided run sent and did not translate.

Lines says of every line that is not translated why (translation/
left_reason), and reads it here: per file, the outcome and its reason of
each line the file's run left, named by the line's place in the run's
frozen input file (the engine's util/line_places) or, for a speaker's name,
which has no place, by its text. A line the run translated is not held.

The run's evidence stays the authority, and this is only what it says of
its lines (`Notes`, fed each saved request as request_scope reads it):

- A run frozen with the line-names policy recorded each request's places
  beside its sources, so each line gets the outcome of its own request, and
  of the line itself where an otherwise kept reply left it.
- An older run recorded only a request's file, so its outcomes are kept of
  the file as a whole (`whole`) and never said of one line.
- The names pass's lines are told by their text in either.

A Live run's requests sit in its ledger by file, so a file's are read from
there when it is opened (`live`). A Batch's sit in a queue of every file's
requests, which is too much to load to open one file: the record of an
ended Batch is kept beside the run (`keep`, as its request view is built)
and a file's part read from that (`read`), built again from the evidence
when it is missing, was built by another VERSION or the evidence changed.
"""

from __future__ import annotations

import ast
import sqlite3
from contextlib import closing
from pathlib import Path

from dazedtl.translation.files import digest
from dazedtl.translation.left_reason import (
    FAILED,
    REFUSED,
    STOPPED,
    UNKEPT,
    UNSURE,
    Reason,
)

from .process_view import NAMES_FILE, clean_message, file_lines, ledger_records
from .provider_responses import NO_REASON

# Raise when Notes would say something else of the same evidence.
VERSION = 1
# The kept record of a Batch, in a folder of its own beside the run's
# evidence, which the engine makes with the run's other folders
# (prepare_inputs): a write there changes nothing a poll stamps.
FOLDER = "line-record"
NAME = "lines.sqlite3"
# A request's line that belongs to another of the files it gathers
# (batch_evidence `asked`).
OTHER = False


def _said(error):
    """A Batch request's error in the provider's words: the engine records
    the error object of a Batch result as text."""
    text = str(error or "")
    if text.startswith("{"):
        try:
            value = ast.literal_eval(text)
        except ValueError, SyntaxError, RecursionError, MemoryError:
            return text
        if isinstance(value, dict) and isinstance(value.get("message"), str):
            return value["message"] or text
    return text


def _fate(item, complete):
    """What became of a saved request's lines, as (kind, detail), or None
    when the run translated them; *complete* says the run finished, which
    leaves no request stopped."""
    state = item["state"]
    error = item.get("error") or {}
    if state in {"validated", "saved"}:
        return None
    if state == "rejected":
        if item.get("refused") or error.get("code") == "provider_refusal":
            return (REFUSED, "")
        # The record of a reply that failed its check holds no finding.
        return (UNKEPT, "")
    if state == "failed":
        message = error.get("message") or _said(item.get("providerError"))
        # A Batch request that ended with no response and no reason was
        # canceled, or expired, before the provider answered it.
        if not message or message == NO_REASON:
            return (STOPPED, "") if "providerError" in item else (FAILED, "")
        return (FAILED, clean_message(message, limit=400))
    if state == "uncertain":
        return (UNSURE, "")
    # A Batch's reply that was never checked came back, and was not saved
    # because its file failed over another request.
    if complete or state == "received":
        return None
    # A Live request sent and never answered may have been billed; a Batch
    # request waits at the provider, or was never sent.
    if state == "submitted" and "providerFinished" not in item:
        return (UNSURE, "")
    return (STOPPED, "")


class Notes:
    """The line record of one run, from its saved requests in order: a
    later request of the same lines, such as a retry, replaces what an
    earlier one left of them."""

    def __init__(self, job):
        self.complete = job.get("status") == "complete"
        self.names: dict[str, tuple | None] = {}
        self.files: dict[str, dict] = {}

    def _file(self, name):
        return self.files.setdefault(name, {"places": {}, "texts": {}, "whole": {}})

    def add(self, item):
        source = item["source"]
        keys = list(source) if isinstance(source, dict) else []
        texts = [source[key] for key in keys]
        fate = _fate(item, self.complete)
        kept = {
            row["line"]: (UNKEPT, clean_message(row.get("reason"), limit=400))
            for row in item.get("keptLines") or []
        }
        fates = [kept.get(key, fate) for key in keys]
        if item["file"] == NAMES_FILE:
            for text, mine in zip(texts, fates):
                if isinstance(text, str):
                    self.names[text] = mine
            return
        placed = item.get("lines") or {}
        for name in file_lines(item):
            if name is None:
                continue
            asks = placed.get(name)
            if not asks or any(len(ask) != len(keys) for ask in asks):
                # The request names no line of this file.
                identity = digest(item.get("keys") or texts)
                self._file(name)["whole"][identity] = fate or next(
                    (mine for mine in kept.values()), None
                )
                continue
            for ask in asks:
                for place, text, mine in zip(ask, texts, fates):
                    if place is OTHER:
                        continue
                    if place is None:
                        if isinstance(text, str):
                            self._file(name)["texts"][text] = mine
                    else:
                        self._file(name)["places"][place] = mine

    def record(self):
        """{"names": {text: [kind, detail]}, "files": {name: {"places":
        {place: [kind, detail]}, "texts": {text: ...}, "whole": [[kind,
        detail], ...]}}}, holding only what the run left."""

        def left(found):
            return {key: list(mine) for key, mine in found.items() if mine}

        files = {}
        for name, held in self.files.items():
            part = {
                "places": left(held["places"]),
                "texts": left(held["texts"]),
                "whole": [
                    list(mine)
                    for mine in dict.fromkeys(
                        mine for mine in held["whole"].values() if mine
                    )
                ],
            }
            if any(part.values()):
                files[name] = part
        return {"names": left(self.names), "files": files}


def of(record, name):
    """What a record holds of the file *name*: its own lines' reasons by
    place and by text, the names pass's by text, and the reasons known only
    of the file, each a left_reason Reason."""
    part = record["files"].get(name) or {}

    def reasons(found, whole=False):
        return {key: Reason(kind, detail, whole) for key, (kind, detail) in found}

    return {
        "places": reasons((part.get("places") or {}).items()),
        "texts": reasons((part.get("texts") or {}).items()),
        "names": reasons(record["names"].items()),
        "whole": [Reason(kind, detail, True) for kind, detail in part.get("whole", [])],
    }


def live(root, job, name):
    """of() for a Live run's file, from the file's requests and the names
    pass's in its ledger."""
    from .request_scope import requests

    notes = Notes(job)
    for filename in (NAMES_FILE, name):
        rows = ledger_records(root, filename)
        if not rows:
            continue
        for row, item in zip(rows, requests(root, job, {}, rows), strict=True):
            notes.add({**item, "refused": bool(row.get("provider_refusal"))})
    return of(notes.record(), name)


def signature(stamp, job):
    """What a kept record was built from: the run's evidence as a poll
    stamps it (observations.process_stamp) without the run's folder itself,
    which gains the record, and the fields of its job that change a
    request's state (observations.RunObservations.view)."""
    from .batch_continuation import APPROVAL

    return digest(
        [
            VERSION,
            [list(row) for row in stamp[1:]],
            job.get("mode"),
            job.get("status"),
            bool(job.get("dazedtl_submission_intent")),
            digest(job.get(APPROVAL)),
        ]
    )


def _path(root):
    folder = Path(root) / FOLDER
    if folder.is_symlink() or (folder / NAME).is_symlink():
        raise ValueError("Saved process evidence cannot follow symbolic links.")
    return folder / NAME


def ready(root):
    """Whether the run has the folder its record is kept in. A run started
    before the record has none, and a poll keeps no record of it: making the
    folder changes the run folder a poll stamps, which would have the next
    poll read the whole run again. Lines makes it when it opens such a
    run's file."""
    return (Path(root) / FOLDER).is_dir()


def keep(root, built, record):
    """Keeps a Batch's *record*, built from the evidence *built* names
    (signature), unless that is what is kept."""
    path = _path(root)
    if kept(root) == built:
        return
    path.parent.mkdir(exist_ok=True)
    rows = [(None, None, text, *mine) for text, mine in record["names"].items()]
    for name, part in record["files"].items():
        rows += [(name, place, None, *mine) for place, mine in part["places"].items()]
        rows += [(name, None, text, *mine) for text, mine in part["texts"].items()]
        rows += [(name, None, None, *mine) for mine in part["whole"]]
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS built(signature TEXT)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS lines"
            "(file TEXT, place TEXT, text TEXT, kind TEXT, detail TEXT)"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS by_file ON lines(file)")
        connection.execute("DELETE FROM built")
        connection.execute("DELETE FROM lines")
        connection.executemany("INSERT INTO lines VALUES (?,?,?,?,?)", rows)
        connection.execute("INSERT INTO built VALUES (?)", (built,))


def kept(root):
    """The signature of the record kept for the run, or None."""
    path = _path(root)
    if not path.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        ) as connection:
            row = connection.execute("SELECT signature FROM built").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def read(root, built, name):
    """of() for a file of a Batch from its kept record, or None unless the
    record was built from the evidence *built* names (signature)."""
    path = _path(root)
    if built is None or kept(root) != built:
        return None
    record: dict = {
        "names": {},
        "files": {name: {"places": {}, "texts": {}, "whole": []}},
    }
    part = record["files"][name]
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        ) as connection:
            if connection.execute("SELECT signature FROM built").fetchone() != (built,):
                return None
            for file, place, text, kind, detail in connection.execute(
                "SELECT file,place,text,kind,detail FROM lines "
                "WHERE file=? OR file IS NULL",
                (name,),
            ):
                if file is None:
                    record["names"][text] = [kind, detail]
                elif place is not None:
                    part["places"][place] = [kind, detail]
                elif text is not None:
                    part["texts"][text] = [kind, detail]
                else:
                    part["whole"].append([kind, detail])
    except sqlite3.Error:
        return None
    return of(record, name)
