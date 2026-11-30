"""A stand-in for a game's window on Linux, for tests and scenarios of the
launch check (backend/dazedtl/game_launch); standin_game.cs is Windows'.

`install` gives a game folder a program its player can start on this
system, which shows the stand-in's window: on Linux a script that runs this
file, on Windows standin_game.cs built with the C# compiler every Windows
carries.

Run with a game's program file, this file opens an X11 window as that game
would. It maps the file, as Wine maps the .exe it runs, so that started as
the application that opens a Windows program it is taken for the game.
`standin-window.json` beside the program says how either stand-in behaves,
every key optional:

- "title": the window's title ("Stand-in game").
- "picture": "drawn", bands of colour, or "blank", all black ("drawn").
- "window": false opens no window and waits.
- "delay": seconds before the window opens (0).
- "hidden": true opens the window minimized, which nothing shows.
- "stays": true ignores a request to close, as a game asking "Quit?" does.
- "unpacks": true starts as a launcher that unpacks the game into the
  temporary folder, starts the player with that folder on its command line
  and exits; the player removes the folder when it closes by itself.
- "closes": seconds after which the window's game ends by itself.
- "exit": a number ends the program with that exit code at once.
- "hands": on Windows, a desktop such as "WinSta0\\Default" the launcher
  starts the game on before it exits, as one that hands the start to a
  program already running there does.
- "copies": [from, to], two paths inside the game folder: the game copies
  the first to the second as it starts, as a runtime hook's self-test writes
  its answers to DazedTL's probes (translation/hook_probes).
- "saves": where the game writes its save and settings as it starts (SAVES):
  "inside" its own folder, as RPG Maker and Bakin do, or "home", the user's
  data and settings folders, as many other engines do: on Linux
  $XDG_DATA_HOME and $XDG_CONFIG_HOME, else ~/.local/share and ~/.config, and
  on Windows %APPDATA% and %LOCALAPPDATA%, each in a folder named NAME.

Usage: standin_game.py PROGRAM [--player FOLDER]
       standin_game.py --install FOLDER [--name NAME]
"""

import ctypes
import ctypes.util
import json
import mmap
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

WIDTH, HEIGHT = 480, 320
# The game's own save and settings files, which tests of a screen proof's
# copy look for outside it (translation/screen_proof): the folder named
# NAME and the files in it, or with "inside" these paths in the game folder.
NAME = "Stand-in game"
SAVES = {"save": "save01.dat", "settings": "settings.ini"}
INSIDE = {"save": "save/save01.dat", "settings": "settings.ini"}
BANDS = (0x1F3A5F, 0xE4572E, 0x17BEBB, 0xFFC914, 0x76B041, 0x8E5572, 0xF2F2F2, 0x2E282A)
EXPOSE, CLIENT_MESSAGE = 12, 33
EXPOSURE_MASK, STRUCTURE_MASK = 1 << 15, 1 << 17


def window(title, picture, stays, hidden, closes):
    """Shows the window until it is asked to close, or *closes* seconds."""
    lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XCreateGC.restype = ctypes.c_void_p
    for name in ("XDefaultRootWindow", "XCreateSimpleWindow", "XInternAtom"):
        getattr(lib, name).restype = ctypes.c_ulong
    display = ctypes.c_void_p(lib.XOpenDisplay(None))
    if not display:
        sys.exit("standin_game: no X display")
    root = ctypes.c_ulong(lib.XDefaultRootWindow(display))
    shown = ctypes.c_ulong(
        lib.XCreateSimpleWindow(display, root, 0, 0, WIDTH, HEIGHT, 0, 0, 0)
    )

    def atom(name):
        return ctypes.c_ulong(lib.XInternAtom(display, name.encode(), 0))

    text = title.encode()
    lib.XStoreName(display, shown, text)
    lib.XChangeProperty(
        display, shown, atom("_NET_WM_NAME"), atom("UTF8_STRING"), 8, 0, text, len(text)
    )
    pid = ctypes.c_ulong(os.getpid())
    lib.XChangeProperty(
        display,
        shown,
        atom("_NET_WM_PID"),
        atom("CARDINAL"),
        32,
        0,
        ctypes.byref(pid),
        1,
    )
    if hidden:
        # What a window manager sets on a window it minimizes.
        state = atom("_NET_WM_STATE_HIDDEN")
        lib.XChangeProperty(
            display,
            shown,
            atom("_NET_WM_STATE"),
            atom("ATOM"),
            32,
            0,
            ctypes.byref(state),
            1,
        )
    delete = atom("WM_DELETE_WINDOW")
    lib.XSetWMProtocols(display, shown, ctypes.byref(delete), 1)
    lib.XSelectInput(display, shown, ctypes.c_long(EXPOSURE_MASK | STRUCTURE_MASK))
    context = ctypes.c_void_p(lib.XCreateGC(display, shown, ctypes.c_ulong(0), None))
    lib.XMapWindow(display, shown)
    if hidden:
        # A window manager minimizes it; without one the mark above stands.
        lib.XIconifyWindow(display, shown, lib.XDefaultScreen(display))
    lib.XFlush(display)
    if closes:
        threading.Timer(closes, os._exit, (0,)).start()
    event = (ctypes.c_long * 24)()
    while True:
        lib.XNextEvent(display, event)
        kind = ctypes.c_int.from_buffer(event).value
        if kind == EXPOSE:
            colours = BANDS if picture == "drawn" else (0,)
            band = WIDTH // len(colours) + 1
            for index, colour in enumerate(colours):
                lib.XSetForeground(display, context, ctypes.c_ulong(colour))
                lib.XFillRectangle(
                    display, shown, context, index * band, 0, band, HEIGHT
                )
            lib.XFlush(display)
        elif kind == CLIENT_MESSAGE and event[7] == delete.value and not stays:
            return


def save(folder, where):
    """Writes the game's save and settings, "inside" its *folder* or in the
    user's "home" folders, as the "saves" key says."""
    if where == "inside":
        paths = [Path(folder) / INSIDE[kind] for kind in ("save", "settings")]
    else:
        home = Path.home()
        data = os.environ.get("XDG_DATA_HOME") or str(home / ".local/share")
        config = os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")
        paths = [
            Path(data) / NAME / SAVES["save"],
            Path(config) / NAME / SAVES["settings"],
        ]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stand-in game " + path.stem + "\n", encoding="utf-8")


# Where Windows' built stand-in is kept between calls.
BUILT = Path(tempfile.gettempdir()) / "dazedtl-standin-game"


def install(folder, name="Game.exe"):
    """Writes the program *name* into the game *folder* and returns its
    path."""
    program = Path(folder) / name
    if os.name != "nt":
        program.write_text(
            "#!/bin/sh\n"
            "# Stands in for a game's program (scripts/testkit/standin_game.py).\n"
            f'exec "{sys.executable}" "{Path(__file__).resolve()}" "$0" "$@"\n',
            encoding="utf-8",
        )
        program.chmod(0o755)
        return program
    source = Path(__file__).with_suffix(".cs")
    compiled = BUILT / "standin_game.exe"
    if not compiled.is_file() or compiled.stat().st_mtime < source.stat().st_mtime:
        BUILT.mkdir(exist_ok=True)
        compiler = (
            Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        )
        # Several test workers may build at once; each swaps its own in whole.
        mine = BUILT / f"standin_game.{os.getpid()}.exe"
        subprocess.run(
            [
                str(compiler),
                "/nologo",
                "/target:winexe",
                "/out:" + str(mine),
                "/r:System.Windows.Forms.dll",
                "/r:System.Drawing.dll",
                "/r:System.Web.Extensions.dll",
                str(source),
            ],
            check=True,
            capture_output=True,
        )
        os.replace(mine, compiled)
    shutil.copyfile(compiled, program)
    return program


def main():
    arguments = sys.argv[1:]
    if arguments[:1] == ["--install"]:
        name = arguments[3] if arguments[2:3] == ["--name"] else "Game.exe"
        print(install(Path(arguments[1]), name))
        return 0
    program = Path(arguments[0]).resolve()
    settings = {}
    described = program.parent / "standin-window.json"
    if described.is_file():
        settings = json.loads(described.read_text(encoding="utf-8"))
    if "exit" in settings:
        return int(settings["exit"])
    unpacked = Path(arguments[2]) if arguments[1:2] == ["--player"] else None
    if settings.get("unpacks") and unpacked is None:
        folder = Path(tempfile.gettempdir()) / "standin-game" / secrets.token_hex(4)
        folder.mkdir(parents=True)
        (folder / "unpacked.bin").write_bytes(b"stand-in game data")
        subprocess.Popen(
            [sys.executable, __file__, str(program), "--player", str(folder)],
            start_new_session=True,
        )
        return 0
    # Wine maps the program it runs; so does its stand-in.
    with open(program, "rb") as handle:
        held = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
    kept = open(unpacked / "unpacked.bin", "rb") if unpacked else None  # noqa: SIM115
    if settings.get("copies"):
        source, target = (program.parent / part for part in settings["copies"])
        shutil.copyfile(source, target)
    if settings.get("saves"):
        save(program.parent, settings["saves"])
    time.sleep(float(settings.get("delay", 0)))
    if settings.get("window", True) is False:
        time.sleep(3600)
        return 0
    window(
        settings.get("title", "Stand-in game"),
        settings.get("picture", "drawn"),
        settings.get("stays", False),
        settings.get("hidden", False),
        float(settings.get("closes", 0)),
    )
    held.close()
    if kept and unpacked:
        kept.close()
        shutil.rmtree(unpacked, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
