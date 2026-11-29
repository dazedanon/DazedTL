"""LC4 Windows study (run on a disposable Windows machine, never merged):
what game_launch reads while the session is unlocked, with the display off,
and locked, for a GDI stand-in and a Direct3D 11 stand-in, on the user's
desktop and on a desktop of its own (CreateDesktop).

usage: python lc4_study.py <out folder> <d3dstandin.exe>
"""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/testkit"))

import standin_game  # noqa: E402
from dazedtl import game_launch  # noqa: E402
from dazedtl.game_launch import _windows  # noqa: E402

OUT = Path(sys.argv[1]).resolve()
D3D = Path(sys.argv[2]).resolve()
OUT.mkdir(parents=True, exist_ok=True)
LOG = open(OUT / "study.txt", "w", encoding="utf-8")  # noqa: SIM115
RESULTS = []

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.OpenInputDesktop.restype = wintypes.HANDLE
user32.GetThreadDesktop.restype = wintypes.HANDLE
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
user32.CloseDesktop.argtypes = [wintypes.HANDLE]
user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]


def say(*parts):
    text = " ".join(str(part) for part in parts)
    print(text, file=LOG, flush=True)
    print(text, flush=True)


def name_of(desktop):
    if not desktop:
        return f"none (error {ctypes.get_last_error()})"
    buffer = ctypes.create_unicode_buffer(256)
    size = wintypes.DWORD()
    user32.GetUserObjectInformationW(desktop, 2, buffer, 512, ctypes.byref(size))
    return buffer.value


def state():
    session = wintypes.DWORD()
    kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    opened = user32.OpenInputDesktop(0, False, 0x0001)
    held = name_of(opened)
    if opened:
        user32.CloseDesktop(opened)
    return {
        "session": session.value,
        "console": kernel32.WTSGetActiveConsoleSessionId(),
        "input desktop": held,
        "thread desktop": name_of(user32.GetThreadDesktop(kernel32.GetCurrentThreadId())),
        "locked (game_launch)": _windows.Desktop(OUT)._locked(),
    }


def games(base):
    gdi = base / "gdi"
    gdi.mkdir(parents=True, exist_ok=True)
    gdi_program = standin_game.install(gdi)
    d3d = base / "d3d"
    d3d.mkdir(parents=True, exist_ok=True)
    d3d_program = d3d / "Game.exe"
    shutil.copyfile(D3D, d3d_program)
    return {"gdi": (gdi, gdi_program), "d3d": (d3d, d3d_program)}


def look(label, folder, program, raw):
    """game_launch.look as built (raw False) or with the lock test off."""
    capture = OUT / f"{label}.png"
    patches = [
        mock.patch.object(game_launch, "WINDOW_SECONDS", 30),
        mock.patch.object(game_launch, "SETTLE_SECONDS", 12),
    ]
    if raw:
        patches.append(mock.patch.object(_windows.Desktop, "_locked", lambda _self: False))
    for patch in patches:
        patch.start()
    began = time.monotonic()
    try:
        answer = game_launch.look(program, folder, capture)
    except Exception as error:  # noqa: BLE001
        answer = {"outcome": "error", "summary": repr(error)}
    finally:
        for patch in patches:
            patch.stop()
    answer["seconds"] = round(time.monotonic() - began, 1)
    log = folder / "d3dstandin.log"
    if log.is_file():
        answer["d3dlog"] = log.read_text(encoding="utf-8", errors="replace")[-300:]
    RESULTS.append({"label": label, **answer})
    say(label, json.dumps(answer, ensure_ascii=False))
    return answer


# A desktop of its own


class Startup(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("reserved", wintypes.LPWSTR),
        ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR),
        ("x", wintypes.DWORD),
        ("y", wintypes.DWORD),
        ("width", wintypes.DWORD),
        ("height", wintypes.DWORD),
        ("columns", wintypes.DWORD),
        ("rows", wintypes.DWORD),
        ("fill", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("show", wintypes.WORD),
        ("reserved2", wintypes.WORD),
        ("reserved3", ctypes.c_void_p),
        ("stdin", wintypes.HANDLE),
        ("stdout", wintypes.HANDLE),
        ("stderr", wintypes.HANDLE),
    ]


class Information(ctypes.Structure):
    _fields_ = [
        ("process", wintypes.HANDLE),
        ("thread", wintypes.HANDLE),
        ("pid", wintypes.DWORD),
        ("tid", wintypes.DWORD),
    ]


def own_desktop(label, folder, program):
    """Starts the program on a desktop of its own and reads its window there
    with game_launch's own window and picture code."""
    name = "dazedtl-look-" + label
    desktop = user32.CreateDesktopW(name, None, None, 0, 0x10000000, None)
    say(label, "CreateDesktop", bool(desktop), ctypes.get_last_error())
    if not desktop:
        return
    startup = Startup(cb=ctypes.sizeof(Startup), desktop="WinSta0\\" + name)
    information = Information()
    created = kernel32.CreateProcessW(
        str(program),
        None,
        None,
        None,
        False,
        0,
        None,
        str(folder),
        ctypes.byref(startup),
        ctypes.byref(information),
    )
    say(label, "CreateProcess", created, ctypes.get_last_error(), information.pid)
    found = {}

    def watch():
        found["set"] = bool(user32.SetThreadDesktop(desktop))
        found["thread desktop"] = name_of(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
        reader = _windows.Desktop(folder)
        deadline = time.monotonic() + 25
        last = None
        while time.monotonic() < deadline:
            keys = {(information.pid, 0)}
            windows = [w for w in reader.windows(keys)]
            if windows:
                window = max(windows, key=lambda item: item.area)
                found["window"] = {"caption": window.caption, "w": window.width, "h": window.height, "hidden": window.hidden}
                picture = reader.picture(window)
                if picture is not None:
                    last = picture
                    found["drawn"] = game_launch.drawn(picture)
                    if found["drawn"] > 0.5:
                        break
            time.sleep(1)
        if last is not None:
            last.save(OUT / f"{label}.png")

    thread = threading.Thread(target=watch)
    thread.start()
    thread.join()
    say(label, json.dumps(found, ensure_ascii=False))
    RESULTS.append({"label": label, **found})
    if created:
        kernel32.TerminateProcess(information.process, 1)
        kernel32.CloseHandle(information.process)
        kernel32.CloseHandle(information.thread)
    time.sleep(1)
    user32.CloseDesktop(desktop)


def main():
    base = Path(os.environ.get("RUNNER_TEMP", OUT)) / "lc4-games"
    programs = games(base)
    say("start", json.dumps(state()))
    say(subprocess.run(["query", "session"], capture_output=True, text=True).stdout)
    say(subprocess.run(["whoami"], capture_output=True, text=True).stdout)
    for phase in ("unlocked", "off", "locked", "locked-off"):
        if phase == "off" or phase == "locked-off":
            # SC_MONITORPOWER to every top-level window, as a power timeout does.
            user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
            time.sleep(3)
        if phase == "locked":
            say("LockWorkStation", user32.LockWorkStation(), ctypes.get_last_error())
            time.sleep(5)
        say(phase, json.dumps(state()))
        for kind, (folder, program) in programs.items():
            look(f"{phase}-{kind}", folder, program, raw=False)
            look(f"{phase}-{kind}-raw", folder, program, raw=True)
            own_desktop(f"{phase}-{kind}-own", folder, program)
    (OUT / "results.json").write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")


main()
