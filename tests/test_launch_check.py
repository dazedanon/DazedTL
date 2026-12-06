"""The launch check: game_launch starts a stand-in game the way a
double-click does and reads its window, and translation/launch_check keeps
what it saw as a record bound to the patch's files.

The windows are real. On Windows they open on the desktop. On Linux they
open on the X display DAZEDTL_TEST_X_DISPLAY names, a private one and never
the desktop's, such as one xvfb-run starts, and are skipped without it.
"""

import contextlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch
from dazedtl.translation import launch_check
from dazedtl.translation.jobs import Jobs, RunStore
from PIL import Image

STANDIN = Path(__file__).resolve().parents[1] / "scripts/testkit/standin_game.py"
_spec = importlib.util.spec_from_file_location("standin_game", STANDIN)
assert _spec and _spec.loader
standin_game = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(standin_game)

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
if WINDOWS:
    import ctypes
    from ctypes import wintypes

    from dazedtl.game_launch import _windows
# Where a look first starts the game: a desktop of its own on Windows 10 and
# later, nobody's screen.
OWN = WINDOWS and game_launch._ways()[0] == game_launch.DESKTOP
# A look's waits, shortened: the stand-in draws at once.
QUICK = {
    "POLL_SECONDS": 0.05,
    "LOOK_SECONDS": 0.1,
    "WINDOW_SECONDS": 8,
    "SETTLE_SECONDS": 4,
    "GONE_SECONDS": 0.3,
    "CLOSE_SECONDS": 0.4,
    "END_SECONDS": 4,
}
state: dict = {"display": None}


def setUpModule():
    if LINUX:
        state["display"] = os.environ.get("DAZEDTL_TEST_X_DISPLAY")


class Games(unittest.TestCase):
    """Stand-in games in a scratch folder, started as this system starts
    them: on Linux a Windows program the stand-in is set to open, on
    Windows the stand-in itself."""

    def setUp(self):
        if not WINDOWS and not state["display"]:
            self.skipTest("Needs DAZEDTL_TEST_X_DISPLAY naming a private X display.")
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(os.path.realpath(scratch.name))
        self.temporary = self.scratch / "tmp"
        self.temporary.mkdir()
        variables = {"TEMP": str(self.temporary), "TMP": str(self.temporary)}
        removed = []
        if LINUX:
            empty = self.scratch / "empty"
            applications = self.scratch / "share/applications"
            applications.mkdir(parents=True)
            (self.scratch / "config").mkdir()
            empty.mkdir()
            (applications / "standin.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Stand-in opener\n"
                f'Exec="{sys.executable}" "{STANDIN}" %f\n',
                encoding="utf-8",
            )
            (self.scratch / "config/mimeapps.list").write_text(
                "[Default Applications]\n"
                "application/vnd.microsoft.portable-executable=standin.desktop\n",
                encoding="utf-8",
            )
            variables.update(
                DISPLAY=state["display"],
                XDG_SESSION_TYPE="x11",
                XDG_DATA_HOME=str(self.scratch / "share"),
                XDG_CONFIG_HOME=str(self.scratch / "config"),
                XDG_DATA_DIRS=str(empty),
                XDG_CONFIG_DIRS=str(empty),
                TMPDIR=str(self.temporary),
            )
            removed = ["WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"]
        patched = mock.patch.dict(os.environ, variables)
        patched.start()
        self.addCleanup(patched.stop)
        for name in removed:
            os.environ.pop(name, None)
        quick = mock.patch.multiple(game_launch, **QUICK)
        quick.start()
        self.addCleanup(quick.stop)
        self.started = []
        self.addCleanup(self.stop)

    def stop(self):
        for process in self.started:
            process.kill()
            process.wait()

    def game(self, name="game", **settings):
        folder = self.scratch / name
        folder.mkdir()
        if WINDOWS:
            program = standin_game.install(folder)
        else:
            program = folder / "Game.exe"
            program.write_bytes(b"MZ" + bytes(126))
        if settings:
            (folder / "standin-window.json").write_text(
                json.dumps(settings), encoding="utf-8"
            )
        return folder, program

    def by_hand(self, program):
        """Starts a stand-in as its user would have, before any check."""
        command = (
            [str(program)] if WINDOWS else [sys.executable, str(STANDIN), str(program)]
        )
        process = subprocess.Popen(command)
        self.started.append(process)
        return process

    def look(self, folder, program):
        capture = folder / "capture.png"
        return game_launch.look(program, folder, capture), capture

    def running(self, folder):
        desktop = game_launch._desktop(folder)
        try:
            return desktop.running()
        finally:
            desktop.close()

    def wait(self, done, seconds=5):
        deadline = time.monotonic() + seconds
        while not done() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(done())

    def assertLeftNothing(self, folder, pid=None):
        """No process of the game is left, nor on Windows a desktop that the
        looks of process *pid*, this one by default, made for themselves:
        Windows ends a job's processes and its desktop by itself, soon."""
        prefix = f"{_windows.PREFIX}{pid or os.getpid()}-" if WINDOWS else ""

        def left():
            return [
                *(["the game"] if self.running(folder) else []),
                *(desktops(prefix) if prefix else []),
            ]

        self.wait(lambda: not left())
        self.assertEqual(left(), [])


def desktops(prefix):
    """The desktops of this window station whose names start with *prefix*."""
    user = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.LPWSTR, wintypes.LPARAM)  # type: ignore[attr-defined]
    user.GetProcessWindowStation.restype = wintypes.HANDLE
    user.EnumDesktopsW.argtypes = [wintypes.HANDLE, each, wintypes.LPARAM]
    names: list[str] = []

    def listed(name, _unused):
        if name.startswith(prefix):
            names.append(name)
        return True

    user.EnumDesktopsW(user.GetProcessWindowStation(), each(listed), 0)
    return names


def watched():
    """Every title the real desktop shows while a look runs, read on a thread
    of its own, which Windows puts on the real desktop."""
    shown: set[str] = set()
    done = threading.Event()
    user = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
    user.EnumWindows.argtypes = [each, wintypes.LPARAM]

    def listed(window, _unused):
        if user.IsWindowVisible(window):
            title = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(window, title, 512)
            shown.add(title.value)
        return True

    def watch():
        while not done.is_set():
            user.EnumWindows(each(listed), 0)
            time.sleep(0.05)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()

    def stop():
        done.set()
        thread.join(5)

    return shown, stop


class LookTests(Games):
    def test_a_stop_while_the_game_is_closing_hurries_the_rest(self):
        # A look that had its answer still waited out a game that would not
        # close, and the app's close would have cut it off midway.
        folder, program = self.game(stays=True)
        closing: list[float] = []
        ordinary = game_launch._close

        def close(*arguments):
            closing.append(time.monotonic())
            return ordinary(*arguments)

        with (
            mock.patch.object(game_launch, "_close", close),
            mock.patch.object(game_launch, "CLOSE_SECONDS", 30),
        ):
            answer = game_launch.look(
                program, folder, folder / "capture.png", stopped=lambda: bool(closing)
            )
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertLess(time.monotonic() - closing[0], 3)
        self.assertFalse(self.running(folder))

    def test_a_drawn_window_is_read_and_the_game_closed(self):
        # The close it asks for gets its time: on a busy runner the stand-in
        # outlasted the quick wait and was ended by force.
        self.enterContext(mock.patch.object(game_launch, "CLOSE_SECONDS", 30))
        folder, program = self.game(title="生贄聖女 Stand-in")
        if OWN:
            # Read on a desktop of its own, nothing of it on the real one.
            shown, stop = watched()
            try:
                answer, capture = self.look(folder, program)
            finally:
                stop()
            self.assertNotIn("生贄聖女 Stand-in", shown)
            self.assertEqual(
                [entry["screen"] for entry in answer["tried"]], [game_launch.DESKTOP]
            )
            self.assertEqual(answer["opened"], "run directly")
            self.assertLeftNothing(folder)
        else:
            answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertEqual(answer["window"]["caption"], "生贄聖女 Stand-in")
        self.assertFalse(answer["picture"]["blank"])
        self.assertGreater(answer["picture"]["drawn"], 0.8)
        self.assertIn("生贄聖女 Stand-in", answer["summary"])
        self.assertIn("drawn", answer["summary"])
        # What the start itself showed: the game ran until asked to close.
        self.assertEqual(
            (answer["start"]["ran"], answer["start"]["ended"]), (True, "asked")
        )
        self.assertGreater(answer["start"]["seconds"], 0)
        self.assertNotIn("code", answer["start"])
        self.assertIn("closed when DazedTL asked it to", answer["summary"])
        with Image.open(capture) as picture:
            self.assertEqual(picture.size, (480, 320))
        self.assertFalse(self.running(folder))
        if LINUX:
            self.assertEqual(answer["opened"], "opened with Stand-in opener")

    def test_a_look_waits_at_least_as_long_as_the_untouched_game_took(self):
        # A Charlotte copy read "Blank picture" 7 seconds in, maybe while it
        # was still loading.
        folder, program = self.game()
        answer = game_launch.look(
            program,
            folder,
            folder / "capture.png",
            waits={game_launch._ways()[0]: 2.5, "another way": 60},
        )
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertGreaterEqual(answer["took"], 2.5)
        self.assertLess(answer["took"], game_launch.SETTLE_SECONDS)
        kept = answer["picture"]["print"]
        self.assertTrue(game_launch.alike(kept, kept))
        self.assertFalse(self.running(folder))

    def test_a_window_that_draws_nothing_reads_as_mostly_blank(self):
        folder, program = self.game(picture="blank")
        with mock.patch.object(game_launch, "SETTLE_SECONDS", 0.5):
            answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertTrue(answer["picture"]["blank"])
        self.assertIn("mostly blank", answer["summary"])
        self.assertTrue(capture.is_file())

    def test_a_window_nothing_shows_is_not_read_as_blank(self):
        # Behind a locked screen every window came out black, and the check
        # called a working game's picture blank.
        folder, program = self.game(title="Hidden stand-in", hidden=True)
        with (
            mock.patch.object(game_launch, "HIDDEN_SECONDS", 0.3),
            mock.patch.object(game_launch, "CLOSE_SECONDS", 30),
        ):
            answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "cannot-look", answer)
        self.assertEqual(answer["window"]["caption"], "Hidden stand-in")
        self.assertIn("minimized, or the screen is off or locked", answer["summary"])
        self.assertNotIn("picture", answer)
        # It took no picture, and its start still showed the game running:
        # the look's evidence of it, a status of its own (launch_gate).
        self.assertEqual(
            (answer["start"]["ran"], answer["start"]["ended"]), (True, "asked")
        )
        self.assertIn("closed when DazedTL asked it to", answer["summary"])
        self.assertFalse(capture.exists())
        self.assertFalse(self.running(folder))

    def test_only_the_games_own_window_is_ever_captured(self):
        # Another program's window is in front; the game shows none.
        _other, bystander = self.game("other", title="Somebody else's window")
        front = self.by_hand(bystander)
        self.wait(lambda: self.running(bystander.parent))
        folder, program = self.game(window=False)
        with mock.patch.object(game_launch, "WINDOW_SECONDS", 2):
            answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "no-window", answer)
        self.assertIn("no window within 2 seconds", answer["summary"])
        self.assertNotIn("window", answer)
        self.assertFalse(capture.exists())
        # The check ended the game it started and nothing else.
        self.assertFalse(self.running(folder))
        self.assertIsNone(front.poll())

    def test_a_game_already_running_is_refused_and_left_running(self):
        folder, program = self.game()
        own = self.by_hand(program)
        self.wait(lambda: self.running(folder))
        answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "running", answer)
        self.assertEqual(
            answer["summary"],
            "game is already running. Close the game, then check again.",
        )
        self.assertFalse(capture.exists())
        self.assertIsNone(own.poll())

    def test_what_a_game_ended_by_force_left_is_removed(self):
        earlier = self.temporary / "standin-game" / "earlier"
        earlier.mkdir(parents=True)
        folder, program = self.game(unpacks=True, stays=True)
        answer, _capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        # Named by its place in the temporary folder, which may hold
        # another entry of the same name.
        self.assertEqual(len(answer["removed"]), 1, answer)
        self.assertRegex(answer["removed"][0], "^standin-game/[0-9a-f]+$")
        self.assertEqual(
            [path.name for path in (self.temporary / "standin-game").iterdir()],
            ["earlier"],
        )
        # It ignored the request to close, so the look ended it.
        self.assertEqual(answer["start"]["ended"], "forced")
        self.assertIn("until DazedTL ended it", answer["summary"])
        self.assertFalse(self.running(folder))

    def test_a_game_that_closes_by_itself_leaves_nothing_behind(self):
        folder, program = self.game(unpacks=True)
        answer, _capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        # The player removed what it unpacked; the launcher's empty folder,
        # made by this launch, went with it.
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_a_window_that_drew_and_then_closed_says_so(self):
        folder, program = self.game(closes=1.5)
        # A look waits LOOK_SECONDS between pictures; the time the game ran
        # was cut to the last picture before it closed.
        with (
            mock.patch.object(game_launch, "STILL", 1000),
            mock.patch.object(game_launch, "LOOK_SECONDS", 2.0),
        ):
            answer, _capture = self.look(folder, program)
        self.assertGreaterEqual(answer["start"]["seconds"], 1.2, answer)
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertFalse(answer["picture"]["blank"])
        self.assertTrue(answer["closed"])
        self.assertIn("closed by itself", answer["summary"])
        self.assertEqual(
            (answer["start"]["ended"], answer["start"]["code"]), ("itself", 0)
        )
        self.assertIn("closed by itself, with exit code 0", answer["summary"])

    def test_a_start_that_fails_says_so_and_saves_nothing(self):
        folder, program = self.game(exit=3)
        answer, capture = self.look(folder, program)
        self.assertFalse(capture.exists())
        if LINUX:
            # What opens the program ended before any process ran it.
            self.assertEqual(answer["outcome"], "not-started", answer)
            self.assertIn("exit code 3", answer["summary"])
            self.assertEqual(answer["cause"], "game")
            self.assertEqual(
                answer["start"], {"ran": False, "ended": "itself", "code": 3}
            )
        else:
            # On Windows the program itself ran, for a moment that a look
            # may or may not have seen.
            self.assertIn(answer["outcome"], {"not-started", "no-window"}, answer)

    def test_a_stop_at_the_first_message_still_closes_the_game(self):
        # The worker stops a check by raising from any progress message, and
        # the first one came before anything was set to close the game.
        folder, program = self.game()

        def progress(_message):
            raise InterruptedError("stopped")

        with self.assertRaises(InterruptedError):
            game_launch.look(program, folder, folder / "capture.png", progress=progress)
        self.wait(lambda: not self.running(folder), seconds=2)

    def test_a_stopped_look_ends_at_once_a_game_that_will_not_close(self):
        # The app ends a stopped worker four seconds after asking, and a
        # game still being asked to close by itself outlived it.
        folder, program = self.game(stays=True)
        said: list[str] = []
        asked: list[float] = []

        def stopped():
            found = any("Found the window" in message for message in said)
            if found and not asked:
                asked.append(time.monotonic())
            return found

        with (
            mock.patch.object(game_launch, "CLOSE_SECONDS", 30),
            self.assertRaises(InterruptedError),
        ):
            game_launch.look(
                program,
                folder,
                folder / "capture.png",
                stopped=stopped,
                progress=said.append,
            )
        self.assertLess(time.monotonic() - asked[0], 3)
        self.assertFalse(self.running(folder))
        self.assertLeftNothing(folder)

    def test_a_look_stopped_before_its_start_starts_no_game(self):
        # A look that gives way while it is still getting ready started the
        # game only to end it.
        folder, program = self.game()
        said: list[str] = []
        with self.assertRaises(InterruptedError):
            game_launch.look(
                program,
                folder,
                folder / "capture.png",
                stopped=lambda: True,
                progress=said.append,
            )
        self.assertEqual(said, [])
        self.assertFalse(self.running(folder))

    def test_the_game_a_look_started_is_closed_before_whoever_asked_goes_on(self):
        # A look held its project for as long as its game ran. Now whoever
        # starts something is let through, and must never meet the game's
        # open files: the stand-in keeps its program file mapped, and will
        # not close when asked.
        folder, program = self.game(stays=True)
        store = RunStore(self.scratch / "profile")
        manager = Jobs(store.workspace, False)
        self.addCleanup(manager.close)
        job = store.create(
            "project",
            {
                "version": 1,
                "kind": "operation",
                "action": launch_check.ACTION,
                "source": str(folder),
                "arguments": {"executable": program.name},
            },
        )
        job.update(status="running")
        store.save(job)
        said: list[str] = []

        def look():
            with contextlib.suppress(InterruptedError):
                launch_check.run(
                    folder,
                    program.name,
                    [],
                    lambda: store.stopped(job["id"]),
                    said.append,
                )

        class Worker:
            """The look's worker, as a thread of this test."""

            def __init__(self):
                self.thread = threading.Thread(target=look)
                self.thread.start()

            def poll(self):
                return None if self.thread.is_alive() else 0

        manager.processes[job["id"]] = Worker()
        self.wait(lambda: any("Found the window" in line for line in said), 15)
        self.assertTrue(self.running(folder))
        if WINDOWS:
            with self.assertRaises(OSError), open(program, "r+b"):
                pass
        with mock.patch.object(game_launch, "CLOSE_SECONDS", 30):
            self.assertFalse(manager.running("project"))
        # Answered only now: the game is gone and its file is free to write.
        self.assertFalse(self.running(folder))
        with open(program, "r+b"):
            pass
        self.assertEqual(store.record(job["id"])["status"], "stopped")
        self.assertFalse((folder / launch_check.RECORD).exists())


@unittest.skipUnless(WINDOWS, "How Windows opens a file.")
class WindowsStartTests(Games):
    def test_a_program_that_cannot_run_is_the_games_own_cause(self):
        folder, program = self.game()
        program.write_bytes(b"MZ" + bytes(62))
        answer, _capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "not-started", answer)
        self.assertEqual(answer["cause"], "game", answer)


@unittest.skipUnless(OWN, "Windows 10 and later's desktop of a look's own.")
class OwnDesktopTests(Games):
    """What a look on a desktop of its own cannot start there, leaves to
    the real desktop, and leaves behind."""

    def own(self):
        """The hidden desktop alone, so no real desktop is tried after it."""
        return mock.patch.object(game_launch, "_ways", lambda: (game_launch.DESKTOP,))

    def test_a_look_whose_worker_is_killed_leaves_nothing_behind(self):
        # The app ends a worker by force when it does not stop in time, and
        # a crash ends it any moment; a game left would run where nobody sees.
        folder, program = self.game(stays=True)
        script = f"""
import json, os, sys
sys.path.insert(0, {str(Path(game_launch.__file__).parents[2])!r})
from dazedtl import game_launch
# A virtual environment's python.exe runs the look in a process of its own.
print(json.dumps(os.getpid()), flush=True)
game_launch.look({str(program)!r}, {str(folder)!r}, {str(folder / "c.png")!r},
    progress=lambda message: print(json.dumps(message), flush=True))
"""
        worker = subprocess.Popen(
            [sys.executable, "-I", "-c", script],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        looking = 0
        try:
            for line in worker.stdout or ():
                said = json.loads(line)
                looking = looking or said
                if "Found the window" in str(said):
                    break
            self.assertTrue(self.running(folder))
            self.assertTrue(desktops(f"{_windows.PREFIX}{looking}-"))
        finally:
            if looking:
                with contextlib.suppress(OSError):
                    os.kill(looking, signal.SIGTERM)
            worker.kill()
            worker.wait()
            if worker.stdout:
                worker.stdout.close()
        self.assertLeftNothing(folder, looking)

    def test_a_file_from_the_internet_is_left_to_the_real_desktop(self):
        # A double-click may stop it at SmartScreen, which nobody would see.
        folder, program = self.game()
        with open(f"{program}:Zone.Identifier", "w", encoding="ascii") as zone:
            zone.write("[ZoneTransfer]\r\nZoneId=3\r\n")
        with self.own():
            answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "cannot-look", answer)
        self.assertIn("came from the internet", answer["summary"])
        self.assertNotIn("started_at", answer)
        self.assertFalse(capture.exists())

    def test_a_game_that_opens_on_the_real_desktop_ends_the_look_there(self):
        # A launcher that hands the start to a program on the real desktop;
        # its window there stayed until a close it was never asked for timed
        # out.
        folder, program = self.game(title="Handed", hands="WinSta0\\Default")
        began = time.monotonic()
        with self.own(), mock.patch.object(game_launch, "CLOSE_SECONDS", 30):
            answer, capture = self.look(folder, program)
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual(answer["outcome"], "cannot-look", answer)
        self.assertIn("opened its window on the real desktop", answer["summary"])
        self.assertFalse(capture.exists())
        self.assertLeftNothing(folder)

    def test_a_locked_windows_keeps_the_real_desktop_out_of_a_look(self):
        # Windows' lock test never saw a lock (SC5): a look on the locked real
        # desktop drew there, which may read blank on a real graphics card.
        self.assertEqual(_windows.dark(), "")
        folder, program = self.game(picture="blank")
        with (
            mock.patch.object(_windows, "dark", lambda: "locked"),
            mock.patch.object(game_launch, "SETTLE_SECONDS", 0.5),
        ):
            answer, _capture = self.look(folder, program)
        # The hidden desktop does not depend on the lock.
        self.assertEqual(
            [(entry["screen"], entry["outcome"]) for entry in answer["tried"]],
            [(game_launch.DESKTOP, "seen"), (game_launch.SCREEN, "cannot-look")],
        )
        self.assertEqual(answer["tried"][1]["dark"], "locked")
        # Looked at alone, the real desktop shows no picture behind the lock.
        folder, program = self.game("alone")
        with (
            mock.patch.object(_windows, "dark", lambda: "locked"),
            mock.patch.object(game_launch, "_ways", lambda: (game_launch.SCREEN,)),
            mock.patch.object(game_launch, "HIDDEN_SECONDS", 0.3),
        ):
            answer, capture = self.look(folder, program)
        self.assertEqual(
            (answer["outcome"], answer.get("hidden")), ("cannot-look", True)
        )
        self.assertFalse(capture.exists())
        self.assertLeftNothing(folder)


@unittest.skipUnless(LINUX, "How Linux desktops open a file.")
class OpenerTests(Games):
    def test_no_application_for_windows_programs_is_not_a_start(self):
        folder, program = self.game()
        (self.scratch / "config/mimeapps.list").unlink()
        answer, capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "not-started", answer)
        self.assertIn("No application on this computer", answer["summary"])
        self.assertEqual(answer["cause"], "computer")
        self.assertFalse(capture.exists())

    def test_a_file_that_cannot_be_run_is_the_games_own_cause(self):
        folder, program = self.game()
        for head in (b"GIF89a", b"#!/bin/sh\n", None):
            if head is None:
                program.unlink()
            else:
                program.write_bytes(head)
            answer, _capture = self.look(folder, program)
            self.assertEqual(answer["outcome"], "not-started", answer)
            self.assertEqual(answer["cause"], "game", answer)

    def test_an_opener_that_takes_no_file_or_a_terminal_is_this_computers(self):
        folder, program = self.game()
        entry = self.scratch / "share/applications/standin.desktop"
        for line in ("Exec=true", "Exec=true %f\nTerminal=true", "Exec=/nowhere %f"):
            entry.write_text(
                f"[Desktop Entry]\nType=Application\nName=Opener\n{line}\n",
                encoding="utf-8",
            )
            answer, _capture = self.look(folder, program)
            self.assertEqual(answer["outcome"], "not-started", answer)
            self.assertEqual(answer["cause"], "computer", answer)

    def hands_off(self):
        """The opener becomes a launcher that hands the game to a runner of
        its own and ends at once, as Faugus does."""
        (self.scratch / "share/applications/standin.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Stand-in launcher\n"
            'Exec=sh -c \'setsid sh -c "sleep 0.5; exec \\"$0\\" \\"$1\\" '
            f'\\"$2\\"" "$0" "$1" "$2" &\' "{sys.executable}" "{STANDIN}" %f\n',
            encoding="utf-8",
        )

    def test_a_launcher_that_hands_the_game_on_and_ends_is_waited_for(self):
        # The game came up after the check had answered that it never started.
        self.hands_off()
        folder, program = self.game()
        answer, _capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertFalse(self.running(folder))

    def test_a_look_that_ends_early_leaves_no_game_to_come_up(self):
        self.hands_off()
        folder, program = self.game()
        with self.assertRaises(InterruptedError):
            game_launch.look(
                program, folder, folder / "capture.png", stopped=lambda: True
            )
        time.sleep(0.7)
        self.assertFalse(self.running(folder))

    def test_a_program_of_this_system_runs_directly(self):
        folder = self.scratch / "native"
        folder.mkdir()
        program = standin_game.install(folder, "Game.sh")
        answer, _capture = self.look(folder, program)
        self.assertEqual(answer["outcome"], "seen", answer)
        self.assertEqual(answer["opened"], "run directly")
        self.assertFalse(self.running(folder))

    def test_the_default_application_wins_over_one_that_only_claims_the_type(self):
        from dazedtl.game_launch import _linux

        applications = self.scratch / "share/applications"
        (applications / "claims.desktop").write_text(
            "[Desktop Entry]\nName=Claims\nExec=claims %f\n", encoding="utf-8"
        )
        (applications / "mimeinfo.cache").write_text(
            "[MIME Cache]\napplication/x-ms-dos-executable=claims.desktop;\n",
            encoding="utf-8",
        )
        self.assertEqual(
            _linux._handler(_linux.WINDOWS_PROGRAM).name, "standin.desktop"
        )
        (self.scratch / "config/mimeapps.list").write_text(
            "[Removed Associations]\napplication/x-ms-dos-executable=claims.desktop;\n",
            encoding="utf-8",
        )
        self.assertIsNone(_linux._handler(_linux.WINDOWS_PROGRAM))

    def test_an_exec_line_takes_the_file_where_its_field_code_stands(self):
        from dazedtl.game_launch import _linux

        target = Path("/games/My Game/Game.exe")
        entry = {"Exec": 'env A=1 "/opt/run it" --file=%f %i %c %%', "Name": "Run It"}
        self.assertEqual(
            _linux._command(Path("/x/run.desktop"), entry, target),
            ["env", "A=1", "/opt/run it", "--file=" + str(target), "Run It", "%"],
        )


@unittest.skipUnless(LINUX, "Linux desktops DazedTL cannot read.")
class CannotLookTests(unittest.TestCase):
    def look(self, **variables):
        with TemporaryDirectory() as scratch:
            kept = {
                name: value
                for name, value in os.environ.items()
                if name
                not in {"DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "PATH"}
                and "DESKTOP" not in name
                and not name.startswith("DAZEDTL_TEST_")
            }
            # An application that opens Windows programs, so a look gets past
            # the start's plan to its display.
            applications = Path(scratch) / "share/applications"
            applications.mkdir(parents=True)
            (applications / "standin.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Stand-in opener\n"
                f'Exec="{sys.executable}" "{STANDIN}" %f\n',
                encoding="utf-8",
            )
            (Path(scratch) / "mimeapps.list").write_text(
                "[Default Applications]\n"
                "application/vnd.microsoft.portable-executable=standin.desktop\n",
                encoding="utf-8",
            )
            kept.update(
                XDG_DATA_HOME=str(Path(scratch) / "share"),
                XDG_CONFIG_HOME=scratch,
                XDG_DATA_DIRS=str(applications),
                XDG_CONFIG_DIRS=str(applications),
            )
            with mock.patch.dict(os.environ, {**kept, **variables}, clear=True):
                program = Path(scratch) / "Game.exe"
                program.write_bytes(b"MZ")
                return game_launch.look(program, scratch, Path(scratch) / "c.png")

    def test_a_session_without_a_display_cannot_look(self):
        answer = self.look(PATH=os.environ.get("PATH", ""))
        self.assertEqual(answer["outcome"], "cannot-look")
        self.assertEqual(
            answer["summary"],
            "DazedTL cannot look at windows here: this session has no display "
            "(neither DISPLAY nor WAYLAND_DISPLAY is set).",
        )

    def test_a_missing_tool_is_named_at_once_for_each_way(self):
        # KDE Plasma's Wayland session tries a hidden display, then the
        # real screen, and each needs tools of its own.
        with TemporaryDirectory() as empty:
            began = time.monotonic()
            answer = self.look(
                PATH=empty,
                XDG_SESSION_TYPE="wayland",
                XDG_CURRENT_DESKTOP="KDE",
                WAYLAND_DISPLAY="wayland-none",
            )
        self.assertEqual(answer["outcome"], "cannot-look")
        self.assertEqual(answer["screen"], game_launch.SCREEN)
        self.assertEqual(
            answer["summary"],
            "A hidden display needs kwin_wayland, which is not installed. Real "
            "screen: dbus-send is not installed.",
        )
        self.assertEqual(
            [entry["screen"] for entry in answer["tried"]],
            [game_launch.HIDDEN, game_launch.SCREEN],
        )
        self.assertLess(time.monotonic() - began, 1)

    def test_wayland_without_plasma_or_x11_cannot_look(self):
        answer = self.look(
            PATH=os.environ.get("PATH", ""),
            XDG_SESSION_TYPE="wayland",
            XDG_CURRENT_DESKTOP="GNOME",
            WAYLAND_DISPLAY="wayland-none",
        )
        self.assertEqual(answer["outcome"], "cannot-look")
        self.assertIn("only on KDE Plasma", answer["summary"])


SCREEN = game_launch.SCREEN


def way_saw(summary, drawn=None, **more):
    """What one way's look returned: a window whose picture is *drawn* that
    share, or with no *drawn*, the outcome in *more*."""
    if drawn is None:
        return {"summary": summary, **more}
    picture = {"drawn": drawn, "blank": drawn < game_launch.BLANK, "width": 4}
    return {"outcome": "seen", "summary": summary, "picture": picture, **more}


class WaysTests(unittest.TestCase):
    """On KDE Plasma's Wayland session a look tries a hidden display, then
    the real screen while it is on and unlocked (plan section 8), and on
    Windows a hidden desktop by the same rules (DesktopWaysTests); each way's
    own look is stood in for, with the picture it would have saved."""

    hidden = game_launch.HIDDEN

    def look(self, saw, dark="", left=()):
        """A look whose ways return *saw*, by way; *dark* is what the real
        screen's state reads, and *left* the pictures an earlier look left.
        Returns the answer, the ways looked at, the way whose picture became
        the capture and the files left beside it."""
        looked, asked = [], []

        def one(
            _program, _root, capture, _stopped, _progress, least, way, named, **_given
        ):
            looked.append((way, least, named))
            answer = dict(saw[way])
            if answer.get("outcome") == "seen":
                Image.new("RGB", (4, 4), "red" if way == self.hidden else "blue").save(
                    capture
                )
            return answer, answer.get("outcome") == "running"

        def reads():
            asked.append(True)
            return dark

        with TemporaryDirectory() as scratch:
            capture = Path(scratch) / "capture.new.png"
            for name in left:
                Image.new("RGB", (4, 4), "red").save(Path(scratch) / name)
            with (
                mock.patch.object(game_launch, "_ways", lambda: (self.hidden, SCREEN)),
                mock.patch.object(game_launch, "_look", one),
                mock.patch.object(game_launch, "_dark", reads),
            ):
                answer = game_launch.look(
                    Path(scratch) / "Game.exe",
                    scratch,
                    capture,
                    waits={self.hidden: 7.0, SCREEN: 3.0},
                )
            picture = None
            if capture.is_file():
                with Image.open(capture) as saved:
                    red = saved.convert("RGB").getpixel((0, 0)) == (255, 0, 0)
                    picture = self.hidden if red else SCREEN
            left = sorted(path.name for path in Path(scratch).iterdir())
        ways = [way for way, _least, _named in looked]
        self.assertTrue(all(named for _way, _least, named in looked))
        # Each way waits as long as the untouched game took on that way.
        self.assertEqual(
            [least for _way, least, _named in looked],
            [{self.hidden: 7.0, SCREEN: 3.0}[way] for way in ways],
        )
        self.asked = bool(asked)
        return answer, ways, picture, left

    def tried(self, answer):
        return [(entry["screen"], entry["outcome"]) for entry in answer["tried"]]

    def test_a_hidden_display_that_drew_answers_and_the_real_screen_is_left_alone(
        self,
    ):
        answer, ways, picture, left = self.look(
            {self.hidden: way_saw("Drew.", 0.9)}, dark="locked"
        )
        self.assertEqual(ways, [self.hidden])
        # Nothing of the real screen is read when no look is made there.
        self.assertFalse(self.asked)
        self.assertEqual((answer["screen"], answer["summary"]), (self.hidden, "Drew."))
        self.assertEqual(self.tried(answer), [(self.hidden, "seen")])
        self.assertEqual((picture, left), (self.hidden, ["capture.new.png"]))

    def test_a_blank_hidden_display_tries_the_real_screen_while_it_is_on(self):
        answer, ways, picture, left = self.look(
            {self.hidden: way_saw("Blank.", 0.03), SCREEN: way_saw("Drew.", 0.9)}
        )
        self.assertEqual(ways, [self.hidden, SCREEN])
        self.assertEqual(
            (answer["screen"], answer["picture"]["blank"]), (SCREEN, False)
        )
        self.assertEqual(self.tried(answer), [(self.hidden, "seen"), (SCREEN, "seen")])
        self.assertEqual(
            answer["summary"], f"{self.hidden.capitalize()}: Blank. Real screen: Drew."
        )
        self.assertEqual((picture, left), (SCREEN, ["capture.new.png"]))
        # Blank on both, the last way that could look answers.
        answer, _ways, picture, _left = self.look(
            {self.hidden: way_saw("Blank.", 0.03), SCREEN: way_saw("Blank too.", 0.04)}
        )
        self.assertEqual((answer["screen"], picture), (SCREEN, SCREEN))

    def test_a_blank_hidden_display_answers_while_the_real_screen_is_locked_or_off(
        self,
    ):
        for dark, words in (("locked", "locked"), ("off", "off")):
            answer, ways, picture, _left = self.look(
                {self.hidden: way_saw("Blank.", 0.03)}, dark=dark
            )
            self.assertEqual(ways, [self.hidden])
            self.assertEqual(
                (answer["outcome"], answer["screen"], picture),
                ("seen", self.hidden, self.hidden),
            )
            self.assertEqual(
                self.tried(answer), [(self.hidden, "seen"), (SCREEN, "cannot-look")]
            )
            # The real screen's state is kept, for a later ask to read again.
            self.assertEqual(answer["tried"][1]["dark"], dark)
            self.assertEqual(
                answer["summary"],
                f"{self.hidden.capitalize()}: Blank. The real screen is {words}, so "
                "DazedTL did not look there.",
            )

    def test_a_hidden_display_that_could_not_start_tries_the_real_screen(self):
        cannot = game_launch.CANNOT + f"the {self.hidden} did not start: no X display."
        answer, ways, picture, _left = self.look(
            {
                self.hidden: way_saw(cannot, outcome="cannot-look"),
                SCREEN: way_saw("Drew.", 0.9),
            }
        )
        self.assertEqual(ways, [self.hidden, SCREEN])
        self.assertEqual((answer["screen"], picture), (SCREEN, SCREEN))
        self.assertEqual(
            self.tried(answer), [(self.hidden, "cannot-look"), (SCREEN, "seen")]
        )
        self.assertEqual(
            answer["summary"],
            f"The {self.hidden} did not start: no X display. Real screen: Drew.",
        )

    def test_neither_way_could_look_says_each_reason(self):
        cannot = (
            game_launch.CANNOT
            + f"a {self.hidden} needs a tool, which is not installed."
        )
        for dark in ("locked", ""):
            saw = {
                self.hidden: way_saw(cannot, outcome="cannot-look"),
                SCREEN: way_saw(
                    game_launch.CANNOT + "Game.exe showed a window titled “G”, but "
                    "nothing shows it.",
                    outcome="cannot-look",
                    hidden=True,
                ),
            }
            answer, ways, picture, left = self.look(saw, dark=dark)
            self.assertEqual(ways, [self.hidden] if dark else [self.hidden, SCREEN])
            self.assertEqual(
                (answer["outcome"], answer["screen"]), ("cannot-look", SCREEN)
            )
            self.assertEqual(
                self.tried(answer),
                [(self.hidden, "cannot-look"), (SCREEN, "cannot-look")],
            )
            self.assertEqual((picture, left), (None, []))
            real = (
                "The real screen is locked, so DazedTL did not look there."
                if dark
                else "Real screen: Game.exe showed a window titled “G”, but nothing "
                "shows it."
            )
            self.assertEqual(
                answer["summary"],
                f"A {self.hidden} needs a tool, which is not installed. {real}",
            )
            # The summary gives both reasons, the hidden window's too.
            self.assertNotIn("hidden", answer)

    def test_a_start_that_took_no_picture_answers_over_a_way_that_started_nothing(
        self,
    ):
        # A hidden way on which the game ran and no picture was taken said as
        # little as a way that started nothing, and the look read "Could not
        # look" although the game had started.
        ran = way_saw(
            game_launch.CANNOT + "Game.exe showed a window titled “G”, but its "
            "picture could not be taken.",
            outcome="cannot-look",
            window={"caption": "G", "width": 4, "height": 4, "seconds": 1.0},
            start={"ran": True, "seconds": 6.0, "ended": "asked"},
        )
        answer, ways, picture, _left = self.look({self.hidden: ran}, dark="locked")
        self.assertEqual(ways, [self.hidden])
        self.assertEqual(
            (answer["outcome"], answer["screen"], picture),
            ("cannot-look", self.hidden, None),
        )
        self.assertEqual(answer["start"], ran["start"])
        self.assertEqual(
            self.tried(answer), [(self.hidden, "cannot-look"), (SCREEN, "cannot-look")]
        )
        # Each way's start is kept with what it returned.
        self.assertEqual(answer["tried"][0]["start"], ran["start"])
        # With the real screen on and no picture there either, its own start
        # answers, the later of the two.
        answer, ways, _picture, _left = self.look({self.hidden: ran, SCREEN: ran})
        self.assertEqual((ways, answer["screen"]), ([self.hidden, SCREEN], SCREEN))

    def test_a_window_that_drew_and_closed_tries_the_real_screen_and_answers_if_none_stays(
        self,
    ):
        closed = way_saw("Drew, then closed.", 0.9, closed=True)
        answer, ways, picture, _left = self.look(
            {self.hidden: closed, SCREEN: way_saw("Blank.", 0.03)}
        )
        self.assertEqual(ways, [self.hidden, SCREEN])
        self.assertEqual(
            (answer["screen"], answer.get("closed"), picture),
            (self.hidden, True, self.hidden),
        )
        answer, _ways, picture, _left = self.look(
            {self.hidden: closed, SCREEN: way_saw("Drew.", 0.9)}
        )
        self.assertEqual((answer["screen"], picture), (SCREEN, SCREEN))

    def test_a_game_already_running_answers_for_both_ways_and_names_neither(self):
        answer, ways, _picture, _left = self.look(
            {self.hidden: way_saw("Open already.", outcome="running")}
        )
        self.assertEqual(ways, [self.hidden])
        # Nothing was started on the hidden way, so no way is named.
        self.assertEqual(
            answer, {"outcome": "running", "summary": "Open already.", "screen": ""}
        )

    def test_a_picture_an_earlier_look_left_is_never_this_looks(self):
        # A worker ended by force between the two ways leaves its picture.
        answer, _ways, picture, left = self.look(
            {self.hidden: way_saw("None came.", outcome="no-window")},
            dark="locked",
            left=["capture.new.0.png", "capture.new.1.png"],
        )
        self.assertEqual(
            (answer["outcome"], answer["screen"]), ("no-window", self.hidden)
        )
        self.assertEqual((picture, left), (None, []))

    def test_a_look_held_to_hidden_ways_never_tries_the_real_screen(self):
        """A screen proof's look (translation/screen_proof): a blank hidden
        way ends it, and where no hidden way is offered it starts nothing."""
        looked = []

        def one(
            _program,
            _root,
            _capture,
            _stopped,
            _progress,
            _least,
            way,
            _named,
            **_given,
        ):
            if way == SCREEN:
                raise AssertionError("The real screen was tried.")
            looked.append(way)
            return way_saw("Blank.", 0.03), False

        for offered, ways in (((self.hidden, SCREEN), [self.hidden]), ((SCREEN,), [])):
            with (
                self.subTest(offered=offered),
                TemporaryDirectory() as scratch,
                mock.patch.object(
                    game_launch, "_ways", lambda offered=offered: offered
                ),
                mock.patch.object(game_launch, "_look", one),
            ):
                looked.clear()
                answer = game_launch.look(
                    Path(scratch) / "Game.exe",
                    scratch,
                    Path(scratch) / "c.png",
                    ways=game_launch.HIDDEN_WAYS,
                )
            self.assertEqual(looked, ways)
            if not ways:
                self.assertEqual(answer["outcome"], "cannot-look")
                self.assertIn("started nothing", answer["summary"])

    def test_one_way_answers_as_it_always_has(self):
        with (
            TemporaryDirectory() as scratch,
            mock.patch.object(game_launch, "_ways", lambda: (SCREEN,)),
            mock.patch.object(
                game_launch,
                "_look",
                lambda *_args, **_given: (
                    way_saw("None came.", outcome="no-window"),
                    False,
                ),
            ),
        ):
            answer = game_launch.look(
                Path(scratch) / "Game.exe", scratch, Path(scratch) / "c.png"
            )
        self.assertEqual(
            answer,
            {"outcome": "no-window", "summary": "None came.", "screen": SCREEN},
        )


class DesktopWaysTests(WaysTests):
    """Windows 10 and later: a hidden desktop first, by the one rule."""

    hidden = game_launch.DESKTOP


class CloseTests(unittest.TestCase):
    def test_a_hurried_close_does_not_wait_out_a_game_that_outlasts_its_end(self):
        # After a stop the app ends the worker four seconds later, and each
        # wait for a forced end still ran its full ten.
        class Undying:
            def game(self):
                return {(1, 1)}

            def end(self, _keys, force=False):
                pass

            def ended(self):
                return 0

            def finish(self, _hurried=False):
                pass

            def leftovers(self):
                return []

        began = time.monotonic()
        with mock.patch.object(game_launch, "HURRIED_SECONDS", 0.3):
            self.assertEqual(game_launch._close(Undying(), True), ([], "forced", None))
        self.assertLess(time.monotonic() - began, 2)

    def test_a_start_still_at_work_when_its_game_is_gone_is_ended_not_closed_by_itself(
        self,
    ):
        # Nena through Proton's Wayland driver on a hidden display: its game
        # process was seen once, the look gave up on its window, and the
        # start, still bringing the game up, read "closed by itself".
        class Starting:
            def __init__(self):
                self.opener = None

            def game(self):
                return set()

            def ended(self):
                return self.opener

            def end(self, _keys, force=False):
                pass

            def finish(self, _hurried=False):
                self.opener = 1

            def leftovers(self):
                return []

        with mock.patch.object(game_launch, "END_SECONDS", 0.1):
            self.assertEqual(game_launch._close(Starting()), ([], "forced", None))
        done = Starting()
        done.opener = 0
        self.assertEqual(game_launch._close(done), ([], "itself", 0))

        # One whose windows nothing can read is ended at once, which it did
        # not do by itself.
        class Unreadable(Starting):
            def __init__(self):
                super().__init__()
                self.keys = {(1, 1)}

            def game(self):
                return self.keys

            def windows(self, _keys):
                raise game_launch.CannotLook("unreadable")

            def end(self, _keys, force=False):
                self.keys, self.opener = set(), 0

        self.assertEqual(game_launch._close(Unreadable()), ([], "forced", None))


class UntilTests(unittest.TestCase):
    def test_a_look_told_to_wait_for_a_file_reads_on_until_the_game_writes_it(self):
        """A screen proof's driver writes its file once it has walked its
        steps (translation/screen_proof); a picture that stands still before
        that does not end the look, and the file ends it at once."""

        class Still:
            """A game whose one window draws the same picture all along."""

            def __init__(self, until):
                self.until, self.reads = until, 0

            def game(self):
                return {(1, 1)}

            def windows(self, _keys):
                return [game_launch._model.Window(1, 1, "Still", 4, 4)]

            def picture(self, _window):
                self.reads += 1
                if self.until and self.reads == 6:
                    self.until.write_text("done", encoding="utf-8")
                return Image.new("RGB", (160, 90), (200, 30, 30)).resize((4, 4))

        with (
            TemporaryDirectory() as scratch,
            mock.patch.multiple(game_launch, **{**QUICK, "LOOK_SECONDS": 0.01}),
            mock.patch.object(game_launch, "drawn", lambda _picture: 0.9),
        ):
            until = Path(scratch) / "done.txt"
            for wanted, reads in ((None, 3), (until, 6)):
                desktop = Still(wanted)
                found, _picture = game_launch._watch(
                    desktop,
                    "Game.exe",
                    lambda: False,
                    lambda _m: None,
                    0,
                    game_launch._Ran(),
                    wanted,
                )
                self.assertEqual((found["outcome"], desktop.reads), ("seen", reads))


class EnvironmentTests(unittest.TestCase):
    def test_a_game_gets_the_sessions_variables_without_dazedtls_or_any_key(self):
        from dazedtl.game_launch._model import environment

        variables = {
            "HOME": "/home/player",
            "DISPLAY": ":7",
            "OPENAI_API_KEY": "sk-canary",
            "OPENROUTER_KEY": "canary",
            "AWS_SECRET_ACCESS_KEY": "canary",
            "GITHUB_TOKEN": "canary",
            "DAZEDTL_PROFILE": "/profile",
            "PYTHONUTF8": "1",
            "PATH": os.pathsep.join(
                ["/usr/bin", str(STANDIN.parents[2] / ".venv/bin")]
            ),
        }
        with mock.patch.dict(os.environ, variables, clear=True):
            self.assertEqual(
                environment(),
                {"HOME": "/home/player", "DISPLAY": ":7", "PATH": "/usr/bin"},
            )


class RecordTests(unittest.TestCase):
    """The saved record, with the look itself stood in for."""

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        (self.root / "Game.exe").write_bytes(b"MZ")
        (self.root / "data").mkdir()
        (self.root / "data/Map001.json").write_text("{}", encoding="utf-8")
        self.paths = ["data/Map001.json"]

    def check(self, outcome="seen", paths=None):
        def look(_program, _root, capture, **_options):
            if outcome == "seen":
                Image.new("RGB", (4, 4)).save(capture)
            return {"outcome": outcome, "summary": "It showed a window."}

        with mock.patch.object(game_launch, "look", look):
            return launch_check.run(
                self.root,
                "Game.exe",
                self.paths if paths is None else paths,
                lambda: False,
                lambda _message: None,
            )

    def test_a_check_is_kept_with_its_picture_and_reads_as_current(self):
        saved = self.check()
        self.assertEqual(saved, launch_check.read(self.root, self.paths))
        self.assertTrue(saved["current"])
        self.assertEqual(saved["executable"], "Game.exe")
        self.assertEqual(saved["capture"], launch_check.CAPTURE)
        self.assertEqual(saved["files"], 1)
        self.assertTrue((self.root / launch_check.CAPTURE).is_file())

    def test_a_look_that_tried_two_ways_reads_as_the_api_says(self):
        # --report after a look on a hidden way and the real screen broke the
        # API's contract, which had neither `tried` nor a real screen's `dark`.
        from dazedtl.api.contracts import validation

        drew = {
            "outcome": "seen",
            "summary": "Drew.",
            "screen": "hidden desktop",
            "desktop": "Windows, on a desktop of its own",
            "opened": "run directly",
            "started_at": "2026-11-30T00:00:00+00:00",
            "removed": [],
            "window": {"caption": "G", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
            "took": 2.0,
        }
        locked = {
            "outcome": "cannot-look",
            "summary": "Locked.",
            "screen": "real screen",
            "dark": "locked",
        }
        for answer in (
            {**drew, "tried": [drew]},
            {**locked, "tried": [{**locked, "screen": "hidden desktop"}, locked]},
        ):
            with (
                self.subTest(outcome=answer["outcome"]),
                mock.patch.object(game_launch, "look", lambda *_a, **_o: answer),
            ):
                launch_check.run(
                    self.root, "Game.exe", self.paths, lambda: False, lambda _m: None
                )
                validation.check_response(
                    "translation_launch_check",
                    {"check": launch_check.read(self.root, self.paths)},
                )

    def test_a_looks_start_says_whether_the_hooks_self_test_answered(self):
        # A look is a start of the game, the one the hook's self-test needs,
        # and its report said nothing of the answers, so an assistant started
        # the game again for them.
        from dazedtl.translation import hook_probes
        from dazedtl.translation.files import digest

        plugin = "BepInEx/plugins/English/English.dll"
        (self.root / plugin).parent.mkdir(parents=True)
        (self.root / plugin).write_bytes(b"MZ")
        listed = (
            '{"id": "a", "unit": "u1", "text": "はい"}\n'
            '{"id": "b", "unit": "u2", "text": "いいえ"}\n'
        ).encode()
        probes = self.root / hook_probes.PROBES
        probes.parent.mkdir(parents=True)
        probes.write_bytes(listed)
        results = self.root / hook_probes.RESULTS

        def answers(of, *ids):
            return "\n".join(
                [json.dumps({"probes": of}), *(json.dumps({"id": i}) for i in ids)]
            )

        def look(written=None, answer=None):
            def started(_program, _root, _capture, **_options):
                if written is not None:
                    results.write_text(written, encoding="utf-8")
                return answer or {
                    "outcome": "no-window",
                    "summary": "None came.",
                    "start": {"ran": True, "seconds": 9.0, "ended": "forced"},
                }

            with mock.patch.object(game_launch, "look", started):
                return launch_check.run(
                    self.root,
                    "Game.exe",
                    [*self.paths, plugin],
                    lambda: False,
                    lambda _message: None,
                )

        said = "The hook's self-test wrote"
        for written, kept, words in (
            (None, {"written": False, "answered": 0}, "no answers during this start"),
            (
                answers(digest(listed), "a"),
                {"written": True, "answered": 1},
                "answers during this start for 1 of the 2 listed probes",
            ),
            # Answers an earlier start wrote are not this one's.
            (None, {"written": False, "answered": 0}, "no answers during this start"),
            (
                answers(digest(b"earlier"), "a", "b"),
                {"written": True, "answered": 0, "earlier": True},
                "answers during this start to an earlier probe list",
            ),
            (
                "{",
                {"written": True, "answered": 0, "unread": True},
                "answers during this start that DazedTL could not read",
            ),
        ):
            with self.subTest(words=words):
                saved = look(written)
                self.assertEqual(saved["probes"], {"listed": 2, **kept})
                self.assertIn(f"{said} {words}.", saved["summary"])
                self.assertEqual(
                    launch_check.read(self.root, [*self.paths, plugin]), saved
                )
        # A look that started nothing gave the self-test no start to answer
        # on, so it says nothing of it.
        for nothing in (
            {"outcome": "running", "summary": "Open already."},
            {"outcome": "cannot-look", "summary": "Locked."},
        ):
            saved = look(answer=nothing)
            self.assertNotIn("probes", saved)
            self.assertEqual(saved["summary"], nothing["summary"])
        # A patch no hook looks its text up for has no probes to answer.
        self.assertNotIn("probes", self.check())

    def test_a_changed_patch_file_puts_the_check_out_of_date(self):
        self.check()
        (self.root / "data/Map001.json").write_text('{"a": 1}', encoding="utf-8")
        saved = launch_check.read(self.root, self.paths)
        self.assertFalse(saved["current"])
        self.assertEqual(
            saved["summary"], "It showed a window. " + launch_check.OUTDATED
        )

    def test_a_file_the_patch_gained_or_lost_puts_the_check_out_of_date(self):
        self.check(paths=[])
        self.assertTrue(launch_check.read(self.root, [])["current"])
        self.assertFalse(launch_check.read(self.root, self.paths)["current"])
        self.check()
        (self.root / "data/Map001.json").unlink()
        self.assertFalse(launch_check.read(self.root, self.paths)["current"])

    def test_a_record_naming_a_file_no_check_could_read_is_out_of_date(self):
        # The record lies in the game folder, where anything may write it.
        outside = self.root.parent / f"{self.root.name}-outside.json"
        outside.write_text("{}", encoding="utf-8")
        self.addCleanup(outside.unlink)
        self.check()
        path = self.root / launch_check.RECORD
        record = json.loads(path.read_text(encoding="utf-8"))
        info = outside.stat()
        stamp = [info.st_size, info.st_mtime_ns, "0" * 64]
        for name in (f"../{outside.name}", outside.as_posix()):
            path.write_text(
                json.dumps({**record, "files": {name: stamp}}), encoding="utf-8"
            )
            self.assertFalse(launch_check.read(self.root, [name])["current"])

    def test_a_check_that_saw_no_window_leaves_no_earlier_picture(self):
        self.check()
        saved = self.check("no-window")
        self.assertNotIn("capture", saved)
        self.assertFalse((self.root / launch_check.CAPTURE).exists())

    def test_a_check_stopped_midway_leaves_the_last_one_whole(self):
        saved = self.check()

        def stopped(*_arguments, **_options):
            raise InterruptedError

        with (
            mock.patch.object(game_launch, "look", stopped),
            self.assertRaises(InterruptedError),
        ):
            launch_check.run(
                self.root, "Game.exe", self.paths, lambda: True, lambda _message: None
            )
        self.assertEqual(launch_check.read(self.root, self.paths), saved)
        self.assertTrue((self.root / launch_check.CAPTURE).is_file())

    def test_no_check_reads_as_none(self):
        self.assertIsNone(launch_check.read(self.root, self.paths))

    def test_a_damaged_record_reads_as_no_check(self):
        self.check()
        path = self.root / launch_check.RECORD
        whole = json.loads(path.read_text(encoding="utf-8"))
        for damage in (
            {"files": {"data/Map001.json": 5}},
            {"files": {"data/Map001.json": None}},
            {"files": {"data/Map001.json": [1, 2]}},
            {"summary": None},
            {"capture": 5},
            {"executable": 7},
            {"outcome": "passed"},
            {"version": 0},
        ):
            with self.subTest(damage=damage):
                path.write_text(json.dumps({**whole, **damage}), encoding="utf-8")
                self.assertIsNone(launch_check.read(self.root, self.paths))
        path.write_text("{", encoding="utf-8")
        self.assertIsNone(launch_check.read(self.root, self.paths))

    def test_the_program_is_the_one_named_then_the_last_then_the_only_one(self):
        self.assertEqual(launch_check.choose(self.root), "Game.exe")
        (self.root / "UnityCrashHandler64.exe").write_bytes(b"MZ")
        self.assertEqual(launch_check.choose(self.root), "Game.exe")
        (self.root / "Other.exe").write_bytes(b"MZ")
        (self.root / "Game.exe").unlink()
        (self.root / "Play.exe").write_bytes(b"MZ")
        with self.assertRaisesRegex(ValueError, "Other.exe, Play.exe"):
            launch_check.choose(self.root)
        self.assertEqual(launch_check.choose(self.root, "Play.exe"), "Play.exe")
        # A missing one is looked for, which says so; one outside is refused.
        self.assertEqual(launch_check.choose(self.root, "Missing.exe"), "Missing.exe")
        with self.assertRaises(ValueError):
            launch_check.choose(self.root, "../Missing.exe")
        self.check_named("Play.exe")
        self.assertEqual(launch_check.choose(self.root), "Play.exe")
        # The one the last check started, gone, is still the one to look for.
        (self.root / "Other.exe").unlink()
        (self.root / "Play.exe").unlink()
        self.assertEqual(launch_check.choose(self.root), "Play.exe")

    def check_named(self, name):
        with mock.patch.object(
            game_launch,
            "look",
            lambda *_arguments, **_options: {"outcome": "running", "summary": "x"},
        ):
            launch_check.run(self.root, name, [], lambda: False, lambda _message: None)


if __name__ == "__main__":
    unittest.main()
