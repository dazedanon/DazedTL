"""Packs a test game into its Game.exe as Enigma Virtual Box does, for
scripts/testkit/games.mjs.

    python scripts/testkit/enigma_game.py GAME

Every file of the game folder goes into Game.exe, a small stand-in program
(tests/enigma_packing.py), and leaves the folder, as a developer ships a
game packed this way.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    sys.path[:0] = [str(ROOT / "backend/dazedtl/engine"), str(ROOT)]
    from util.system import remove_tree, unlink

    from tests.enigma_packing import packed

    game = Path(sys.argv[1])
    exe = game / "Game.exe"
    files = {
        path.relative_to(game).as_posix(): path.read_bytes()
        for path in sorted(game.rglob("*"))
        if path.is_file() and path != exe
    }
    exe.write_bytes(packed(files))
    for entry in game.iterdir():
        if entry == exe:
            continue
        if entry.is_dir():
            remove_tree(entry)
        else:
            unlink(entry)


if __name__ == "__main__":
    main()
