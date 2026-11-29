"""Starts a game the way a double-click does on this computer, reads what
its window shows, and closes it again.

`look` is the whole interface: it answers with one of five outcomes, each
with a sentence a person can act on.

- `seen`: a window of the game was found; the answer holds its title and
  how much of its picture is drawn, the picture is saved with a small print
  of it that `alike` compares, `took` says how many seconds after the start
  it was taken, and `closed` says that the window or the game then went away
  by itself.
- `no-window`: the game started and showed no window in time.
- `not-started`: the start itself failed, with the reason, and `cause` says
  whether the `game`'s own file or start failed or this `computer` cannot
  start such a file.
- `running`: the game was already running, so nothing was started.
- `cannot-look`: DazedTL has no way to read the window on this desktop, or
  nothing shows the window now, as behind a locked screen (`hidden`). This
  never means the game failed.

Each answer names its `screen`: the display of the session DazedTL runs in,
the only one it looks at, is the "real screen". It does not see whether that
session's own display is a virtual one, as a test's is.

What it promises, whatever the desktop (the modules beside this one say how
each keeps them):

- The game starts as its user starts it: through the application this
  desktop opens the file with, in the session's own environment, never
  through a stand-in start that skips the launcher or its hooks.
- Only a window of a process that runs the game's own files is read, and
  only that window's picture is saved, whatever else is on the screen.
- It ends only processes that appeared after its own start and run the
  game's files or were opening them, never a game the user had open, and
  it removes only what those processes left in the temporary folder.
- It answers only once the game it started is closed, so no game comes up
  after the answer, and a look that is stopped ends the game at once.

The picture's fact is how much of it differs from its most common colour:
a window that draws nothing, or only a corner, is mostly one flat colour.
A game takes a while to reach a screen worth reading, so the window is read
every LOOK seconds until its picture is drawn and has stood still for
STILL looks, or SETTLE seconds have passed; the last picture is the one
kept. A look given how long the untouched game took on its way of looking
(`waits`) takes no picture as the one to keep before that, within LONGEST,
so a game still loading is not read too early.
"""

import base64
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from dazedtl import system

from ._model import CannotLook, NotStarted

__all__ = ["BLANK", "alike", "look"]

# How long a game has to show its first window.
WINDOW_SECONDS = 90
# How long a window has to draw a picture that stands still.
SETTLE_SECONDS = 30
# No look runs longer than this, however many windows come and go.
LONGEST_SECONDS = 180
POLL_SECONDS = 0.5
LOOK_SECONDS = 2.0
STILL = 3
# A window nothing shows, minimized or on a screen that is off or locked,
# is given this long to come back before the look gives up on its picture.
HIDDEN_SECONDS = 5
# A game that has left for this long, its opener ended too, is gone.
GONE_SECONDS = 5
# What a window gets to close by itself before its process is ended.
CLOSE_SECONDS = 3
END_SECONDS = 10
# How often a waiting look asks whether to stop, and what a stopped one
# gives the opener to end by itself: the app ends a stopped worker 4
# seconds after asking (translation/jobs Jobs.close).
STOP_SECONDS = 0.2
HURRIED_SECONDS = 1
# Below this share of drawn picture a window is mostly one flat colour. A
# black window with one drawn corner measured 0.04, and 0.12 on a smaller
# screen; a logo on black 0.11; title screens 0.89 to 0.98.
BLANK = 0.2
# Two looks show the same screen below this mean difference of grey levels,
# which a blinking cursor stays under.
SAME = 2.0
# The size of the grey print two pictures are compared by.
PRINT = (64, 36)


# The display a look is made on.
SCREEN = "real screen"


def _desktop(root):
    if sys.platform.startswith("linux"):
        from ._linux import Desktop
    elif os.name == "nt":
        from ._windows import Desktop
    else:
        raise CannotLook("it reads game windows on Windows and Linux only")
    return Desktop(root)


def drawn(image):
    """The share of *image* that differs from its most common colour."""
    small = image.convert("RGB").resize((160, 90), Image.Resampling.BOX)
    # Sixteen levels a channel, so noise in a flat colour stays one colour.
    counts = small.point(lambda level: level >> 4).getcolors(160 * 90) or []
    return round(1 - max(count for count, _colour in counts) / (160 * 90), 3)


def _same(first, second):
    return ImageStat.Stat(ImageChops.difference(first, second)).mean[0] < SAME


def _print(small):
    return base64.b64encode(small.tobytes()).decode("ascii")


def alike(first, second):
    """Whether the pictures two looks kept the prints *first* and *second*
    of show the same screen, as a picture that stands still does."""
    try:
        first, second = (
            Image.frombytes("L", PRINT, base64.b64decode(value, validate=True))
            for value in (first, second)
        )
    except TypeError, ValueError:
        return None
    return _same(first, second)


def look(
    executable, root, capture, *, stopped=lambda: False, progress=None, waits=None
) -> dict[str, Any]:
    """Starts *executable*, a program of the game in the folder *root*, and
    answers what its window showed, saving the picture as the PNG *capture*.

    *stopped* is asked before the start and between looks, and ends the look
    early with InterruptedError, no game started or the game closed first;
    *progress* is told each step.
    *waits* holds, by way of looking, the seconds the untouched game took to
    its picture there, which a look that way waits at least.
    """
    least = min(float((waits or {}).get(SCREEN) or 0), LONGEST_SECONDS)
    answer = _look(
        executable, root, capture, stopped, progress or (lambda _message: None), least
    )
    return {**answer, "screen": SCREEN}


def _look(executable, root, capture, stopped, progress, least) -> dict[str, Any]:
    root = Path(os.path.realpath(root))
    executable = Path(os.path.realpath(executable))
    name = executable.name
    try:
        desktop = _desktop(root)
    except CannotLook as error:
        return {
            "outcome": "cannot-look",
            "summary": f"DazedTL cannot look at windows here: {error}.",
        }
    try:
        if desktop.running():
            return {
                "outcome": "running",
                "summary": f"{root.name} is already running. Close the game, "
                "then check again.",
                "desktop": desktop.name,
            }
        if stopped():
            # Stopped while it was still getting ready: no game is started.
            raise InterruptedError("The launch check ended before it started the game.")
        started_at = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            how = desktop.begin(executable)
        except NotStarted as error:
            return {
                "outcome": "not-started",
                "summary": str(error),
                "cause": error.cause,
                "desktop": desktop.name,
            }
        answer: dict[str, Any] = {
            "desktop": desktop.name,
            "opened": how,
            "started_at": started_at,
        }
        hurried = False
        try:
            # Whatever ends the look from here on, the game is closed first.
            progress(f"Started {name} ({how})")
            found, picture = _watch(desktop, name, stopped, progress, least)
        except InterruptedError:
            hurried = True
            raise
        finally:
            answer["removed"] = _close(desktop, hurried, stopped)
        answer.update(found)
        if picture is not None:
            Path(capture).parent.mkdir(parents=True, exist_ok=True)
            picture.save(capture, "PNG")
        return answer
    finally:
        desktop.close()


def _watch(desktop, name, stopped, progress, least) -> tuple[dict[str, Any], Any]:
    """Waits for the game's window and reads it, taking no picture to keep
    before *least* seconds; returns the answer's outcome fields and the
    picture to keep, if any."""
    started = time.monotonic()
    ever = False
    absent = None
    # The window being read, when it appeared and its looks.
    watched: dict[str, Any] | None = None
    # The latest picture read: window, picture, share, seconds, its print
    # and when it was read.
    last: tuple[Any, Any, float, float, Any, float] | None = None

    def seen(closed):
        assert last is not None
        window, picture, share, seconds, small, read = last
        blank = share < BLANK
        words = (
            f"mostly blank ({share:.0%} of it differs from one flat colour)"
            if blank
            else "drawn"
        )
        ending = (
            " The window then closed and no other came."
            if closed == "window"
            else " The game then closed by itself."
            if closed == "game"
            else ""
        )
        return {
            "outcome": "seen",
            "summary": f"{name} showed a window titled “{window.caption}” "
            f"of {window.width} x {window.height} pixels after {seconds:.0f} "
            f"second{'' if round(seconds) == 1 else 's'}; its picture is "
            f"{words}.{ending}",
            "window": _window(window, seconds),
            "picture": {
                "drawn": share,
                "blank": blank,
                "width": picture.width,
                "height": picture.height,
                "print": _print(small),
            },
            "took": round(read - started, 1),
            **({"closed": True} if closed else {}),
        }, picture

    def pause(seconds):
        """Waits, asking in between whether to stop: a stopped worker has
        only a few seconds left to close the game in."""
        deadline = time.monotonic() + seconds
        while True:
            if stopped():
                raise InterruptedError("The launch check ended early at your request.")
            left = deadline - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(STOP_SECONDS, left))

    while True:
        pause(0)
        now = time.monotonic()
        keys = desktop.game()
        ever = ever or bool(keys)
        windows = desktop.windows(keys) if keys else []
        if windows:
            absent = None
            window = max(windows, key=lambda item: item.area)
            if watched is None or watched["key"] != window.key:
                watched = {"key": window.key, "since": now, "still": 0, "small": None}
                progress(f"Found the window “{window.caption}”")
            # A hidden window is drawn nowhere, so a picture of it would
            # show a blank that is not the game's.
            picture = None if window.hidden else desktop.picture(window)
            if picture is not None:
                share = drawn(picture)
                small = picture.convert("L").resize(PRINT, Image.Resampling.BOX)
                still = (
                    share >= BLANK
                    and watched["small"] is not None
                    and _same(watched["small"], small)
                )
                watched["still"] = watched["still"] + 1 if still else 0
                watched["small"] = small
                last = (window, picture, share, watched["since"] - started, small, now)
                if watched["still"] >= STILL - 1 and now - started >= least:
                    return seen("")
            waited = now - watched["since"]
            unread = not (last and last[0].key == window.key)
            if (
                (waited >= SETTLE_SECONDS and now - started >= least)
                or now - started >= LONGEST_SECONDS
                or (window.hidden and unread and waited >= HIDDEN_SECONDS)
            ):
                if not unread:
                    return seen("")
                return {
                    "outcome": "cannot-look",
                    "summary": f"DazedTL cannot look at windows here: {name} "
                    f"showed a window titled “{window.caption}”, but "
                    + (
                        "nothing shows it: the window is minimized, or the "
                        "screen is off or locked. Turn the screen on and "
                        "unlock it, or restore the window, then check again."
                        if window.hidden
                        else "its picture could not be taken."
                    ),
                    "window": _window(window, watched["since"] - started),
                    **({"hidden": True} if window.hidden else {}),
                }, None
            pause(LOOK_SECONDS)
            continue
        watched = None
        gone = not keys and desktop.ended() is not None
        absent = (absent or now) if gone else None
        if absent is not None and now - absent >= GONE_SECONDS:
            if last:
                return seen("game")
            if ever:
                return {
                    "outcome": "no-window",
                    "summary": f"{name} closed by itself after "
                    f"{now - started:.0f} seconds without showing a window.",
                }, None
            code, said = desktop.ended(), desktop.said()
            return {
                "outcome": "not-started",
                "summary": f"{name} did not start: what opens it ended "
                + (
                    f"with exit code {code}" + (f", saying “{said}”." if said else ".")
                    if code
                    else "without starting the game."
                ),
                "cause": "game",
            }, None
        limit = LONGEST_SECONDS if last else WINDOW_SECONDS
        if now - started >= limit:
            if last:
                return seen("window")
            unseen = desktop.unseen() if keys else ""
            if unseen:
                return {
                    "outcome": "cannot-look",
                    "summary": f"DazedTL cannot look at windows here: {unseen}.",
                }, None
            return {
                "outcome": "no-window",
                "summary": f"{name} showed no window within {limit} seconds."
                if ever
                else f"{name} had not started after {limit} seconds.",
            }, None
        pause(POLL_SECONDS)


def _window(window, seconds):
    return {
        "caption": window.caption,
        "width": window.width,
        "height": window.height,
        "seconds": round(seconds, 1),
    }


def _close(desktop, hurried=False, stopped=lambda: False):
    """Closes the game the look started and removes what it left; returns
    what was removed, each as its path inside the temporary folder.
    *hurried*, as after a stop, ends the game at once: the app ends a stopped
    worker a few seconds later, and a game still asked to close by itself
    would outlive it. A stop that *stopped* reports while the game is closing
    hurries the rest the same way."""

    def pending():
        try:
            return stopped()
        except InterruptedError:
            return True

    def wait(seconds, done):
        nonlocal hurried
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if done():
                return True
            if not hurried and pending():
                hurried = True
                desktop.end(desktop.game(), force=True)
                deadline = min(deadline, time.monotonic() + HURRIED_SECONDS)
            time.sleep(STOP_SECONDS)
        return done()

    def limit():
        """What an end by force gets to take effect: little once a stop
        hurries the close, whatever outlasts it."""
        return HURRIED_SECONDS if hurried else END_SECONDS

    keys = desktop.game()
    if hurried:
        desktop.end(keys, force=True)
    else:
        for window in desktop.windows(keys) if keys else []:
            desktop.ask_close(window)
        if keys and not wait(CLOSE_SECONDS, lambda: not desktop.game()):
            desktop.end(desktop.game(), force=hurried)
            if not wait(limit(), lambda: not desktop.game()):
                desktop.end(desktop.game(), force=True)

    def settled():
        # A launcher may start one more process of the game on its way out.
        late = desktop.game()
        if late:
            desktop.end(late, force=True)
        return not late and desktop.ended() is not None

    wait(limit(), settled)
    desktop.finish(hurried)
    # A helper ended by force may have started the game a moment before.
    late = desktop.game()
    if late:
        desktop.end(late, force=True)
        wait(limit(), lambda: not desktop.game())
    removed = []
    for path, name in desktop.leftovers():
        if path.is_dir() and not path.is_symlink():
            system.remove_tree(path, ignore_errors=True)
        else:
            system.unlink(path, missing_ok=True, ignore_errors=True)
        removed.append(name)
    return removed
