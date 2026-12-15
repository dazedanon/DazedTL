"""The hidden display (game_launch/_hidden): what it reads of the real
desktop, when it is not used, what its compositor and the game get, and,
with real KWins, that a look there reads the game, shows nothing of it on
the session's own display and leaves nothing behind, whichever way it ends.

The KWin tests start private KWins of their own, one standing in for the
desktop session and the hidden display a look starts beside it, never the
desktop's, and run only with DAZEDTL_TEST_KWIN set, on Linux with
kwin_wayland, Xwayland and dbus-daemon, outside a sandbox such as Claude
Code's, which hides /dev/dri; CI's runners have no KWin, so a change to
game_launch runs them on a KDE Plasma machine before it lands (platformPaths
in scripts/land-lock.mjs).
"""

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch

LINUX = sys.platform.startswith("linux")
if LINUX:
    from dazedtl.game_launch import _hidden, _linux, _model
    from dazedtl.game_launch._model import CannotLook, Start
    from dazedtl.game_launch._x11 import X11

STANDIN = Path(__file__).resolve().parents[1] / "scripts/testkit/standin_game.py"
_spec = importlib.util.spec_from_file_location("standin_game", STANDIN)
assert _spec and _spec.loader
standin_game = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(standin_game)

KWIN = bool(
    LINUX
    and os.environ.get("DAZEDTL_TEST_KWIN")
    and all(shutil.which(tool) for tool in ("kwin_wayland", "Xwayland", "dbus-daemon"))
)
QUICK = {
    "POLL_SECONDS": 0.05,
    "LOOK_SECONDS": 0.1,
    "WINDOW_SECONDS": 8,
    "SETTLE_SECONDS": 3,
    "GONE_SECONDS": 0.3,
    "CLOSE_SECONDS": 0.4,
    "END_SECONDS": 4,
}
# KDE Plasma's support information for one screen, as dbus-send prints it.
SUPPORT = """   string "KWin Support Information:
Platform
==========
Name: KWin::DrmBackend

Screens
=======
Screen 0:
---------
Name: eDP-2
Enabled: 1
Geometry: 0,0,1440x900
Physical size: 302x189mm
Scale: 2
Refresh Rate: 120000

Screen 1:
---------
Name: DP-1
Enabled: 0
Geometry: 0,0,1920x1080
Scale: 1

Compositing
===========
OpenGL renderer string: AMD Radeon 890M Graphics (radeonsi)
Name: not a screen's
"
"""
SCREEN = {
    "name": "eDP-2",
    "enabled": True,
    "width": 1440,
    "height": 900,
    "scale": 2.0,
    "node": "/dev/dri/renderD128",
    "renderer": "AMD Radeon 890M Graphics (radeonsi)",
}


def asked(replies):
    """A stand-in for _hidden._ask that answers each method from *replies*."""
    return lambda _destination, _path, method, _address=None: replies.get(
        method.rsplit(".", 1)[-1], ""
    )


# Where the Wine prefixes the tests start are, apart from this computer's.
PLAYER = "/home/player"


@contextlib.contextmanager
def wine(prefix):
    """A process named wineserver running for the Wine prefix *prefix*."""
    with TemporaryDirectory() as scratch:
        server = Path(scratch) / "wineserver"
        shutil.copy(shutil.which("sleep") or "/bin/sleep", server)
        process = subprocess.Popen(
            [str(server), "30"], env={**os.environ, "WINEPREFIX": prefix}
        )
        try:
            # Popen returns as the server's exec begins, before /proc gives
            # its new name and environment, which a busy machine shows late.
            deadline = time.monotonic() + 5
            while prefix not in _hidden.wine_sessions():
                if time.monotonic() > deadline:
                    raise AssertionError(f"The Wine session {prefix} never showed.")
                time.sleep(0.01)
            yield
        finally:
            process.kill()
            process.wait()


@unittest.skipUnless(LINUX, "A hidden display is KDE Plasma's, on Linux.")
class ReadingTests(unittest.TestCase):
    def setUp(self):
        stood = mock.patch.dict(os.environ)
        stood.start()
        self.addCleanup(stood.stop)
        for name in (_model.HIDDEN_FAILS, _model.SCREEN_STATE):
            os.environ.pop(name, None)

    def test_the_real_screen_reads_as_locked_off_or_neither_without_touching_it(self):
        locked = {"GetActive": "   boolean true\n", "supportInformation": SUPPORT}
        with mock.patch.object(_hidden, "_ask", asked(locked)):
            self.assertEqual(_hidden.dark(), "locked")
        unlocked = {**locked, "GetActive": "   boolean false\n"}
        for dpms, dark in (("Off", "off"), ("On", ""), ("", "")):
            with (
                mock.patch.object(_hidden, "_ask", asked(unlocked)),
                mock.patch.object(_hidden, "_connector", lambda name: f"/sys/{name}"),
                mock.patch.object(
                    _hidden,
                    "_read",
                    lambda folder, name: dpms if str(folder) == "/sys/eDP-2" else "On",
                ),
            ):
                # Only the screens KWin has on count: DP-1 is off by its choice.
                self.assertEqual(_hidden.dark(), dark)
        # A session that says nothing, as one without KWin, is not dark.
        with mock.patch.object(_hidden, "_ask", asked({})):
            self.assertEqual(_hidden.dark(), "")
        # The test scenarios' stand-in, which a look reads on either system.
        os.environ[_model.SCREEN_STATE] = "off"
        self.assertEqual(game_launch._dark(), "off")

    def test_the_desktop_is_its_active_screen_on_the_card_that_drives_it(self):
        replies = {
            "supportInformation": SUPPORT,
            "activeOutputName": '   string "eDP-2"\n',
        }
        with (
            mock.patch.object(_hidden, "_ask", asked(replies)),
            mock.patch.object(_hidden, "_node", lambda name: "/dev/dri/renderD128"),
        ):
            self.assertEqual(_hidden.desktop(), SCREEN)
        with (
            mock.patch.object(_hidden, "_ask", asked(replies)),
            mock.patch.object(_hidden, "_node", lambda name: ""),
            self.assertRaisesRegex(CannotLook, "graphics card drives the screen eDP-2"),
        ):
            _hidden.desktop()
        unnamed = {"supportInformation": SUPPORT.replace("OpenGL renderer", "Other")}
        with (
            mock.patch.object(_hidden, "_ask", asked(unnamed)),
            self.assertRaisesRegex(CannotLook, "KWin did not say"),
        ):
            _hidden.desktop()


@unittest.skipUnless(LINUX, "A hidden display is KDE Plasma's, on Linux.")
class RefusalTests(unittest.TestCase):
    """Plan section 8: the risks a hidden display handles before it is used."""

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.runtime = Path(scratch.name)
        stood = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": scratch.name})
        stood.start()
        self.addCleanup(stood.stop)
        for name in (_model.HIDDEN_FAILS, _hidden.WAYLAND_DRIVER, *_hidden.CARDS):
            os.environ.pop(name, None)
        # Only the Wine sessions a test starts count: one of this computer's
        # own, such as a game the user plays through Faugus, would name its
        # prefix in place of the test's, or hold every display back.
        sessions = _hidden.wine_sessions
        for patched in (
            mock.patch.object(_hidden, "TOOLS", ()),
            mock.patch.object(_hidden, "desktop", lambda: dict(SCREEN)),
            mock.patch.object(_hidden, "WINE_SECONDS", 0.3),
            mock.patch.object(
                _hidden,
                "wine_sessions",
                lambda: [item for item in sessions() if item.startswith(PLAYER)],
            ),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def display(self, direct=False):
        plan = Start(["opener", "Game.exe"], "/games", "opened with Opener", direct)
        return _hidden.Display(plan, lambda: False, lambda _message: None)

    def test_a_session_set_to_protons_wayland_driver_uses_no_hidden_display(self):
        # The window would be the hidden KWin's alone, which X11 cannot read.
        os.environ[_hidden.WAYLAND_DRIVER] = "1"
        with (
            mock.patch.object(_hidden, "desktop", side_effect=AssertionError),
            self.assertRaisesRegex(CannotLook, "Proton's Wayland driver"),
        ):
            self.display()

    def test_a_running_wine_session_keeps_a_windows_program_off_the_hidden_display(
        self,
    ):
        # umu joins a running prefix's container, with its display.
        began = time.monotonic()
        with wine(f"{PLAYER}/Faugus/default"):
            self.assertIn("/home/player/Faugus/default", _hidden.wine_sessions())
            with self.assertRaisesRegex(
                CannotLook, "Wine prefix /home/player/Faugus/default, and a game"
            ):
                self.display()
            # A program of this system joins no Wine session, so it starts.
            with (
                mock.patch.object(_hidden.system, "popen", side_effect=OSError("held")),
                self.assertRaisesRegex(OSError, "held"),
            ):
                self.display(direct=True)
        self.assertGreater(time.monotonic() - began, 0.3)
        self.assertEqual(list(self.runtime.iterdir()), [])

    def test_the_compositor_keeps_to_its_own_folders_and_the_desktops_card(self):
        os.environ.update(
            DRI_PRIME="1", __NV_PRIME_RENDER_OFFLOAD="1", HOME="/home/player"
        )
        started = {}

        def popen(command, **options):
            started.update(command=command, env=options["env"])
            started["folder"] = next(self.runtime.iterdir())
            raise OSError("held")

        with (
            mock.patch.object(_hidden.system, "popen", popen),
            self.assertRaisesRegex(OSError, "held"),
        ):
            self.display(direct=True)
        folder, variables = started["folder"], started["env"]
        self.assertTrue(folder.name.startswith(_hidden.PREFIX))
        for name in (
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
            "XDG_RUNTIME_DIR",
            "HOME",
        ):
            self.assertTrue(Path(variables[name]).is_relative_to(folder), name)
        self.assertEqual(variables["KWIN_RENDER_NODES"], SCREEN["node"])
        for name in (
            *_hidden.CARDS,
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "DBUS_SESSION_BUS_ADDRESS",
        ):
            self.assertNotIn(name, variables)
        self.assertIn("--scale", started["command"])
        self.assertEqual(
            started["command"][started["command"].index("--width") + 1 :][:3],
            ["1440", "--height", "900"],
        )
        # The display's folder goes with a display that never started.
        self.assertFalse(folder.exists())

    def test_a_folder_whose_keeper_is_gone_is_swept_and_one_at_work_is_not(self):
        gone, held, young = (self.runtime / f"{_hidden.PREFIX}{name}" for name in "abc")
        for folder in (gone, held, young):
            folder.mkdir()
        old = time.time() - 2 * _hidden.START_SECONDS
        for folder in (gone, held):
            os.utime(folder, (old, old))
        # A keeper at work holds its folder's lock, whatever the folder is
        # called where the sweep reads it.
        import fcntl

        link = self.runtime.parent / f"{self.runtime.name}-link"
        link.symlink_to(self.runtime)
        self.addCleanup(link.unlink)
        with open(held / "keeper.lock", "a", encoding="ascii") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _hidden._sweep(link)
        self.assertEqual(
            sorted(path.name for path in self.runtime.iterdir()),
            [held.name, young.name],
        )


class Session:
    """A private KWin standing in for the desktop session, started through
    the keeper: its bus, Wayland socket, X display and render node."""

    def __init__(self, scratch):
        self.folder = scratch / "session"
        runtime = self.folder / "runtime"
        for part in ("config", "cache", "state", "data", "runtime", "home"):
            (self.folder / part).mkdir(parents=True, mode=0o700)
        (self.folder / "bus.conf").write_text(
            _hidden.BUS.format(folder=runtime), encoding="utf-8"
        )
        self.node = min(str(path) for path in Path("/dev/dri").glob("renderD*"))
        variables = {
            name: value
            for name, value in os.environ.items()
            if name
            not in (*_hidden.SESSION, "DBUS_SESSION_BUS_ADDRESS", *_hidden.CARDS)
            and not name.startswith("DAZEDTL_")
        }
        variables.update(
            {
                f"XDG_{part.upper()}_HOME": str(self.folder / part)
                for part in ("config", "cache", "state", "data")
            },
            XDG_RUNTIME_DIR=str(runtime),
            KWIN_RENDER_NODES=self.node,
            HOME=str(self.folder / "home"),
        )
        self.keeper = subprocess.Popen(
            [
                sys.executable,
                "-I",
                str(_hidden.KEEPER),
                str(self.folder),
                "kwin_wayland",
                "--virtual",
                "--xwayland",
                "--no-lockscreen",
                "--socket",
                "session",
                "--width",
                "640",
                "--height",
                "480",
            ],
            env=variables,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        said = json.loads(self.keeper.stdout.readline())
        self.bus, compositor = said["bus"], said["compositor"]
        deadline = time.monotonic() + 30
        number = None
        while number is None or "OpenGL renderer" not in _hidden._support(self.bus):
            if time.monotonic() > deadline:
                self.close()
                raise AssertionError("The stand-in session's KWin did not start.")
            for name in os.listdir("/tmp"):
                locked = name.startswith(".X") and name.endswith("-lock")
                if locked and _hidden._read("/tmp", name) == str(compositor):
                    number = name[2:-5]
            time.sleep(0.1)
        while not _hidden._answers(number, deadline):
            time.sleep(0.1)
        self.display = f":{number}"
        self.wayland = str(runtime / "session")

    def close(self):
        for stream in (self.keeper.stdin, self.keeper.stdout):
            if stream:
                stream.close()
        self.keeper.wait(10)


class Spy:
    """What the looks of a test started: each hidden display and the game's
    processes it found."""

    def __init__(self, test):
        self.displays, self.game = [], set()
        start, game = _hidden.Display._start, _linux.Desktop.game

        def started(display, *arguments):
            # Kept also when the display's start is stopped or fails.
            self.displays.append(display)
            return start(display, *arguments)

        def found(desktop):
            keys = game(desktop)
            self.game |= keys
            return keys

        for patched in (
            mock.patch.object(_hidden.Display, "_start", started),
            mock.patch.object(_linux.Desktop, "game", found),
        ):
            patched.start()
            test.addCleanup(patched.stop)


def alive(pid, start=None):
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read()
    except OSError:
        return False
    fields = stat[stat.rindex(b")") + 2 :].split()
    return fields[0] != b"Z" and (start is None or int(fields[19]) == start)


@unittest.skipUnless(KWIN, "Needs DAZEDTL_TEST_KWIN and KWin with Xwayland.")
class KWinTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(os.path.realpath(scratch.name))
        for part in ("home", "run", "share/applications", "config", "empty", "tmp"):
            (self.scratch / part).mkdir(parents=True, mode=0o700)
        self.session = Session(self.scratch)
        self.addCleanup(self.session.close)
        self.opener()
        variables = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("DAZEDTL_", "ORIGINAL_XDG"))
            and name not in _hidden.CARDS
        }
        variables.update(
            DBUS_SESSION_BUS_ADDRESS=self.session.bus,
            WAYLAND_DISPLAY=self.session.wayland,
            DISPLAY=self.session.display,
            XDG_SESSION_TYPE="wayland",
            XDG_CURRENT_DESKTOP="KDE",
            XDG_RUNTIME_DIR=str(self.scratch / "run"),
            HOME=str(self.scratch / "home"),
            XDG_DATA_HOME=str(self.scratch / "share"),
            XDG_CONFIG_HOME=str(self.scratch / "config"),
            XDG_DATA_DIRS=str(self.scratch / "empty"),
            XDG_CONFIG_DIRS=str(self.scratch / "empty"),
            TMPDIR=str(self.scratch / "tmp"),
            # The game keeps a variable that picks its card; the hidden
            # display's compositor never takes it.
            DRI_PRIME="1",
        )
        variables.pop("XAUTHORITY", None)
        for patched in (
            mock.patch.dict(os.environ, variables, clear=True),
            mock.patch.multiple(game_launch, **QUICK),
            # A virtual screen has no connector: the session's card is known.
            mock.patch.object(_hidden, "_node", lambda _name: self.session.node),
        ):
            patched.start()
            self.addCleanup(patched.stop)
        self.spy = Spy(self)

    def opener(self, prefix=""):
        (self.scratch / "share/applications/standin.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Stand-in opener\n"
            f'Exec={prefix}"{sys.executable}" "{STANDIN}" %f\n',
            encoding="utf-8",
        )
        (self.scratch / "config/mimeapps.list").write_text(
            "[Default Applications]\n"
            "application/vnd.microsoft.portable-executable=standin.desktop\n",
            encoding="utf-8",
        )

    def game(self, **settings):
        folder = self.scratch / f"game{len(list(self.scratch.glob('game*')))}"
        folder.mkdir()
        program = folder / "Game.exe"
        program.write_bytes(b"MZ" + bytes(126))
        if settings:
            (folder / "standin-window.json").write_text(
                json.dumps(settings), encoding="utf-8"
            )
        return folder, program

    def look(self, folder, program, **options):
        return game_launch.look(program, folder, folder / "capture.png", **options)

    def watched(self):
        """Every window the session's own display ever shows while the test
        runs, read only."""
        shown, done = set(), threading.Event()
        real = X11(self.session.display)

        def watch():
            while not done.is_set():
                pids = {int(entry) for entry in os.listdir("/proc") if entry.isdigit()}
                shown.update(window.caption for window in real.windows(pids))
                time.sleep(0.05)

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()

        def stop():
            done.set()
            thread.join(5)
            real.close()

        return shown, stop

    def assertLeftNothing(self, seconds=8):
        """No hidden display a test's look started, nor its bus, Xwayland,
        game, socket, lock or folder, is left."""
        self.assertTrue(self.spy.displays)

        def grouped(pgid):
            found = []
            for entry in os.listdir("/proc"):
                with contextlib.suppress(OSError, ValueError):
                    if alive(entry) and os.getpgid(int(entry)) == pgid:
                        found.append(entry)
            return found

        def left():
            found = []
            for display in self.spy.displays:
                group = grouped(display.group) if display.group else []
                number = display.name.lstrip(":")
                lock = Path(f"/tmp/.X{number}-lock")
                found += [f"process {pid} of the display" for pid in group]
                if alive(display.compositor):
                    found.append("its KWin")
                if lock.exists() and _hidden._read("/tmp", lock.name) == str(
                    display.compositor
                ):
                    found.append(str(lock))
                if not lock.exists() and Path(f"/tmp/.X11-unix/X{number}").exists():
                    found.append(f"the socket of {display.name}")
                if display.folder and display.folder.exists():
                    found.append(str(display.folder))
            found += [
                f"game process {pid}"
                for pid, start in self.spy.game
                if alive(pid, start)
            ]
            found += [path.name for path in (self.scratch / "run").iterdir()]
            return found

        deadline = time.monotonic() + seconds
        while left() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(left(), [])
        # The display's own files never reached the home folder.
        home = self.scratch / "home"
        self.assertEqual(
            sorted({path.relative_to(home).parts[:3] for path in home.rglob("*")}), []
        )

    def test_a_look_reads_the_game_on_a_hidden_display_and_shows_none_of_it_on_the_real_one(
        self,
    ):
        folder, program = self.game(title="Hidden stand-in")
        shown, stop = self.watched()
        environments = []
        found = _linux.Desktop.game

        def game(desktop):
            keys = found(desktop)
            for pid, _start in keys:
                with contextlib.suppress(OSError):
                    environments.append(Path(f"/proc/{pid}/environ").read_bytes())
            return keys

        try:
            with mock.patch.object(_linux.Desktop, "game", game):
                answer = self.look(folder, program)
        finally:
            stop()
        self.assertEqual(
            (answer["screen"], answer["outcome"], answer["picture"]["blank"]),
            (game_launch.HIDDEN, "seen", False),
        )
        self.assertEqual(answer["window"]["caption"], "Hidden stand-in")
        self.assertTrue((folder / "capture.png").is_file())
        self.assertEqual(
            [entry["screen"] for entry in answer["tried"]], [game_launch.HIDDEN]
        )
        self.assertEqual(shown, set())
        # The game got the hidden display's sockets and bus, and its card.
        display = self.spy.displays[0]
        self.assertTrue(environments)
        for variables in environments:
            entries = set(variables.split(b"\0"))
            self.assertIn(f"DISPLAY={display.name}".encode(), entries)
            self.assertIn(f"DBUS_SESSION_BUS_ADDRESS={display.bus}".encode(), entries)
            self.assertIn(b"DRI_PRIME=1", entries)
            self.assertNotIn(f"DISPLAY={self.session.display}".encode(), entries)
        self.assertLeftNothing()

    def test_a_blank_hidden_display_reports_while_the_real_screen_is_locked(self):
        folder, program = self.game(picture="blank")
        with mock.patch.object(_hidden, "dark", lambda: "locked"):
            answer = self.look(folder, program)
        self.assertEqual(
            (answer["screen"], answer["outcome"], answer["picture"]["blank"]),
            (game_launch.HIDDEN, "seen", True),
        )
        self.assertEqual(
            [(entry["screen"], entry["outcome"]) for entry in answer["tried"]],
            [(game_launch.HIDDEN, "seen"), (game_launch.SCREEN, "cannot-look")],
        )
        self.assertIn("The real screen is locked", answer["summary"])
        self.assertLeftNothing()

    def test_a_game_set_to_protons_wayland_driver_is_looked_at_on_the_real_screen(self):
        # Faugus's "wayland-driver" sets it for the game alone.
        self.opener("env PROTON_ENABLE_WAYLAND=1 ")
        folder, program = self.game()
        answer = self.look(folder, program)
        hidden, real = answer["tried"]
        self.assertEqual(hidden["outcome"], "cannot-look")
        self.assertIn("Proton's Wayland driver", hidden["summary"])
        self.assertEqual(
            (answer["screen"], real["outcome"]), (game_launch.SCREEN, "seen")
        )
        self.assertLeftNothing()

    def test_a_game_that_opens_on_the_real_screen_ends_the_hidden_displays_look(
        self,
    ):
        # As a game that joins a Wine session already running does, with
        # that session's display: the look closes it and says so.
        self.opener(f"env DISPLAY={self.session.display} ")
        folder, program = self.game(title="Leaked")
        with mock.patch.object(_hidden, "dark", lambda: "locked"):
            answer = self.look(folder, program)
        hidden, real = answer["tried"]
        self.assertEqual(hidden["outcome"], "cannot-look")
        self.assertIn("opened its window on the real screen", hidden["summary"])
        self.assertEqual(real["outcome"], "cannot-look")
        # The game ran there and no picture was taken, which the look says
        # over a real screen that started nothing (game_launch `_answer`).
        self.assertEqual(answer["screen"], game_launch.HIDDEN)
        self.assertEqual(
            (answer["start"]["ran"], answer["start"]["ended"]), (True, "forced")
        )
        self.assertLeftNothing()

    def test_a_look_that_gives_way_takes_the_hidden_display_down(self):
        # Stopped while the display starts, and once the game's window shows.
        for moment in ("Starting a hidden display", "Found the window"):
            with self.subTest(moment=moment):
                folder, program = self.game(stays=True)
                said, stops = [], []

                def stopped(moment=moment, said=said, stops=stops):
                    if any(moment in message for message in said):
                        stops.append(time.monotonic())
                    return bool(stops)

                with self.assertRaises(InterruptedError):
                    self.look(folder, program, stopped=stopped, progress=said.append)
                # The app ends a stopped worker four seconds after asking.
                self.assertLess(time.monotonic() - stops[0], 4)
                self.assertLeftNothing()

    def test_a_display_whose_keeper_was_ended_by_force_is_swept_whole(self):
        # Nothing ends a display whose keeper itself was killed but the next
        # look's sweep, which never takes one whose keeper is at work.
        plan = Start(["opener"], str(self.scratch), "opened", True)
        display = _hidden.Display(plan, lambda: False, lambda _message: None)
        folder = display.folder
        assert display.keeper is not None and folder is not None
        try:
            old = time.time() - 2 * _hidden.START_SECONDS
            os.utime(folder, (old, old))
            _hidden._sweep(folder.parent)
            self.assertTrue(display.alive())
            os.kill(display.keeper.pid, signal.SIGKILL)
            display.keeper.wait()
            _hidden._sweep(folder.parent)
            deadline = time.monotonic() + 5
            while alive(display.compositor) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertFalse(alive(display.compositor))
            self.assertFalse(folder.exists())
        finally:
            display.close(hurried=True)
        self.assertLeftNothing()

    def test_a_look_whose_worker_is_killed_leaves_nothing_behind(self):
        # The app ends a worker by force when it does not stop in time, and
        # a crash ends it any moment.
        folder, program = self.game(stays=True)
        script = f"""
import json, sys
sys.path.insert(0, {str(Path(game_launch.__file__).parents[2])!r})
from dazedtl import game_launch
from dazedtl.game_launch import _hidden, _linux
_hidden._node = lambda _name: {self.session.node!r}
display, game = _hidden.Display, _linux.Desktop.game
def started(*arguments):
    made = display(*arguments)
    print(json.dumps({{"display": [made.name, made.compositor, made.group, str(made.folder)]}}), flush=True)
    return made
def found(desktop):
    keys = game(desktop)
    print(json.dumps({{"game": sorted(keys)}}), flush=True)
    return keys
_hidden.Display, _linux.Desktop.game = started, found
game_launch.look({str(program)!r}, {str(folder)!r}, {str(folder / "c.png")!r},
    progress=lambda message: print(json.dumps({{"said": message}}), flush=True))
"""
        worker = subprocess.Popen(
            [sys.executable, "-I", "-c", script], stdout=subprocess.PIPE, text=True
        )
        displays, keys = [], set()
        try:
            for line in worker.stdout or ():
                said = json.loads(line)
                if "display" in said:
                    displays.append(said["display"])
                keys |= {tuple(key) for key in said.get("game", [])}
                if "Found the window" in said.get("said", ""):
                    break
        finally:
            worker.send_signal(signal.SIGKILL)
            worker.wait()
            if worker.stdout:
                worker.stdout.close()
        self.assertTrue(displays and keys)
        for name, compositor, group, folder_name in displays:
            self.spy.displays.append(
                types.SimpleNamespace(
                    name=name,
                    compositor=compositor,
                    group=group,
                    folder=Path(folder_name),
                )
            )
        self.spy.game |= keys
        self.assertLeftNothing()


if __name__ == "__main__":
    unittest.main()
