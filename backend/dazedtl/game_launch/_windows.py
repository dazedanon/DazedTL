"""Windows: the shell opens the file, as a double-click does; the game's
processes are those it starts and those running a program of the game
folder; a window's picture comes from the window manager.

Opening. ShellExecuteEx with the default verb is what Explorer runs on a
double-click, so SmartScreen, a compatibility layer or an elevation prompt
answer as they would for the user. The game inherits this process's
environment, so DazedTL's own variables are taken out for the call.

The game's processes. A process that appeared after the start is the game's
when its program file is inside the game folder, or when a process of the
game started it. Windows keeps a dead parent's id, so each process is
checked against the ones seen so far, with its creation time, never a bare
id that another program may have been given since.

Pictures. PrintWindow asks the window manager for the window's own picture,
so nothing in front of it gets in and the window need not be active. A game
that draws exclusive full screen may come out black, which reads as mostly
blank and sends its user to look for themselves. A minimized window, and
any window while the screen is locked, has no picture to read.

Leftovers. A process's open files cannot be listed here, so an entry of the
temporary folder is the launch's only when it was created after the start
and a process of the game names it on its command line, as a launcher that
unpacks its game does for the player it starts.
"""

import ctypes
import os
import time
from ctypes import wintypes
from pathlib import Path

from PIL import Image

from ._model import NotStarted, Window, environment

_SNAP_PROCESSES = 0x2
_QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
_TERMINATE = 0x1
_SYNCHRONIZE = 0x100000
_STILL_ACTIVE = 259
_NO_CLOSE_PROCESS = 0x40
_NO_ASYNC = 0x100
_NO_UI = 0x400
_SHOW = 1
_CLOAKED = 14
# Why Windows opened nothing that says nothing of the file: no program is set
# to open it, the user refused it, or a policy of this computer's did.
_COMPUTERS = (1155, 1223, 1260)
_CLOSE = 0x10
_CLIENT_ONLY = 0x1
_FULL_CONTENT = 0x2
_COMMAND_LINE = 60
_PER_MONITOR_V2 = -4
_SWITCH_DESKTOP = 0x100
_INVALID = wintypes.HANDLE(-1).value
# A game's window is larger than the helper windows programs keep beside it.
_SMALLEST = 32
# A console is never the game's picture.
_CONSOLES = {"ConsoleWindowClass", "PseudoConsoleWindow"}
BOUNDARY = "\\/|\"' \t"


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
    window, context = wintypes.HWND, wintypes.HDC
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
            "OpenInputDesktop": (handle, [word, flag, word]),
            "SwitchDesktop": (flag, [handle]),
            "CloseDesktop": (flag, [handle]),
            "PostMessageW": (
                flag,
                [window, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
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


class Desktop:
    """This Windows desktop for one look at the game in *root*."""

    name = "Windows"

    def __init__(self, root):
        self.root = os.path.normcase(str(root)).rstrip("\\") + "\\"
        self.kernel, self.user, self.graphics, self.shell = _libraries()
        try:
            # Sizes and pictures in the window's own pixels on a scaled display.
            self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_V2))
        except AttributeError, OSError:
            pass
        self.before = {}
        self.started = 0.0
        self.launch = None
        self.first = None
        self.seen = {}
        self.commands = set()

    def close(self):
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
            code = ctypes.get_last_error()  # type: ignore[attr-defined]
        finally:
            os.environ.update(saved)
        if not opened:
            raise NotStarted(
                f"Windows could not open {executable.name}: "
                f"{ctypes.FormatError(code).strip()}",  # type: ignore[attr-defined]
                "computer" if code in _COMPUTERS else "game",
            )
        self.launch = request.process or None
        if self.launch:
            pid = ctypes.WinDLL("kernel32").GetProcessId(  # type: ignore[attr-defined]
                wintypes.HANDLE(self.launch)
            )
            self.first = (pid, self._created(self.launch))
        return "opened by Windows"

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

    def finish(self, _hurried=False):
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
        pids = {pid for pid, _created in keys}
        found = []
        locked = self._locked()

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

    def _locked(self):
        """Whether the screen is locked, when Windows lets this process ask:
        the desktop that takes input is then not one it may switch to."""
        desktop = self.user.OpenInputDesktop(0, False, _SWITCH_DESKTOP)
        if not desktop:
            return False
        try:
            return not self.user.SwitchDesktop(wintypes.HANDLE(desktop))
        finally:
            self.user.CloseDesktop(wintypes.HANDLE(desktop))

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
        self.user.PostMessageW(window.key[1], _CLOSE, 0, 0)
