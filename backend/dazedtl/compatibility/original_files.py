"""The original game's files, kept in the game's own Git repository.

The `original` branch holds only the files a patch can change, and it is
published with the translation, so the whole game as DazedTL found it is
kept under a private ref instead, `refs/dazedtl/originals`, which no branch
push sends. Each of its commits holds every file of a game folder but `.git`
and `.dazedtl`, in native bytes, and says which kind of record it is in a
`DazedTL-Original` trailer:

- `found`: the game before DazedTL first changes it. The game-write gateway
  records it before the first write to a game whose Git is not set up, so
  even the Git repository may start with it.
- `prepared`: the game as its Git baseline is made, after preparation, and
  the prepared release a game update brings in, with its version.
- `update`: a new official release as the user chose it, before it is laid
  out as the game.

A game update records its prepared release before it moves the `original`
branch, so that record says `DazedTL-Read: when-named`: it is the game's
original only once the update's commit on that branch names it in a
`DazedTL-Prepared` trailer. An update cancelled, failed or stopped before it
moved the branch leaves the record read as it was, even for a release given
the current version's label (`prepared_record`).

Nothing is ever removed from the ref, so a game's records keep every version
DazedTL saw; identical files are one Git object. The game as DazedTL found
and set it up is kept whole, so every file a translation changes keeps its
original bytes. A game update's records, its `update` and its named
`prepared` record, keep only the fingerprint of a big file no translation
can change whose bytes Git lacks (`_lean`): its name, size and Git ID, in
the record's list at `FINGERPRINTS`, since a Git tree can't name a missing
object. Readers take such a file from a copy at hand whose bytes match,
the game's own or the release's (`copies`), and refuse when none does
(`Unkept`). Saved backups from before these records stay readable through
[originals](../translation/originals.py), which picks the record each
reader needs.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from dazedtl import system
from dazedtl.storage import exclusive, hold

from .checkpoint_commits import _git

REF = "refs/dazedtl/originals"
# Where the original files `copies` kept outside any record stay reachable:
# a commit whose tree names each blob by its ID.
KEPT = "refs/dazedtl/kept"
KIND_TRAILER = "DazedTL-Original"
VERSION_TRAILER = "DazedTL-Version"
# A record that counts only once an `original` commit names it.
READ_TRAILER, WHEN_NAMED = "DazedTL-Read", "when-named"
FOUND, PREPARED, UPDATE = "found", "prepared", "update"
_SUBJECTS = {
    FOUND: "Original game files as DazedTL found them",
    PREPARED: "Original game files as prepared",
    UPDATE: "Official release files",
}
# Files hashed by one Git process, so progress and a stop come between them.
_CHUNK = 2000
# Git processes hashing at once: zlib on one core takes nearly all of a
# record's time, and a few at a time keep a disk busy without thrashing it.
_HASHERS = min(4, os.cpu_count() or 1)
# Files already compressed, such as images, audio and archives, which zlib
# can't shrink, so Git keeps them as they are, three times faster.
_COMPRESSED = frozenset(
    [
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".ogg",
        ".m4a",
        ".mp3",
        ".mp4",
        ".webm",
        ".ogv",
        ".woff2",
        ".rpgmvp",
        ".rpgmvo",
        ".rpgmvm",
        ".png_",
        ".ogg_",
        ".m4a_",
        ".zip",
        ".7z",
        ".rar",
        ".gz",
        ".rgssad",
        ".rgss2a",
        ".rgss3a",
    ]
)
# Blobs at least this large are written by a Git process of their own rather
# than read into memory with others.
_LARGE = 32 * 1024 * 1024
# A game update's records keep only the fingerprint of audio and video, and
# of any other file this large but images, fonts, executables and the files
# and archives games keep text in, such as those the Assistant-led tools
# repack, when no translation can change it and Git lacks its bytes: a
# game's updates once grew its Git by gigabytes each, from voice and movie
# archives no translation touches.
_FINGERPRINT_SIZE = 16 * 1024 * 1024
_MEDIA = frozenset(
    [
        ".ogg",
        ".m4a",
        ".mp3",
        ".wav",
        ".wma",
        ".flac",
        ".opus",
        ".mid",
        ".midi",
        ".mp4",
        ".webm",
        ".ogv",
        ".avi",
        ".wmv",
        ".mpg",
        ".mpeg",
        ".mkv",
        ".mov",
        ".rpgmvo",
        ".rpgmvm",
        ".ogg_",
        ".m4a_",
    ]
)
_WHOLE = frozenset(
    [
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tga",
        ".dds",
        ".ico",
        ".png_",
        ".rpgmvp",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".json",
        ".js",
        ".txt",
        ".csv",
        ".xml",
        ".ini",
        ".html",
        ".css",
        ".ks",
        ".tjs",
        ".rb",
        ".rpy",
        ".rpyc",
        ".lua",
        ".dat",
        ".rvdata2",
        ".rvdata",
        ".rxdata",
        ".rgss3a",
        ".rgss2a",
        ".rgssad",
        ".wolf",
        ".pak",
        ".assets",
        ".bundle",
        ".xp3",
        ".ypf",
        ".rpa",
        ".pck",
        ".asar",
        ".win",
        ".ucas",
        ".utoc",
        ".dxa",
        ".pfs",
        ".ybn",
        ".exe",
        ".dll",
    ]
)
# Where a record lists the files it keeps only the fingerprint of, as
# `ls-tree -l` lists the rest. No reader takes it for a game file (`held`).
FINGERPRINTS = ".dazedtl/fingerprints"


@dataclass(frozen=True)
class Record:
    commit: str
    kind: str
    version: str
    # Whether it counts only once an `original` commit names it.
    named: bool = False


def _folder(root):
    from .checkpoint_commits import _folder as checkpoints

    return checkpoints(root).parent


def _trailer(message, key):
    for line in message.splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip() == key:
            return value.strip()
    return ""


# A record never changes once made, so what was read of one is kept by its
# commit, and a game's list of records by the tip of its ref; the Checkpoints
# tab's restores keep what they read of a commit here too.
_READ: dict[tuple[str, str, str], Any] = {}


def _kept(key, read):
    if key not in _READ:
        if len(_READ) > 64:
            _READ.clear()
        _READ[key] = read()
    return _READ[key]


def _tip(root, ref=REF):
    """The commit `ref`, the records' by default, names, read from the Git
    folder without a Git process, or "" without one."""
    git = Path(root) / ".git"
    try:
        return (git / ref).read_text(encoding="utf-8").strip()
    except OSError:
        pass
    try:
        packed = (git / "packed-refs").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in packed.splitlines():
        if line.endswith(" " + ref):
            return line.split(" ", 1)[0]
    return ""


def records(root) -> list[Record]:
    """The game's records, oldest first; none without a repository."""
    root = Path(root)
    if not (root / ".git").is_dir():
        return []
    tip = _tip(root)
    if not tip:
        return []
    return list(_kept((str(root), "records", tip), lambda: _records(root)))


def _records(root):
    log = _git(root, "log", "--first-parent", "--format=%H%x1f%B%x1e", REF).stdout
    rows = []
    for entry in log.split("\x1e"):
        if "\x1f" not in entry:
            continue
        commit, message = entry.strip("\n").split("\x1f", 1)
        rows.append(
            Record(
                commit,
                _trailer(message, KIND_TRAILER),
                _trailer(message, VERSION_TRAILER),
                _trailer(message, READ_TRAILER) == WHEN_NAMED,
            )
        )
    return rows[::-1]


def found_record(root):
    """The game as DazedTL first found it, its oldest `found` record; None
    without one."""
    return next((row for row in records(root) if row.kind == FOUND), None)


def prepared_record(root, commit=None):
    """The prepared record of the game as the `original` commit `commit`, the
    branch's tip by default, holds it: the one that commit or an older one of
    its version names, as a game update's commit names the record it was made
    from. A version none of whose commits name one, set up or updated before
    records were named, reads the newest record of its version label that
    waits for no name; without the branch, the newest of any version. None
    without one."""
    from util.version_update.git_workflow import ORIGINAL_BRANCH

    rows = [row for row in records(root) if row.kind == PREPARED]
    if not rows:
        return None
    commit = commit or _tip(root, "refs/heads/" + ORIGINAL_BRANCH)
    if not commit:
        return labelled_record(root, None)
    # A commit never changes, so what its history names is kept by it.
    named, version = _kept((str(root), "named", commit), lambda: _named(root, commit))
    if named:
        return next((row for row in rows if row.commit == named), None)
    return labelled_record(root, version)


def labelled_record(root, version):
    """The newest prepared record of the version label `version`, of any
    version when None, that waits for no name: what a version none of whose
    `original` commits name a record reads, as every version did before
    records were named."""
    rows = [row for row in records(root) if row.kind == PREPARED and not row.named]
    if version is not None:
        rows = [row for row in rows if row.version == version]
    return rows[-1] if rows else None


def _named(root, commit):
    """The record the `original` commit `commit` or an older one of its
    version names, or "", and its version label."""
    from util.version_update.git_workflow import PREPARED_TRAILER

    log = _git(
        root, "log", "--first-parent", "--format=%x1e%B", commit, "--", check=False
    )
    version = None
    for message in log.stdout.split("\x1e")[1:] if not log.returncode else ():
        label = _trailer(message, VERSION_TRAILER)
        if version is None:
            version = label
        elif label != version:
            break
        if named := _trailer(message, PREPARED_TRAILER):
            return named, version
    return "", version


def revision(root):
    """What moves whenever `prepared_record` could read another record: the
    tips of the records and of the `original` branch, read without a Git
    process, for polls."""
    from util.version_update.git_workflow import ORIGINAL_BRANCH

    return _tip(root), _tip(root, "refs/heads/" + ORIGINAL_BRANCH)


def recorded(root):
    """Whether the game has its original files recorded, from one look at
    its Git folder, for polls."""
    return (Path(root) / ".git").is_dir() and bool(_tip(root))


def _relative(name):
    if any(ord(char) < 32 for char in name) or "\\" in name:
        raise ValueError(
            f"Git can't keep the file name {name!r}."
            " Rename it or move it out of the folder, then try again."
        )
    return name


def held(relative):
    """Whether a record holds the file at `relative` in the game folder:
    every file but Git's and the project's own (`is_project_file`). Records
    made before the assistant notes were the project's may hold them; no
    reader takes them from one (`_files`)."""
    from util.paths import is_project_file

    relative = PurePosixPath(str(relative).replace("\\", "/")).as_posix()
    return relative == "." or not (
        relative.partition("/")[0] == ".git" or is_project_file(relative)
    )


def has_files(folder):
    """Whether `folder` holds a file a record holds, from as much of a walk
    as finds the first, for requests."""
    for directory, names, entries in os.walk(folder):
        if Path(directory) == Path(folder):
            names[:] = [name for name in names if held(name)]
            entries = [name for name in entries if held(name)]
        if entries:
            return True
    return False


def inventory(folder, stopped=lambda: False):
    """Every file of `folder` a record holds, with what says it changed:
    size, modification time and mode."""

    def failed(error):
        raise error

    files = {}
    for directory, names, entries in os.walk(folder, onerror=failed):
        if stopped():
            raise InterruptedError("Stopped before the original files were recorded.")
        here = Path(directory)
        if here == folder:
            names[:] = [name for name in names if held(name)]
            entries = [name for name in entries if held(name)]
        for name in names + entries:
            path = here / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or (
                os.name == "nt"
                and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
            ):
                raise ValueError(
                    f"{path.relative_to(folder).as_posix()} is a symbolic link"
                    " or junction, which DazedTL can't keep as an original file."
                )
        for name in entries:
            path = here / name
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("DazedTL keeps regular files only.")
            relative = _relative(path.relative_to(folder).as_posix())
            executable = os.name != "nt" and bool(info.st_mode & stat.S_IXUSR)
            files[relative] = (info.st_size, info.st_mtime_ns, executable)
    return files


def _repository(root):
    """The game's own repository, made when the game has none; its Git
    baseline configures it later. Files are kept with `--no-filters`, so no
    setting changes their bytes. Git makes it in DazedTL's folder in the
    game, from where it becomes `.git` whole, so another process never meets
    one Git is still making; a `.git` folder without its HEAD, as a `git
    init` stopped midway leaves, is made whole again."""
    from util.paths import game_metadata_dir
    from util.version_update.git_workflow import (
        TRANSLATION_BRANCH,
        GitWorkflowError,
    )

    git = root / ".git"
    if git.is_file() or (git / "HEAD").exists():
        return
    if git.is_dir():
        try:
            _git(root, "init", "-q", "-b", TRANSLATION_BRANCH)
        except GitWorkflowError:
            # Another process makes it whole at once, and their copies of
            # Git's templates collide; a second init keeps those it finds.
            _git(root, "init", "-q", "-b", TRANSLATION_BRANCH)
        return
    with system.staging_folder(game_metadata_dir(root, create=True), "git-") as made:
        _git(made, "init", "-q", "-b", TRANSLATION_BRANCH)
        try:
            system.rename(made / ".git", git)
        except OSError:
            # Another process made it first.
            if not (git / "HEAD").exists():
                raise


def record(
    root,
    kind,
    version="",
    *,
    folder=None,
    over=None,
    named=False,
    stopped=lambda: False,
    progress=lambda _message: None,
):
    """Records every file of `folder`, the game itself by default, as the
    game's newest record of `kind`, and returns its commit; with `over`, a
    record the folder's files are laid over, as a patch is over the game, and
    with `named`, one that counts only once an `original` commit names it. A
    game update's records, of kind `update` or `named`, keep only the
    fingerprint of some files (`_lean`). A folder that changes while it is
    read records nothing."""
    from util.version_update.git_workflow import _temporary_index

    root = Path(root).resolve(strict=True)
    folder = root if folder is None else Path(folder).resolve(strict=True)
    if kind not in _SUBJECTS:
        raise ValueError("Unknown kind of original record.")
    _repository(root)
    before = inventory(folder, stopped)
    if not before:
        raise ValueError("There are no game files to record.")
    names = sorted(before)
    lean = _lean(root, before) if kind == UPDATE or named else set()
    whole = [name for name in names if name not in lean]

    def done(count):
        progress(
            f"Recorded {count:,} of {len(names):,} original file"
            f"{'' if len(names) == 1 else 's'} in Git."
        )

    found = identities(root, folder, whole, stopped, done=done, keep=True)
    fingerprints = {}
    if lean:
        hashed = identities(
            root,
            folder,
            sorted(lean),
            stopped,
            done=lambda count: done(len(whole) + count),
        )
        # Bytes an older version brought are kept already, at no cost.
        present = _in_git(root, hashed.values())
        for name, blob in hashed.items():
            if blob in present:
                found[name] = blob
            else:
                fingerprints[name] = blob
    if inventory(folder, stopped) != before:
        raise ValueError(
            "The game's files changed while DazedTL recorded them. Try again"
            " once nothing else is changing them."
        )

    def mode(name):
        return "100755" if before[name][2] else "100644"

    lines = "".join(f"{mode(name)} {found[name]}\t{name}\0" for name in sorted(found))
    # The record a patch is laid over keeps listing the files the patch
    # leaves as they were.
    listed = {
        path: row
        for path, row in (fingerprinted(root, over) if over else {}).items()
        if path not in before
    }
    listed.update(
        (name, (mode(name), blob, before[name][0]))
        for name, blob in fingerprints.items()
    )
    if over:
        # Mode 0 takes out what the record laid over held at those paths.
        lines += "".join(
            f"0 {'0' * len(over)}\t{name}\0" for name in [*fingerprints, FINGERPRINTS]
        )
    if listed:
        text = "".join(
            f"{row[0]} {row[1]} {row[2]}\t{path}\n"
            for path, row in sorted(listed.items())
        )
        manifest = _git(root, "hash-object", "-w", "--stdin", input_text=text)
        lines += f"100644 {manifest.stdout.strip()}\t{FINGERPRINTS}\0"
    index, environment = _temporary_index()
    try:
        if over:
            _git(root, "read-tree", over, env=environment)
        _git(
            root,
            "update-index",
            "--add",
            "-z",
            "--index-info",
            env=environment,
            input_text=lines,
        )
        tree = _git(root, "write-tree", env=environment).stdout.strip()
    finally:
        system.unlink(index, ignore_errors=True)
    trailers = [f"{KIND_TRAILER}: {kind}"]
    if version:
        trailers.append(f"{VERSION_TRAILER}: {version}")
    if named:
        trailers.append(f"{READ_TRAILER}: {WHEN_NAMED}")
    text = (
        _SUBJECTS[kind]
        + (f" ({version})" if version else "")
        + "\n\n"
        + "\n".join(trailers)
    )
    from util.version_update.git_workflow import _TOOL_EMAIL, _TOOL_NAME

    with exclusive(_folder(root) / "originals.lock"):
        parent = _tip(root)
        commit = _git(
            root,
            "-c",
            f"user.name={_TOOL_NAME}",
            "-c",
            f"user.email={_TOOL_EMAIL}",
            "commit-tree",
            tree,
            *(("-p", parent) if parent else ()),
            input_text=text,
        ).stdout.strip()
        _git(
            root,
            "update-ref",
            "-m",
            "originals: " + text.splitlines()[0],
            REF,
            commit,
            parent or "0" * 40,
        )
    return commit


def ensure_found(root, log=lambda _message: None, stopped=lambda: False):
    """Records the game as found unless it has a record already, as the
    [background record](original_record.py) does when DazedTL opens the game
    and the game-write gateway outside a request before writing to a game
    whose Git is not set up. Only one record of a game runs at a time; one
    that starts while another runs waits for it, then finds its record."""
    root = Path(root).resolve(strict=True)
    if recorded(root):
        return None
    _repository(root)
    lock = _folder(root) / "found.lock"
    held_lock = hold(lock)
    if held_lock is None:
        # Another record of the game runs, such as the background one.
        log("Waiting for the original game files to be recorded.")
        while (held_lock := hold(lock)) is None:
            if stopped():
                raise InterruptedError(
                    "Stopped before the original files were recorded."
                )
            time.sleep(0.2)
    with held_lock:
        # A folder with no files yet has none to keep.
        if recorded(root) or not inventory(root, stopped):
            return None
        log("Recording the original game files in Git.")
        return record(root, FOUND, stopped=stopped, progress=log)


def files(root, commit) -> dict[str, tuple[str, str, int]]:
    """A record's files: path to (mode, blob, size), with those it keeps only
    the fingerprint of (`fingerprinted`)."""
    whole, listed = _read(root, commit)
    return {**whole, **listed}


def fingerprinted(root, commit) -> dict[str, tuple[str, str, int]]:
    """The files of `files` a game update's record keeps only the fingerprint
    of, whose blobs Git may lack (`copies`)."""
    return dict(_read(root, commit)[1])


def _read(root, commit):
    return _kept((str(root), "files", commit), lambda: _files(root, commit))


def _files(root, commit):
    listing = _git(root, "ls-tree", "-r", "-z", "-l", commit).stdout
    result, manifest = {}, None
    for entry in listing.split("\0"):
        if not entry:
            continue
        metadata, path = entry.split("\t", 1)
        mode, kind, blob, size = metadata.split()
        if path == FINGERPRINTS:
            manifest = blob
        elif kind == "blob" and held(path):
            result[path] = (mode, blob, int(size))
    listed = {}
    if manifest:
        for line in _git(root, "cat-file", "blob", manifest).stdout.splitlines():
            metadata, path = line.split("\t", 1)
            mode, blob, size = metadata.split()
            listed[path] = (mode, blob, int(size))
    return result, listed


def _lean(root, found):
    """The files of `found`, an inventory of the game or a release, a game
    update's record keeps only the fingerprint of when Git lacks their bytes:
    audio and video, and other files at least `_FINGERPRINT_SIZE` large but
    those `_WHOLE` names, that the game's ignore rules leave out of the
    patch and the translation branch doesn't hold, so no translation changes
    them. None where Git can't read the rules."""
    from util.version_update.git_workflow import TRANSLATION_BRANCH

    candidates = sorted(
        name
        for name, (size, _time, _executable) in found.items()
        if (suffix := PurePosixPath(name).suffix.casefold()) in _MEDIA
        or (size >= _FINGERPRINT_SIZE and suffix not in _WHOLE)
    )
    if not candidates:
        return set()
    ignored = _git(
        root,
        "check-ignore",
        "--no-index",
        "-z",
        "--stdin",
        check=False,
        input_text="\0".join(candidates) + "\0",
    )
    if ignored.returncode not in {0, 1}:
        return set()
    lean = set(ignored.stdout.split("\0")) & set(candidates)
    branch = "refs/heads/" + TRANSLATION_BRANCH
    if lean and _tip(root, branch):
        held_files = _git(root, "ls-tree", "-r", "-z", "--name-only", branch).stdout
        lean -= set(held_files.split("\0"))
    return lean


def _in_git(root, blobs):
    """The blobs of `blobs` Git holds."""
    blobs = list(dict.fromkeys(blobs))
    if not blobs:
        return set()
    listing = _git(
        root, "cat-file", "--batch-check", input_text="".join(f"{b}\n" for b in blobs)
    ).stdout
    return {
        line.split(" ", 1)[0]
        for line in listing.splitlines()
        if not line.endswith(" missing")
    }


class Unkept(ValueError):
    """Files a game update's record keeps only the fingerprint of, which
    neither Git nor any copy at hand holds; `found` has the copies at hand
    for the rest, as `copies` returns them."""

    def __init__(self, paths, found):
        self.paths = sorted(set(paths))
        self.found = found
        shown = ", ".join(self.paths[:3])
        if len(self.paths) > 3:
            shown += f" and {len(self.paths) - 3:,} more"
        one = len(self.paths) == 1
        super().__init__(
            f"DazedTL keeps only a fingerprint of {shown} from a game update,"
            f" and the game's {'copy has' if one else 'copies have'} changed"
            f" since. Put the official release's {'copy' if one else 'copies'}"
            " back in the game folder, then try again."
        )


def copies(root, wanted, folders=(), *, keep=False, stopped=lambda: False):
    """For each blob of `wanted`, a blob to the game paths it is at, that Git
    lacks, as a game update's record may (`fingerprinted`): the first file at
    one of those paths, in one of `folders` or else the game, whose bytes are
    that blob, and with `keep`, Git keeps it, reachable from `KEPT`. Raises
    Unkept naming the paths of any that no file matches."""
    root = Path(root)
    present = _in_git(root, wanted)
    found, unmatched, kept = {}, [], {}
    for blob, paths in wanted.items():
        if blob in present:
            continue
        if stopped():
            raise InterruptedError("Stopped before every original file was found.")
        match = next(
            (
                (Path(folder), path)
                for folder in (*folders, root)
                for path in paths
                if _identity(Path(folder) / path, len(blob)) == blob
            ),
            None,
        )
        if match is None:
            unmatched.extend(paths)
            continue
        found[blob] = match[0] / match[1]
        kept.setdefault(match[0], []).append(match[1])
    if keep:
        for folder, paths in kept.items():
            identities(root, folder, paths, stopped, keep=True)
        _hold(root, found)
    if unmatched:
        raise Unkept(unmatched, found)
    return found


def _hold(root, blobs):
    """Names `blobs`, which `copies` kept outside any record, in the tree of
    `KEPT`'s commit, so Git's garbage collection never prunes them."""
    if not blobs:
        return
    from util.version_update.git_workflow import _TOOL_EMAIL, _TOOL_NAME

    with exclusive(_folder(root) / "originals.lock"):
        parent = _tip(root, KEPT)
        listing = _git(root, "ls-tree", parent).stdout if parent else ""
        held_blobs = {line.rsplit("\t", 1)[-1] for line in listing.splitlines()}
        new = [blob for blob in blobs if blob not in held_blobs]
        if not new:
            return
        tree = _git(
            root,
            "mktree",
            input_text=listing + "".join(f"100644 blob {b}\t{b}\n" for b in new),
        ).stdout.strip()
        commit = _git(
            root,
            "-c",
            f"user.name={_TOOL_NAME}",
            "-c",
            f"user.email={_TOOL_EMAIL}",
            "commit-tree",
            tree,
            input_text="Original files kept before DazedTL changed them\n",
        ).stdout.strip()
        _git(
            root,
            "update-ref",
            "-m",
            "originals: kept",
            KEPT,
            commit,
            parent or "0" * 40,
        )


def keep_before_change(root, paths):
    """Keeps in Git, before a write of DazedTL's changes or removes `paths`,
    game files, the bytes of those the game's current record keeps only the
    fingerprint of while the game's copy is still that file, so undoing the
    write and the next game update find the original there. A copy changed
    since keeps nothing, as its original is gone already."""
    row = prepared_record(root)
    listed = fingerprinted(root, row.commit) if row else {}
    wanted = {}
    for path in paths:
        name = PurePosixPath(str(path).replace("\\", "/")).as_posix()
        if name in listed:
            wanted.setdefault(listed[name][1], []).append(name)
    if wanted:
        try:
            copies(root, wanted, keep=True)
        except Unkept:
            pass


def _identity(path, length):
    """The Git blob ID of the file at `path` in a repository whose IDs are
    `length` hex digits long, read a part at a time; None without it."""
    digest = hashlib.sha256() if length == 64 else hashlib.sha1()
    try:
        with path.open("rb") as handle:
            digest.update(b"blob %d\0" % os.fstat(handle.fileno()).st_size)
            for part in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(part)
    except OSError:
        return None
    return digest.hexdigest()


def peek(root, blob, size):
    """The first `size` bytes of one blob, such as an archive's index."""
    with system.popen(
        ["git", "-C", str(root), "cat-file", "blob", blob],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        assert process.stdout is not None
        data = process.stdout.read(size)
        process.kill()
    return data


# Readers such as plugin scans take the same few original files again and
# again; a blob's bytes never change, so small ones are kept in memory.
_BLOBS: dict[str, bytes] = {}
_BLOB_LIMIT = 256 * 1024
_BLOBS_LIMIT = 16 * 1024 * 1024
_held = [0]


def _keep_blob(blob, raw):
    if len(raw) > _BLOB_LIMIT or blob in _BLOBS:
        return
    if _held[0] + len(raw) > _BLOBS_LIMIT:
        _BLOBS.clear()
        _held[0] = 0
    _BLOBS[blob] = raw
    _held[0] += len(raw)


def write(root, entries: Iterable[tuple[str, str, int]], target, stopped):
    """Writes blobs to files: each entry is (blob, path under `target`, size).
    Small blobs are read a few at a time, large ones streamed one by one."""
    from .checkpoint_history import _blob_contents

    target = Path(target)
    small, large = {}, []
    for blob, path, size in entries:
        if size >= _LARGE:
            large.append((blob, path))
        else:
            small.setdefault(blob, []).append(path)
    kept = {blob: _BLOBS[blob] for blob in small if blob in _BLOBS}
    read = _blob_contents(root, [blob for blob in small if blob not in kept])
    for blob, raw in [*kept.items(), *read]:
        if stopped():
            raise InterruptedError("Stopped before every original file was written.")
        _keep_blob(blob, raw)
        for path in small[blob]:
            destination = target / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            system.write_bytes(destination, raw)
    for blob, path in large:
        if stopped():
            raise InterruptedError("Stopped before every original file was written.")
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".dazedtl-part")
        try:
            with temporary.open("wb") as handle:
                system.run(
                    ["git", "-C", str(root), "cat-file", "blob", blob],
                    stdout=handle,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
            system.replace(temporary, destination)
        finally:
            system.unlink(temporary, missing_ok=True, ignore_errors=True)


def identities(
    root, folder, names, stopped=lambda: False, *, keep=False, done=lambda _n: None
):
    """The blob each file of `folder` named in `names` would be, kept in the
    game's Git only with `keep`, hashed by a few Git processes at once;
    `done` hears how many are hashed after each round of chunks."""
    groups = {True: [], False: []}
    for name in names:
        groups[PurePosixPath(name).suffix.casefold() in _COMPRESSED].append(name)
    chunks = [
        (group[start : start + _CHUNK], compressed)
        for compressed, group in groups.items()
        for start in range(0, len(group), _CHUNK)
    ]

    def hashed(chunk, compressed):
        listed = "".join(str(Path(folder) / name) + "\n" for name in chunk)
        stored = ("-c", "core.compression=0", "-c", "core.looseCompression=0")
        found = _git(
            root,
            *(stored if keep and compressed else ()),
            "hash-object",
            *(["-w"] if keep else []),
            "--no-filters",
            "--stdin-paths",
            input_text=listed,
            timeout=3600,
        ).stdout.split()
        if len(found) != len(chunk):
            raise ValueError("Git did not keep every original file.")
        return dict(zip(chunk, found))

    result = {}
    with ThreadPoolExecutor(_HASHERS) as pool:
        # A few chunks at a time, so a stop comes between them.
        for start in range(0, len(chunks), _HASHERS):
            if stopped():
                raise InterruptedError(
                    "Stopped before the original files were recorded."
                    if keep
                    else "Stopped before the game's files were compared."
                )
            for value in pool.map(
                lambda item: hashed(*item), chunks[start : start + _HASHERS]
            ):
                result.update(value)
            done(len(result))
    return result


@contextmanager
def temporary(prefix):
    """A temporary folder outside the game, removed afterwards."""
    with system.staging_folder(tempfile.gettempdir(), prefix) as folder:
        yield Path(folder)
