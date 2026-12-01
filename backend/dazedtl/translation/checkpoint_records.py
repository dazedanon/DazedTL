"""What a project's records of applied work do when a checkpoint is undone
or gone back past: they follow the game's files.

Each feature's apply names, in its record, the checkpoint its write made.
Undoing a checkpoint, or going back past it, hands the checkpoints taken
out, newest first, to each feature, which takes out what it applied there
as made by the new checkpoint: text batches' receipts, which History, Text
QA and `applied-outputs.json` read ([publication](publication.py)), Plugin
files' applications ([plugins](../plugins/service.py)), and an Assistant-led
report's phases, whose checkpoints reopen their phase and every one after it
([progress_report](progress_report.py)). A restore is
a record too, so taking one out brings back what it restored. Images reads
whether an image is applied from its file, which it checks again once the
game's checkpoints move ([images](../images/service.py)). A Guided
project's Line widths are the game's settings: a restore that changes the
widths the game uses leaves them in the project's folder, which Guided takes
on its next look ([guided](guided.py)). Records from before applies named
their checkpoint stay as they are.

History's Undo, Plugin files' Recovery and the Checkpoints tab all undo
through `undo` or `go_back` here, so their records follow the same way;
Start over, which takes out every checkpoint, calls `follow` itself.

Correcting the label a game's version was recorded under gives every commit
after it a new id (`relabel`, the engine's
[relabel](../engine/util/version_update/relabel.py)), so every record that
names one follows by one rule, whichever feature wrote it (`_renamed`): in
the project's JSON records, a string that is exactly a rewritten commit's id
becomes the new id, and a field that holds the game's version label
(`LABEL_FIELDS`) the new label. Only those bytes change, so a record named by
its digest still names the same work. A record is one of the project's files
in the workspace, a delivery's sidecar, a text batch's receipt, the saved
result of a game update's or a checkpoint's operation, which the Checkpoints
tab compares with the game's Git, to tell a finished update from one to
review again and to show an undo's outcome beside its checkpoint, or a file
of DazedTL's own in the game's folder that Git does not track. Left as they
are: the game's tracked files, since no tree may change; the folders of the
game's `.dazedtl` that hold the assistant's work or copies of game files
(`_NOT_RECORDS`); every other saved run, whose result says what it made
then, and every run's plan, frozen under its digest; and a delivery's ZIP
and its name, which a rename would make read as changed.
"""

import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from dazedtl import system
from dazedtl.compatibility import checkpoint_history
from dazedtl.storage import write_json
from dazedtl.system import unlink
from dazedtl.translation.files import read_json

# The Line widths a restore gave the game, for its Guided project to take.
RESTORED_WIDTHS = "restored-line-widths.json"


@dataclass(frozen=True)
class Records:
    """Where one project's records of applied work are kept."""

    root: Path
    workspace: Path | None = None
    project_id: str | None = None
    # The Guided project's folder of text publications, when it has one,
    # which also keeps a VX Ace game's packing receipt.
    publications: Path | None = None
    # The translation engine, which republishes an Assistant-led report; an
    # undo of one feature's own checkpoint, never a phase's, passes none.
    engine: Any = None


def undoes(record):
    """Whether a record of applied work restores through Git: by undoing
    the checkpoint its write made, or, when the write made none because it
    stopped or failed after writing, by putting its files back as the
    checkpoint it started from had them. One from before records named them
    restores from the copies it saved; one restored since still reads as
    undone through Git."""
    return bool(record.get("commit") or record.get("parent"))


def publications(backend, project):
    """The folder of a project's text publications, or None without a
    Guided project."""
    native = project.get("backend_id")
    return Path(backend.workflows.root) / native if native else None


def _widths(root):
    """The Line widths the game uses, or None when its settings can't be
    read."""
    from util.game_settings import game_wrap_widths

    try:
        return game_wrap_widths(root)
    except OSError, ValueError:
        return None


def follow(records, undone, commit, widths=None):
    """Takes out what each feature applied in the checkpoints `undone`,
    newest first, as made by checkpoint `commit`; `widths` are the Line
    widths the game used before."""
    from dazedtl.plugins.service import follow as plugins

    from . import progress_report, publication

    if records.publications is not None and records.publications.is_dir():
        publication.follow(records.publications, records.root, undone, commit)
        restored = _widths(records.root)
        if restored is not None and restored != widths:
            write_json(
                records.publications / RESTORED_WIDTHS,
                {"version": 1, "widths": restored},
            )
    if records.workspace is not None and records.project_id:
        plugins(records.workspace, records.project_id, records.root, undone, commit)
        if records.engine is not None:
            progress_report.follow(
                records.workspace,
                records.project_id,
                records.engine,
                records.root,
                undone,
            )


def restored_widths(folder):
    """The Line widths a restore gave the game of the Guided project in
    `folder`, which it takes once, or None."""
    path = Path(folder) / RESTORED_WIDTHS
    try:
        saved = read_json(path) if path.is_file() else {}
    except OSError, ValueError:
        saved = {}
    widths = saved.get("widths") if saved.get("version") == 1 else None
    return widths if isinstance(widths, dict) else None


def took_widths(folder):
    """The Guided project in `folder` took the restored Line widths."""
    unlink(Path(folder) / RESTORED_WIDTHS, missing_ok=True)


# The records' fields that hold the game's version label, wherever they sit,
# and the one whose name alone would not say so.
LABEL_FIELDS = ("game_version", "original_version", "translation_version")
_LABELLED = (
    rb'("(?:' + "|".join(LABEL_FIELDS).encode() + rb')"\s*:\s*)',
    rb'("version_update"\s*:\s*\{[^{}]*?"version"\s*:\s*)',
)
# A game update's operations call the version they staged, compared or
# applied `version` in their saved results.
_UPDATE_LABELLED = (*_LABELLED, rb'("version"\s*:\s*)')
# A JSON string that is an object id and nothing else.
_ID = re.compile(rb'(?<!\\)"([0-9a-f]{40}|[0-9a-f]{64})"')


def _not_records():
    """The folders of a game's `.dazedtl` that hold no record of DazedTL's:
    the assistant's work, backups from before original files were kept in
    Git, and what Start over set aside, the last two copies of game files."""
    from dazedtl.foreign_work import ARCHIVE

    from .project import WORK

    return {WORK, ".dazedtl/backups", ARCHIVE}


def _compared_results(records) -> Iterator[tuple[Path, tuple[bytes, ...]]]:
    """The saved results of the project's operations that the Checkpoints tab
    compares with the game's Git, each with its label fields: a game
    update's (versionState.ts `versionSession`), and a go back's, an undo's
    or a saved checkpoint's, whose outcome shows beside the checkpoint it
    made (checkpoints.ts `reportsBeside`)."""
    for path in sorted((records.workspace / "translation/runs").glob("*/job.json")):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            job = json.loads(system.read_bytes(path))
        except OSError, ValueError:
            continue
        action = job.get("action") if isinstance(job, dict) else None
        if (
            isinstance(action, str)
            and job.get("project_id") == records.project_id
            and job.get("kind") == "operation"
        ):
            if action == "stage_update" or action.startswith("version_"):
                yield path, _UPDATE_LABELLED
            elif action.startswith("checkpoint"):
                yield path, _LABELLED


def _record_files(records) -> Iterator[tuple[Path, tuple[bytes, ...]]]:
    """Each JSON record of the project that can name a checkpoint or the
    game's version label (the module's account says which are left out),
    with the fields that hold the label there."""
    for path in _own_records(records):
        yield path, _LABELLED
    if records.workspace is not None and records.project_id:
        yield from _compared_results(records)


def _own_records(records) -> Iterator[Path]:
    left_out = _not_records()
    if records.workspace is not None and records.project_id:
        for folder in ("translation/projects", "deliveries"):
            yield from sorted(
                (records.workspace / folder / records.project_id).glob("*.json")
            )
    if records.publications is not None and records.publications.is_dir():
        yield from sorted(records.publications.glob("*.json"))
        yield from sorted(records.publications.rglob("receipt.json"))
    own = records.root / ".dazedtl"
    if not own.is_dir():
        return
    listed = checkpoint_history._git(
        records.root, "ls-files", "-z", "--", ".dazedtl", check=False
    )
    tracked = set(listed.stdout.split("\0")) if not listed.returncode else None
    if tracked is None:
        return
    for current, folders, names in os.walk(own):
        here = Path(current)
        folders[:] = sorted(
            name
            for name in folders
            if not (here / name).is_symlink()
            and (here / name).relative_to(records.root).as_posix() not in left_out
        )
        for name in sorted(names):
            path = here / name
            if (
                name.endswith(".json")
                and not path.is_symlink()
                and path.relative_to(records.root).as_posix() not in tracked
            ):
                yield path


def _renamed(records, commits: Mapping[str, str], labels: tuple[str, str]) -> None:
    """Brings the project's records in step with a relabel: each commit of
    `commits` named by its new id, and the label `labels[0]` as `labels[1]`.
    Called again with the same, it changes nothing; with both reversed, it
    puts the records back."""

    def moved(found):
        new = commits.get(found.group(1).decode())
        return b'"' + new.encode() + b'"' if new else found.group(0)

    # A label as each JSON writer spells it, with and without escapes.
    spellings = {
        json.dumps(labels[0], ensure_ascii=plain).encode(): json.dumps(
            labels[1], ensure_ascii=plain
        ).encode()
        for plain in (True, False)
    }
    for path, fields in _record_files(records):
        try:
            raw = system.read_bytes(path)
        except FileNotFoundError:
            continue
        updated = _ID.sub(moved, raw)
        for old, new in spellings.items():
            for field in fields:
                updated = re.sub(
                    field + re.escape(old) + rb"(?=\s*[,}\]])",
                    lambda found, new=new: found.group(1) + new,
                    updated,
                )
        if updated != raw:
            system.write_bytes(path, updated)


def relabel(records, version):
    """Records the game's current version under the label `version`, as the
    engine's `relabel_version` does, and the project's records follow, all
    or nothing."""
    from util.version_update.relabel import relabel_version

    return relabel_version(records.root, version, partial(_renamed, records))


def unsettled(root):
    """Whether a relabel of the game at `root` is under way or ended midway,
    from one look for a file."""
    from util.version_update.relabel import relabel_pending

    return relabel_pending(root)


def settle(records):
    """Finishes or undoes a relabel of the game whose process ended midway,
    with the project's records; None when there is none to settle."""
    from util.version_update.relabel import settle_relabel

    return settle_relabel(records.root, partial(_renamed, records))


def undo(records, commit, **options):
    """Undoes one checkpoint, as `checkpoint_history.undo` does, and the
    records follow."""
    widths = _widths(records.root)
    result = checkpoint_history.undo(
        records.root, commit, folder=records.publications, **options
    )
    follow(records, result["undone"], result["commit"], widths)
    return result


def go_back(records, commit, **options):
    """Goes back to a checkpoint, as `checkpoint_history.go_back` does, and
    the records of every checkpoint after it follow."""
    widths = _widths(records.root)
    result = checkpoint_history.go_back(
        records.root, commit, folder=records.publications, **options
    )
    follow(records, result["undone"], result["commit"], widths)
    return result
