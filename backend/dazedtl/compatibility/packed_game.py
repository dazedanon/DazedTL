"""A game whose files came packed inside its exe by Enigma Virtual Box
([enigma](../engine/gameupdate/gameupdate/enigma)), unpacked when DazedTL opens it, so it opens as any game would
and every method, engine and step reads its files. Nothing asks the user.

- The [background record](original_record.py) unpacks it right after it
  records the game as found, so that record keeps the packed exe and every
  file the unpacking replaces ([original_files](original_files.py)); the
  write runs through the [gateway](game_write.py) as any other.
- Only a game whose Git is not set up is unpacked: one set up while packed
  was prepared by an assistant around its exe, and its translation branch
  would take the unpacked files as a change.
- The files go into a staging folder under `.dazedtl/enigma` first, then
  into the game, the exe's original program last, so a stop or a failure
  before the move leaves the game as packed as it came; the next open starts
  again.
- While it runs, other writes to the game wait for it, or refuse in a
  request ([gateway](game_write.py)), and the game's engine is not known yet
  (`packed` in the record's view).
- `.dazedtl/enigma/unpacked.json` names each exe unpacked, which patches
  read: a player's copy that is still packed reads its packed files, never a
  patch's loose ones (`came_packed`), until GameUpdate unpacks it
  ([enigma/__main__.py](../engine/gameupdate/gameupdate/enigma/__main__.py)).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from dazedtl import system
from dazedtl.storage import hold

KEPT = Path(".dazedtl/enigma")
RECORD = KEPT / "unpacked.json"
_LOCK = KEPT / "unpacking.lock"


def due(root) -> bool:
    """Whether the game at `root` waits to be unpacked: its Git is not set
    up and an exe beside its files is packed. Reads only exe headers."""
    from gameupdate.gameupdate import enigma
    from util.paths import game_git_set_up

    root = Path(root)
    return not game_git_set_up(root) and bool(enigma.packed(root))


def came_packed(root) -> list[str]:
    """The names of the game's exes that came packed and were unpacked."""
    try:
        value = system.read_text(Path(root) / RECORD)
    except OSError:
        return []
    import json

    try:
        names = json.loads(value).get("exes", [])
    except ValueError, AttributeError:
        return []
    return [str(name) for name in names if isinstance(name, str)]


def unpack(
    root,
    log: Callable[[str], None] = lambda _line: None,
    stopped: Callable[[], bool] = lambda: False,
) -> list[str]:
    """Unpacks every packed exe of the game at `root` that `due` finds, in
    one write to the game, and returns the files it wrote. Raises ValueError
    saying why an exe can't be unpacked, InterruptedError at a stop."""
    from gameupdate.gameupdate import enigma

    from .game_write import write_game

    root = Path(root).resolve()
    if not due(root):
        return []
    kept = root / KEPT
    written: list[str] = []
    with (
        write_game(
            root, log=log, pack=False, summary="Unpack the game's files"
        ) as game,
        _unpacking(root),
    ):
        for exe in enigma.packed(root):
            kept.mkdir(parents=True, exist_ok=True)
            names = _in_place(exe, kept, log, stopped)
            game.wrote(*names)
            done = [*came_packed(root), exe.name]
            system.write_json(root / RECORD, {"exes": sorted(set(done))})
            written += names
    return written


def unpack_release(
    folder,
    log: Callable[[str], None] = lambda _line: None,
    stopped: Callable[[], bool] = lambda: False,
) -> list[str]:
    """Unpacks the packed exes anywhere in `folder`, a private copy of a
    game's new official release, as opening the game unpacked it, so its
    update brings in files rather than a packed exe that would hide them
    again. Returns the names of the exes unpacked."""
    from gameupdate.gameupdate import enigma

    unpacked = []
    for exe in enigma.packed_below(Path(folder)):
        _in_place(exe, exe.parent, log, stopped)
        unpacked.append(exe.name)
    return unpacked


def _in_place(exe: Path, staging: Path, log, stopped) -> list[str]:
    """Unpacks the exe beside itself: its files into its folder, where no
    loose file of that name is, since one there may hold the user's edits,
    then its original program in its place. They are written into a new
    folder in `staging`, on the same drive, and moved in once all are
    written, so a stop or a failure leaves the folder as it was. Returns the
    paths moved in, relative to the exe's folder, the program last."""
    from gameupdate.gameupdate import enigma

    shown = -1

    def progress(done, total):
        nonlocal shown
        share = done * 100 // max(total, 1)
        if share != shown:
            shown = share
            log(f"Preparing the game's files ({share}%).")

    moved = []
    try:
        with system.staging_folder(staging, ".unpacking-") as folder:
            names = enigma.unpack(
                exe, folder, progress=progress, stopped=stopped, log=log
            )
            for name in names:
                target = exe.parent / name
                if target != exe and os.path.lexists(target):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                system.replace(folder / name, target)
                moved.append(name)
    except enigma.PackedError as error:
        raise ValueError(
            f"The game's files are packed inside {exe.name}, and DazedTL "
            f"couldn't unpack them. {error} Assistant-led can still "
            "investigate the game."
        ) from None
    log(f"Unpacked {len(moved) - 1:,} files from {exe.name}.")
    return moved


def wait(root, requesting: bool, log: Callable[[str], None]) -> None:
    """Holds a write to the game at `root` back while it is being unpacked:
    a request's write refuses, saying so, and a worker's waits for it."""
    lock = Path(root) / _LOCK
    if not lock.exists():
        return
    while (held := hold(lock)) is None:
        if requesting:
            from .original_record import PREPARING, RecordPending

            raise RecordPending(PREPARING)
        log("Waiting for the game's files to be prepared.")
        time.sleep(0.5)
    held.close()


@contextmanager
def _unpacking(root: Path):
    lock = root / _LOCK
    held = hold(lock)
    if held is None:
        raise ValueError("The game's files are being prepared already.")
    try:
        yield
    finally:
        held.close()
        system.unlink(lock, missing_ok=True, ignore_errors=True)
