"""Unpacks a player's copy of a game, so the translation beside its exe shows.

    python3 -m enigma GAME      run from the gameupdate folder

GameUpdate's patch.sh runs this before it looks for a patch and after it
applied one; patch.ps1 runs Unpacker.cs's PackedGame, which follows the same
rules:

- Only an exe that hides a loose file is unpacked: one of its packed files
  also sits beside it, as a patch's translated files do. An exe that packs
  something else, such as the game's engine, shows the translation already
  and stays as it is.
- Loose files stay, since they are the patch's, and so do saves. But in a copy
  GameUpdate unpacked before, a packed exe is a new version of the game put
  over the old one, whose loose files are then the old version's: the new
  ones replace them, and GameUpdate forgets which patch it applied, so the
  whole patch goes over them again.
- Everything is written into gameupdate/unpacking first, then moved in, the
  game's own program last. Until then the exe stays packed and reads only
  itself, so a failure or a stop leaves a game that runs as before, and the
  next run starts again.
- The packed exe is kept beside the program as <name>.exe.packed.bak.

Exits with 1 when an exe that hides the translation is still packed, having
said why.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from . import NoTable, PackedError, listing, packed, unpack

KEPT = ".packed.bak"
# Saves by RPG Maker, WOLF, Tyrano and KiriKiri games.
_SAVES = re.compile(
    r"(^|/)(saves?|savedata)/|(^|/)save\d+\.\w+$|\.(rpgsave|rmmzsave|sav)$",
    re.IGNORECASE,
)


def unpack_game(root: Path) -> bool:
    """Unpacks each packed exe of the game at `root` that hides a loose file,
    and returns whether none is left that does."""
    folder = root / "gameupdate"
    # A run that ended while swapping an exe left only the packed one, and the
    # unpacked one still staged. Without that, the player took the exe away.
    for kept in root.glob("*" + KEPT):
        exe = kept.with_name(kept.name[: -len(KEPT)])
        staged = folder / "unpacking" / exe.name
        if staged.is_file() and not os.path.lexists(exe):
            os.replace(kept, exe)
    shutil.rmtree(folder / "unpacking", ignore_errors=True)
    done = True
    for exe in packed(root):
        try:
            _unpack(exe, folder)
        except NoTable:
            continue
        except (PackedError, OSError) as error:
            reason = str(error)
            if isinstance(error, OSError):
                reason = (
                    f"{error.strerror or error}. Close the game, check that its "
                    "drive has room, then run GameUpdate again."
                )
            print(f"ERROR: GameUpdate couldn't unpack {exe.name}. {reason}")
            done = False
        finally:
            shutil.rmtree(folder / "unpacking", ignore_errors=True)
    return done


def _unpack(exe: Path, folder: Path) -> None:
    root, staging, record = exe.parent, folder / "unpacking", folder / "unpacked.txt"
    sizes = listing(exe)
    before = record.read_text("utf-8").splitlines() if record.is_file() else []
    again = exe.name in before
    if not again and not any(
        os.path.lexists(root / name) for name in sizes if not _SAVES.search(name)
    ):
        return
    print(
        f"The game's files are packed inside {exe.name}, which hides the "
        "translation. Unpacking them once; a big game takes several minutes."
    )
    needed, free = sum(sizes.values()), shutil.disk_usage(folder).free
    if free < needed:
        raise PackedError(
            f"That needs {needed / 1e9:.1f} GB free on the game's drive, which "
            f"has {free / 1e9:.1f} GB."
        )
    names = unpack(exe, staging, progress=_Progress())
    if again:
        (folder / "previous_patch_sha.txt").unlink(missing_ok=True)
    for name in names[:-1]:
        target = root / name
        if target == exe or (
            os.path.lexists(target) and (not again or _SAVES.search(name))
        ):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging / name, target)
    shutil.copymode(exe, staging / exe.name)
    kept = exe.with_name(exe.name + KEPT)
    os.replace(exe, kept)
    try:
        os.replace(staging / exe.name, exe)
    except OSError:
        os.replace(kept, exe)
        raise
    if not again:
        lines = "".join(f"{name}\n" for name in [*before, exe.name])
        record.write_bytes(lines.encode("utf-8"))
    print(
        f"Unpacked the game's files. The packed game is kept as {kept.name}; "
        "delete it once the game runs."
    )
    if again and not (folder / "patch-config.txt").is_file():
        print(
            "This was a new version of the game, whose files replaced the ones "
            "here. Extract its patch over the game once more."
        )


class _Progress:
    """Says each tenth of the unpacking as it is reached."""

    said = 0

    def __call__(self, done: int, total: int) -> None:
        tenth = done * 10 // max(total, 1)
        if tenth > self.said:
            self.said = tenth
            print(f"  {tenth * 10}%", flush=True)


if __name__ == "__main__":
    try:
        sys.exit(0 if unpack_game(Path(sys.argv[1]).resolve()) else 1)
    except KeyboardInterrupt:
        sys.exit(130)
