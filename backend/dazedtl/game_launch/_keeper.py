"""Keeps one hidden display (_hidden) for exactly as long as the look that
started it, and ends everything the look started there.

Run as `python -I _keeper.py FOLDER COMMAND...` at the head of a process
group of its own (system.popen with group=True). It holds FOLDER/keeper.lock
while it runs, so a later look tells a folder whose keeper is gone from one
in use (_hidden `_sweep`), starts the display's session bus from
FOLDER/bus.conf and COMMAND, the compositor, in its group, and says on one
line of standard output where they are: {"bus": address, "compositor":
pid}, or {"error": why}. It then reads standard input, where the look names what it started
on the display, one JSON object a line: {"group": the process group of the
game's opener} and {"game": [[pid, start time], ...]}, the game's processes
as game_launch's Linux desktop keys them.

Once standard input closes, because the look closed it or ended in any way,
a forced end included, it ends the game's named processes and the opener's
group, then every process of its own group, the compositor's Xwayland and
anything the bus started included, removes the X lock and socket a
compositor ended by force leaves behind, and removes FOLDER, which holds the
display's configuration, cache, state, data and sockets. A compositor's file
capability drops a parent-death signal, so this pipe is what ties the
display to the look.

It uses the standard library only, since it runs apart from DazedTL's
packages, so its few file and process calls are the raw ones.
"""

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time

# What the compositor gets to end by itself, which removes its own X lock
# and socket, before what is left of the group is ended by force.
TERM_SECONDS = 2.0
X_SOCKETS = "/tmp/.X11-unix"

# Linux's alone: what follows is left out of Windows' type check.
if sys.platform == "win32":
    raise SystemExit("A hidden display's keeper runs on Linux alone.")


def main():
    folder, command = sys.argv[1], sys.argv[2:]
    # Held until this process ends, whatever ends it.
    lock = open(os.path.join(folder, "keeper.lock"), "a", encoding="ascii")  # noqa: SIM115
    fcntl.flock(lock, fcntl.LOCK_EX)
    started = []
    named = {"groups": set(), "game": set()}
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, _leave)
    try:
        try:
            bus = subprocess.Popen(
                [
                    "dbus-daemon",
                    "--config-file=" + os.path.join(folder, "bus.conf"),
                    "--nofork",
                    "--nopidfile",
                    "--print-address=1",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
            )
            started.append(bus)
            address = bus.stdout.readline().decode().strip() if bus.stdout else ""
            if not address:
                raise OSError("its session bus did not start")
            compositor = subprocess.Popen(
                command,
                env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": address},
                stdin=subprocess.DEVNULL,
                # Standard output is the line to the look; the compositor's
                # goes to the log with its errors.
                stdout=sys.stderr,
            )
            started.append(compositor)
            said = {"bus": address, "compositor": compositor.pid}
        except OSError as error:
            said = {"error": str(error.strerror or error)}
        print(json.dumps(said), flush=True)
        if "error" not in said:
            # Until the look closes it, or ends.
            for line in sys.stdin:
                _note(named, line)
    except _Left:
        pass
    finally:
        end(started, named, folder)


class _Left(Exception):
    """A signal asked this keeper to end the display now."""


def _leave(_number, _frame):
    raise _Left


def _note(named, line):
    try:
        said = json.loads(line)
    except ValueError:
        return
    if not isinstance(said, dict):
        return
    if isinstance(said.get("group"), int):
        named["groups"].add(said["group"])
    for key in said.get("game") or []:
        if isinstance(key, list) and len(key) == 2 and all(type(n) is int for n in key):
            named["game"].add(tuple(key))


def _started(pid):
    """The start time of process *pid*, as /proc keeps it, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read()
        return int(stat[stat.rindex(b")") + 2 :].split()[19])
    except OSError, ValueError, IndexError:
        return None


def _group(pgid):
    """The processes of process group *pgid*, but this one."""
    found, own = [], os.getpid()
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == own:
            continue
        try:
            if os.getpgid(int(entry)) == pgid:
                found.append(int(entry))
        except OSError:
            continue
    return found


def _kill(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def end(started, named, folder):
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, signal.SIG_IGN)
    # The game first, so nothing of it outlives the display it drew on.
    for pid, start in named["game"]:
        if _started(pid) == start:
            _kill(pid)
    for pgid in named["groups"]:
        for pid in _group(pgid):
            _kill(pid)
    group = os.getpgid(0)
    for pid in _group(group):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue
    deadline = time.monotonic() + TERM_SECONDS
    while time.monotonic() < deadline and any(
        process.poll() is None for process in started
    ):
        time.sleep(0.05)
    for pid in _group(group):
        _kill(pid)
    for process in started:
        try:
            process.wait(TERM_SECONDS)
        except subprocess.TimeoutExpired:
            pass
    # A compositor ended by force leaves its X lock and socket, which name it.
    pids = {str(process.pid) for process in started}
    for name in os.listdir("/tmp"):
        if not (name.startswith(".X") and name.endswith("-lock")):
            continue
        try:
            with open(os.path.join("/tmp", name), encoding="ascii") as handle:
                owner = handle.read().strip()
        except OSError, UnicodeError:
            continue
        if owner in pids:
            number = name[2:-5]
            for path in (
                os.path.join(X_SOCKETS, "X" + number),
                os.path.join("/tmp", name),
            ):
                try:
                    os.unlink(path)
                except OSError:
                    pass
    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
