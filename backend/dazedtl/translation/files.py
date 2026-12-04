"""Bounded project files and portable, content-bound identities."""

import hashlib
import json
import os
import stat
from pathlib import Path

from dazedtl import system
from dazedtl.freshness import Digests
from dazedtl.storage import write_json


def encode(value):
    """The canonical JSON text digest hashes a value by."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value):
    raw = value if isinstance(value, bytes) else encode(value).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def digest_members(members):
    """digest() of an object whose members are already encoded, by key, so
    variants of a large object encode its shared members once."""
    return digest(
        (
            "{"
            + ",".join(f"{encode(key)}:{members[key]}" for key in sorted(members))
            + "}"
        ).encode("utf-8")
    )


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not allowed.")
        result[key] = value
    return result


def decode_json(raw):
    return json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=unique_object,
        parse_constant=lambda _value: (_ for _ in ()).throw(
            ValueError("JSON numbers must be finite.")
        ),
    )


# Which JSON files have a size cap: the one rule for it.
#
# A file whose size follows the game has none, here or at its reader: the
# game's data, their working copies and outputs, units, the census, results,
# run records, plans, queues, receipts, glossaries, and the state a task keeps
# for each file, line or image. A cap there only stops a large game, whose
# data the engine reads without one: a 970-map game saved a 75 MB census, a
# 107 MB Batch queue and a 165 MB plan, and each cap they met had to go.
#
# A cap is for a file that stays small however large the game is, where more
# is damage or another program's file and would be parsed on every poll. Its
# reader names one of these, or the limit its own writer or provider keeps to
# (translation_file.LIMIT, screen_proof.TABLE_LIMIT, openrouter_batch
# .MAX_RESPONSE_BYTES); scripts/platform_calls.py refuses a bare number.
#
# A marker of a few fixed fields: who owns the workspace, the project a game
# folder names, a stop request, an approval's receipt.
MARKER_LIMIT = 4096
# A record of choices, not of the game's text: settings, a project's options
# and drafts, its task list, a setup task's request and its assistant's
# report, an image editing task's exchange.
RECORD_LIMIT = 8_000_000


def read_json(path, *, limit: int | None = None):
    """The JSON of a regular file, which is never a link; `limit` is one of
    the caps above for a file that stays small, in bytes. What it refuses
    names the file and why, so a report of it says what to look at."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError(
            f"DazedTL can't read {path}: it is a symbolic link, and DazedTL "
            "reads only the file itself."
        )
    if not path.is_file():
        raise ValueError(
            f"DazedTL can't read {path}: "
            + (
                "it is a folder or a special file, not a file."
                if path.exists()
                else "the file is missing."
            )
        )
    if limit is not None and (held := path.stat().st_size) > limit:
        raise ValueError(
            f"DazedTL can't read {path}: it is {size(held)}, and this kind of "
            f"file is at most {size(limit)}."
        )
    return decode_json(system.read_bytes(path))


def project_path(root, relative, *, exists=True):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("The selected game folder is unavailable.")
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("Use a project-relative path with forward slashes.")
    child = Path(relative)
    if child.is_absolute() or any(
        part.casefold() in {"..", ".git"} for part in child.parts
    ):
        raise ValueError(
            "Files must stay inside the selected game and outside Git internals."
        )
    path = root
    for part in child.parts:
        path /= part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Project operations cannot follow symbolic links.")
    if not path.resolve().is_relative_to(root) or path == root:
        raise ValueError("Choose a file inside the selected game.")
    if exists and not path.is_file():
        raise ValueError("The selected project file is missing.")
    return path


def outside_game(path, game, suffixes, name):
    """*path* as where a file the user picks may be written: a new or
    replaced file ending in one of *suffixes*, in a folder that exists,
    outside the game folder at *game*, so it never joins the game's files.
    *name*, such as "translation file", names it in the messages."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError(f"Choose where to save the {name}.")
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise ValueError(f"Choose where to save the {name}.")
    if target.suffix.lower() not in suffixes:
        raise ValueError(f"Save the {name} as {' or '.join(suffixes)}.")
    if target.is_symlink() or target.is_dir():
        raise ValueError("Choose a file name, not a folder or a link.")
    folder = target.parent.resolve()
    if not folder.is_dir():
        raise ValueError("That folder doesn't exist.")
    target = folder / target.name
    root = Path(game).resolve()
    if target == root or target.is_relative_to(root):
        raise ValueError(
            f"Save the {name} outside the game folder, so it never joins the game's files."
        )
    return target


def live_path(root, relative, *, exists=True):
    """project_path for a file other processes replace, such as a running
    run's job.json or its translated outputs. It checks the folder holding
    the file and the file's own name but never resolves the file: on Windows,
    resolving a file replaced meanwhile keeps a \\?\\ prefix that no longer
    lies inside root."""
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError("Use a project-relative path with forward slashes.")
    parent, _, name = relative.rpartition("/")
    if name.casefold() in {"", ".", "..", ".git"}:
        raise ValueError("Choose a file inside the selected game.")
    if parent:
        folder = project_path(root, parent, exists=False)
    else:
        folder = Path(root).resolve(strict=True)
        if not folder.is_dir():
            raise ValueError("The selected game folder is unavailable.")
    path = folder / name
    if Path(relative).anchor or path.parent != folder:
        # A rooted path, or a drive-relative name such as C:x on Windows,
        # would leave the folder.
        raise ValueError(
            "Files must stay inside the selected game and outside Git internals."
        )
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("Project operations cannot follow symbolic links.")
    if exists and not path.is_file():
        raise ValueError("The selected project file is missing.")
    return path


class ObservedFiles:
    """One observation's look at project files.

    A poll asks the same questions of hundreds of game files: is each a
    regular file inside its folder, and what does it hold. Each folder is
    listed once per observation, and a listed file's digest is reused across
    observations while its listed stat signature holds, so routine polls
    neither resolve paths nor reread unchanged files. Whatever a listing
    cannot settle, such as a missing file, a link or a name in another case,
    gets project_path's own answer or error. Execution and explicit
    inspection keep project_path and fresh reads.
    """

    def __init__(self, digests):
        # A Digests shared by every observation. Paths are kept as strings: a
        # poll looks up thousands, and pathlib's own equality and hashing
        # would cost more than the listing saves.
        self.digests = digests
        self.roots, self.folders, self.listings = {}, {}, {}

    def listing(self, folder):
        """A folder's entries by name, or None when it cannot be listed."""
        key = os.fspath(folder)
        if key not in self.listings:
            try:
                with os.scandir(key) as entries:
                    self.listings[key] = {entry.name: entry for entry in entries}
            except OSError:
                self.listings[key] = None
        return self.listings[key]

    def entry(self, path):
        """A regular file's listing entry, or None for anything else."""
        folder, name = os.path.split(os.fspath(path))
        entries = self.listing(folder)
        entry = entries.get(name) if entries else None
        return (
            entry
            if entry is not None and entry.is_file(follow_symlinks=False)
            else None
        )

    def folder(self, root, relative):
        """project_path's checks for a game folder, once per observation."""
        key = (os.fspath(root), relative)
        if key not in self.folders:
            try:
                root = Path(root).resolve(strict=True)
                path = project_path(root, relative, exists=False) if relative else root
                self.folders[key] = path if path.is_dir() else None
            except ValueError, OSError:
                self.folders[key] = None
        return self.folders[key]

    def project_path(self, root, relative):
        """project_path(root, relative) for an existing file."""
        if isinstance(relative, str) and "\\" not in relative:
            parent, _, name = relative.rpartition("/")
            folder = self.folder(root, parent)
            if (
                folder is not None
                and name.casefold() not in {"", ".", "..", ".git"}
                and self.entry(os.path.join(folder, name)) is not None
            ):
                return folder / name
        return project_path(root, relative)

    def digests_in(self, root, names):
        """digest(project_path(root, name)) for each name, settled from one
        listing of root: a poll compares every saved run's outputs, and
        looking each one up on its own took seconds on Windows."""
        folder = self.folder(root, "")
        entries = (self.listing(folder) if folder is not None else None) or {}
        result = {}
        for name in names:
            entry = entries.get(name) if "/" not in name and "\\" not in name else None
            if (
                folder is not None
                and entry is not None
                and entry.is_file(follow_symlinks=False)
                and name.casefold() not in {".", "..", ".git"}
            ):
                result[name] = self._digest(os.path.join(folder, name), entry)
            else:
                result[name] = self.digest(self.project_path(root, name))
        return result

    def digest(self, path):
        """A file's content digest, read again only after its listed stat
        signature changes."""
        key = os.fspath(path)
        return self._digest(key, self.entry(key))

    def _digest(self, key, entry):
        info = entry.stat(follow_symlinks=False) if entry else os.lstat(key)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("Observed artifacts cannot be symbolic links.")
        return self.digests.file(key, info)


def evidence(root, paths):
    if not isinstance(paths, list) or not paths or len(set(paths)) != len(paths):
        raise ValueError("Supply unique source and guidance file paths.")
    return {
        relative: read_evidence(project_path(root, relative))[1] for relative in paths
    }


def read_evidence(path):
    """A file's stat and SHA-256 from one read; refuses a file that changed
    while it was read."""
    before = path.stat()
    with system.open_read(path) as stream:
        fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("A source file changed while it was being read.")
    return after, fingerprint


def bound(root, paths):
    """What a record keeps of the game files it stands for: each file's
    size, time and SHA-256, which `unchanged` reads again."""
    files = {}
    for relative in dict.fromkeys(paths):
        stat, sha256 = read_evidence(project_path(root, relative))
        files[relative] = [stat.st_size, stat.st_mtime_ns, sha256]
    return files


# Files written again since a record was made of them are read to compare
# them; each is read again only once it changes.
_rewritten = Digests()


def holds(root, path, saved):
    """Whether a game file holds what it held when *saved* was recorded of it:
    its size, time and SHA-256.

    Its size and time say so without reading it. A file written again with
    the same bytes, as a checkpoint restore that went back to the same files
    writes it, still holds it: its digest tells. A record from before digests
    were kept cannot tell, so the file reads changed.
    """
    if not isinstance(saved, list) or len(saved) not in (2, 3):
        return False
    size, modified, *fingerprint = saved
    # Polls ask this of every file of a patch or an export, whose paths were
    # checked as they were saved, so only one that changed is looked up as a
    # path.
    info = os.lstat(os.path.join(root, path))
    if stat.S_ISREG(info.st_mode) and (info.st_size, info.st_mtime_ns) == (
        size,
        modified,
    ):
        return True
    target = project_path(root, path)
    info = target.stat()
    return (
        bool(fingerprint)
        and info.st_size == size
        and fingerprint == [_rewritten.file(target, info)]
    )


def unchanged(root, files):
    """Whether each bound file holds what it held."""
    return all(holds(root, path, saved) for path, saved in files.items())


def verify_evidence(root, expected):
    if (
        not isinstance(expected, dict)
        or not expected
        or evidence(root, list(expected)) != expected
    ):
        raise ValueError(
            "Source or guidance changed. Compile and review a new request plan."
        )


def write_project_json(root, relative, value):
    path = project_path(root, relative, exists=False)
    write_json(path, value)
    return path


def size(count, of=None):
    """How many bytes *count* is, as "300.5 MB"; with *of*, how much of that
    total it is, both in the total's unit, as "14.7 of 104.9 MB". Such an
    amount in GB or more has two decimals, as "1.23 of 2.20 GB", so while a
    file is written it moves about as often as one in MB does, instead of
    once every 100 MB."""
    total, scale = count if of is None else of, 1
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if total < 1000 or unit == "TB":
            break
        total /= 1000
        scale *= 1000
    decimals = 2 if of is not None and scale >= 1_000_000_000 else 1

    def shown(value):
        if unit == "bytes":
            return f"{value:,.0f}"
        return f"{value / scale:.{decimals}f}"

    return (
        f"{shown(count)} {unit}"
        if of is None
        else f"{shown(count)} of {shown(of)} {unit}"
    )
