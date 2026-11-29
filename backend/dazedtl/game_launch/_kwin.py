"""Windows on KDE Plasma's Wayland session, read through KWin.

Wayland lets no program list or capture another's windows, so KWin does
both: a KWin script lists the windows of the game's processes and nothing
else, and Spectacle, which KWin trusts, saves the active window.

A script has no way to return a value, so it answers by calling the session
bus's own NameHasOwner with its answer as the name asked about, a call that
changes nothing, and dbus-monitor, watching that one call, hands the answer
over. Only the game's windows are ever named in an answer.

Spectacle saves whichever window is active, so a picture counts only when
the game's window was the active one before and after it was taken and the
picture has that window's size; any other is deleted unseen. A launcher's
splash that closed in between once put another window of the user's in the
file.
"""

import json
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote

from PIL import Image

from dazedtl import system

from ._model import CannotLook, Window

TOOLS = ("dbus-send", "dbus-monitor", "spectacle")
ANSWER_SECONDS = 3.0
SPECTACLE_SECONDS = 20
# The compositor draws the window it just made active before it is saved.
ACTIVATION_SECONDS = 0.4
# Sizes may round differently between KWin and the saved picture.
SIZE_SLACK = 2

LIST = """
for (const w of workspace.windowList()) {
  if (pids.indexOf(w.pid) < 0 || !(w.normalWindow || w.dialog)) continue;
  say(seen(w));
}
"""
ACTIVATE = """
for (const w of workspace.windowList()) {
  if (String(w.internalId) !== id) continue;
  if (!w.active) workspace.activeWindow = w;
}
"""
READ = """
for (const w of workspace.windowList()) {
  if (String(w.internalId) === id) say(seen(w));
}
"""
CLOSE = """
for (const w of workspace.windowList()) {
  if (String(w.internalId) === id) w.closeWindow();
}
"""


class KWin:
    """The windows KWin manages in this session."""

    name = "KDE Plasma"

    def __init__(self):
        for tool in TOOLS:
            if not shutil.which(tool):
                raise CannotLook(f"{tool} is not installed")
        described = system.run(
            ["spectacle", "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=SPECTACLE_SECONDS,
        ).stdout
        if "--no-shadow" not in described or "--no-decoration" not in described:
            raise CannotLook(
                "this Spectacle cannot save a window without its frame and "
                "shadow, which takes a newer version"
            )
        self.mark = "dazedtl.launch." + secrets.token_hex(6) + "."
        self.requests = 0
        self.answers: queue.Queue[tuple[int, str]] = queue.Queue()
        self.monitor = system.popen(
            [
                "dbus-monitor",
                "--session",
                (
                    "type='method_call',interface='org.freedesktop.DBus',"
                    "member='NameHasOwner'"
                ),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        threading.Thread(target=self._listen, daemon=True).start()
        # The monitor takes a moment to start watching.
        deadline = time.monotonic() + ANSWER_SECONDS
        while self._ask("", seconds=0.5) is None:
            if time.monotonic() > deadline:
                self.close()
                raise CannotLook("KWin does not answer on this session's D-Bus")

    def close(self):
        if self.monitor.poll() is None:
            self.monitor.terminate()

    def _listen(self):
        pattern = re.compile(r'string "' + re.escape(self.mark) + r'(\d+)\.(.*)"')
        for line in self.monitor.stdout or ():
            found = pattern.search(line)
            if found:
                self.answers.put((int(found.group(1)), unquote(found.group(2))))

    def _call(self, path, method, *arguments):
        return system.run(
            [
                "dbus-send",
                "--session",
                "--print-reply",
                "--dest=org.kde.KWin",
                path,
                method,
                *("string:" + argument for argument in arguments),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=ANSWER_SECONDS,
        )

    def _ask(self, body, seconds=ANSWER_SECONDS, **values):
        """Runs *body* in KWin with *values* defined and returns what it
        said, or None when KWin gave no answer."""
        self.requests += 1
        request = self.requests
        script = (
            "".join(
                f"const {name} = {json.dumps(value)};\n"
                for name, value in values.items()
            )
            + "function say(value) { callDBus('org.freedesktop.DBus', "
            "'/org/freedesktop/DBus', 'org.freedesktop.DBus', 'NameHasOwner', "
            f"{json.dumps(self.mark + str(request) + '.')} + "
            "encodeURIComponent(JSON.stringify(value))); }\n"
            "function seen(w) { return {id: String(w.internalId), pid: w.pid, "
            "caption: w.caption, active: w.active, hidden: w.minimized, "
            "scale: w.output ? w.output.devicePixelRatio : 1, "
            "width: w.clientGeometry.width, height: w.clientGeometry.height}; }\n"
            + body
            + "\nsay(null);\n"
        )
        name = self.mark + str(request)
        with tempfile.NamedTemporaryFile(
            "w", suffix=".js", encoding="utf-8", delete=False
        ) as handle:
            handle.write(script)
        try:
            try:
                loaded = self._call(
                    "/Scripting", "org.kde.kwin.Scripting.loadScript", handle.name, name
                )
                number = re.search(r"int32 (-?\d+)", loaded.stdout)
                if loaded.returncode or not number or int(number.group(1)) < 0:
                    return None
                self._call(
                    f"/Scripting/Script{number.group(1)}", "org.kde.kwin.Script.run"
                )
            except subprocess.TimeoutExpired:
                return None
            said = []
            deadline = time.monotonic() + seconds
            while True:
                try:
                    asked, text = self.answers.get(
                        timeout=max(0.01, deadline - time.monotonic())
                    )
                except queue.Empty:
                    return None
                if asked != request:
                    continue
                value = json.loads(text)
                if value is None:
                    return said
                said.append(value)
        finally:
            try:
                self._call("/Scripting", "org.kde.kwin.Scripting.unloadScript", name)
            except subprocess.TimeoutExpired:
                pass
            system.unlink(Path(handle.name), missing_ok=True, ignore_errors=True)

    def windows(self, pids):
        return [
            Window(
                key=("kwin", item["id"]),
                pid=item["pid"],
                caption=item["caption"],
                width=round(item["width"] * item["scale"]),
                height=round(item["height"] * item["scale"]),
                hidden=item["hidden"],
            )
            for item in self._ask(LIST, pids=sorted(pids)) or []
        ]

    def _active(self, window):
        """The window as KWin has it now, when it is the active one."""
        said = self._ask(READ, id=window.key[1]) or []
        return said[0] if said and said[0]["active"] else None

    def picture(self, window):
        """The window's picture, or None when it cannot be told from
        another window's."""
        self._ask(ACTIVATE, id=window.key[1])
        time.sleep(ACTIVATION_SECONDS)
        before = self._active(window)
        if not before:
            return None
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
            path = Path(handle.name)
        try:
            try:
                taken = system.run(
                    ["spectacle", "-b", "-n", "-a", "-e", "-S", "-o", str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=SPECTACLE_SECONDS,
                )
            except subprocess.TimeoutExpired:
                return None
            after = self._active(window)
            if taken.returncode or not after or path.stat().st_size == 0:
                return None
            with Image.open(path) as saved:
                image = saved.convert("RGB")
            wanted = tuple(
                round(after[side] * after["scale"]) for side in ("width", "height")
            )
            same = all(
                abs(have - want) <= SIZE_SLACK
                for have, want in zip(image.size, wanted, strict=True)
            )
            unchanged = (before["width"], before["height"]) == (
                after["width"],
                after["height"],
            )
            return image if same and unchanged else None
        finally:
            system.unlink(path, missing_ok=True, ignore_errors=True)

    def ask_close(self, window):
        self._ask(CLOSE, id=window.key[1])
