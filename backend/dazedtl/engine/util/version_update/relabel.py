"""Correcting the label a game's current version was recorded under.

A version's label is written into commits: the `DazedTL-Version` trailer and
the subject of the setup or update commit on `original`, of its copy on the
translation branch, and of the record of the original files under
`refs/dazedtl/originals`. Correcting it therefore rewrites history. The
commits of the current version that carry the old label are reworded, and
every commit after them is rebuilt with its new parents; a trailer naming a
rewritten commit, as a go back names its target and an update the record it
was made from, names the new one. Nothing else of a commit changes: its tree,
author, committer and both dates stay, so do the order and the commits of
earlier versions, and no file of the game is read or written. A signature on
a rebuilt commit is dropped, since it signed the commit as it was.

Saved records outside Git name commits too, so the operation takes the
caller's `follow`, which brings them in step when given a mapping of old
commit to new and the old and new label, and puts them back when given the
reverse. One journal, beside game updates' records in the Git folder, holds
both tips of every ref and the whole mapping before anything is written;
the records follow first and the refs move last, the translation branch
last of all. A failure puts everything back before it is raised. A process
ended midway is settled by `settle_relabel` from the journal alone: finished
once the translation branch has moved, else undone. Once done the journal
becomes the game's record of its last relabel, with where the history as it
was is kept: private refs under `refs/dazedtl/relabelled/`, which no branch
push sends and nothing deletes but the user.

It never fetches or pushes. A remote-tracking branch still at a rewritten
commit is named in the result, since the published branch then needs a
force-push, which stays the user's decision.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from util import system

from .git_workflow import (
    _PRIVATE_REFS,
    ORIGINAL_BRANCH,
    VERSION_TRAILER,
    UserFacingGitError,
    _asset_state_path,
    _reject_original_checked_out_elsewhere,
    _run_git,
    _validate_version,
    _write_json_atomic,
    read_objects,
    read_repository,
)

# Brings the saved records outside Git in step: called with old commit to
# new and (old label, new label), and with both reversed to put them back,
# so it changes nothing when called again with what it was last given.
Follow = Callable[[Mapping[str, str], tuple[str, str]], None]

ORIGINALS_REF = _PRIVATE_REFS + "originals"
KEPT_REFS = _PRIVATE_REFS + "relabelled/"
_FORMAT = 1
# The journal of a relabel under way, and the record of the last one done.
_JOURNAL, _RECORD = "relabel", "relabelled"
_VERSION = re.compile(
    rf"^({re.escape(VERSION_TRAILER)}:[ \t]*)(\S(?:.*?\S)?)([ \t\r]*)$", re.MULTILINE
)
# A trailer whose whole value is an object id, as a go back's target is.
_NAMED = re.compile(r"^([A-Za-z0-9-]+:[ \t]*)([0-9a-f]{40}|[0-9a-f]{64})([ \t\r]*)$", re.MULTILINE)
_SIGNATURES = ("gpgsig", "gpgsig-sha256")


def _journal(game: Path) -> Path | None:
    """Where a relabel of the game under way keeps its journal, without a
    Git process for a game folder that is its own repository; None outside
    one. It sits with game updates' records, whose files every cached read
    of the repository is signed by (git_status_cache), so each sees a
    relabel."""
    git = game / ".git"
    if git.is_dir():
        # As `_asset_state_path` names it for a game at its repository's top.
        key = hashlib.sha256(b"").hexdigest()[:16]
        return git.resolve() / "dazedtl" / "version-update" / f"{key}-{_JOURNAL}.json"
    if git.is_file():
        try:
            return _asset_state_path(game, "", _JOURNAL)
        except RuntimeError:
            return None
    return None


def _read_record(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) and document.get("format") == _FORMAT else None


def _held(game: Path):
    """The lock one relabel or settle of the game holds, or None while
    another does."""
    from dazedtl.storage import hold

    return hold(_asset_state_path(game, "", _JOURNAL).parent.parent / "relabel.lock")


def _label(message: str) -> str | None:
    found = _VERSION.search(message)
    return found.group(2) if found else None


def _reworded(message: str, old: str, new: str) -> str:
    """`message` with the label `old` as `new`, in its version trailer and
    where its subject names it."""
    subject, separator, rest = message.partition("\n")
    named = list(re.finditer(rf"(?<![\w.+-]){re.escape(old)}(?![\w.+-])", subject))
    if named:
        last = named[-1]
        subject = subject[: last.start()] + new + subject[last.end() :]
    rest = _VERSION.sub(
        lambda found: (
            found.group(1) + new + found.group(3) if found.group(2) == old else found.group(0)
        ),
        rest,
    )
    return subject + separator + rest


class _Commit:
    """One commit as Git stores it: its header lines and its message."""

    def __init__(self, raw: bytes):
        head, _, message = raw.partition(b"\n\n")
        self.headers = head.split(b"\n")
        self.message = message.decode("utf-8", "surrogateescape")
        self.parents = [
            line.removeprefix(b"parent ").decode() for line in self.headers if line.startswith(b"parent ")
        ]

    def rebuilt(self, parents: list[str], message: str) -> bytes:
        """The commit with `parents` and `message`, and no signature."""
        headers, signed, placed = [], False, False
        for line in self.headers:
            if line.startswith(b" ") and signed:
                continue
            signed = line.split(b" ", 1)[0].decode("ascii", "replace") in _SIGNATURES
            if signed:
                continue
            if line.startswith(b"parent "):
                continue
            headers.append(line)
            if line.startswith(b"tree ") and not placed:
                headers.extend(b"parent " + parent.encode() for parent in parents)
                placed = True
        return b"\n".join(headers) + b"\n\n" + message.encode("utf-8", "surrogateescape")


def _first_parents(commits: Mapping[str, _Commit], tip: str | None) -> list[str]:
    chain = []
    while tip and tip in commits:
        chain.append(tip)
        tip = commits[tip].parents[0] if commits[tip].parents else None
    return chain


def _history(repo: Path, tips: list[str]) -> tuple[list[str], dict[str, _Commit]]:
    """Every commit `tips` reach, parents before children, and each as Git
    stores it."""
    order = _run_git(repo, "rev-list", "--topo-order", "--reverse", *tips, "--").stdout.split()
    read = read_objects(repo, order)
    if len(read) != len(order):
        raise UserFacingGitError("Git could not read every commit of the game's history.")
    return order, {name: _Commit(read[name][2]) for name in order}


def _plan(repo: Path, refs: dict[str, str], old: str, new: str) -> tuple[dict[str, str], dict[str, bytes]]:
    """Old commit to new for every commit the relabel rewrites, and the new
    commits as Git stores them. `refs` are the three refs' tips by ref, the
    record of the original files first."""
    branches = [ref for ref in refs if ref != ORIGINALS_REF]
    reword: set[str] = set()
    others: set[str] = set()
    listed, commits = _history(repo, list(refs.values()))
    # An update's commit names the record it was made from, and no record
    # names a branch's commit, so the records' commits are rebuilt first.
    records: set[str] = set()
    reached = [refs[ORIGINALS_REF]] if ORIGINALS_REF in refs else []
    while reached:
        name = reached.pop()
        if name not in records:
            records.add(name)
            reached.extend(commits[name].parents)
    order = [name for name in listed if name in records] + [name for name in listed if name not in records]
    for ref in branches:
        current = True
        for name in _first_parents(commits, refs[ref]):
            label = _label(commits[name].message)
            current = current and label in (None, old)
            if current and label == old:
                reword.add(name)
            elif label is not None and not current:
                others.add(label)
    if new in others:
        raise UserFacingGitError(
            f"{new} is already the label of another version this game recorded. Give the "
            "current version a label of its own, or bring a new release in as a game update."
        )
    # The records of the current version are the newest ones under its
    # label, back to the first record of an earlier version.
    for name in _first_parents(commits, refs.get(ORIGINALS_REF)):
        label = _label(commits[name].message)
        if label == old:
            reword.add(name)
        elif label in others:
            break
    moved: dict[str, str] = {}
    made: dict[str, bytes] = {}
    algorithm = "sha256" if len(next(iter(refs.values()))) == 64 else "sha1"
    for name in order:
        commit = commits[name]
        parents = [moved.get(parent, parent) for parent in commit.parents]
        message = _reworded(commit.message, old, new) if name in reword else commit.message
        message = _NAMED.sub(
            lambda found: found.group(1) + moved.get(found.group(2), found.group(2)) + found.group(3),
            message,
        )
        if parents == commit.parents and message == commit.message:
            continue
        raw = commit.rebuilt(parents, message)
        identity = hashlib.new(algorithm, b"commit %d\0" % len(raw) + raw).hexdigest()
        moved[name] = identity
        made[identity] = raw
    return moved, made


def _write_commits(repo: Path, made: Mapping[str, bytes]) -> None:
    """Stores the new commits, which no ref names yet, from one Git call."""
    if not made:
        return
    with system.staging_folder(Path(tempfile.gettempdir()), "dazedtl-relabel-") as folder:
        names = list(made)
        for index, name in enumerate(names):
            Path(folder, str(index)).write_bytes(made[name])
        written = _run_git(
            repo,
            "hash-object",
            "-t",
            "commit",
            "-w",
            "--stdin-paths",
            input_text="".join(f"{Path(folder, str(index))}\n" for index in range(len(names))),
        ).stdout.split()
    if written != names:
        raise UserFacingGitError("Git stored the reworded commits under other ids; nothing was changed.")


def _shape(repo: Path, tips: list[str]) -> list[str]:
    """What must stay of the history `tips` reach: each commit's tree,
    people, dates and number of parents, in order."""
    listed = _run_git(
        repo,
        "log",
        "--topo-order",
        "--date=raw",
        "--format=%T%x00%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd%x00%p",
        *tips,
        "--",
    ).stdout.splitlines()
    # The parents' own ids change; how many there are does not.
    return [line.rpartition("\x00")[0] + "\x00" + str(len(line.rpartition("\x00")[2].split())) for line in listed]


def _refs(repo: Path) -> dict[str, tuple[str, str]]:
    """Every ref of the repository with the object it names and, for a
    symbolic one, the ref it stands for, from one Git call."""
    listed = _run_git(repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)").stdout
    return {
        name: (commit, symbolic)
        for name, commit, symbolic in (line.split("\x00") for line in listed.splitlines() if line.count("\x00") == 2)
    }


def _update_refs(repo: Path, note: str, lines: list[str]) -> None:
    """Git's `update-ref --stdin` commands `lines` in one call: all of them
    or, when Git refuses one, none. A Git ended midway can leave some refs
    moved, which the journal settles."""
    if lines:
        _run_git(repo, "update-ref", "-m", note, "--stdin", input_text="".join(line + "\n" for line in lines))


def _own_records(repo: Path, commits: Mapping[str, str], labels: tuple[str, str]) -> None:
    """The record of the original game's assets, which names the version and
    the `original` commit it was made for."""
    path = _asset_state_path(repo, "", "official-assets")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(document, dict):
        return
    updated = dict(document)
    if updated.get("original_commit") in commits:
        updated["original_commit"] = commits[updated["original_commit"]]
    if updated.get("version") == labels[0]:
        updated["version"] = labels[1]
    if updated != document:
        _write_json_atomic(path, updated)


def _order(document: dict) -> list[str]:
    """The refs in the order they move: the translation branch last."""
    last = document["translation"]
    return [ref for ref in document["refs"] if ref != last] + [last]


def _forward(repo: Path, path: Path, document: dict, follow: Follow | None) -> None:
    """Brings the records in step and moves the refs, each step doing
    nothing where it is already done, then keeps the journal as the record
    of the relabel."""
    commits, labels = document["commits"], (document["from"], document["to"])
    _own_records(repo, commits, labels)
    if follow is not None:
        follow(commits, labels)
    current = _refs(repo)
    note = f"relabel: version {labels[0]} to {labels[1]}"
    moves = []
    for ref in _order(document):
        before, after = document["refs"][ref]
        tip = current.get(ref, ("", ""))[0]
        if tip == before and before != after:
            moves.append(f"update {ref} {after} {before}")
        elif tip != after and not _descends(repo, tip, after):
            raise UserFacingGitError(
                f"{ref} changed while its version was relabelled; nothing was changed. Try again."
            )
    # The translation branch moves last and by itself: until it has, the
    # relabel is undone, and from then on finished.
    last = [moves.pop()] if moves and moves[-1].startswith(f"update {document['translation']} ") else []
    keeps = [f"update {kept} {tip}" for kept, tip in document["kept"].items() if current.get(kept, ("", ""))[0] != tip]
    _update_refs(repo, note, keeps + moves)
    _update_refs(repo, note, last)
    _write_json_atomic(_asset_state_path(repo, "", _RECORD), document)
    system.unlink(path, missing_ok=True)


def _backward(repo: Path, path: Path, document: dict, follow: Follow | None) -> None:
    """Puts the refs and the records back as they were before the relabel."""
    commits, labels = document["commits"], (document["from"], document["to"])
    current = _refs(repo)
    moves = [
        f"update {ref} {before} {after}"
        for ref, (before, after) in ((ref, document["refs"][ref]) for ref in reversed(_order(document)))
        if before != after and current.get(ref, ("", ""))[0] == after
    ]
    # The translation branch first and by itself, as it moved last.
    first = [moves.pop(0)] if moves and moves[0].startswith(f"update {document['translation']} ") else []
    _update_refs(repo, "relabel: undone", first)
    drops = [f"delete {kept} {tip}" for kept, tip in document["kept"].items() if current.get(kept, ("", ""))[0] == tip]
    _update_refs(repo, "relabel: undone", moves + drops)
    reverse = {after: before for before, after in commits.items()}
    if follow is not None:
        follow(reverse, (labels[1], labels[0]))
    _own_records(repo, reverse, (labels[1], labels[0]))
    system.unlink(path, missing_ok=True)


def _descends(repo: Path, commit: str, ancestor: str) -> bool:
    return bool(commit) and not _run_git(
        repo, "merge-base", "--is-ancestor", ancestor, commit, check=False
    ).returncode


def relabel_pending(game_root: str | Path) -> bool:
    """Whether a relabel of the game is under way or ended midway, from one
    look for a file."""
    path = _journal(Path(game_root))
    return path is not None and path.exists()


def settle_relabel(game_root: str | Path, follow: Follow | None = None) -> str | None:
    """Settles a relabel whose process ended midway: "finished" once the
    translation branch had moved, "undone" before that, None when there is
    none to settle or another process is at it. `follow` is the one the
    relabel was given. With nothing to settle it costs one look for a
    file."""
    game = Path(game_root).expanduser().resolve()
    path = _journal(game)
    if path is None or not path.exists():
        return None
    lock = _held(game)
    if lock is None:
        return None
    with lock:
        document = _read_record(path)
        if document is None:
            # Not a journal written whole, so nothing was moved by it.
            system.unlink(path, missing_ok=True)
            return None
        branch = document["translation"]
        if _descends(game, _refs(game).get(branch, ("", ""))[0], document["refs"][branch][1]):
            _forward(game, path, document, follow)
            return "finished"
        _backward(game, path, document, follow)
        return "undone"


def _refusal(status, new: str) -> str | None:
    """Why the game's version can't be relabelled now, with what to do."""
    if not status.repo_root or not status.original_commit or not status.translation_commit:
        return "Version tracking is not set up for this game. Run operation git_setup with the game's version first."
    if status.game_prefix:
        return "The game folder is inside another Git repository. Its version can be relabelled only in a repository of its own."
    if status.asset_sync_pending:
        return "A game update is waiting to be finished. Finish it or cancel it (operation version_continue or version_abort), then relabel."
    if status.pending_operations:
        return "A Git operation is under way in the game folder. Finish or abort it, then relabel."
    if status.current_branch != status.translation_branch:
        return f"The game is not on its translation branch. Check out {status.translation_branch}, then relabel."
    if not status.worktree_clean:
        return "The game has changes no checkpoint holds. Save them with operation checkpoint, then relabel."
    if not status.original_version:
        return "No version is recorded for this game. Record one with operation git_setup."
    if status.translation_version != status.original_version:
        return (
            f"The translation is at version {status.translation_version or 'none'} and the original game at "
            f"{status.original_version}. Finish the game update first, then relabel."
        )
    return None


def relabel_version(game_root: str | Path, version: str, follow: Follow | None = None) -> dict:
    """Records the game's current version under the label `version` instead
    of the one it has, in every commit that carries it and every saved
    record `follow` brings in step, all or nothing. Relabelling to the label
    the version already has changes nothing. Returns what it did: the labels,
    how many commits it rewrote, where the history as it was is kept, and the
    published branches that now need a force-push."""
    game = Path(game_root).expanduser().resolve()
    new = _validate_version(version)
    settle_relabel(game, follow)
    status, _checkout = read_repository(game)
    refusal = _refusal(status, new)
    if refusal:
        raise UserFacingGitError(refusal)
    repo, old = status.repo_root, status.original_version
    try:
        _reject_original_checked_out_elsewhere(repo)
    except RuntimeError as exc:
        raise UserFacingGitError(str(exc) + " Then relabel.") from exc
    if new == old:
        return _result(old, new, {}, {}, ())
    lock = _held(repo)
    if lock is None:
        raise UserFacingGitError("This game's version is being relabelled already. Wait for it to finish.")
    with lock:
        branch = "refs/heads/" + status.translation_branch
        listed = _refs(repo)
        refs = {
            ref: tip
            for ref, tip in (
                (ORIGINALS_REF, listed.get(ORIGINALS_REF, ("", ""))[0]),
                ("refs/heads/" + ORIGINAL_BRANCH, status.original_commit),
                (branch, status.translation_commit),
            )
            if tip
        }
        commits, made = _plan(repo, refs, old, new)
        moving = {ref: [tip, commits.get(tip, tip)] for ref, tip in refs.items()}
        if any(before == after for ref, (before, after) in moving.items() if ref != ORIGINALS_REF):
            raise UserFacingGitError(
                f"The label {old} is not recorded in this game's commits, so it can't be relabelled. "
                "Record the version with operation git_setup."
            )
        _write_commits(repo, made)
        if _shape(repo, [before for before, _after in moving.values()]) != _shape(
            repo, [after for _before, after in moving.values()]
        ):
            raise UserFacingGitError(
                "The reworded history would differ in more than its labels; nothing was changed."
            )
        path = _asset_state_path(repo, "", _JOURNAL)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        folder, count = KEPT_REFS + stamp, 1
        while any(name.startswith(folder + "/") for name in listed):
            count += 1
            folder = f"{KEPT_REFS}{stamp}-{count}"
        names = {ORIGINALS_REF: "originals", branch: "translation"}
        document = {
            "format": _FORMAT,
            "from": old,
            "to": new,
            "at": datetime.now(UTC).isoformat(),
            "translation": branch,
            "refs": moving,
            "kept": {
                f"{folder}/{names.get(ref, ORIGINAL_BRANCH)}": before
                for ref, (before, after) in moving.items()
                if before != after
            },
            "commits": commits,
            "published": _published(listed, commits),
        }
        _write_json_atomic(path, document)
        try:
            _forward(repo, path, document, follow)
        except Exception:
            # Once the translation branch has moved the relabel stands, and
            # the next settle finishes what is left; a process ended here is
            # settled from the journal too.
            if not _descends(repo, _refs(repo).get(branch, ("", ""))[0], moving[branch][1]):
                _backward(repo, path, document, follow)
            raise
    return _result(old, new, commits, document["kept"], document["published"])


def _published(listed: Mapping[str, tuple[str, str]], commits: Mapping[str, str]) -> list[str]:
    """The remote-tracking branches among the repository's refs `listed`
    (`_refs`) still at a commit the relabel rewrote."""
    remotes = "refs/remotes/"
    return sorted(
        name.removeprefix(remotes)
        for name, (commit, symbolic) in listed.items()
        if name.startswith(remotes) and commit in commits and not symbolic
    )


def _result(old: str, new: str, commits: Mapping[str, str], kept: Mapping[str, str], published) -> dict:
    changed = bool(commits)
    message = (
        f"The game's version is now recorded as {new} instead of {old}."
        if changed
        else f"The game's version is already recorded as {new}; nothing was changed."
    )
    if published:
        message += (
            f" The published {'branch' if len(published) == 1 else 'branches'} {', '.join(published)} "
            "still hold the commits as they were and now differ from the game's: publishing "
            "the new label needs a force-push of each, which DazedTL never does. Ask the user first."
        )
    if kept:
        message += (
            f" The history as it was stays under {sorted(kept)[0].rpartition('/')[0]}/ in the game's Git, "
            "which no push sends; delete those refs once nobody needs it."
        )
    return {
        "changed": changed,
        "previous": old,
        "version": new,
        "commits": len(commits),
        "kept": sorted(kept),
        "force_push": list(published),
        "message": message,
    }
