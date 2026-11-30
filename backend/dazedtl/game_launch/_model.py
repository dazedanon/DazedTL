"""What the desktops of game_launch share: a window, a start, the two ways a
look ends before any window is read, and the test scenarios' stand-ins.

DAZEDTL_TEST_HIDDEN_FAILS stands in for a hidden way that cannot start, its
value the reason, and DAZEDTL_TEST_SCREEN, "locked" or "off", for the real
screen's state, so the test scenarios reach both ways' reports (`twoWays` in
scripts/testkit/scenarios.mjs): on Linux the first also offers a hidden
display on any desktop.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HIDDEN_FAILS = "DAZEDTL_TEST_HIDDEN_FAILS"
SCREEN_STATE = "DAZEDTL_TEST_SCREEN"


def hidden_fails():
    """Raises CannotLook with the scenarios' reason for a hidden way that
    cannot start, when one stands in."""
    stood = os.environ.get(HIDDEN_FAILS)
    if stood:
        raise CannotLook(stood)


# What DazedTL adds to its own processes, which no double-click carries.
OWN_VARIABLES = ("PYTHON", "DAZEDTL_", "ELECTRON_", "CHROME_", "NODE_", "NPM_")
# Variables that hold a key or a token, such as a provider's API key in the
# environment DazedTL was started from: a game has no use for one. A name
# counts when it holds one of these words, or is KEY or ends in _KEY, so
# that MONKEY and KEYBOARD_LAYOUT stay.
SECRET = re.compile(
    r"API[_-]?KEY|ACCESS[_-]?KEY|(?:^|_)KEY$|SECRET|TOKEN|PASSWORD|CREDENTIAL",
    re.IGNORECASE,
)
INSTALL = Path(__file__).resolve().parents[3]


def environment():
    """The desktop session's environment, as a double-click passes it on:
    this process's without what DazedTL added for itself, and without any
    key or token it holds."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(OWN_VARIABLES) and not SECRET.search(name)
    }
    # Electron renames the desktop for itself and keeps the real name here.
    original = kept.pop("ORIGINAL_XDG_CURRENT_DESKTOP", None)
    if original:
        kept["XDG_CURRENT_DESKTOP"] = original
    install = os.path.normcase(str(INSTALL)) + os.sep
    path = next((name for name in kept if name.upper() == "PATH"), "PATH")
    kept[path] = os.pathsep.join(
        part
        for part in kept.get(path, "").split(os.pathsep)
        if part and not os.path.normcase(part + os.sep).startswith(install)
    )
    return kept


class CannotLook(Exception):
    """DazedTL cannot look at windows on this computer; the message says why
    and completes "DazedTL cannot look at windows here: "."""


class NotStarted(Exception):
    """The game could not be started; the message is a whole sentence.
    `cause` says what kept it from starting: the `game`'s own file or start,
    or this `computer`, such as one where nothing opens that kind of file."""

    def __init__(self, message, cause="game"):
        super().__init__(message)
        self.cause = cause


@dataclass(frozen=True)
class Window:
    """A window of the game: `key` is the desktop's own name for it, the
    size is its drawing area's, and `hidden` says nothing shows it now, as
    when it is minimized or the screen is off or locked, so it has no
    picture."""

    key: Any
    pid: int
    caption: str
    width: int
    height: int
    hidden: bool = False

    @property
    def area(self):
        return self.width * self.height


@dataclass
class Start:
    """How a double-click starts a file here: the command, the folder it
    runs in, the words for it, and whether the file itself is the program
    (`direct`) rather than one that another program opens."""

    command: list[str]
    folder: str
    how: str
    direct: bool
