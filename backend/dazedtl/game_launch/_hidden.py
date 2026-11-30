"""Linux: a hidden display of a look's own on KDE Plasma's Wayland session,
drawn as the real desktop draws, and what the real screen shows now.

How it draws. A private KWin (`kwin_wayland --virtual`, with Xwayland) at
the real desktop's active screen, its size in logical pixels and its scale,
on the graphics card that drives that screen, all read from the real KWin
over the session bus and from the kernel's list of screens, which answer
behind the lock and with the screen off, and change nothing. The card
matters: on a laptop whose desktop runs on its AMD card, a display on its
NVIDIA card drew only a corner of a game the real screen drew whole. So a
look is made there only once the hidden KWin names the very renderer, size
and scale the real one does; otherwise the hidden display could not look.

What it keeps apart. The hidden KWin keeps its configuration, cache, state,
data, sockets and home folder in a folder of its own in the session's
runtime folder, so nothing of it lands in the user's KDE files or caches,
and has a session bus of its own that starts no services. It never takes a variable that picks a graphics
card, which the game keeps, so the game picks its card as it does on the
real screen. The game gets the hidden display's X display, its Wayland
socket and its bus in place of the session's, so no window of the game, and
nothing a launcher hands to a program already open on the desktop over the
bus, reaches the real screen.

What it refuses. A Windows program started while another runs may join that
one's Wine session, and with it the real screen, so the hidden display waits
briefly for every Wine session to end and is not used while one runs. A game
set to draw through Proton's Wayland driver draws where only KWin could read
it, so the hidden display is not used when the session sets that driver.

Its life. A keeper (_keeper.py) holds the display's processes in a group of
its own, ends them with what the look started there and removes their folder
once the look closes the display or ends in any way, so the display never
outlives its look. Every wait here has a limit and asks whether to stop.

`dark` says whether the real screen can be looked at now: it is "locked"
behind its lock screen, or "off" while every screen it drives sleeps.

DAZEDTL_TEST_HIDDEN_FAILS stands in for a hidden display that cannot start,
its value the reason, and DAZEDTL_TEST_SCREEN, "locked" or "off", for the real
screen's state, so the test scenarios reach both ways' reports on any Linux
desktop (`twoWays` in scripts/testkit/scenarios.mjs).
"""

import json
import os
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

from dazedtl import system

from ._model import CannotLook, environment

TOOLS = ("kwin_wayland", "Xwayland", "dbus-daemon", "dbus-send")
KEEPER = Path(__file__).with_name("_keeper.py")
# How long the hidden display has to start, and a KWin to answer.
START_SECONDS = 30
ANSWER_SECONDS = 5
# What the keeper gets to end the display once the look lets it go.
CLOSE_SECONDS = 5
# How long a Wine session that is ending has to go before the hidden
# display is not used.
WINE_SECONDS = 10
SOCKET = "look"
PREFIX = "dazedtl-look-"
POLL_SECONDS = 0.1
# Variables that make a graphics library pick a card: the game keeps them,
# the hidden display's compositor and Xwayland never take them.
CARDS = (
    "DRI_PRIME",
    "__NV_PRIME_RENDER_OFFLOAD",
    "__NV_PRIME_RENDER_OFFLOAD_PROVIDER",
    "__GLX_VENDOR_LIBRARY_NAME",
    "__EGL_VENDOR_LIBRARY_FILENAMES",
    "__EGL_VENDOR_LIBRARY_DIRS",
    "__VK_LAYER_NV_optimus",
    "MESA_VK_DEVICE_SELECT",
    "MESA_LOADER_DRIVER_OVERRIDE",
    "LIBGL_ALWAYS_SOFTWARE",
    "GALLIUM_DRIVER",
)
# What sets Proton's Wayland driver, as Faugus's "wayland-driver" does, and
# why a hidden display cannot look at a game that draws through it.
WAYLAND_DRIVER = "PROTON_ENABLE_WAYLAND"
WAYLAND = (
    f"the game is set to draw through Proton's Wayland driver ({WAYLAND_DRIVER}), "
    "whose windows a hidden display cannot read"
)
# Linux's alone, named this way for the type check, which also runs on
# Windows, where the socket family does not exist.
_UNIX = getattr(socket, "AF_UNIX", 1)
# The session's own display and bus, which the hidden display replaces.
SESSION = ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "XAUTHORITY")
BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={folder}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""
STAND_IN = "DAZEDTL_TEST_HIDDEN_FAILS"
SCREEN_STAND_IN = "DAZEDTL_TEST_SCREEN"


def offered():
    """Whether a look here may use a hidden display: a scenario's stand-in
    says so on any Linux desktop."""
    return bool(os.environ.get(STAND_IN))


def wayland_driver(variables):
    """Whether *variables* set Proton's Wayland driver."""
    return (variables.get(WAYLAND_DRIVER) or "0").strip().lower() not in {
        "",
        "0",
        "false",
        "no",
    }


def dark():
    """Why the real screen cannot be looked at now: "locked" behind its lock
    screen, "off" while every screen KWin drives sleeps, else "", also when
    it cannot be told."""
    stood = os.environ.get(SCREEN_STAND_IN, "")
    if stood in {"locked", "off"}:
        return stood
    if "boolean true" in _ask(
        "org.freedesktop.ScreenSaver",
        "/ScreenSaver",
        "org.freedesktop.ScreenSaver.GetActive",
    ):
        return "locked"
    screens = [screen for screen in _screens(_support()) if screen["enabled"]]
    states = [_read(_connector(screen["name"]), "dpms") for screen in screens]
    return "off" if states and all(state == "Off" for state in states) else ""


def _ask(destination, path, method, address=None):
    """A method's reply on the session bus, or on the bus at *address*, or
    "" when there is none."""
    variables = None
    if address:
        # dbus-send's --address skips the bus's own greeting, which every
        # call through a bus needs.
        variables = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": address}
    try:
        done = system.run(
            [
                "dbus-send",
                "--session",
                "--print-reply",
                f"--dest={destination}",
                path,
                method,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=ANSWER_SECONDS,
            env=variables,
        )
    except OSError, subprocess.TimeoutExpired:
        return ""
    return done.stdout if done.returncode == 0 else ""


def _support(address=None):
    return _ask("org.kde.KWin", "/KWin", "org.kde.KWin.supportInformation", address)


def _screens(information):
    """The screens a KWin's support information lists: name, whether it is
    on, its size in logical pixels and its scale."""
    screens = []
    for block in re.split(r"\n(?=Screen \d+:)", information)[1:]:
        # A screen's lines end at the first empty one.
        block = block.split("\n\n", 1)[0]
        found = dict(
            re.findall(r"^(Name|Enabled|Geometry|Scale): (.*)$", block, re.MULTILINE)
        )
        size = re.search(r"(\d+)x(\d+)$", found.get("Geometry", "").strip())
        try:
            scale = float(found.get("Scale", ""))
        except ValueError:
            continue
        if found.get("Name") and size:
            screens.append(
                {
                    "name": found["Name"].strip(),
                    "enabled": found.get("Enabled", "").strip() == "1",
                    "width": int(size.group(1)),
                    "height": int(size.group(2)),
                    "scale": scale,
                }
            )
    return screens


def _renderer(information):
    found = re.search(r"^OpenGL renderer string: (.+)$", information, re.MULTILINE)
    return found.group(1).strip() if found else ""


def _read(folder, name):
    try:
        return (Path(folder) / name).read_text(encoding="ascii").strip()
    except OSError, UnicodeError, TypeError:
        return ""


def _connector(name):
    """The kernel's folder for the screen connector KWin calls *name*."""
    found = list(Path("/sys/class/drm").glob(f"card*-{name}"))
    return found[0] if len(found) == 1 else None


def _node(name):
    """The render node of the graphics card that drives the screen KWin
    calls *name*, or ""."""
    connector = _connector(name)
    if connector is None:
        return ""
    card = connector.name.split("-", 1)[0]
    nodes = sorted((Path("/sys/class/drm") / card / "device/drm").glob("renderD*"))
    return "/dev/dri/" + nodes[0].name if len(nodes) == 1 else ""


def desktop():
    """The real desktop as a hidden display copies it: its active screen's
    size in logical pixels and scale, the render node of the card that
    drives that screen, and the renderer KWin names; raises CannotLook when
    it cannot tell."""
    information = _support()
    active = re.search(
        r'string "(.*)"', _ask("org.kde.KWin", "/KWin", "org.kde.KWin.activeOutputName")
    )
    screens = {
        screen["name"]: screen for screen in _screens(information) if screen["enabled"]
    }
    screen = screens.get(active.group(1) if active else "")
    if screen is None and len(screens) == 1:
        screen = next(iter(screens.values()))
    renderer = _renderer(information)
    if screen is None or not renderer:
        raise CannotLook(
            "KWin did not say which screen it draws on and with which graphics "
            "card, so no hidden display can draw as the real screen does"
        )
    node = _node(screen["name"])
    if not node:
        raise CannotLook(
            f"nothing says which graphics card drives the screen {screen['name']}, "
            "so no hidden display can draw as it does"
        )
    return {**screen, "node": node, "renderer": renderer}


def wine_sessions():
    """The Wine prefixes that Windows programs run in now, by their server."""
    prefixes = set()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/comm", encoding="utf-8") as handle:
                if handle.read().strip() != "wineserver":
                    continue
            with open(f"/proc/{entry.name}/environ", "rb") as handle:
                variables = handle.read().split(b"\0")
        except OSError, UnicodeError:
            continue
        prefix = next(
            (item[11:] for item in variables if item.startswith(b"WINEPREFIX=")), b""
        )
        prefixes.add(os.fsdecode(prefix) or str(Path.home() / ".wine"))
    return sorted(prefixes)


def outputs(screen):
    """KWin's output configuration that gives the hidden screen the real
    one's scale: told only its size and scale, KWin sets a screen of no
    physical size to scale 1."""
    return [
        {
            "name": "outputs",
            "data": [
                {
                    "connectorName": "Virtual-0",
                    "mode": {
                        "basic": {
                            "width": round(screen["width"] * screen["scale"]),
                            "height": round(screen["height"] * screen["scale"]),
                            "refreshRate": 60000,
                        },
                        "flags": 1,
                    },
                    "scale": screen["scale"],
                    "transform": "Normal",
                }
            ],
        },
        {
            "name": "setups",
            "data": [
                {
                    "lidClosed": False,
                    "outputs": [
                        {
                            "enabled": True,
                            "outputIndex": 0,
                            "position": {"x": 0, "y": 0},
                            "priority": 0,
                            "replicationSource": "",
                        }
                    ],
                }
            ],
        },
    ]


def command(screen):
    """The hidden KWin's command for *screen*, as `desktop` reads it."""
    return [
        "kwin_wayland",
        "--virtual",
        "--xwayland",
        "--no-lockscreen",
        "--no-global-shortcuts",
        "--no-kactivities",
        "--socket",
        SOCKET,
        "--width",
        str(screen["width"]),
        "--height",
        str(screen["height"]),
        "--scale",
        f"{screen['scale']:g}",
    ]


def _runtime():
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not runtime or not os.path.isdir(runtime):
        raise CannotLook(
            "a hidden display needs the session's runtime folder (XDG_RUNTIME_DIR)"
        )
    return Path(os.path.realpath(runtime))


def _sweep(runtime):
    """Removes the folders of hidden displays whose keeper is gone, as when
    something ended the keeper itself by force, and ends what such a display
    left running, its KWin's X lock and socket included: its bus names the
    folder on its command line, and its KWin and Xwayland share the bus's
    process group, the keeper's. A keeper at
    work holds its folder's lock; a folder younger than a display's start
    may be one whose keeper has yet to take it."""
    if os.name == "nt":
        # Linux's alone, which also keeps Windows' type check out of it.
        return
    import fcntl

    gone = []
    for folder in runtime.glob(PREFIX + "*"):
        try:
            if time.time() - folder.stat().st_mtime < START_SECONDS:
                continue
            with open(folder / "keeper.lock", "a", encoding="ascii") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            continue
        gone.append(os.fsencode(str(folder)) + b"/")
    if not gone:
        return
    groups, members = set(), []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/stat", "rb") as handle:
                stat = handle.read()
            with open(f"/proc/{entry.name}/cmdline", "rb") as handle:
                command = handle.read()
            group = int(stat[stat.rindex(b")") + 2 :].split()[2])
        except OSError, ValueError, IndexError:
            continue
        members.append((int(entry.name), group))
        if any(folder in command for folder in gone):
            groups.add(group)
    ended = {str(pid) for pid, group in members if group in groups}
    for pid in ended:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            continue
    # A KWin ended by force leaves its X lock and socket, which name it.
    for name in os.listdir("/tmp"):
        number = re.fullmatch(r"\.X(\d+)-lock", name)
        if number and _read("/tmp", name) in ended:
            for path in (f"/tmp/.X11-unix/X{number.group(1)}", f"/tmp/{name}"):
                system.unlink(Path(path), missing_ok=True, ignore_errors=True)
    for folder in gone:
        system.remove_tree(
            os.fsdecode(folder[:-1]), missing_ok=True, ignore_errors=True
        )


class Display:
    """A hidden display started for one look of the game *plan* starts (a
    _model.Start); raises CannotLook with the reason when it is not used or
    cannot draw as the real desktop does, and InterruptedError when
    *stopped* says so while it starts. *progress* is told each step."""

    def __init__(self, plan, stopped, progress):
        self.keeper = None
        self.folder = None
        self.name = ""
        # The keeper's process group, which holds the display's processes,
        # and its KWin.
        self.group = self.compositor = 0
        stood = os.environ.get(STAND_IN)
        if stood:
            raise CannotLook(stood)
        missing = [tool for tool in TOOLS if not shutil.which(tool)]
        if missing:
            raise CannotLook(
                f"a hidden display needs {missing[0]}, which is not installed"
            )
        if wayland_driver(environment()):
            raise CannotLook(WAYLAND)
        self.screen = desktop()
        if not plan.direct:
            self._wine(stopped)
        runtime = _runtime()
        _sweep(runtime)
        progress("Starting a hidden display")
        try:
            self._start(runtime, self.screen, stopped)
        except BaseException as error:
            # A stopped worker has a few seconds left: its keeper finishes.
            self.close(hurried=isinstance(error, InterruptedError))
            raise

    def _wine(self, stopped):
        deadline = time.monotonic() + WINE_SECONDS
        while True:
            running = wine_sessions()
            if not running:
                return
            if time.monotonic() > deadline:
                raise CannotLook(
                    f"a Windows program runs in the Wine prefix {running[0]}, and a "
                    "game started now could join it and show on the real screen"
                )
            if stopped():
                raise InterruptedError("The launch check ended early at your request.")
            time.sleep(0.5)

    def _start(self, runtime, screen, stopped):
        self.folder = system.new_folder(runtime, PREFIX)
        self.folder.chmod(0o700)
        parts = {
            part: self.folder / part
            for part in ("config", "cache", "state", "data", "runtime", "home")
        }
        for folder in parts.values():
            folder.mkdir(mode=0o700)
        system.write_text(self.folder / "bus.conf", BUS.format(folder=parts["runtime"]))
        system.write_json(parts["config"] / "kwinoutputconfig.json", outputs(screen))
        variables = {
            name: value
            for name, value in environment().items()
            if name not in (*SESSION, "DBUS_SESSION_BUS_ADDRESS", *CARDS)
        }
        variables.update(
            XDG_CONFIG_HOME=str(parts["config"]),
            XDG_CACHE_HOME=str(parts["cache"]),
            XDG_STATE_HOME=str(parts["state"]),
            XDG_DATA_HOME=str(parts["data"]),
            XDG_RUNTIME_DIR=str(parts["runtime"]),
            # KWin's file capability has its graphics library ignore the
            # folders above and keep its shader cache in the home folder.
            HOME=str(parts["home"]),
            KWIN_RENDER_NODES=screen["node"],
        )
        self.log = self.folder / "display.log"
        with open(self.log, "wb") as log:
            self.keeper = keeper = system.popen(
                [sys.executable, "-I", str(KEEPER), str(self.folder), *command(screen)],
                env=variables,
                group=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
            )
        self.group = keeper.pid
        deadline = time.monotonic() + START_SECONDS

        def wait(what, done):
            while True:
                if stopped():
                    raise InterruptedError(
                        "The launch check ended early at your request."
                    )
                found = done()
                if found:
                    return found
                if keeper.poll() is not None or time.monotonic() > deadline:
                    raise CannotLook(
                        f"the hidden display did not start: {what}{self._said()}"
                    )
                time.sleep(POLL_SECONDS)

        said = wait("its keeper gave no answer", lambda: self._line(keeper))
        if "error" in said:
            raise CannotLook(f"the hidden display did not start: {said['error']}")
        self.bus = said["bus"]
        self.compositor = said["compositor"]
        number = wait("KWin made no X display", self._number)
        information = wait("KWin did not answer on its bus", lambda: _support(self.bus))
        renderer = _renderer(information)
        if renderer != screen["renderer"]:
            raise CannotLook(
                f"the hidden display drew with “{renderer or 'no graphics card'}”, "
                f"not with “{screen['renderer']}”, which draws the real screen, so it "
                "cannot show the game as the real screen does"
            )
        shown = [item for item in _screens(information) if item["enabled"]]
        wanted = {key: screen[key] for key in ("width", "height", "scale")}
        if [{key: item[key] for key in wanted} for item in shown] != [wanted]:
            raise CannotLook(
                "the hidden display did not take the real screen's size and scale "
                f"({wanted['width']} x {wanted['height']} at {wanted['scale']:g})"
            )
        # Xwayland starts on the first client, once KWin has set it up.
        wait("Xwayland did not answer", lambda: _answers(number, deadline))
        self.name = f":{number}"
        self.socket = parts["runtime"] / SOCKET

    @staticmethod
    def _line(keeper):
        """The *keeper*'s line, once it has said it."""
        stream = keeper.stdout
        if stream is None or not select.select([stream], [], [], 0)[0]:
            return None
        line = stream.readline()
        try:
            said = json.loads(line)
        except ValueError:
            said = None
        return said if isinstance(said, dict) else {"error": "its keeper ended"}

    def _number(self):
        """The X display KWin made, by the lock file that names it."""
        found = []
        for name in os.listdir("/tmp"):
            match = re.fullmatch(r"\.X(\d+)-lock", name)
            if match and _read("/tmp", name) == str(self.compositor):
                found.append(int(match.group(1)))
        return f"{min(found)}" if found else None

    def _said(self):
        try:
            lines = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError, AttributeError:
            return ""
        last = next((line.strip() for line in reversed(lines) if line.strip()), "")
        return f" (“{last[:200]}”)" if last else ""

    def environment(self, variables):
        """*variables*, a double-click's environment, on this display."""
        variables = {
            name: value for name, value in variables.items() if name not in SESSION
        }
        variables.update(
            DISPLAY=self.name,
            WAYLAND_DISPLAY=str(self.socket),
            DBUS_SESSION_BUS_ADDRESS=self.bus,
        )
        return variables

    def alive(self):
        """Whether the display still runs."""
        return (
            self.keeper is not None
            and self.keeper.poll() is None
            and Path(f"/proc/{self.compositor}").exists()
        )

    def keep(self, group=None, game=()):
        """Names to the keeper what the look started on the display, which it
        ends with the display: the opener's process *group* and the *game*'s
        processes, as (pid, start time)."""
        said = {
            **({"group": group} if group else {}),
            **({"game": [list(key) for key in game]} if game else {}),
        }
        stream = self.keeper.stdin if self.keeper else None
        if not said or stream is None:
            return
        try:
            stream.write((json.dumps(said) + "\n").encode())
            stream.flush()
        except OSError, ValueError:
            pass

    def close(self, hurried=False):
        """Lets the display go; its keeper ends it with what the look started
        there and removes its folder. *hurried*, as after a stop, waits for
        that only briefly."""
        keeper, self.keeper = self.keeper, None
        if keeper is None:
            if self.folder:
                system.remove_tree(self.folder, missing_ok=True, ignore_errors=True)
            return
        for stream in (keeper.stdin, keeper.stdout):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            keeper.wait(1 if hurried else CLOSE_SECONDS)
        except subprocess.TimeoutExpired:
            if not hurried:
                system.stop_tree(keeper, force=True)
                system.remove_tree(self.folder, missing_ok=True, ignore_errors=True)


def _answers(number, deadline):
    """Whether the X server of display *number* answers a client."""
    client = socket.socket(_UNIX, socket.SOCK_STREAM)
    client.settimeout(max(0.1, min(ANSWER_SECONDS, deadline - time.monotonic())))
    try:
        client.connect(f"/tmp/.X11-unix/X{number}")
        # A connection setup with no authorization, least byte first.
        client.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
        return client.recv(1) == b"\x01"
    except OSError:
        return False
    finally:
        client.close()
