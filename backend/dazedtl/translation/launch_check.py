"""The launch check: DazedTL starts the game as its user does, reads what
its window shows, and keeps what it saw as one record a later step can
trust. Both methods run it and read it here.

`run` does the check in an operation worker (ACTION), which starts in the
desktop session's own environment, since the game starts there
(translation/jobs). It hands the start, the window and the picture to
game_launch, which says how each desktop does them and what it promises,
and saves RECORD with the picture as CAPTURE. Both sit in `.dazedtl/`,
which the game's Git ignores and no patch or release ZIP carries
(util/paths GAME_TOOL_GITIGNORE_BLOCK).

The record stands for the game's files as they were: it binds the files of
the translation's patch (operations.translation_files), none before Git is
set up, and `read` says it is out of date once that set or any file in it
changes, so a check of the untouched game never passes for the translated
one. A check that saw no window removes the earlier picture with the
earlier record, so none is left to be taken for its own.

The record keeps what the start itself showed (game_launch `start`), for
each way it tried, and for a patch whose text a runtime hook looks up with
a probe list written, whether the hook's self-test answered on this start
(`probes`, hook_probes `answering`), which its summary says too.

`programs` and `choose` name the program a player starts: the one given,
else the one the last check started, else the only program at the top of
the game folder.
"""

import re
from datetime import UTC, datetime
from pathlib import Path

from dazedtl import system
from dazedtl.storage import write_json

from . import hook_probes
from .files import bound, project_path, read_json, unchanged

ACTION = "launch_check"
# A screen proof's begin and look (screen_proof), which start or copy the
# game as a look does: like a look, each gives way to other work and no
# screen shows it, and it is never a launch check's look.
SCREEN_PROOF = "screen_proof"
LOOKS = (ACTION, SCREEN_PROOF)
LABEL = "Check that the game starts"
FOLDER = ".dazedtl/launch-check"
RECORD = FOLDER + "/record.json"
CAPTURE = FOLDER + "/capture.png"
FRESH = FOLDER + "/capture.new.png"
VERSION = 1
OUTCOMES = ("seen", "no-window", "not-started", "running", "cannot-look")
# game_launch's names for the ways nobody sees, not the real screen: a hidden
# display on KDE Plasma, a hidden desktop on Windows.
HIDDEN_WAYS = ("hidden display", "hidden desktop")
OUTDATED = "The game's translated files have changed since this check; check again."
# Programs beside a game that are not the game: installers, settings tools
# and crash reporters.
HELPERS = re.compile(
    r"unins|setup|install|config|crash|notification_helper|redist|dxweb|"
    r"update|patch|vc_|dotnet",
    re.IGNORECASE,
)
# What a game's own program for this system is named, beside Windows' .exe.
NATIVE = {"", ".sh", ".x86_64", ".x86", ".appimage"}


def unshown(jobs):
    """*jobs* as a screen shows them, without the looks: a look is the
    assistant's tool, which no screen shows (launch_gate)."""
    return [job for job in jobs if job.get("action") not in LOOKS]


def programs(root):
    """The programs at the top of the game folder a player may start."""
    found = []
    for path in sorted(Path(root).iterdir(), key=lambda item: item.name.casefold()):
        if path.is_symlink() or not path.is_file() or HELPERS.search(path.name):
            continue
        suffix = path.suffix.lower()
        if suffix == ".exe":
            found.append(path.name)
        elif suffix in NATIVE and not path.name.startswith("."):
            try:
                with open(path, "rb") as handle:
                    head = handle.read(4)
            except OSError:
                continue
            if head == b"\x7fELF" or (suffix and head[:2] == b"#!"):
                found.append(path.name)
    return found


def choose(root, executable=None):
    """The program to start, as a path inside the game folder: *executable*
    when given, else the last check's, else the only one there is. One that
    is missing is a look that says so, not a refusal."""
    if executable:
        project_path(root, executable, exists=False)
        return executable
    saved = _saved(root)
    if saved and saved.get("executable"):
        try:
            project_path(root, saved["executable"])
        except ValueError:
            pass
        else:
            return saved["executable"]
    found = programs(root)
    if len(found) == 1:
        return found[0]
    # RPG Maker's and many other engines' name for the game itself.
    named = [name for name in found if name.casefold() == "game.exe"]
    if named:
        return named[0]
    if not found and saved:
        return saved["executable"]
    if not found:
        raise ValueError(
            "DazedTL found no program to start at the top of the game "
            "folder. Name the file the game's player starts."
        )
    raise ValueError(
        "Several programs could start this game: "
        + ", ".join(found)
        + ". Name the one its player starts."
    )


def run(root, executable, paths, stopped, progress, waits=None):
    """Starts *executable* and saves what its window showed as RECORD,
    bound to the patch's files *paths*; returns `read`'s view of it with the
    picture's `print`. *waits* is game_launch's, the seconds a look waits at
    least on each way."""
    # Read only by the worker that looks: it loads the picture library.
    from dazedtl import game_launch

    root = Path(root)
    program = project_path(root, executable, exists=False)
    capture = project_path(root, CAPTURE, exists=False)
    fresh = project_path(root, FRESH, exists=False)
    capture.parent.mkdir(parents=True, exist_ok=True)
    system.unlink(fresh, missing_ok=True)
    files = bound(root, paths)
    said = "Starting the game"

    def told(message):
        nonlocal said
        said = message
        progress(message)

    def asked():
        # Each look also tells the worker it is still at work.
        progress(said)
        return stopped()

    # A hook's self-test answers on any start, this one too.
    answering = hook_probes.answering(root, paths)
    answer = game_launch.look(
        program, root, fresh, stopped=asked, progress=told, waits=waits
    )
    probes = None
    # Only a start on which the game ran is one its self-test could answer.
    ran = any(
        (entry.get("start") or {}).get("ran")
        for entry in [answer, *(answer.get("tried") or [])]
    )
    if answering and ran:
        probes, said = answering()
        answer = {**answer, "summary": f"{answer['summary']} {said}"}
    # The record and its picture change together, once the look has
    # answered: a check stopped midway leaves the last one whole.
    if fresh.is_file():
        system.replace(fresh, capture)
    else:
        system.unlink(capture, missing_ok=True)
    # The pictures' prints are for the steps' comparison alone (launch_gate):
    # the look's, and each way's where it tried two.
    answer, printed = _unprinted(answer)
    tried = [_unprinted(entry) for entry in answer.get("tried") or []]
    record = {
        "version": VERSION,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "executable": executable,
        **answer,
        **({"tried": [entry for entry, _print in tried]} if tried else {}),
        **({"probes": probes} if probes else {}),
        "files": files,
    }
    if capture.is_file():
        record["capture"] = CAPTURE
    write_json(project_path(root, RECORD, exists=False), record)
    view = _view(root, record, paths)
    if tried:
        view["tried"] = [
            {**entry, **({"print": kept} if kept else {})} for entry, kept in tried
        ]
    return {**view, **({"print": printed} if printed else {})}


def _unprinted(answer):
    """*answer* without its picture's print, and the print."""
    picture = dict(answer.get("picture") or {})
    printed = picture.pop("print", None)
    answer = {key: value for key, value in answer.items() if key != "picture"}
    return {**answer, **({"picture": picture} if picture else {})}, printed


def _saved(root):
    try:
        path = project_path(root, RECORD, exists=False)
        record = read_json(path) if path.is_file() else None
    except ValueError, OSError:
        return None
    if (
        not isinstance(record, dict)
        or record.get("version") != VERSION
        or record.get("outcome") not in OUTCOMES
        or not isinstance(record.get("summary"), str)
        or not isinstance(record.get("executable"), str)
        or record.get("capture", CAPTURE) != CAPTURE
        or not isinstance(record.get("files"), dict)
        or not all(_held(entry) for entry in record["files"].values())
    ):
        # A record this version did not write, or a damaged one, is no check.
        return None
    return record


def _held(entry):
    """Whether *entry* is what `bound` keeps of one file."""
    return (
        isinstance(entry, list)
        and len(entry) == 3
        and type(entry[0]) is int
        and type(entry[1]) is int
        and isinstance(entry[2], str)
    )


def read(root, paths):
    """The last check as its readers see it, or None when there is none:
    the record without its file list, with `current` saying whether the
    patch's files *paths* are still the ones it saw."""
    record = _saved(root)
    return None if record is None else _view(root, record, paths)


def _view(root, record, paths):
    record = dict(record)
    files = record.pop("files")
    try:
        # Anything may have written the record, which the game folder holds.
        for relative in files:
            project_path(root, relative)
        current = set(paths) == set(files) and unchanged(root, files)
    except ValueError, OSError:
        current = False
    try:
        if record.get("capture"):
            project_path(root, CAPTURE)
    except ValueError:
        record.pop("capture")
    record["files"] = len(files)
    record["current"] = current
    if not current:
        record["summary"] += " " + OUTDATED
    return record
