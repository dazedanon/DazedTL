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

Every answer of a way that started something also says what the start
itself showed, picture or not (`start`, screen checks plan, section 14):
whether the game's own program came up (`ran`), for how many `seconds`
until it ended or the look began to close it, and how it `ended`: `asked`,
it closed when the look asked its windows to; `forced`, the look ended it;
or `itself`, with the `code` its start ended with where that is known, the
exit code of the program the look started, which is the game's own where
it runs directly or through Wine. Its `window` is kept whenever one came,
and the summary says the start's facts in one sentence. So a look that
took no picture, `cannot-look` with `start.ran`, still reports that the
game came up, stayed up and opened its window.

Each answer names its `screen`, the way it looked: the display of the
session DazedTL runs in is the "real screen", whether or not that display is
a virtual one, as a test's is; a "hidden display" (KDE Plasma) or a "hidden
desktop" (Windows) is one a look starts for itself, which nobody sees
(HIDDEN_WAYS).

Two ways. On KDE Plasma's Wayland session a look tries a hidden display
first (_hidden), and on Windows 10 and later a desktop of its own (_windows),
so nothing opens on the user's screen and it may be off or locked; it tries
the real screen second, when the hidden way could not look or got no window
that drew and stayed, and only while the real screen is on and unlocked
(screen checks plan, section 8). `tried` lists what each way returned, in
order, a real screen not tried with its state (`dark`, which `dark()` reads
now); the answer is the way whose window drew and stayed, else one whose
window drew, else what the last way that could look returned, else the last
on which the game ran, its summary then giving each way's. Elsewhere the
real screen is the one way, and a look answers as it always has. A game already running, or a start refused before
anything ran, answers for every way at once, its `screen` empty.

A look may be held to some ways (`ways`), as a screen proof's copy of a game
is to the hidden ones (translation/screen_proof): where none of them is
offered it answers `cannot-look` and starts nothing. It may be given a
`home`, a folder that becomes the game's home, data, settings and temporary
folders wherever the look runs the program itself (`own_home`): a program
of this system on Linux, any program on a hidden desktop on Windows. A
program another application opens keeps the home and the Wine prefix that
application gives it, which the look cannot change. And it may be told to
end once the game writes a file (`until`) rather than once its picture
stands still, within LONGEST.

What it promises, whatever the desktop (the modules beside this one say how
each keeps them):

- The game starts as its user starts it: through the application this
  desktop opens the file with, in the session's own environment, never
  through a stand-in start that skips the launcher or its hooks. On a
  hidden desktop Windows runs the program itself, as a double-click does
  once nothing asks first, and a program something would ask about is left
  to the real screen.
- Nothing a look started outlives it on a way nobody sees, whatever ends it.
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

from ._model import SCREEN_STATE, CannotLook, NotStarted

__all__ = [
    "BLANK",
    "DESKTOP",
    "HIDDEN",
    "HIDDEN_WAYS",
    "SCREEN",
    "alike",
    "dark",
    "look",
    "own_home",
    "running",
]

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


# The ways a look is made, each named for the display it reads.
SCREEN = "real screen"
HIDDEN = "hidden display"
DESKTOP = "hidden desktop"
# The ways nobody sees, whose blank picture or missing window says nothing
# of the game until the real screen shows the same.
HIDDEN_WAYS = (HIDDEN, DESKTOP)
# What every answer of a look that could not look starts with.
CANNOT = "DazedTL cannot look at windows here: "
# Why the real screen is not tried after a hidden way, by `dark`.
DARK = {
    "locked": "the real screen is locked, so DazedTL did not look there",
    "off": "the real screen is off, so DazedTL did not look there",
}


def _ways():
    """The ways to look here, in the order they are tried."""
    if sys.platform.startswith("linux"):
        from . import _linux

        if _linux.hidden_display():
            return (HIDDEN, SCREEN)
    elif os.name == "nt":
        from . import _windows

        if _windows.hidden_desktop():
            return (DESKTOP, SCREEN)
    return (SCREEN,)


def _dark():
    """Why the real screen cannot be looked at now, one of DARK, or "": as
    the test scenarios' stand-in says, else as this system reads it."""
    stood = os.environ.get(SCREEN_STATE, "")
    if stood in DARK:
        return stood
    if os.name == "nt":
        from . import _windows

        return _windows.dark()
    from . import _linux

    return _linux.dark()


def dark():
    """Why a look here would not try the real screen now, one of DARK's
    keys, or "": only where a hidden way comes first."""
    return _dark() if len(_ways()) > 1 else ""


def running(root):
    """Whether a program of the game in the folder *root* runs now, as a
    look reads it before it starts one."""
    root = Path(os.path.realpath(root))
    if sys.platform.startswith("linux"):
        from ._linux import running as linux

        return linux(root)
    if os.name == "nt":
        from ._windows import Desktop

        return Desktop(root).running()
    return False


def own_home(executable):
    """Whether a look here runs *executable* itself, so that a `home` it is
    given is the game's: a program of this system on Linux, which runs as
    it is, and any program on Windows' hidden desktop; not a Windows program
    on Linux, which the application the desktop opens it with starts in the
    home and Wine prefix that application picks."""
    if sys.platform.startswith("linux"):
        from ._linux import start

        try:
            return start(Path(os.path.realpath(executable))).direct
        except NotStarted:
            return False
    return os.name == "nt"


def _desktop(
    root, way=SCREEN, stopped=lambda: False, progress=lambda _message: None, home=None
):
    if sys.platform.startswith("linux"):
        from ._linux import Desktop

        if way == HIDDEN:
            from ._hidden import Display

            return Desktop(
                root,
                hidden=lambda plan: Display(plan, stopped, progress),
                home=home,
            )
    elif os.name == "nt":
        from ._windows import Desktop

        return Desktop(root, hidden=way == DESKTOP, home=home)
    else:
        raise CannotLook("it reads game windows on Windows and Linux only")
    return Desktop(root, home=home)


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
    executable,
    root,
    capture,
    *,
    stopped=lambda: False,
    progress=None,
    waits=None,
    ways=None,
    until=None,
    home=None,
) -> dict[str, Any]:
    """Starts *executable*, a program of the game in the folder *root*, and
    answers what its window showed, saving the picture as the PNG *capture*.

    *stopped* is asked before the start and between looks, and ends the look
    early with InterruptedError, no game started or the game closed first;
    *progress* is told each step.
    *waits* holds, by way of looking, the seconds the untouched game took to
    its picture there, which a look that way waits at least.
    *ways*, when given, are the only ways it may look; *until*, a file, ends
    the look once the game writes it; *home*, a folder, holds the game's
    home where the look runs the program itself (`own_home`).
    """
    progress = progress or (lambda _message: None)
    capture = Path(capture)
    allowed, ways = ways, tuple(way for way in _ways() if ways is None or way in ways)
    if not ways:
        return {
            "outcome": "cannot-look",
            "summary": f"{CANNOT}this look may use only "
            + " or ".join(f"a {way}" for way in allowed or ())
            + ", which this computer does not offer now, so it started nothing.",
            "screen": "",
        }
    # Each way keeps its picture apart until one answers for the look.
    pictures = {
        way: capture
        if len(ways) == 1
        else capture.with_name(f"{capture.stem}.{index}{capture.suffix}")
        for index, way in enumerate(ways)
    }
    tried: list[dict[str, Any]] = []
    # A worker ended by force between two ways leaves its picture behind.
    for picture in pictures.values():
        if picture != capture:
            system.unlink(picture, missing_ok=True, ignore_errors=True)
    try:
        for way in ways:
            if tried:
                if _stayed(tried[-1]):
                    break
                why = _dark() if way == SCREEN else ""
                if why:
                    tried.append(
                        {
                            "outcome": "cannot-look",
                            "summary": CANNOT + DARK[why] + ".",
                            "screen": way,
                            "dark": why,
                        }
                    )
                    continue
            least = min(float((waits or {}).get(way) or 0), LONGEST_SECONDS)
            answer, final = _look(
                executable,
                root,
                pictures[way],
                stopped,
                progress,
                least,
                way,
                len(ways) > 1,
                until=Path(until) if until else None,
                home=Path(home) if home else None,
            )
            if final and not tried and len(ways) > 1:
                # A game already open, or a start refused before anything
                # ran, answers for every way and was looked at on none.
                return {**answer, "screen": ""}
            tried.append({**answer, "screen": way})
            if final:
                break
        return _answer(tried, capture, pictures)
    finally:
        for picture in pictures.values():
            if picture != capture:
                system.unlink(picture, missing_ok=True, ignore_errors=True)


def _drew(answer):
    """Whether a way's window drew a picture that is not mostly blank."""
    return answer["outcome"] == "seen" and not answer["picture"]["blank"]


def _stayed(answer):
    """Whether a way's window drew and stayed, which no other way improves."""
    return _drew(answer) and not answer.get("closed")


def _answer(tried, capture, pictures):
    """The look's answer from what each way *tried* returned: the way whose
    window drew and stayed, else the last whose window drew, else the last
    that could look, else the last on which the game ran, else the last; its
    picture becomes *capture*."""
    if len(tried) == 1 and len(pictures) == 1:
        return tried[0]
    stayed = [answer for answer in tried if _stayed(answer)]
    drew = [answer for answer in tried if _drew(answer)]
    looked = [answer for answer in tried if answer["outcome"] != "cannot-look"]
    ran = [answer for answer in tried if (answer.get("start") or {}).get("ran")]
    chosen = (stayed[:1] or drew or looked or ran or tried)[-1]
    if pictures[chosen["screen"]].is_file():
        system.replace(pictures[chosen["screen"]], capture)
    else:
        system.unlink(capture, missing_ok=True)
    answer = {**chosen, "tried": tried}
    if len(tried) > 1:
        answer["summary"] = " ".join(_said(entry) for entry in tried)
        # The summary says why each way saw nothing, a hidden window too.
        answer.pop("hidden", None)
    return answer


def _said(entry):
    """What one way returned, as the look's summary says it: a reason that
    names its way stands as it is, anything else after the way's name."""
    said = entry["summary"].removeprefix(CANNOT)
    if said.startswith((f"the {entry['screen']} ", f"a {entry['screen']} ")):
        return said[:1].upper() + said[1:]
    return f"{entry['screen'].capitalize()}: {said}"


def _look(
    executable, root, capture, stopped, progress, least, way, named, *, until, home
) -> tuple[dict[str, Any], bool]:
    """One way's look, and whether it answers for every way, as a game
    already running or a start refused before anything ran does. *named*
    says the way in its progress, where there are two; *until* and *home*
    are `look`'s."""
    root = Path(os.path.realpath(root))
    executable = Path(os.path.realpath(executable))
    name = executable.name
    try:
        desktop = _desktop(root, way, stopped, progress, home)
    except CannotLook as error:
        return {"outcome": "cannot-look", "summary": f"{CANNOT}{error}."}, False
    try:
        if desktop.running():
            return {
                "outcome": "running",
                "summary": f"{root.name} is already running. Close the game, "
                "then check again.",
                "desktop": desktop.name,
            }, True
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
            }, True
        except CannotLook as error:
            # A hidden way that is not used or did not start; no game ran.
            return {
                "outcome": "cannot-look",
                "summary": f"{CANNOT}{error}.",
                "desktop": desktop.name,
            }, False
        answer: dict[str, Any] = {
            "desktop": desktop.name,
            "opened": how,
            "started_at": started_at,
        }
        ran = _Ran()
        hurried = False
        try:
            # Whatever ends the look from here on, the game is closed first.
            progress(f"Started {name} ({how})" + (f" on the {way}" if named else ""))
            try:
                found, picture = _watch(
                    desktop, name, stopped, progress, least, ran, until
                )
            except CannotLook as error:
                # The hidden way cannot show this game, or ended.
                found, picture = (
                    {"outcome": "cannot-look", "summary": f"{CANNOT}{error}."},
                    None,
                )
        except InterruptedError:
            hurried = True
            raise
        finally:
            closing = time.monotonic()
            answer["removed"], ended, code = _close(desktop, hurried, stopped)
        answer.update(found)
        start = ran.facts(closing, ended, code)
        answer["start"] = start
        if ran.window and "window" not in answer:
            answer["window"] = ran.window
        if start["ran"]:
            answer["summary"] += " " + _ran_for(start)
        if picture is not None:
            Path(capture).parent.mkdir(parents=True, exist_ok=True)
            picture.save(capture, "PNG")
        return answer, False
    finally:
        desktop.close()


class _Ran:
    """What a start itself shows as the look watches it: when the game's own
    program was first and last seen up, and the first window it showed."""

    def __init__(self):
        self.began = time.monotonic()
        self.came: float | None = None
        self.last: float | None = None
        self.window: dict[str, Any] | None = None

    def saw(self, keys, now):
        if keys:
            if self.came is None:
                self.came = now
            self.last = now

    def facts(self, closing, ended, code):
        """The start's facts, as `start` holds them, once the look closed
        what it started at *closing*, as *ended* says, *code* the exit code
        of a start that ended by itself."""
        facts: dict[str, Any] = {"ran": self.came is not None}
        if self.came is not None:
            until = self.last if ended == "itself" else closing
            facts["seconds"] = round(max(0.0, (until or closing) - self.came), 1)
        facts["ended"] = ended
        if ended == "itself" and code is not None:
            facts["code"] = code
        return facts


def _seconds(seconds):
    count = round(seconds)
    return f"{count} second{'' if count == 1 else 's'}"


def _ran_for(start):
    """The sentence a way's summary gives of a start on which the game ran."""
    long = _seconds(start["seconds"]) if round(start["seconds"]) else "under a second"
    ran = f"It ran for {long}"
    if start["ended"] == "asked":
        return f"{ran} and closed when DazedTL asked it to."
    if start["ended"] == "forced":
        return f"{ran}, until DazedTL ended it."
    code = start.get("code")
    return f"{ran} and closed by itself" + (
        f", with exit code {code}." if code is not None else "."
    )


def _watch(
    desktop, name, stopped, progress, least, ran, until=None
) -> tuple[dict[str, Any], Any]:
    """Waits for the game's window and reads it, taking no picture to keep
    before *least* seconds, and tells *ran* what it sees of the start;
    returns the answer's outcome fields and the picture to keep, if any.
    Given *until*, a file, it reads on until the game writes that file,
    within LONGEST, however still the picture stands."""
    started = time.monotonic()

    def written():
        return until is not None and until.exists()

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
        # How the game itself ended the start's sentence says (_ran_for).
        ending = (
            " The window then closed and no other came." if closed == "window" else ""
        )
        return {
            "outcome": "seen",
            "summary": f"{name} showed a window titled “{window.caption}” "
            f"of {window.width} x {window.height} pixels after "
            f"{_seconds(seconds)}; its picture is {words}.{ending}",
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

    def pause(seconds, sample=False):
        """Waits, asking in between whether to stop: a stopped worker has
        only a few seconds left to close the game in. *sample* also tells
        *ran* every POLL_SECONDS whether the game is still up, so the time
        it ran is not cut short by a long wait between looks."""
        deadline = time.monotonic() + seconds
        sampled = time.monotonic()
        while True:
            if stopped():
                raise InterruptedError("The launch check ended early at your request.")
            now = time.monotonic()
            left = deadline - now
            if left <= 0:
                return
            if sample and now - sampled >= POLL_SECONDS:
                sampled = now
                ran.saw(desktop.game(), now)
            time.sleep(min(STOP_SECONDS, left))

    while True:
        pause(0)
        now = time.monotonic()
        keys = desktop.game()
        ran.saw(keys, now)
        windows = desktop.windows(keys) if keys else []
        if windows:
            absent = None
            window = max(windows, key=lambda item: item.area)
            if watched is None or watched["key"] != window.key:
                watched = {"key": window.key, "since": now, "still": 0, "small": None}
                if ran.window is None:
                    ran.window = _window(window, now - started)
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
                if (
                    until is None
                    and watched["still"] >= STILL - 1
                    and now - started >= least
                ):
                    return seen("")
            waited = now - watched["since"]
            unread = not (last and last[0].key == window.key)
            if (
                (until is None and waited >= SETTLE_SECONDS and now - started >= least)
                or written()
                or now - started >= LONGEST_SECONDS
                or (window.hidden and unread and waited >= HIDDEN_SECONDS)
            ):
                if not unread:
                    return seen("")
                return {
                    "outcome": "cannot-look",
                    "summary": f"{CANNOT}{name} "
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
            pause(LOOK_SECONDS, sample=True)
            continue
        watched = None
        gone = not keys and desktop.ended() is not None
        absent = (absent or now) if gone else None
        if absent is not None and now - absent >= GONE_SECONDS:
            if last:
                return seen("game")
            if ran.window:
                # No picture was taken, and the reason is the game's closing,
                # not this computer's.
                return {
                    "outcome": "cannot-look",
                    "summary": f"{name} showed a window titled "
                    f"“{ran.window['caption']}”, but the game closed before its "
                    "picture was taken.",
                }, None
            if ran.came is not None:
                # How and when it closed the start's sentence says.
                return {
                    "outcome": "no-window",
                    "summary": f"{name} showed no window.",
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
                    "summary": f"{CANNOT}{unseen}.",
                }, None
            return {
                "outcome": "no-window",
                "summary": f"{name} showed no window within {limit} seconds."
                if ran.came is not None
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
    what was removed, each as its path inside the temporary folder, how the
    start ended (`start`'s `ended`) and, ended by itself, the exit code of
    what the look started, None while that runs or is unknown.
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
    # Nothing the look started is left to close, neither a process of the
    # game nor what opened it: it ended by itself. What opened it still at
    # work, as while a game is still coming up, is ended below.
    code = None if keys else desktop.ended()
    ended = "itself" if code is not None else "forced"
    if hurried:
        desktop.end(keys, force=True)
    else:
        try:
            windows = desktop.windows(keys) if keys else []
            unforced = True
        except CannotLook:
            # Nothing shows them where the look started them, or one shows on
            # the real screen, where it must not stay: they end at once.
            desktop.end(keys, force=True)
            windows, unforced = [], False
        for window in windows:
            desktop.ask_close(window)
        if keys and wait(CLOSE_SECONDS, lambda: not desktop.game()):
            if windows:
                ended = "asked"
            elif unforced and desktop.ended() is not None:
                # Nothing asked it to, and nothing it started is left.
                ended, code = "itself", desktop.ended()
        elif keys:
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
    return removed, ended, code
