"""How DazedTL and its engine touch files and start processes.

Each rule here came from a bug only Windows users saw, so code goes through
these functions instead of the os, shutil, tempfile and subprocess calls they
replace; the build rejects those calls anywhere else (pyproject.toml lists
them). The engine imports this module as util.system.

Files
- Another process reading a file, such as the app's poll or a virus scanner,
  makes Windows refuse to replace, rename or delete it ("Access is denied",
  WinError 5 or 32), so replace, rename, unlink, rmdir, remove_tree and the
  writers wait up to about two seconds for it to let go. Opening a file while
  another process replaces it fails the same way ("Permission denied", Errno
  13), so open_read, read_bytes and read_text wait too; run records such as
  job.json and plan.json are read only through them. A cleanup that may leave
  its file behind says so with ignore_errors instead of catching the error.
- Saved files are written whole through a file beside them, as UTF-8 with
  "\\n" line ends, so a crash never leaves half a file and Windows never adds
  "\\r".
- tempfile.mkdtemp's mode 0o700 becomes an owner-only ACL on Windows with
  Python 3.13+, which locks the app out of files an elevated assistant writes
  there; new_folder and staging_folder keep the parent's permissions. An old
  folder is repaired with `icacls <folder> /reset /T`.
- A path handed to translation.files.project_path is project_relative's
  forward-slash string, never str(Path), whose backslashes it rejects.
  Never project_path a file other processes may be replacing: Windows'
  realpath reads its final path twice, and a file replaced in between keeps a
  \\?\\ prefix that no longer lies inside the game folder. live_path checks
  its folder instead.

Processes
- Children never inherit standard input: on Windows a child's startup blocks
  while another process waits to read that pipe, which froze workers and Git.
  The backend and its workers also call private_stdin on themselves.
- Python children run in UTF-8 mode (-X utf8): -I ignores PYTHONUTF8, and
  without it Windows decodes pipes and JSON as cp1252, turning Japanese folder
  names into mojibake. Text pipes are read as UTF-8.
- Python children compile modules where this process does: into its
  pycache_prefix, the profile's python-cache folder the app starts the backend
  with, or nowhere when it runs with -B. Nothing may be written inside the
  install, whose files must match the release's signed manifest, and without a
  cache every worker compiled DazedTL and the engine again, about half of a
  translation worker's start on Linux. No launch passes -B or
  PYTHONDONTWRITEBYTECODE itself, which would stop its child caching. A
  command handed to an assistant, which runs it outside the app, carries the
  same options (python_command), quoted for its shell (shell_command).
  prune_bytecode drops what a moved install left in the cache, and what a
  Python that has not started for a month did, keeping the cache of another
  install with its own Python that shares the profile. On Windows without
  long paths, Python skips a compiled file whose path passes 260 characters
  and compiles that module in memory each time;
  DazedTL's own modules stay within it for an install folder of up to about
  120 characters, so only the deepest package modules of a deep install
  lose the cache.
- An assistant's shell on Windows is PowerShell: Codex runs commands only
  there, and Claude Code's PowerShell tool, on by default, is its main shell.
  PowerShell decodes a command's output in the console's ANSI code page,
  which cannot hold Japanese game text, so shell_command's form has it decode
  UTF-8. No form runs unchanged in both PowerShell and Git Bash, the shell
  Claude Code falls back on without that tool, so shell_note tells an
  assistant in Git Bash or WSL how to hand a command to PowerShell as it is.
- Console children open no window on Windows.
- Stopping a worker stops everything it started (stop_tree), or a Git command
  it waits on outlives it.
- A worker started from a filtered environment still gets the system
  variables (system_environment): without USERPROFILE and APPDATA the Anthropic
  SDK cannot find a home folder on Windows.
"""

import importlib.util
import os
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path, PurePath

__all__ = [
    "SYSTEM_VARIABLES",
    "Process",
    "Reader",
    "held_open",
    "locked",
    "new_folder",
    "open_read",
    "popen",
    "private_stdin",
    "project_relative",
    "prune_bytecode",
    "python_command",
    "read_bytes",
    "read_text",
    "remove_tree",
    "rename",
    "replace",
    "rmdir",
    "run",
    "shell_argument",
    "shell_command",
    "shell_note",
    "staging_folder",
    "stop_tree",
    "system_environment",
    "try_lock",
    "unlink",
    "write_bytes",
    "write_json",
    "write_text",
]

# Files


# Windows errors that clear once another process closes the file.
_HELD_ERRORS = {
    5,  # ERROR_ACCESS_DENIED
    32,  # ERROR_SHARING_VIOLATION
    33,  # ERROR_LOCK_VIOLATION
}
_held = {}


class _HeldOpen(PermissionError):
    """The failure held_open simulates."""


class Reader:
    """A simulated reader of one file; attempts counts the failures left."""

    def __init__(self, attempts):
        self.attempts = attempts


@contextmanager
def held_open(path, attempts=2):
    """Test seam: the next ``attempts`` reads, replaces, renames or deletes of
    ``path``, or renames or removals of a folder holding it, fail as Windows
    fails them while another process has the file open or is replacing it.
    Retries after a simulated failure do not wait.
    Yields the Reader, whose attempts reach 0 once the writer met them all.
    """
    key = _key(path)
    reader = _held[key] = Reader(attempts)
    try:
        yield reader
    finally:
        _held.pop(key, None)


def _key(path):
    return os.path.normcase(os.path.abspath(path))


# Whether file locks take Windows' byte-range locks (msvcrt), as tests set to
# check that path on any platform. A flag hides the platform from the type
# check, which runs for Windows and Linux and knows msvcrt's calls on the one
# and fcntl's on the other alone, so each such call tells it so.
_WINDOWS = os.name == "nt"


def try_lock(handle):
    """Takes an exclusive lock on the file open as *handle*, in a binary
    append mode, without waiting; False while another thread or process
    holds it. Closing the handle releases it."""
    try:
        if _WINDOWS:
            import msvcrt

            # Windows locks a byte range, so the file needs a byte.
            handle.seek(0, os.SEEK_END)
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # pyright: ignore[reportAttributeAccessIssue]
    except OSError:
        return False
    return True


@contextmanager
def locked(path, wait=True):
    """Holds an exclusive lock on the file at *path* while the block runs,
    across threads and processes, waiting while another holds it; with
    *wait* False, yields whether it got the lock instead of waiting.
    Windows' own waiting lock gives up after ten seconds with "Resource
    deadlock avoided", so there it is tried again until it is free."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if wait and not _WINDOWS:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)  # pyright: ignore[reportAttributeAccessIssue]
        elif not try_lock(handle):
            if not wait:
                yield False
                return
            while not try_lock(handle):
                time.sleep(0.05)
        try:
            yield True
        finally:
            handle.seek(0)
            if _WINDOWS:
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_UN)  # pyright: ignore[reportAttributeAccessIssue]


def _simulate_reader(path, tree=False):
    if not _held:
        return
    key = _key(path)
    for held, reader in _held.items():
        inside = held == key or (tree and held.startswith(key.rstrip(os.sep) + os.sep))
        if inside and reader.attempts:
            reader.attempts -= 1
            raise _HeldOpen(13, "Simulated reader holds the file", held)


def _retryable(error):
    if isinstance(error, _HeldOpen):
        return True
    return os.name == "nt" and (
        isinstance(error, PermissionError)
        or getattr(error, "winerror", None) in _HELD_ERRORS
    )


def _retried(operation, path, tree=False):
    delay = 0.05
    for _attempt in range(7):
        try:
            _simulate_reader(path, tree)
            return operation()
        except OSError as error:
            if not _retryable(error):
                raise
            if not isinstance(error, _HeldOpen):
                time.sleep(delay)
            delay = min(delay * 2, 0.5)
    _simulate_reader(path, tree)
    return operation()


def replace(source, target):
    """os.replace, waiting for a reader of target to let go."""
    _retried(lambda: os.replace(source, target), target)


def rename(source, target):
    """os.rename, waiting for a reader of source, or of a file inside the
    folder source names, to let go. Unlike replace it fails on Windows when
    target exists."""
    _retried(lambda: os.rename(source, target), source, tree=True)


def open_read(path):
    """open(path, "rb"), waiting for a writer replacing the file to finish."""
    return _retried(lambda: open(path, "rb"), path)


def read_bytes(path):
    """Path.read_bytes, waiting for a writer replacing the file to finish."""
    with open_read(path) as stream:
        return stream.read()


def read_text(path):
    """read_bytes decoded as UTF-8, keeping its line ends."""
    return read_bytes(path).decode("utf-8")


def unlink(path, missing_ok=False, ignore_errors=False):
    """Path.unlink, waiting for a reader to let go. ignore_errors leaves a
    file that still cannot go, for a cleanup that must not hide the error it
    cleans up after or fail what already succeeded."""
    try:
        _retried(lambda: Path(path).unlink(missing_ok=missing_ok), path)
    except OSError:
        if not ignore_errors:
            raise


def rmdir(path, missing_ok=False, ignore_errors=False):
    """Path.rmdir of an empty folder, waiting for a reader of it to let go;
    ignore_errors leaves a folder that is not empty or still cannot go."""
    try:
        _retried(lambda: os.rmdir(path), path)
    except FileNotFoundError:
        if not (missing_ok or ignore_errors):
            raise
    except OSError:
        if not ignore_errors:
            raise


def remove_tree(path, missing_ok=False, ignore_errors=False):
    """shutil.rmtree that also removes read-only files and waits for readers
    of the files inside to let go. Never follows a link out of the folder.
    ignore_errors leaves what still cannot go, for a cleanup that must not
    hide the error it cleans up after."""
    if not os.path.lexists(path):
        if missing_ok or ignore_errors:
            return
        raise FileNotFoundError(2, "No such folder", os.fspath(path))
    try:
        _retried(lambda: shutil.rmtree(path, onexc=_writable), path, tree=True)
    except OSError:
        if not ignore_errors:
            raise


def _writable(function, path, error):
    if isinstance(error, FileNotFoundError):
        return  # Already gone.
    if not isinstance(error, PermissionError) or function is os.path.islink:
        raise error
    # Windows refuses to delete read-only files, such as restored ones; a file
    # another process holds fails again, and remove_tree retries.
    os.chmod(path, stat.S_IWRITE)
    function(path)


def write_bytes(path, content, mode=0o600):
    """Replaces path's content whole: the bytes go into a file beside it,
    which then takes its place with the file's permissions. A new file gets
    mode, owner-only unless given, since workspace files such as the approval
    key and settings must stay private."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(temporary, flags, mode)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        except FileNotFoundError:
            pass
        replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # Keep the write's own error when a scanner holds the leftover.
            pass


def write_text(path, text):
    """write_bytes of text as UTF-8, keeping its "\\n" line ends."""
    write_bytes(path, text.encode("utf-8"))


def write_json(path, value):
    """write_text of value as indented JSON that keeps Japanese readable."""
    import json

    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def new_folder(parent, prefix):
    """Creates a uniquely named folder in parent that keeps its permissions,
    in place of tempfile.mkdtemp."""
    parent = Path(parent)
    for _attempt in range(100):
        folder = parent / (prefix + secrets.token_hex(8))
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return folder
    raise FileExistsError(f"No unused folder name in {parent}")


@contextmanager
def staging_folder(parent, prefix):
    """A new_folder that is removed on exit unless it was renamed away, in
    place of tempfile.TemporaryDirectory."""
    folder = new_folder(parent, prefix)
    try:
        yield folder
    finally:
        if folder.is_dir() and not folder.is_symlink():
            remove_tree(folder, missing_ok=True)


def project_relative(path, root):
    """path inside root as the forward-slash string project paths use."""
    return PurePath(path).relative_to(root).as_posix()


# Processes

# The type popen returns, for annotations.
Process = subprocess.Popen


def run(arguments, *, check=False, console=False, **options):
    """subprocess.run with the rules above; see popen."""
    return subprocess.run(
        _python_command(arguments), check=check, **_options(options, console)
    )


def popen(arguments, *, console=False, group=False, **options):
    """subprocess.Popen with the rules above.

    Standard input is the null device unless given; text pipes read UTF-8,
    replacing bytes that are not, unless an encoding is given; a command that
    starts sys.executable gets -X utf8 and this process's bytecode cache, or
    -B when it writes no bytecode; on Windows a console child opens
    no window unless console is set. group starts the child as the head of its
    own process group, so stop_tree can stop what it starts too.
    """
    options = _options(options, console)
    if group and os.name != "nt":
        options["start_new_session"] = True
    return subprocess.Popen(_python_command(arguments), **options)


def _options(options, console):
    options = dict(options)
    if "stdin" not in options and "input" not in options:
        options["stdin"] = subprocess.DEVNULL
    if (options.get("text") or options.get("universal_newlines")) and not options.get(
        "encoding"
    ):
        options["encoding"] = "utf-8"
        options.setdefault("errors", "replace")
    if os.name == "nt" and not console:
        options["creationflags"] = options.get("creationflags", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
    return options


def _python_command(arguments):
    """Adds -X utf8 and this process's bytecode rule to a command that starts
    this Python, where it does not set them."""
    if isinstance(arguments, (str, bytes)) or not arguments:
        return arguments
    arguments = list(arguments)
    if os.fspath(arguments[0]) != sys.executable:
        return arguments
    flags = _interpreter_options(arguments[1:])
    options = {
        os.fspath(flag).partition("=")[0]
        for previous, flag in pairwise(flags)
        if previous == "-X"
    }
    added = [] if "utf8" in options else ["-X", "utf8"]
    if sys.pycache_prefix and "pycache_prefix" not in options:
        added += ["-X", "pycache_prefix=" + sys.pycache_prefix]
    if sys.dont_write_bytecode and "-B" not in flags:
        added.append("-B")
    return [arguments[0], *added, *arguments[1:]]


def python_command(*arguments):
    """A command that starts this Python with arguments by the rules above,
    for a program other than this one, such as an assistant, to run."""
    return _python_command([sys.executable, *map(os.fspath, arguments)])


def shell_argument(value, windows=None):
    """Quotes one argument for an assistant's shell: PowerShell on Windows,
    sh elsewhere; *windows* names the platform when not this one."""
    text = os.fspath(value)
    if not _windows(windows):
        return shlex.quote(text)
    return "'" + text.replace("'", "''") + "'"


def shell_command(arguments, windows=None):
    """A command line for an assistant's shell that runs arguments and, on
    Windows, decodes its UTF-8 output; *windows* names the platform when
    not this one."""
    line = " ".join(shell_argument(argument, windows) for argument in arguments)
    if not _windows(windows):
        return line
    return "[Console]::OutputEncoding = [Text.Encoding]::UTF8; & " + line


def shell_note(windows=None):
    """What an assistant on Windows reads before shell_command's commands:
    they are PowerShell, and how to run one from a POSIX shell. Empty
    elsewhere; *windows* names the platform when not this one."""
    if not _windows(windows):
        return ""
    return (
        "On Windows, every command DazedTL gives here is for PowerShell: run it in PowerShell,"
        " such as Claude Code's PowerShell tool. Where your shell is Git Bash, WSL"
        " or another POSIX shell, hand the command to PowerShell exactly as written:\n"
        f"```\n{_through_powershell('<command>')}\n```\n\n"
    )


def _windows(windows):
    return os.name == "nt" if windows is None else windows


def _through_powershell(line):
    """A POSIX shell command that has PowerShell run line. The quoted here
    document passes line as one argument with no character changed, so its
    quotes, $ and Japanese reach PowerShell as written, and Git Bash leaves
    its paths alone. Its end marker is a word no command holds as a line."""
    return (
        "MSYS_NO_PATHCONV=1 powershell.exe -NoProfile -NonInteractive"
        f" -Command \"$(cat <<'END_POWERSHELL'\n{line}\nEND_POWERSHELL\n)\""
    )


# How long another Python's compiled modules stay in the cache after it last
# started: another install sharing the profile with a Python of its own keeps
# them while it is in use, and a replaced Python's leave.
BYTECODE_KEPT_DAYS = 30


def prune_bytecode():
    """Records that this Python started, then drops what no Python reads
    again from this process's pycache_prefix: compiled modules whose source
    is gone, such as a moved install's or a removed runtime's, and those of a
    Python that has not started for BYTECODE_KEPT_DAYS."""
    if not sys.pycache_prefix:
        return
    cache = Path(sys.pycache_prefix)
    # The cache leaves out a Windows path's drive letter, and a network path's
    # first separator, so each Python records the drives its installs and
    # their DazedTL run from, where a source may be.
    drives = {
        "\\" if drive.startswith("\\\\") else drive
        for drive in (
            os.path.splitdrive(path)[0]
            for path in (sys.prefix, sys.base_prefix, __file__)
        )
    }
    started = cache / _started_name(sys.implementation.cache_tag)
    try:
        write_json(started, sorted(drives | _started_drives(started)))
    except OSError:
        return  # Pruning waits for a start that can record itself.
    since = time.time() - BYTECODE_KEPT_DAYS * 86400
    tags = set()
    for marker in cache.glob(_started_name("*")):
        try:
            current = marker.stat().st_mtime >= since
        except OSError:
            continue
        if current:
            tags.add("." + marker.name.removesuffix(_STARTED) + ".")
            drives |= _started_drives(marker)
        else:
            unlink(marker, missing_ok=True, ignore_errors=True)
    for folder, _folders, names in os.walk(sys.pycache_prefix, topdown=False):
        for name in names:
            if name.endswith(".pyc") and not _compiled_current(
                os.path.join(folder, name), tags, drives
            ):
                unlink(os.path.join(folder, name), missing_ok=True, ignore_errors=True)
        if os.path.normpath(folder) != os.path.normpath(sys.pycache_prefix):
            try:
                os.rmdir(folder)
            except OSError:
                pass  # It still holds files.


_STARTED = ".started"


def _started_name(tag):
    """The file at the cache's top whose time says when a Python with the
    cache tag tag last started, holding the drives its installs run from."""
    return tag + _STARTED


def _started_drives(path):
    import json

    try:
        drives = json.loads(read_text(path))
    except OSError, ValueError:
        return set()
    if not isinstance(drives, list):
        return set()
    return {drive for drive in drives if isinstance(drive, str)}


def _compiled_current(path, tags, drives):
    name = os.path.basename(path)
    if not any(tag in name for tag in tags):
        return False
    try:
        source = importlib.util.source_from_cache(path)
    except ValueError:
        return False
    return any(os.path.isfile(drive + source) for drive in drives)


def _interpreter_options(arguments):
    """The options a Python command gives the interpreter: those before its
    script, -c or -m, whose own arguments may look like options."""
    options = []
    rest = iter(arguments)
    for argument in rest:
        if not isinstance(argument, str) or argument in {"-c", "-m"}:
            break
        if not argument.startswith("-") or argument == "-":
            break
        options.append(argument)
        if argument in {"-X", "-W"}:
            options.append(next(rest, ""))
    return options


def stop_tree(process, force=False):
    """Stops process and everything it started. On Linux and macOS the
    process must have been started with popen(group=True)."""
    if os.name == "nt":
        # taskkill finds the tree through a running process.
        if process.poll() is not None:
            return
        run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    # The group outlives its first process, which may have exited already.
    try:
        os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError, PermissionError:
        pass


# What workers start from in place of the whole environment, which may hold
# provider keys. Claude's SDK looks for its settings under APPDATA or the home
# folder whenever a client is created, and Windows has no home folder without
# USERPROFILE.
SYSTEM_VARIABLES = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
)


def system_environment(*names):
    """This process's system variables and names, for a worker to start from."""
    # Windows lists every variable name in capitals.
    wanted = {
        name.upper() if os.name == "nt" else name
        for name in (*SYSTEM_VARIABLES, *names)
    }
    return {key: value for key, value in os.environ.items() if key in wanted}


def private_stdin():
    """Moves standard input to a descriptor that children cannot inherit.

    A child receives the standard input handle unless told otherwise, and on
    Windows its startup blocks while another process waits to read that pipe,
    which froze every per-file translation worker until the next command
    arrived. Standard input becomes the null device; the returned stream keeps
    reading the original pipe.
    """
    channel = os.fdopen(os.dup(0), "r", encoding="utf-8")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    return channel
