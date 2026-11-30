"""Windows: the shell opens the file, as a double-click does; the game's
processes are those it starts and those running a program of the game
folder; a window's picture comes from the window manager.

Opening. ShellExecuteEx with the default verb is what Explorer runs on a
double-click, so SmartScreen, a compatibility layer or an elevation prompt
answer as they would for the user. The game inherits this process's
environment, so DazedTL's own variables are taken out for the call.

A desktop of its own. On Windows 10 and later a look first starts the game on
a desktop it makes for itself in the session (`Desktop(root, hidden=True)`),
which nothing shows, so nothing opens on the user's screen and the look works
with Windows locked; the real desktop comes second (game_launch `look`).
There the program is run directly (CreateProcess) in the environment, folder
and window state a double-click gives it, without the shell's prompts, which
nobody could answer there. So the hidden desktop could not look, and leaves
the game to the real desktop, when the start would ask or go elsewhere:

- a program that asks for administrator rights, by its manifest or its
  compatibility settings, which CreateProcess refuses (ERROR_ELEVATION_REQUIRED);
- a file from the internet, whose Zone.Identifier names the Internet or
  Restricted zone, which a double-click may stop at SmartScreen first;
- any other start Windows refuses there, in its words;
- a launcher that hands the start to another program, such as a store's
  client already running, whose window then shows on the real desktop: the
  look closes the game at once and says so.

A missing file, or one that is no program this computer runs, did not start
whichever way. A crash ends the game's process at once, with no report window
where nobody sees it.

Nothing outlives the look there. The game is created inside a job object of
the look's own, from its first instruction (PROC_THREAD_ATTRIBUTE_JOB_LIST),
and every process it starts joins that job and cannot leave it. The job ends
all of them once its last handle closes, and only this process holds it, so
Windows ends the game when the look closes it or this process ends in any
way, a forced end included; the desktop goes once nothing uses it. Its
windows are listed and drawn on a thread of that desktop, since Windows does
both only for a thread of the window's own desktop.

What it cannot keep from the user: the game's sound plays, since Windows
mutes a program only through the volume it keeps for that program's later
starts, a setting of the user's a look leaves alone; and a game that draws
only while it is on screen may show its first picture alone there, which
reads as that way's fact (`screen`), not the game's.

The game's processes. A process that appeared after the start is the game's
when its program file is inside the game folder, or when a process of the
game started it. Windows keeps a dead parent's id, so each process is
checked against the ones seen so far, with its creation time, never a bare
id that another program may have been given since.

Pictures. PrintWindow asks the window manager for the window's own picture,
so nothing in front of it gets in and the window need not be active. A game
that draws exclusive full screen may come out black, which reads as mostly
blank and sends its user to look for themselves. A minimized window, and on
the real desktop any window while Windows is locked (`dark`), has no picture
to read.

Leftovers. A process's open files cannot be listed here, so an entry of the
temporary folder is the launch's only when it was created after the start
and a process of the game names it on its command line, as a launcher that
unpacks its game does for the player it starts.
"""

import ctypes
import os
import re
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

from PIL import Image

from ._model import CannotLook, NotStarted, Window, environment, hidden_fails

_SNAP_PROCESSES = 0x2
_QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
_TERMINATE = 0x1
_STILL_ACTIVE = 259
_NO_CLOSE_PROCESS = 0x40
_NO_ASYNC = 0x100
_NO_UI = 0x400
_SHOW = 1
_CLOAKED = 14
# Why Windows opened nothing that says nothing of the file: no program is set
# to open it, the user refused it, or a policy of this computer's did.
_COMPUTERS = (1155, 1223, 1260)
# Why a start failed that is the file's own, whichever way it is started: it
# or its folder is missing, or it is no program this computer runs.
_FILE_FAULTS = (2, 3, 193, 216)
_ELEVATION = 740
_CLOSE = 0x10
_CLIENT_ONLY = 0x1
_FULL_CONTENT = 0x2
_COMMAND_LINE = 60
_PER_MONITOR_V2 = -4
_INVALID = wintypes.HANDLE(-1).value
# A game's window is larger than the helper windows programs keep beside it.
_SMALLEST = 32
# A console is never the game's picture.
_CONSOLES = {"ConsoleWindowClass", "PseudoConsoleWindow"}
BOUNDARY = "\\/|\"' \t"

# A desktop of a look's own, named for the process that made it.
PREFIX = "dazedtl-look-"
_ALL_ACCESS = 0x10000000  # GENERIC_ALL
_STATION_NAME = 2  # UOI_NAME
_NEW_CONSOLE = 0x10
_UNICODE_ENVIRONMENT = 0x400
_EXTENDED_STARTUP = 0x80000
_DEFAULT_ERROR_MODE = 0x04000000
_USE_SHOW = 0x1
_JOB_LIST = 0x2000D  # PROC_THREAD_ATTRIBUTE_JOB_LIST
_KILL_ON_CLOSE = 0x2000
_DIE_ON_EXCEPTION = 0x400
_JOB_LIMITS = 9  # JobObjectExtendedLimitInformation
_JOB_ACCOUNTING = 1  # JobObjectBasicAccountingInformation
# What the processes of an ended job get to be gone in before the desktop
# they used is let go; Windows ends them in any case.
_JOB_SECONDS = 5
# The Internet zone and above, whose files a double-click may stop at
# SmartScreen first.
_ASKED_ZONE = 3
_SESSION_INFORMATION = 25  # WTSSessionInfoEx
_THIS_SESSION = 0xFFFFFFFF
_SESSION_LOCKED = 0  # WTS_SESSIONSTATE_LOCK


class _Entry(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("usage", wintypes.DWORD),
        ("pid", wintypes.DWORD),
        ("heap", ctypes.c_size_t),
        ("module", wintypes.DWORD),
        ("threads", wintypes.DWORD),
        ("parent", wintypes.DWORD),
        ("priority", wintypes.LONG),
        ("flags", wintypes.DWORD),
        ("name", wintypes.WCHAR * 260),
    ]


class _Execute(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("mask", wintypes.ULONG),
        ("window", wintypes.HWND),
        ("verb", wintypes.LPCWSTR),
        ("file", wintypes.LPCWSTR),
        ("parameters", wintypes.LPCWSTR),
        ("directory", wintypes.LPCWSTR),
        ("show", ctypes.c_int),
        ("instance", wintypes.HINSTANCE),
        ("id_list", ctypes.c_void_p),
        ("class_name", wintypes.LPCWSTR),
        ("class_key", wintypes.HKEY),
        ("hot_key", wintypes.DWORD),
        ("monitor", wintypes.HANDLE),
        ("process", wintypes.HANDLE),
    ]


class _Text(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.USHORT),
        ("capacity", wintypes.USHORT),
        ("buffer", ctypes.c_void_p),
    ]


class _BitmapHeader(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("width", wintypes.LONG),
        ("height", wintypes.LONG),
        ("planes", wintypes.WORD),
        ("bits", wintypes.WORD),
        ("compression", wintypes.DWORD),
        ("image_size", wintypes.DWORD),
        ("x_density", wintypes.LONG),
        ("y_density", wintypes.LONG),
        ("colours", wintypes.DWORD),
        ("important", wintypes.DWORD),
    ]


class _Startup(ctypes.Structure):
    """STARTUPINFOW."""

    _fields_ = [
        ("size", wintypes.DWORD),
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


class _StartupEx(ctypes.Structure):
    """STARTUPINFOEXW."""

    _fields_ = [("startup", _Startup), ("attributes", ctypes.c_void_p)]


class _Started(ctypes.Structure):
    """PROCESS_INFORMATION."""

    _fields_ = [
        ("process", wintypes.HANDLE),
        ("thread", wintypes.HANDLE),
        ("pid", wintypes.DWORD),
        ("tid", wintypes.DWORD),
    ]


class _Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""

    _fields_ = [
        ("process_time", ctypes.c_longlong),
        ("job_time", ctypes.c_longlong),
        ("flags", wintypes.DWORD),
        ("least_memory", ctypes.c_size_t),
        ("most_memory", ctypes.c_size_t),
        ("processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
        ("io", ctypes.c_ulonglong * 6),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


class _Accounting(ctypes.Structure):
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION."""

    _fields_ = [
        ("times", ctypes.c_longlong * 4),
        ("page_faults", wintypes.DWORD),
        ("processes", wintypes.DWORD),
        ("active", wintypes.DWORD),
        ("terminated", wintypes.DWORD),
    ]


class _Session(ctypes.Structure):
    """WTSINFOEX_LEVEL1_W."""

    _fields_ = [
        ("session", wintypes.ULONG),
        ("state", ctypes.c_int),
        ("flags", wintypes.LONG),
        ("station", wintypes.WCHAR * 33),
        ("user", wintypes.WCHAR * 21),
        ("domain", wintypes.WCHAR * 18),
        ("times", ctypes.c_longlong * 5),
        ("counts", wintypes.DWORD * 6),
    ]


class _SessionLevel(ctypes.Structure):
    """WTSINFOEXW."""

    _fields_ = [("level", wintypes.DWORD), ("data", _Session)]


_EACH_WINDOW = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
)


def _libraries():
    load = ctypes.WinDLL  # type: ignore[attr-defined]
    kernel = load("kernel32", use_last_error=True)
    user = load("user32", use_last_error=True)
    graphics = load("gdi32", use_last_error=True)
    shell = load("shell32", use_last_error=True)
    handle, word, flag = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    window, context, pointer = wintypes.HWND, wintypes.HDC, ctypes.c_void_p
    signatures = {
        kernel: {
            "CreateToolhelp32Snapshot": (handle, [word, word]),
            "Process32FirstW": (flag, [handle, ctypes.POINTER(_Entry)]),
            "Process32NextW": (flag, [handle, ctypes.POINTER(_Entry)]),
            "OpenProcess": (handle, [word, flag, word]),
            "CloseHandle": (flag, [handle]),
            "GetProcessTimes": (
                flag,
                [handle] + [ctypes.POINTER(wintypes.FILETIME)] * 4,
            ),
            "QueryFullProcessImageNameW": (
                flag,
                [handle, word, wintypes.LPWSTR, ctypes.POINTER(word)],
            ),
            "GetExitCodeProcess": (flag, [handle, ctypes.POINTER(word)]),
            "TerminateProcess": (flag, [handle, wintypes.UINT]),
            "GetProcessId": (word, [handle]),
            "CreateProcessW": (
                flag,
                [wintypes.LPCWSTR, wintypes.LPWSTR, pointer, pointer, flag, word]
                + [pointer, wintypes.LPCWSTR, ctypes.POINTER(_StartupEx)]
                + [ctypes.POINTER(_Started)],
            ),
            "InitializeProcThreadAttributeList": (
                flag,
                [pointer, word, word, ctypes.POINTER(ctypes.c_size_t)],
            ),
            "UpdateProcThreadAttribute": (
                flag,
                [pointer, word, ctypes.c_size_t, pointer, ctypes.c_size_t]
                + [pointer, pointer],
            ),
            "DeleteProcThreadAttributeList": (None, [pointer]),
            "CreateJobObjectW": (handle, [pointer, wintypes.LPCWSTR]),
            "SetInformationJobObject": (flag, [handle, ctypes.c_int, pointer, word]),
            "QueryInformationJobObject": (
                flag,
                [handle, ctypes.c_int, pointer, word, pointer],
            ),
            "TerminateJobObject": (flag, [handle, wintypes.UINT]),
        },
        user: {
            "EnumWindows": (flag, [_EACH_WINDOW, wintypes.LPARAM]),
            "IsWindowVisible": (flag, [window]),
            "IsIconic": (flag, [window]),
            "GetWindowThreadProcessId": (word, [window, ctypes.POINTER(word)]),
            "GetWindowTextW": (ctypes.c_int, [window, wintypes.LPWSTR, ctypes.c_int]),
            "GetClassNameW": (ctypes.c_int, [window, wintypes.LPWSTR, ctypes.c_int]),
            "GetClientRect": (flag, [window, ctypes.POINTER(wintypes.RECT)]),
            "GetDC": (context, [window]),
            "ReleaseDC": (ctypes.c_int, [window, context]),
            "PrintWindow": (flag, [window, context, wintypes.UINT]),
            "PostMessageW": (
                flag,
                [window, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            "CreateDesktopW": (
                handle,
                [wintypes.LPCWSTR, wintypes.LPCWSTR, pointer, word, word, pointer],
            ),
            "CloseDesktop": (flag, [handle]),
            "SetThreadDesktop": (flag, [handle]),
            "GetProcessWindowStation": (handle, []),
            "GetUserObjectInformationW": (
                flag,
                [handle, ctypes.c_int, pointer, word, ctypes.POINTER(word)],
            ),
        },
        graphics: {
            "CreateCompatibleDC": (context, [context]),
            "CreateCompatibleBitmap": (handle, [context, ctypes.c_int, ctypes.c_int]),
            "SelectObject": (handle, [context, handle]),
            "DeleteObject": (flag, [handle]),
            "DeleteDC": (flag, [context]),
            "GetDIBits": (
                ctypes.c_int,
                [context, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
                + [ctypes.POINTER(_BitmapHeader), wintypes.UINT],
            ),
        },
        shell: {"ShellExecuteExW": (flag, [ctypes.POINTER(_Execute)])},
    }
    for library, functions in signatures.items():
        for name, (result, arguments) in functions.items():
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
    return kernel, user, graphics, shell


def _moment(value):
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


def _names(commands, spelling):
    """Whether a command line names exactly *spelling*, not a longer name
    that starts with it."""
    for command in commands:
        at = command.find(spelling)
        while at >= 0:
            end = at + len(spelling)
            if end == len(command) or command[end] in BOUNDARY:
                return True
            at = command.find(spelling, at + 1)
    return False


def _said(code):
    return ctypes.FormatError(code).strip()  # type: ignore[attr-defined]


def _error():
    return ctypes.get_last_error()  # type: ignore[attr-defined]


def _refused(executable, code):
    """A start Windows refused with *code*, in the words a double-click gets."""
    return NotStarted(
        f"Windows could not open {executable.name}: {_said(code)}",
        "computer" if code in _COMPUTERS else "game",
    )


def hidden_desktop():
    """Whether a look here may start the game on a desktop of its own: on
    Windows 10 and later, whose job objects hold a process from its start."""
    if sys.platform != "win32":
        return False
    return sys.getwindowsversion().major >= 10


def dark():
    """ "locked" while this session is behind Windows' lock screen, else "",
    also when Windows does not say; a screen that only sleeps still draws."""
    try:
        library = ctypes.WinDLL("wtsapi32", use_last_error=True)  # type: ignore[attr-defined]
    except OSError:
        return ""
    query = library.WTSQuerySessionInformationW
    query.restype = wintypes.BOOL
    query.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    library.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    held, size = ctypes.c_void_p(), wintypes.DWORD()
    if not query(
        None,
        _THIS_SESSION,
        _SESSION_INFORMATION,
        ctypes.byref(held),
        ctypes.byref(size),
    ):
        return ""
    try:
        if not held.value or size.value < ctypes.sizeof(_SessionLevel):
            return ""
        session = _SessionLevel.from_address(held.value)
        locked = session.level == 1 and session.data.flags == _SESSION_LOCKED
        return "locked" if locked else ""
    finally:
        library.WTSFreeMemory(held)


def _asks_first(executable):
    """Why a double-click may ask before it starts *executable*, which
    nobody could answer on a desktop nobody sees, or "": the file came from
    the internet, as its Zone.Identifier says."""
    try:
        with open(f"{executable}:Zone.Identifier", "rb") as handle:
            data = handle.read(4096)
    except OSError:
        return ""
    text = (
        data.decode("utf-16", "replace")
        if data[:2] in (b"\xff\xfe", b"\xfe\xff")
        else data.decode("utf-8", "replace")
    )
    zone = re.search(r"^\s*ZoneId\s*=\s*(\d+)", text, re.MULTILINE | re.IGNORECASE)
    if not zone or int(zone.group(1)) < _ASKED_ZONE:
        return ""
    return (
        f"{executable.name} came from the internet, so Windows may ask before it "
        "starts it (SmartScreen), and nobody could answer on a hidden desktop"
    )


class _Own:
    """A desktop of one look's own, the job that holds every process the
    look starts on it, and a thread of that desktop, which alone may list
    and draw its windows; raises CannotLook when Windows makes none."""

    def __init__(self, kernel, user):
        self.kernel, self.user = kernel, user
        self.handle = self.job = self.thread = None
        self.name = f"{PREFIX}{os.getpid()}-{secrets.token_hex(4)}"
        station = ctypes.create_unicode_buffer(256)
        user.GetUserObjectInformationW(
            user.GetProcessWindowStation(),
            _STATION_NAME,
            station,
            ctypes.sizeof(station),
            ctypes.byref(wintypes.DWORD()),
        )
        self.path = f"{station.value or 'WinSta0'}\\{self.name}"
        try:
            self.handle = user.CreateDesktopW(
                self.name, None, None, 0, _ALL_ACCESS, None
            )
            if not self.handle:
                raise self._cannot("Windows made no desktop of its own for the look")
            self.job = kernel.CreateJobObjectW(None, None)
            limits = _Limits(flags=_KILL_ON_CLOSE | _DIE_ON_EXCEPTION)
            if not self.job or not kernel.SetInformationJobObject(
                self.job, _JOB_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise self._cannot("Windows made no job to hold the game on it")
            self.thread = ThreadPoolExecutor(1, initializer=self._enter)
            self.call(lambda: None)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _cannot(what):
        code = _error()
        return CannotLook(f"{what} ({_said(code)})" if code else what)

    def _enter(self):
        if not self.user.SetThreadDesktop(self.handle):
            raise OSError("this thread could not join the look's desktop")
        try:
            self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_V2))
        except AttributeError, OSError:
            pass

    def call(self, work):
        """What *work* returns, done on a thread of this desktop."""
        assert self.thread is not None
        try:
            return self.thread.submit(work).result()
        except RuntimeError as error:
            # A thread that could not join the desktop leaves the pool broken.
            raise CannotLook(
                "DazedTL could not read windows on its own desktop"
            ) from error

    def start(self, executable, variables):
        """Starts *executable* on this desktop, in its job, as a double-click
        starts a program but for the shell's prompts; returns
        PROCESS_INFORMATION and 0, or None and Windows' error code."""
        size = ctypes.c_size_t()
        self.kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        held = ctypes.cast(attributes, ctypes.c_void_p)
        if not self.kernel.InitializeProcThreadAttributeList(
            held, 1, 0, ctypes.byref(size)
        ):
            return None, _error()
        jobs = (wintypes.HANDLE * 1)(self.job)
        try:
            if not self.kernel.UpdateProcThreadAttribute(
                held, 0, _JOB_LIST, ctypes.byref(jobs), ctypes.sizeof(jobs), None, None
            ):
                return None, _error()
            # Each buffer lives until CreateProcess returns.
            desktop = ctypes.create_unicode_buffer(self.path)
            startup = _StartupEx(attributes=held)
            startup.startup.size = ctypes.sizeof(_StartupEx)
            startup.startup.desktop = ctypes.cast(desktop, wintypes.LPWSTR)
            startup.startup.flags = _USE_SHOW
            startup.startup.show = _SHOW
            # Sorted as Windows keeps an environment, ending in an empty entry.
            block = ctypes.create_unicode_buffer(
                "".join(
                    f"{name}={value}\0"
                    for name, value in sorted(
                        variables.items(), key=lambda item: item[0].upper()
                    )
                )
                + "\0"
            )
            # CreateProcess may write into its command line.
            command = ctypes.create_unicode_buffer(f'"{executable}"')
            started = _Started()
            created = self.kernel.CreateProcessW(
                str(executable),
                command,
                None,
                None,
                False,
                _NEW_CONSOLE
                | _UNICODE_ENVIRONMENT
                | _EXTENDED_STARTUP
                | _DEFAULT_ERROR_MODE,
                ctypes.cast(block, ctypes.c_void_p),
                str(executable.parent),
                ctypes.byref(startup),
                ctypes.byref(started),
            )
            code = _error()
        finally:
            self.kernel.DeleteProcThreadAttributeList(held)
        if not created:
            return None, code
        self.kernel.CloseHandle(started.thread)
        return started, 0

    def _active(self):
        """How many processes of the job still run."""
        counted = _Accounting()
        if not self.kernel.QueryInformationJobObject(
            self.job,
            _JOB_ACCOUNTING,
            ctypes.byref(counted),
            ctypes.sizeof(counted),
            None,
        ):
            return 0
        return counted.active

    def close(self, hurried=False):
        """Ends every process of the job, lets the thread go and closes the
        desktop; *hurried*, as after a stop, waits for them only briefly."""
        if self.job:
            self.kernel.TerminateJobObject(self.job, 1)
            deadline = time.monotonic() + (1 if hurried else _JOB_SECONDS)
            while self._active() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.kernel.CloseHandle(self.job)
            self.job = None
        if self.thread:
            # A call waiting on one of the game's windows ends with the game.
            self.thread.shutdown(wait=True)
            self.thread = None
        if self.handle:
            self.user.CloseDesktop(self.handle)
            self.handle = None


def homed(variables, home):
    """*variables* with the user's profile, roaming and local application
    data and temporary folders inside the folder *home*, each made where
    missing. Windows keeps a program's registry, and the folders it asks
    Windows for by name rather than by these variables, where they are."""
    profile = Path(home) / "home"
    folders = {
        "USERPROFILE": profile,
        "APPDATA": profile / "AppData" / "Roaming",
        "LOCALAPPDATA": profile / "AppData" / "Local",
        "TEMP": profile / "AppData" / "Local" / "Temp",
        "TMP": profile / "AppData" / "Local" / "Temp",
    }
    variables = {
        name: value for name, value in variables.items() if name.upper() not in folders
    }
    for name, folder in folders.items():
        folder.mkdir(parents=True, exist_ok=True)
        variables[name] = str(folder)
    return variables


class Desktop:
    """This Windows desktop for one look at the game in *root*, or with
    *hidden* a desktop of the look's own, which `begin` makes; there the
    program gets its home in the folder *home* where one is given
    (game_launch `home`)."""

    def __init__(self, root, hidden=False, home=None):
        self.home = home
        self.root = os.path.normcase(str(root)).rstrip("\\") + "\\"
        self.kernel, self.user, self.graphics, self.shell = _libraries()
        try:
            # Sizes and pictures in the window's own pixels on a scaled display.
            self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_V2))
        except AttributeError, OSError:
            pass
        self.hidden = hidden
        self.name = "Windows, on a desktop of its own" if hidden else "Windows"
        self.own = None
        self.hurried = False
        self.before = {}
        self.started = 0.0
        self.launch = None
        self.first = None
        self.seen = {}
        self.commands = set()

    def close(self):
        # The look's own desktop ends what it started there first.
        if self.own:
            self.own.close(self.hurried)
            self.own = None
        if self.launch:
            self.kernel.CloseHandle(self.launch)
            self.launch = None

    # Processes

    def _open(self, pid, access=_QUERY):
        return self.kernel.OpenProcess(access, False, pid)

    def _created(self, handle):
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.kernel.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return 0
        return _moment(times[0])

    def _program(self, handle):
        size = wintypes.DWORD(32768)
        text = ctypes.create_unicode_buffer(size.value)
        if not self.kernel.QueryFullProcessImageNameW(handle, 0, text, size):
            return ""
        return os.path.normcase(text.value)

    def _command(self, handle):
        native = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
        size = wintypes.ULONG(0)
        native.NtQueryInformationProcess(
            wintypes.HANDLE(handle), _COMMAND_LINE, None, 0, ctypes.byref(size)
        )
        if not size.value:
            return ""
        held = ctypes.create_string_buffer(size.value)
        if (
            native.NtQueryInformationProcess(
                wintypes.HANDLE(handle), _COMMAND_LINE, held, size, ctypes.byref(size)
            )
            < 0
        ):
            return ""
        text = _Text.from_buffer(held)
        return ctypes.wstring_at(text.buffer, text.length // 2) if text.buffer else ""

    def _table(self):
        """Every process as {(pid, creation time): (parent pid, program)};
        one that cannot be asked has neither a time nor a program."""
        snapshot = self.kernel.CreateToolhelp32Snapshot(_SNAP_PROCESSES, 0)
        if snapshot in (None, _INVALID):
            return {}
        table = {}
        entry = _Entry(size=ctypes.sizeof(_Entry))
        more = self.kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            handle = self._open(entry.pid) if entry.pid else None
            created, program = 0, ""
            if handle:
                created, program = self._created(handle), self._program(handle)
                self.kernel.CloseHandle(handle)
            table[(entry.pid, created)] = (entry.parent, program)
            more = self.kernel.Process32NextW(snapshot, ctypes.byref(entry))
        self.kernel.CloseHandle(snapshot)
        return table

    def running(self):
        return any(
            program.startswith(self.root) for _parent, program in self._table().values()
        )

    def begin(self, executable):
        if self.hidden:
            return self._begin_own(executable)
        request = _Execute(
            size=ctypes.sizeof(_Execute),
            mask=_NO_CLOSE_PROCESS | _NO_ASYNC | _NO_UI,
            file=str(executable),
            directory=str(executable.parent),
            show=_SHOW,
        )
        ctypes.WinDLL("ole32").CoInitializeEx(None, 0x2 | 0x4)  # type: ignore[attr-defined]
        self.before = self._table()
        self.started = time.time()
        saved = dict(os.environ)
        wanted = environment()
        try:
            for name in set(saved) - set(wanted):
                del os.environ[name]
            os.environ.update(wanted)
            opened = self.shell.ShellExecuteExW(ctypes.byref(request))
            code = _error()
        finally:
            os.environ.update(saved)
        if not opened:
            raise _refused(executable, code)
        self.launch = request.process or None
        if self.launch:
            self.first = (
                self.kernel.GetProcessId(self.launch),
                self._created(self.launch),
            )
        return "opened by Windows"

    def _begin_own(self, executable):
        """Starts the game on a desktop of the look's own; raises CannotLook
        when it cannot start there as a double-click would start it."""
        hidden_fails()
        asks = _asks_first(executable)
        if asks:
            raise CannotLook(asks)
        if not executable.is_file():
            raise _refused(executable, 2)
        self.own = _Own(self.kernel, self.user)
        self.before = self._table()
        self.started = time.time()
        variables = environment()
        if self.home:
            variables = homed(variables, self.home)
        started, code = self.own.start(executable, variables)
        if started is None:
            if code in _FILE_FAULTS:
                raise _refused(executable, code)
            if code == _ELEVATION:
                raise CannotLook(
                    f"{executable.name} asks for administrator rights, which nobody "
                    "could give it on a hidden desktop"
                )
            raise CannotLook(
                f"Windows did not start {executable.name} on a hidden desktop: "
                f"{_said(code)}"
            )
        self.launch = started.process
        self.first = (started.pid, self._created(self.launch))
        return "run directly"

    def ended(self):
        if not self.launch:
            # Windows handed the file to a program that was running already.
            return 0
        code = wintypes.DWORD()
        if not self.kernel.GetExitCodeProcess(self.launch, ctypes.byref(code)):
            return 0
        return None if code.value == _STILL_ACTIVE else code.value

    def said(self):
        return ""

    def game(self):
        table = self._table()
        found = set()
        # A parent is listed before the processes it started only by chance.
        for _pass in range(3):
            for key, (parent, program) in table.items():
                if key in self.before or key in found:
                    continue
                started_by = [
                    seen
                    for seen in (*self.seen, *found)
                    if seen[0] == parent and seen[1] and seen[1] <= key[1]
                ]
                if (
                    key in self.seen
                    or key == self.first
                    or program.startswith(self.root)
                    or started_by
                ):
                    found.add(key)
        for key in found - set(self.seen):
            self.seen[key] = True
            handle = self._open(key[0])
            if handle:
                if self._created(handle) == key[1]:
                    self.commands.add(os.path.normcase(self._command(handle)))
                self.kernel.CloseHandle(handle)
        return found

    def end(self, keys, force=False):
        for pid, created in keys:
            if (pid, created) in self.before:
                continue
            handle = self._open(pid, _QUERY | _TERMINATE)
            if handle:
                if self._created(handle) == created:
                    self.kernel.TerminateProcess(handle, 1)
                self.kernel.CloseHandle(handle)

    def finish(self, hurried=False):
        self.hurried = hurried
        if self.launch and self.ended() is None:
            self.kernel.TerminateProcess(self.launch, 1)

    def leftovers(self):
        def ours(path):
            try:
                born = path.lstat().st_birthtime
            except OSError, AttributeError:
                return False
            text = os.path.normcase(str(path))
            if born < self.started or (text + "\\").startswith(self.root):
                return False
            return _names(self.commands, text)

        def entries(folder):
            try:
                return sorted(folder.iterdir())
            except OSError:
                return []

        roots = {
            os.path.realpath(os.environ[name])
            for name in ("TEMP", "TMP")
            if os.environ.get(name)
        }
        found = []
        for root in sorted(roots):
            for first in entries(Path(root)):
                if ours(first):
                    found.append((first, first.name))
                elif first.is_dir() and not first.is_symlink():
                    found += [
                        (second, first.name + "/" + second.name)
                        for second in entries(first)
                        if ours(second)
                    ]
        return found

    # Windows

    def windows(self, keys):
        """The game's windows; on a desktop of the look's own raises
        CannotLook once one of them shows on the real desktop."""
        pids = {pid for pid, _created in keys}
        if not self.own:
            return self._listed(pids, dark() == "locked")
        # This thread's desktop is the real one.
        if self._listed(pids, False):
            raise CannotLook(
                "the game opened its window on the real desktop instead of the "
                "hidden one, so DazedTL closed it"
            )
        return self.own.call(lambda: self._listed(pids, False))

    def _listed(self, pids, locked):
        """The windows of the processes *pids* on this thread's desktop;
        *locked* reads each as one nothing shows."""
        found = []

        def each(window, _unused):
            owner = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if (
                owner.value not in pids
                or not self.user.IsWindowVisible(window)
                or self._cloaked(window)
            ):
                return True
            kind = ctypes.create_unicode_buffer(256)
            self.user.GetClassNameW(window, kind, 256)
            area = wintypes.RECT()
            self.user.GetClientRect(window, ctypes.byref(area))
            hidden = bool(self.user.IsIconic(window)) or locked
            if kind.value in _CONSOLES or (
                not hidden and min(area.right, area.bottom) < _SMALLEST
            ):
                return True
            caption = ctypes.create_unicode_buffer(1024)
            self.user.GetWindowTextW(window, caption, 1024)
            found.append(
                Window(
                    key=("win32", window),
                    pid=owner.value,
                    caption=caption.value,
                    width=area.right,
                    height=area.bottom,
                    hidden=hidden,
                )
            )
            return True

        self.user.EnumWindows(_EACH_WINDOW(each), 0)
        return found

    def _cloaked(self, window):
        """Whether the window manager hides the window, as on another
        virtual desktop."""
        value = wintypes.DWORD()
        try:
            manager = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]
            failed = manager.DwmGetWindowAttribute(
                wintypes.HWND(window), _CLOAKED, ctypes.byref(value), 4
            )
        except OSError:
            return False
        return not failed and bool(value.value)

    def unseen(self):
        return ""

    def picture(self, window):
        if self.own:
            return self.own.call(lambda: self._picture(window))
        return self._picture(window)

    def _picture(self, window):
        identity = window.key[1]
        area = wintypes.RECT()
        if not self.user.GetClientRect(identity, ctypes.byref(area)):
            return None
        width, height = area.right, area.bottom
        if min(width, height) < 1:
            return None
        shown = self.user.GetDC(identity)
        if not shown:
            return None
        memory = self.graphics.CreateCompatibleDC(shown)
        bitmap = self.graphics.CreateCompatibleBitmap(shown, width, height)
        try:
            earlier = self.graphics.SelectObject(memory, bitmap)
            drawn = self.user.PrintWindow(
                identity, memory, _CLIENT_ONLY | _FULL_CONTENT
            )
            # A bitmap is read only while no device context holds it.
            self.graphics.SelectObject(memory, earlier)
            if not drawn:
                return None
            # A negative height reads the rows from the top.
            header = _BitmapHeader(
                size=ctypes.sizeof(_BitmapHeader),
                width=width,
                height=-height,
                planes=1,
                bits=32,
            )
            pixels = ctypes.create_string_buffer(width * height * 4)
            rows = self.graphics.GetDIBits(
                shown, bitmap, 0, height, pixels, ctypes.byref(header), 0
            )
            if rows != height:
                return None
            return Image.frombuffer(
                "RGB", (width, height), pixels.raw, "raw", "BGRX", 0, 1
            ).copy()
        finally:
            self.graphics.DeleteObject(bitmap)
            self.graphics.DeleteDC(memory)
            self.user.ReleaseDC(identity, shown)

    def ask_close(self, window):
        if self.own:
            self.own.call(lambda: self._ask_close(window))
        else:
            self._ask_close(window)

    def _ask_close(self, window):
        self.user.PostMessageW(window.key[1], _CLOSE, 0, 0)
