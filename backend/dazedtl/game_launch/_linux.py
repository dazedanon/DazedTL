"""Linux: how a double-click opens a file, which processes are the game's,
what a launch leaves behind, and which windows can be read.

Opening. A program of this system (ELF, or a script with a `#!` line) runs
as it is. A Windows program is opened by the application the desktop has set
for its type, found as the freedesktop rules say (mimeapps.list, then the
applications that claim the type), which on the user's computer may be Wine,
or a launcher such as Faugus that picks a Proton prefix by itself.

A home of a look's own (game_launch `home`) reaches only a program that runs
as it is, as its HOME, XDG folders and TMPDIR: an application that opens a
Windows program finds its own runner and settings through them, and Faugus
takes its prefix from its settings, never from WINEPREFIX, so it keeps the
user's.

The game's processes. A process is the game's when it runs a file of the
game folder: its program is inside the folder, or it has one of the
folder's files mapped, as Wine has the .exe and the DLLs it runs. Parentage
does not find them: umu runs a second launch inside the first launch's
container, and Bakin's player outlives the launcher that started it. Neither
does the opener's own family, whose splash window is not the game's; only a
program started directly counts its whole session as the game.

The opener's helpers. A launcher may hand the game to a runner of its own
and end at once, as Faugus does, so the opener's exit says nothing yet: the
start is over only once no process that appeared after it still names the
program on its command line. Such a helper left when the look ends is ended
with it, or it would bring the game up after the look had answered.

Leftovers. A game ended by force cannot clean up, so what it unpacked stays
in the temporary folder: the Wine prefix's for a Windows program, the
system's for another. An entry there is the launch's to remove only when it
was created after the start and a process of the game named it, in its
command line or among its open and mapped files.

Windows. X11 windows are read through libX11, in an X11 session and for
X11 programs on Wayland, which is what Wine and Proton games are unless set
to draw on Wayland; KDE Plasma's own windows are read through KWin.

A hidden display. On KDE Plasma's Wayland session a look may start the game
on a hidden display of its own (_hidden) instead, in the same way and with
the same environment but for that display's sockets and bus, and read its
X11 windows there. While it does, a window of the game on the session's own
display, or a game set to draw through Proton's Wayland driver, ends that
look as one the hidden display could not make, the game closed as always.
"""

import ctypes
import os
import re
import shlex
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from dazedtl import system

from . import _hidden
from ._kwin import KWin
from ._model import CannotLook, NotStarted, Start, Window, environment
from ._x11 import X11

# The names shared-mime-info and file(1) have given Windows programs.
WINDOWS_PROGRAM = (
    "application/vnd.microsoft.portable-executable",
    "application/x-ms-dos-executable",
    "application/x-msdownload",
    "application/x-dosexec",
    "application/x-msdos-program",
)
# The game's Git and DazedTL's own files there, which its tools map too.
SPARED = (".git", ".dazedtl")
BOUNDARY = "\\/|\"' \t"
# Named this way for the type check, which also runs on Windows, where the
# signal does not exist.
_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


# Opening


def _folders(home_variable, fallback, list_variable, defaults):
    home = os.environ.get(home_variable) or str(Path.home() / fallback)
    listed = os.environ.get(list_variable) or defaults
    return [Path(part) for part in [home, *listed.split(":")] if part]


def _data_folders():
    return _folders(
        "XDG_DATA_HOME", ".local/share", "XDG_DATA_DIRS", "/usr/local/share:/usr/share"
    )


def _groups(path):
    """A desktop or mimeapps file as {group: {key: value}}."""
    groups: dict[str, dict[str, str]] = {}
    current = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return groups
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = groups.setdefault(line[1:-1], {})
        elif current is not None and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            current.setdefault(key.strip(), value.strip())
    return groups


def _application(identity):
    """The desktop file of an application id, which may name a subfolder
    with a dash."""
    names = [identity]
    parts = identity.split("-")
    names += [
        "-".join(parts[:cut]) + "/" + "-".join(parts[cut:])
        for cut in range(1, len(parts))
    ]
    for folder in _data_folders():
        for name in names:
            path = folder / "applications" / name
            if path.is_file():
                return path
    return None


def _handler(kinds):
    """The desktop file of the application set to open any of *kinds*."""
    desktops = [
        name.lower()
        for name in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
        if name
    ]
    folders = [
        *_folders("XDG_CONFIG_HOME", ".config", "XDG_CONFIG_DIRS", "/etc/xdg"),
        *(folder / "applications" for folder in _data_folders()),
    ]
    lists = [
        _groups(folder / name)
        for folder in folders
        for name in [*(f"{desktop}-mimeapps.list" for desktop in desktops)]
        + ["mimeapps.list"]
    ]
    caches = [
        _groups(folder / "applications" / "mimeinfo.cache")
        for folder in _data_folders()
    ]

    def listed(sources, group, kind):
        return [
            identity
            for source in sources
            for identity in source.get(group, {}).get(kind, "").split(";")
            if identity
        ]

    for kind in kinds:
        removed = set(listed(lists, "Removed Associations", kind))
        candidates = [
            *listed(lists, "Default Applications", kind),
            *(
                identity
                for identity in [
                    *listed(lists, "Added Associations", kind),
                    *listed(caches, "MIME Cache", kind),
                ]
                if identity not in removed
            ),
        ]
        for identity in candidates:
            path = _application(identity)
            if path and _groups(path).get("Desktop Entry", {}).get("Exec"):
                return path
    return None


def _command(path, entry, target):
    """The desktop entry's Exec line with its field codes filled in for
    *target*."""
    took = False

    def code(match):
        nonlocal took
        letter = match.group(1)
        if letter in "fF":
            took = True
            return str(target)
        if letter in "uU":
            took = True
            return target.as_uri()
        return {"c": entry.get("Name", ""), "k": str(path), "%": "%"}.get(letter, "")

    command = []
    for word in shlex.split(entry["Exec"]):
        if word == "%i":
            command += ["--icon", entry["Icon"]] if entry.get("Icon") else []
            continue
        word = re.sub("%(.)", code, word)
        if word:
            command.append(word)
    if not took:
        raise NotStarted(
            f"{entry.get('Name') or path.name}, which opens Windows programs "
            "on this computer, takes no file to open.",
            "computer",
        )
    return command


def start(executable):
    """How a double-click starts *executable* on this desktop."""
    name = executable.name
    try:
        with open(executable, "rb") as handle:
            head = handle.read(4)
    except OSError:
        raise NotStarted(f"{name} could not be read.") from None
    if head == b"\x7fELF" or head[:2] == b"#!":
        if not os.access(executable, os.X_OK):
            raise NotStarted(
                f"{name} is not marked as a program, so a double-click does "
                "not run it. Allow it to run as a program in its file "
                "properties, then check again."
            )
        return Start([str(executable)], str(executable.parent), "run directly", True)
    if head[:2] != b"MZ":
        raise NotStarted(
            f"DazedTL does not know how a double-click opens {name} on this "
            "computer: it is neither a Windows program nor one of this system."
        )
    path = _handler(WINDOWS_PROGRAM)
    if path is None:
        raise NotStarted(
            "No application on this computer is set to open Windows programs "
            "(.exe). Set one, such as Wine or a game launcher, as the "
            "application that opens them, then check again.",
            "computer",
        )
    entry = _groups(path)["Desktop Entry"]
    if entry.get("Terminal", "").lower() == "true":
        raise NotStarted(
            f"{entry.get('Name') or path.name}, which opens Windows programs "
            "on this computer, runs in a terminal, which DazedTL does not open.",
            "computer",
        )
    return Start(
        _command(path, entry, executable),
        # KDE starts an application in its file's folder when it names none.
        entry.get("Path") or str(executable.parent),
        "opened with " + (entry.get("Name") or path.stem),
        False,
    )


# Processes


def _table():
    """Every process as {(pid, start time): session id}."""
    table = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/stat", "rb") as handle:
                stat = handle.read()
        except OSError:
            continue
        # The fields after the name, which may hold spaces and brackets.
        fields = stat[stat.rindex(b")") + 2 :].split()
        # A process that has ended stays listed until its parent asks.
        if fields[0] != b"Z":
            table[(int(entry.name), int(fields[19]))] = int(fields[3])
    return table


def _read(path):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return b""


def _mapped(pid):
    """The files the process has mapped."""
    files = set()
    for line in _read(f"/proc/{pid}/maps").splitlines():
        at = line.find(b" /")
        if at >= 0:
            files.add(os.fsdecode(line[at + 1 :]))
    return files


class _Statx(ctypes.Structure):
    _fields_ = [
        ("mask", ctypes.c_uint32),
        ("before", ctypes.c_uint8 * 76),
        ("born_seconds", ctypes.c_int64),
        ("born_nanoseconds", ctypes.c_uint32),
        ("after", ctypes.c_uint8 * 164),
    ]


_BORN = 0x800
_NO_FOLLOW = 0x100
_HERE = -100


def _born(path):
    """When *path* was created, or None where the file system does not say."""
    try:
        statx = ctypes.CDLL(None, use_errno=True).statx
    except AttributeError, OSError:
        return None
    record = _Statx()
    if statx(_HERE, os.fsencode(path), _NO_FOLLOW, _BORN, ctypes.byref(record)):
        return None
    if not record.mask & _BORN:
        return None
    return record.born_seconds + record.born_nanoseconds / 1e9


def _temporary(variables):
    """The temporary folders of a process with these variables."""
    prefix = variables.get("WINEPREFIX")
    if not prefix:
        return [Path(variables.get("TMPDIR") or "/tmp")]
    return [
        folder
        for pattern in (
            "drive_c/users/*/AppData/Local/Temp",
            "drive_c/users/*/Temp",
            "drive_c/windows/temp",
        )
        for folder in Path(prefix).glob(pattern)
    ]


def _spellings(path, prefixes):
    """*path* as a command line may write it: as it is, and as each Wine
    prefix's drive letters name it."""
    text = str(path)
    found = [text]
    for prefix in prefixes:
        try:
            drives = list((Path(prefix) / "dosdevices").iterdir())
        except OSError:
            continue
        for drive in drives:
            if not re.fullmatch("[a-z]:", drive.name):
                continue
            base = os.path.realpath(drive)
            if text.startswith(base.rstrip("/") + "/"):
                rest = text[len(base.rstrip("/")) :].replace("/", "\\")
                found.append(drive.name + rest)
    return found


def _names(commands, spelling):
    """Whether a command line names exactly *spelling*, not a longer name
    that starts with it."""
    spelling = spelling.lower()
    for command in commands:
        at = command.find(spelling)
        while at >= 0:
            end = at + len(spelling)
            if end == len(command) or command[end] in BOUNDARY:
                return True
            at = command.find(spelling, at + 1)
    return False


def _runs(root, pid):
    """Whether the process *pid* runs a file of the game folder *root*."""
    inside = root + "/"
    spared = tuple(inside + name + "/" for name in SPARED)
    try:
        program = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        program = ""
    if program.startswith(inside):
        return True
    maps = _read(f"/proc/{pid}/maps")
    if os.fsencode(" " + inside) not in maps:
        return False
    return any(
        path.startswith(inside) and not path.startswith(spared) for path in _mapped(pid)
    )


def running(root):
    """Whether a program of the game folder *root* runs now."""
    return any(_runs(str(root), pid) for pid, _started in _table())


def homed(variables, home):
    """*variables* with the game's home, data, settings, state, cache and
    temporary folders inside the folder *home*, each made where missing."""
    folders = {
        "HOME": "home",
        "XDG_CONFIG_HOME": "config",
        "XDG_DATA_HOME": "data",
        "XDG_STATE_HOME": "state",
        "XDG_CACHE_HOME": "cache",
        "TMPDIR": "tmp",
    }
    variables = dict(variables)
    for name, part in folders.items():
        folder = Path(home) / part
        folder.mkdir(parents=True, exist_ok=True)
        variables[name] = str(folder)
    return variables


class Desktop:
    """This Linux desktop for one look at the game in *root*: on the
    session's own display, or on the hidden display *hidden* starts for the
    game's start plan, as `begin` asks it to. A program it runs itself gets
    its home in the folder *home* where one is given (game_launch `home`)."""

    def __init__(self, root, hidden=None, home=None):
        self.root = str(root)
        self.hidden = hidden
        self.home = home
        self.display = None
        # The session's own display, which a game started on a hidden one
        # must never reach.
        self.session = None
        self.wayland = False
        self.hurried = False
        if hidden:
            self.x11 = self.kwin = None
            self.name = "X11 on a hidden KWin"
        else:
            self.x11, self.kwin = _watchers()
            self.name = " and ".join(
                watcher.name for watcher in (self.x11, self.kwin) if watcher
            )
        self.before = {}
        self.started = 0.0
        self.program = ""
        self.launch = None
        self.direct = False
        self.log = None
        self.seen = set()
        # What the game's processes named: files, command lines, prefixes
        # and temporary folders.
        self.files = set()
        self.commands = set()
        self.prefixes = set()
        self.temporary = set()
        self.read = set()

    def close(self):
        for watcher in (self.x11, self.kwin, self.session):
            if watcher:
                watcher.close()
        # Its X connection is closed first: the display goes with its keeper.
        if self.display:
            self.display.close(self.hurried)
        if self.log:
            self.log.close()

    # The game's processes

    def _runs(self, pid):
        return _runs(self.root, pid)

    def running(self):
        """Whether the game runs already, started by someone else."""
        return running(self.root)

    def begin(self, executable):
        """Starts the game; raises NotStarted with the reason, and on a
        hidden display CannotLook when that display is not used or cannot
        start, before the game is started."""
        plan = start(executable)
        variables = environment()
        if self.home and plan.direct:
            variables = homed(variables, self.home)
        if self.hidden:
            self.display = self.hidden(plan)
            self.x11 = X11(self.display.name)
            if os.environ.get("DISPLAY"):
                try:
                    self.session = X11()
                except CannotLook:
                    self.session = None
            variables = self.display.environment(variables)
        self.program = str(executable)
        self.before = _table()
        self.started = time.time()
        self.direct = plan.direct
        self.log = tempfile.TemporaryFile()  # noqa: SIM115 - closed by close
        try:
            self.launch = system.popen(
                plan.command,
                cwd=plan.folder,
                env=variables,
                group=True,
                stdout=subprocess.DEVNULL,
                stderr=self.log,
            )
        except OSError as error:
            raise NotStarted(
                f"{Path(plan.command[0]).name} could not be run: "
                f"{error.strerror or error}.",
                # An opener that can't be run is no fault of the game's.
                "game" if plan.direct else "computer",
            ) from None
        if self.display:
            self.display.keep(group=self.launch.pid)
        return plan.how

    def _helpers(self):
        """The processes the opener left to bring the game up or to wait
        for it: those that appeared after the start and name the program."""
        named = os.fsencode(self.program)
        return {
            key
            for key in _table()
            if key not in self.before
            and key not in self.seen
            and named in _read(f"/proc/{key[0]}/cmdline")
        }

    def ended(self):
        """The opener's exit code once it and its helpers have ended, else
        None."""
        code = self.launch.poll() if self.launch else None
        return None if code is None or self._helpers() else code

    def said(self):
        """The last line the opener wrote about a failure."""
        if not self.log:
            return ""
        self.log.seek(0, os.SEEK_END)
        size = self.log.tell()
        self.log.seek(max(0, size - 4000))
        lines = self.log.read().decode("utf-8", "replace").strip().splitlines()
        return lines[-1].strip()[:300] if lines else ""

    def game(self):
        """The game's processes running now."""
        if self.launch:
            self.launch.poll()
        table = _table()
        found = set()
        for key, session in table.items():
            if key in self.before:
                continue
            if (
                key in self.seen
                or (self.direct and self.launch and session == self.launch.pid)
                or self._runs(key[0])
            ):
                found.add(key)
                self._note(key)
        if self.display and found - self.seen:
            # Its keeper ends them should this look end without closing them.
            self.display.keep(game=found - self.seen)
        self.seen |= found
        return found

    def _note(self, key):
        pid = key[0]
        if key not in self.read:
            self.read.add(key)
            variables = dict(
                item.split("=", 1)
                for item in _read(f"/proc/{pid}/environ")
                .decode("utf-8", "replace")
                .split("\0")
                if "=" in item
            )
            if variables.get("WINEPREFIX"):
                self.prefixes.add(variables["WINEPREFIX"])
            # A launcher may set Proton's Wayland driver for this game alone.
            self.wayland = self.wayland or _hidden.wayland_driver(variables)
            self.temporary |= {
                os.path.realpath(folder) for folder in _temporary(variables)
            }
        command = _read(f"/proc/{pid}/cmdline").replace(b"\0", b" ")
        self.commands.add(command.decode("utf-8", "replace").lower())
        named = _mapped(pid)
        try:
            for name in os.listdir(f"/proc/{pid}/fd"):
                try:
                    named.add(os.readlink(f"/proc/{pid}/fd/{name}"))
                except OSError:
                    continue
        except OSError:
            pass
        roots = tuple(folder + "/" for folder in self.temporary)
        self.files |= {path for path in named if path.startswith(roots)}

    def end(self, keys, force=False):
        """Ends these processes of the game, and nothing else."""
        table = _table()
        for key in keys:
            if key in table and key not in self.before:
                try:
                    os.kill(key[0], _KILL if force else signal.SIGTERM)
                except OSError:
                    continue

    def finish(self, hurried=False):
        """Ends what is left of the opener DazedTL started and of its
        helpers; *hurried* ends them by force without waiting."""
        self.hurried = hurried
        if self.launch and self.launch.poll() is None:
            system.stop_tree(self.launch, force=True)
            try:
                self.launch.wait(timeout=0.5 if hurried else 5)
            except subprocess.TimeoutExpired:
                pass
        if hurried:
            self.end(self._helpers(), force=True)
            return
        for force in (False, True):
            helpers = self._helpers()
            if not helpers:
                return
            self.end(helpers, force=force)
            deadline = time.monotonic() + 5
            while self._helpers() and time.monotonic() < deadline:
                time.sleep(0.2)

    def leftovers(self):
        """What the launch left in the temporary folders, to be removed:
        each path with its name inside its temporary folder."""

        def ours(path):
            text = str(path)
            born = _born(path)
            # Nothing made before the start is the launch's, however shortly.
            if born is None or born < self.started:
                return False
            if (text + "/").startswith(self.root + "/"):
                return False
            if any(
                named == text or named.startswith(text + "/") for named in self.files
            ):
                return True
            return any(
                _names(self.commands, spelling)
                for spelling in _spellings(path, self.prefixes)
            )

        def entries(folder):
            try:
                return sorted(folder.iterdir())
            except OSError:
                return []

        found = []
        for root in sorted(self.temporary):
            for first in entries(Path(root)):
                if ours(first):
                    found.append(first)
                elif first.is_dir() and not first.is_symlink():
                    found += [second for second in entries(first) if ours(second)]
        return [
            (
                path,
                path.relative_to(
                    next(r for r in self.temporary if path.is_relative_to(r))
                ).as_posix(),
            )
            for path in found
        ]

    # Windows

    def windows(self, keys):
        """The game's windows; on a hidden display raises CannotLook once
        that display cannot show them."""
        pids = {pid for pid, _started in keys}
        if self.display:
            if not self.display.alive():
                raise CannotLook("the hidden display ended during the look")
            if self.wayland:
                raise CannotLook(_hidden.WAYLAND)
            if self.session and self.session.windows(pids):
                raise CannotLook(
                    "the game opened its window on the real screen instead of the "
                    "hidden display, so DazedTL closed it"
                )
        found = self.x11.windows(pids) if self.x11 else []
        if self.kwin:
            # KWin lists X11 programs' windows too.
            known = {(window.pid, window.caption) for window in found}
            found += [
                window
                for window in self.kwin.windows(pids)
                if (window.pid, window.caption) not in known
            ]
        return found

    def unseen(self):
        """Why a running game may have a window DazedTL cannot read, or ""."""
        if self.kwin or self.hidden or _session() != "wayland":
            return ""
        return (
            "on Wayland it reads the windows of X11 programs, and every "
            "window only on KDE Plasma, and the game shows none it can read"
        )

    def _watcher(self, window: Window):
        watcher = self.x11 if window.key[0] == "x11" else self.kwin
        assert watcher is not None
        return watcher

    def picture(self, window):
        return self._watcher(window).picture(window)

    def ask_close(self, window):
        self._watcher(window).ask_close(window)


def _session():
    kind = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if kind in {"wayland", "x11"}:
        return kind
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    return "x11" if os.environ.get("DISPLAY") else ""


def _plasma():
    """Whether this is KDE Plasma's Wayland session."""
    desktop = os.environ.get("ORIGINAL_XDG_CURRENT_DESKTOP") or os.environ.get(
        "XDG_CURRENT_DESKTOP", ""
    )
    return _session() == "wayland" and "KDE" in desktop.upper().split(":")


def hidden_display():
    """Whether a look here may start the game on a hidden display: on KDE
    Plasma's Wayland session, where a private KWin draws as the real one."""
    return _plasma() or _hidden.offered()


def dark():
    """Why the real screen cannot be looked at now, or "" (_hidden `dark`)."""
    return _hidden.dark()


def _watchers():
    """The ways to read windows here, X11's and KWin's; raises CannotLook
    when there is none."""
    session = _session()
    if not session:
        raise CannotLook(
            "this session has no display (neither DISPLAY nor WAYLAND_DISPLAY is set)"
        )
    reasons = []
    x11 = kwin = None
    if os.environ.get("DISPLAY"):
        try:
            x11 = X11()
        except CannotLook as error:
            reasons.append(str(error))
    if _plasma():
        try:
            kwin = KWin()
        except CannotLook as error:
            reasons.append(str(error))
    if not x11 and not kwin:
        raise CannotLook(
            "; ".join(reasons)
            or "on Wayland it reads the windows of X11 programs, and every "
            "window only on KDE Plasma, and this session offers neither"
        )
    return x11, kwin
