"""A movie's subtitles: the one definition of a subtitle line, its timing and
its text, which an assistant's report, the user's edits, the file a game
reads and the picture drawn into a movie all take from here.

A line has a start and an end in seconds on the movie's own clock, the text
it translates in the game's language (`source`) and its translation. `heard`
marks a line whose source came from listening alone, with no printed text or
game file to check it against, so the user knows which lines to listen to.

Lines never overlap: a game shows one line at a time, at the bottom of the
picture, so two at once would cover each other.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import asdict, dataclass
from itertools import pairwise

# A movie's lines and each line's text stay small enough to read on screen.
LINES_LIMIT = 2000
TEXT_LIMIT = 300
# Two rows at most, as a subtitle at the bottom of the picture shows them.
ROWS_LIMIT = 2
# The shortest a line shows for, in seconds, so it can be read at all.
SHORTEST = 0.3
# How far past the movie's length a line may end, for a rounded length.
PAST_END = 0.5


@dataclass(frozen=True)
class Line:
    start: float
    end: float
    source: str
    translation: str
    heard: bool = False

    def view(self) -> dict:
        return asdict(self)


def stamp(seconds: float) -> str:
    """A time as people read it, such as 1:02.5."""
    tenths = round(seconds * 10)
    minutes, rest = divmod(tenths, 600)
    return f"{minutes}:{rest // 10:02d}.{rest % 10}"


def _text(value, label: str, *, required: bool) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    value = unicodedata.normalize("NFC", value).replace("\r\n", "\n").strip()
    if required and not value:
        raise ValueError(f"{label} is empty.")
    if len(value) > TEXT_LIMIT:
        raise ValueError(f"{label} is longer than {TEXT_LIMIT} characters.")
    rows = value.split("\n")
    if len(rows) > ROWS_LIMIT or (
        len(rows) > 1 and not all(row.strip() for row in rows)
    ):
        raise ValueError(f"{label} must be one or two rows of text.")
    if any(unicodedata.category(c) == "Cc" and c != "\n" for c in value):
        raise ValueError(f"{label} holds a control character.")
    return value


def _seconds(value, label: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a number of seconds, 0 or more.")
    return round(float(value), 3)


def lines(value, duration: float | None = None) -> list[Line]:
    """The lines of `value`, a list of objects with start, end, source,
    translation and an optional heard, checked and sorted by start; `duration`,
    the movie's length in seconds, bounds their timing. What it refuses
    names the line and why, so an assistant or the user can fix it."""
    if not isinstance(value, list):
        raise ValueError("A movie's lines must be a list.")
    if len(value) > LINES_LIMIT:
        raise ValueError(f"A movie holds at most {LINES_LIMIT} lines.")
    found = []
    for number, item in enumerate(value, 1):
        label = f"Line {number}"
        if not isinstance(item, dict):
            raise ValueError(f"{label} must be an object.")
        unknown = set(item) - {"start", "end", "source", "translation", "heard"}
        if unknown:
            raise ValueError(
                f"{label} has fields lines don't have: {', '.join(sorted(unknown))}."
            )
        start = _seconds(item.get("start"), f"{label}'s start")
        end = _seconds(item.get("end"), f"{label}'s end")
        label = f"The line at {stamp(start)}"
        if end - start < SHORTEST:
            raise ValueError(
                f"{label} must end at least {SHORTEST} seconds after it starts."
            )
        if duration is not None and end > duration + PAST_END:
            raise ValueError(
                f"{label} ends at {stamp(end)}, after the movie ends at {stamp(duration)}."
            )
        heard = item.get("heard", False)
        if type(heard) is not bool:
            raise ValueError(f"{label}'s heard must be true or false.")
        found.append(
            Line(
                start,
                end,
                _text(item.get("source", ""), f"{label}'s source", required=False),
                _text(item.get("translation"), f"{label}'s translation", required=True),
                heard,
            )
        )
    found.sort(key=lambda line: (line.start, line.end))
    for before, after in pairwise(found):
        if after.start < before.end:
            raise ValueError(
                f"The lines at {stamp(before.start)} and {stamp(after.start)} overlap; "
                "end one before the next starts."
            )
    return found


def _vtt_time(seconds: float) -> str:
    millis = round(seconds * 1000)
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    seconds, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _escaped(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def webvtt(found: list[Line]) -> str:
    """The translation of `found` as WebVTT, the file a game's subtitle
    add-on reads beside the movie."""
    cues = [
        f"{_vtt_time(line.start)} --> {_vtt_time(line.end)}\n{_escaped(line.translation)}"
        for line in found
    ]
    return "WEBVTT\n\n" + "".join(cue + "\n\n" for cue in cues)
