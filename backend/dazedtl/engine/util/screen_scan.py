"""What a picture of a game's screen shows about text that does not fit,
for the assistant to look at (the release playtest's captures, and screen
proof's pictures with their driver's labels, translation/screen_proof.py).

A game's windows cut their own text off at their inner edge, and the
playtest measures what they draw itself (util/playtest/harness/page.js). Text
drawn on a sprite or a picture has no such edge: it may run past the screen,
past its own sprite's frame, or across the border of a frame drawn under it,
as a status page whose lines ran out of their frame onto the map did. The
harness sends each capture's layout, the screen rectangles of the open
windows and of each sprite's text, and `scan` reads the picture with them.

A fact is what the picture shows, never a verdict on the game: the assistant
looks at the capture and fixes the text or answers why it is right, and no
fact holds a status.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# Pixels of outline and shadow a glyph may reach past where its text ends.
SLACK = 3
# A border is a line at least this many text heights long above and below
# the text, straight down one column.
REACH = 1.5
# Of a column's pixels above and below the text, the share that must be an
# edge for it to be a border.
STRAIGHT = 0.9
# An edge's least change in brightness.
EDGE = 48
# More border columns under one text than this is a texture, not a frame.
TEXTURE = 3


def scan(picture: str | Path, layout: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The facts a capture's *picture* and its *layout* (the harness's
    `layoutNow`) show about sprite text, each with the text and where."""
    layout = layout or {}
    texts = [row for row in layout.get("texts") or [] if _rect(row.get("rect"))]
    if not texts:
        return []
    gray = _gray(picture)
    if gray is None:
        return []
    height, width = gray.shape
    facts = []
    for row in texts:
        x, y, w, h = _rect(row["rect"])
        fact = None
        if x + w > width + SLACK or x < -SLACK or y + h > height + SLACK or y < -SLACK:
            fact = ("past-screen", "runs past the edge of the screen")
        elif _rect(row.get("frame")) and _outside(row["rect"], row["frame"]):
            fact = ("past-frame", f"runs past the edge of its {row.get('sprite') or 'sprite'}")
        else:
            crossed = _crossing_window(row["rect"], layout.get("windows") or [])
            if crossed:
                fact = ("crosses-border", f"runs across the edge of {crossed}")
            elif _border_columns(gray, row["rect"]):
                fact = ("crosses-border", "runs across a frame drawn under it")
        if fact:
            facts.append(
                {
                    "fact": fact[0],
                    "note": f"This text {fact[1]}.",
                    "text": row.get("text", ""),
                    "rect": [x, y, w, h],
                }
            )
    return facts


def _rect(value: Any) -> tuple[int, int, int, int] | None:
    """A rectangle [x, y, width, height] with room in it, or None."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        # A sprite with a NaN transform sends null or NaN.
        x, y, w, h = (int(round(float(part))) for part in value)
    except TypeError, ValueError, OverflowError:
        return None
    return (x, y, w, h) if w > 0 and h > 0 else None


def _gray(picture: str | Path):
    """The picture in shades of gray, or None where it can't be read.

    Through imdecode, as imagetools' load_rgba reads: OpenCV's own path
    handling returns None on Windows for a path with Japanese in it, which a
    game's folder or a user's profile often holds.
    """
    import cv2
    import numpy as np

    try:
        image = cv2.imdecode(np.fromfile(str(picture), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    except Exception:
        return None
    return image if image is not None and image.size else None


def _outside(rect, frame) -> bool:
    """Whether text at *rect* reaches past its sprite's *frame*, which cuts
    it off there."""
    x, y, w, h = _rect(rect)
    fx, fy, fw, fh = _rect(frame)
    return x + w > fx + fw + SLACK or x < fx - SLACK or y + h > fy + fh + SLACK or y < fy - SLACK


def _crossing_window(rect, windows) -> str | None:
    """The window whose left or right edge runs through text at *rect*
    drawn over it, which the window's frame does not cut."""
    x, y, w, h = _rect(rect)
    middle = y + h / 2
    for window in windows:
        frame = _rect(window.get("frame"))
        if not frame:
            continue
        fx, fy, fw, fh = frame
        if not fy <= middle <= fy + fh:
            continue
        for edge in (fx, fx + fw):
            if x + SLACK * 2 < edge < x + w - SLACK * 2:
                return str(window.get("window") or "a window")
    return None


def _border_columns(gray, rect) -> list[int]:
    """The columns inside text at *rect* that a straight border crosses: an
    edge down most of the column for a text height and a half above and
    below the text, in no more than a few columns, since a texture such as
    a fence or tiles has many."""
    import numpy as np

    height, width = gray.shape
    x, y, w, h = _rect(rect)
    reach = int(h * REACH)
    top, bottom = y - reach, y + h + reach
    left, right = x + SLACK * 2, x + w - SLACK * 2
    if top < 0 or bottom > height or left < 1 or right >= width - 1 or right <= left:
        return []
    area = gray[top:bottom, left - 1 : right + 2].astype(np.int16)
    # The change in brightness across each column, above and below the text.
    change = np.abs(area[:, 2:] - area[:, :-2])
    rows = np.r_[0:reach, reach + h : reach + h + reach]
    share = (change[rows] >= EDGE).mean(axis=0)
    found = [int(left + column) for column in np.flatnonzero(share >= STRAIGHT)]
    # A border drawn two pixels wide is one border.
    borders = [column for index, column in enumerate(found) if not index or column - found[index - 1] > 2]
    return borders if 0 < len(borders) <= TEXTURE else []
