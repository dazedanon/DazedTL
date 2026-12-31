"""The platform layer keeps the Windows rules on every platform."""

import importlib
import importlib.util
import json
import os
import shutil
import stat
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dazedtl import storage, system
from dazedtl.translation.files import read_json

from tests.engine import engine_package

BACKEND = Path(__file__).resolve().parents[1] / "backend"


class PrivateStdinTests(unittest.TestCase):
    def test_children_get_the_null_device_while_the_parent_keeps_its_pipe(self):
        # On Windows a child that inherits a pipe its parent is reading blocks
        # during startup, which froze every per-file translation worker.
        script = f"""
import subprocess, sys
sys.path.insert(0, {str(BACKEND)!r})
from dazedtl.system import private_stdin
channel = private_stdin()
child = subprocess.run(
    [sys.executable, "-I", "-c", "import sys; print(repr(sys.stdin.read()))"],
    stdout=subprocess.PIPE, text=True, timeout=20, check=False,
)
print(child.stdout.strip(), repr(channel.readline()))
"""
        # Through the platform layer, so it compiles nothing into the checkout.
        result = system.run(
            [sys.executable, "-I", "-c", script],
            input="request\n",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            encoding="utf-8",
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.strip(), "'' 'request\\n'")


class SpawnTests(unittest.TestCase):
    def test_python_children_read_utf8_and_inherit_no_input(self):
        # Without -X utf8 an isolated child decoded its pipes as cp1252 on
        # Windows; an inherited input pipe froze its startup.
        result = system.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; print(sys.flags.utf8_mode, repr(sys.stdin.read()), 'ゲーム')",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.stdout.strip(), "1 '' ゲーム")

    def test_python_children_compile_where_this_process_does(self):
        # Workers ran with -B, so each compiled DazedTL and the engine again;
        # they must cache in the app's folder, never beside a release's files.
        report = "import sys; print(sys.pycache_prefix, sys.flags.dont_write_bytecode)"
        with TemporaryDirectory() as folder:
            cache = str(Path(folder, "python-cache"))
            for prefix, quiet, expected in (
                (cache, False, f"{cache} 0"),
                (None, True, "None 1"),
            ):
                with (
                    patch.object(sys, "pycache_prefix", prefix),
                    patch.object(sys, "dont_write_bytecode", quiet),
                ):
                    # The script's own arguments are not the interpreter's.
                    result = system.run(
                        [
                            sys.executable,
                            "-I",
                            "-c",
                            report,
                            "-X",
                            "pycache_prefix=x",
                            "-B",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                self.assertEqual(result.stdout.strip(), expected)

    def test_a_command_an_assistant_runs_compiles_where_this_process_does(self):
        # Commands handed to assistants, such as the Text QA CLI, ran this
        # Python without the cache, so a script importing the engine wrote
        # __pycache__ inside the install, which an update must not find.
        with TemporaryDirectory() as folder:
            install = Path(folder, "インストール folder")
            install.mkdir()
            Path(install, "engine_module.py").write_text(
                "NAME = 'engine'\n", encoding="utf-8"
            )
            script = Path(install, "tool.py")
            script.write_text(
                "import sys, engine_module\nprint(engine_module.NAME, sys.argv[1])\n",
                encoding="utf-8",
            )
            cache = Path(folder, "python-cache")
            with (
                patch.object(sys, "pycache_prefix", str(cache)),
                patch.object(sys, "dont_write_bytecode", False),
            ):
                line = system.shell_command(system.python_command(script, "it's"))
            # An assistant's shell may say to write no bytecode at all.
            environment = dict(os.environ)
            environment.pop("PYTHONDONTWRITEBYTECODE", None)
            for name, shell in _assistant_shells(line).items():
                with self.subTest(name):
                    system.remove_tree(cache, missing_ok=True)
                    result = system.run(
                        shell,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        env=environment,
                    )
                    self.assertEqual(
                        result.stdout.strip(), "engine it's", result.stderr
                    )
                    self.assertEqual(list(install.rglob("*.pyc")), [])
                    self.assertTrue(list(cache.rglob("engine_module.*.pyc")))

    @unittest.skipIf(os.name == "nt", "the shells test above runs PowerShell itself")
    def test_a_posix_shell_hands_powershell_the_command_as_written(self):
        # Claude Code without its PowerShell tool runs commands in Git Bash,
        # which cannot parse the PowerShell form an assistant is given.
        line = (
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            "& 'C:\\Users\\O''Neil (x)\\ゲーム\\python.exe' '$HOME' \"`a\" 'C:\\'"
        )
        # A stand-in powershell.exe prints each argument it gets.
        stand_in = "powershell.exe() { printf '%s\\0' \"$@\"; }\n"
        result = system.run(
            ["bash", "-c", stand_in + system._through_powershell(line)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(
            result.stdout.split("\0"),
            ["-NoProfile", "-NonInteractive", "-Command", line, ""],
            result.stderr,
        )

    def test_the_cache_keeps_only_what_a_python_in_use_reads_again(self):
        # A moved install or a replaced Python left its compiled modules in the
        # profile for good, while two installs with Pythons of their own that
        # share the profile dropped each other's at every start.
        with TemporaryDirectory() as folder:
            cache = Path(folder, "python-cache")
            with patch.object(sys, "pycache_prefix", str(cache)):
                current = Path(importlib.util.cache_from_source(system.__file__))
                moved = Path(
                    importlib.util.cache_from_source(str(Path(folder, "old/a.py")))
                )
                tag = sys.implementation.cache_tag
                used = current.with_name(current.name.replace(tag, "cpython-31"))
                replaced = current.with_name(current.name.replace(tag, "cpython-30"))
                unknown = current.with_name(current.name.replace(tag, "cpython-29"))
                for path in (current, moved, used, replaced, unknown):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"")
                Path(cache, "cpython-31.started").write_bytes(b"")
                stale = Path(cache, "cpython-30.started")
                stale.write_bytes(b"")
                old = time.time() - (system.BYTECODE_KEPT_DAYS + 1) * 86400
                os.utime(stale, (old, old))
                system.prune_bytecode()
            self.assertTrue(current.exists())
            self.assertTrue(used.exists())
            self.assertFalse(replaced.exists())
            self.assertFalse(stale.exists())
            self.assertFalse(unknown.exists())
            self.assertFalse(moved.parent.exists())
            self.assertTrue(Path(cache, f"{tag}.started").is_file())


def _assistant_shells(line):
    """Each shell an assistant may run a handed command in, as it runs line:
    on Windows PowerShell, and Git Bash handing it to PowerShell as the shell
    note says, where Git for Windows is installed."""
    if os.name != "nt":
        return {"sh": ["sh", "-c", line]}
    shells = {"PowerShell": ["powershell", "-NoProfile", "-Command", line]}
    git = shutil.which("git")
    folders = [Path(os.environ.get("ProgramFiles", "C:\\Program Files"), "Git")]
    if git:
        folders += Path(git).resolve().parents[1:3]
    bash = next(
        (
            folder / "bin/bash.exe"
            for folder in folders
            if Path(folder, "bin/bash.exe").is_file()
        ),
        None,
    )
    if bash:
        shells["Git Bash"] = [str(bash), "-c", system._through_powershell(line)]
    elif os.environ.get("GITHUB_ACTIONS"):
        raise AssertionError("CI's Windows runner has no Git Bash to test.")
    return shells


class WriteTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows has no mode bits")
    def test_new_saved_files_stay_private_and_rewrites_keep_their_mode(self):
        # The workspace's approval key and settings are written this way.
        with TemporaryDirectory() as folder:
            key = Path(folder, "approval.key")
            system.write_bytes(key, b"secret")
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            key.chmod(0o644)
            system.write_bytes(key, b"other")
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o644)
            self.assertEqual(os.listdir(folder), ["approval.key"])


class HeldFileTests(unittest.TestCase):
    def test_each_writer_waits_for_a_reader_that_holds_its_file(self):
        # Windows refuses to replace or delete a file another process reads,
        # such as the app's poll reading a run record while its worker saves.
        from desktop.backend.project import atomic_json

        rv2json = importlib.import_module(
            engine_package("util/ace").__name__ + ".rv2json"
        )
        writers = {
            "saved state": lambda path: storage.write_json(path, "new"),
            "run records": lambda path: atomic_json(path, "new"),
            "Ace data": lambda path: rv2json._replace(path, b'"new"\n'),
            "deletes": system.unlink,
            "cleanups": lambda path: system.unlink(path, ignore_errors=True),
            "renames": lambda path: system.rename(path, path.with_name("moved")),
            "folders": lambda path: system.remove_tree(path.parent),
            "folder renames": lambda path: system.rename(
                path.parent, path.parent.with_name("moved")
            ),
        }
        with TemporaryDirectory() as root:
            for name, write in writers.items():
                with self.subTest(name):
                    folder = Path(root, name)
                    folder.mkdir()
                    path = folder / "file.json"
                    path.write_bytes(b'"old"\n')
                    with system.held_open(path, attempts=3) as reader:
                        write(path)
                    self.assertEqual(reader.attempts, 0)
                    if name == "folders":
                        self.assertFalse(folder.exists())
                    elif name == "folder renames":
                        self.assertTrue(folder.with_name("moved").is_dir())
                    elif name in {"deletes", "cleanups"}:
                        self.assertEqual(os.listdir(folder), [])
                    elif name == "renames":
                        self.assertEqual(os.listdir(folder), ["moved"])
                    else:
                        self.assertEqual(json.loads(path.read_bytes()), "new")
                        self.assertEqual(os.listdir(folder), ["file.json"])

    def test_a_lock_waits_past_windows_giving_up_on_a_busy_lock(self):
        # Windows' waiting lock gives up after ten seconds with "Resource
        # deadlock avoided", which stopped parallel Text QA workers.
        from util.qa.storage import _task_lock

        class Locks:
            LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

            def __init__(self):
                self.busy, self.calls = 2, []

            def locking(self, _fd, mode, _bytes):
                self.calls.append(mode)
                if mode != self.LK_UNLCK and self.busy:
                    self.busy -= 1
                    raise OSError(36, "Resource deadlock avoided")

        locks = Locks()
        with (
            TemporaryDirectory() as root,
            patch.dict(sys.modules, {"msvcrt": locks}),
            patch.object(system, "_WINDOWS", True),
        ):
            with _task_lock(Path(root)) as got:
                self.assertTrue(got)
                self.assertEqual(locks.calls, [Locks.LK_NBLCK] * 3)
            self.assertEqual(locks.calls[-1], Locks.LK_UNLCK)
            # Without waiting it says so at once.
            locks.busy = 1
            with _task_lock(Path(root), wait=False) as got:
                self.assertFalse(got)

    def test_folder_deletes_wait_and_cleanups_leave_what_cannot_go(self):
        with TemporaryDirectory() as root:
            folder = Path(root, "empty")
            folder.mkdir()
            with system.held_open(folder, attempts=3) as reader:
                system.rmdir(folder)
            self.assertEqual(reader.attempts, 0)
            self.assertFalse(folder.exists())
            path = Path(root, "kept.tmp")
            path.write_bytes(b"")
            with system.held_open(path, attempts=8):
                system.unlink(path, ignore_errors=True)
            with system.held_open(path, attempts=8), self.assertRaises(OSError):
                system.unlink(path)
            system.rmdir(root, ignore_errors=True)
            self.assertTrue(path.exists())

    def test_each_reader_waits_for_a_writer_replacing_its_file(self):
        # Windows refuses to open a file while it is being replaced, which
        # failed a Batch estimate reading job.json as its worker saved it.
        from desktop.backend.manual import ManualJobs
        from util.freshness import Digests

        record = {"id": "run", "version": 2, "status": "done"}
        readers = {
            "bytes": system.read_bytes,
            "text": system.read_text,
            "checked JSON": read_json,
            "digests": lambda path: Digests().file(path),
            "manual runs": lambda path: ManualJobs(
                path.parents[3], threading.Lock()
            ).load_saved(),
        }
        with TemporaryDirectory() as root:
            for name, read in readers.items():
                with self.subTest(name):
                    path = Path(root, name, "manual/jobs/run/job.json")
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps(record), encoding="utf-8")
                    with system.held_open(path, attempts=3) as reader:
                        read(path)
                    self.assertEqual(reader.attempts, 0)
