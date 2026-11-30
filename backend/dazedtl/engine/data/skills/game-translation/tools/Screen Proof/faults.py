"""What a screen proof's run shows wrong on screen, on any engine.

    python -I faults.py <build output> [<original output>]

Each output is the `screen-proof` folder of a copy after a look, which holds
the files a driver writes by DazedTL's driver contract (the module docstring
of translation/screen_proof.py). This reads two of them, labels.tsv and
messages.tsv, and nothing else, so it names no game, box or screen size:
each label's row gives its screen's size and each message's row its room.

It reports three faults, one a line:

- wide: a message drawn wider than its room, which the box cuts at its edge
  or draws past its frame.
- overlap: two texts of different boxes on one screen covering each other,
  by more than 4 px across and half the shorter one's height.
- below the screen: a text whose bottom is past the screen's, but less than
  three of its rows past, since a list's rows further down are scrolled out
  of sight and never shown.

With the output of the original copy run with the same steps, an overlap the
original shows too on that screen between the same boxes, and text below
the screen in a box whose original text reaches as far down, are the game's
own and left out. Without it, both are reported, the game's own included.
A row with the wrong number of fields, such as text with an unescaped tab,
is reported as unreadable rather than left out.
"""

import collections
import re
import sys
from pathlib import Path

LABELS = ("screen", "box", "text", "x", "y", "width", "height", "screen_width", "screen_height")
MESSAGES = ("kind", "key", "box", "text", "width", "room")


def unescape(value):
    return re.sub(r"\\([tn\\])", lambda m: {"t": "\t", "n": "\n"}.get(m[1], m[1]), value)


def table(folder, name, columns, said):
    """The rows of the driver's file *name*, by its columns; none when the
    driver wrote no such file. A row that cannot be read is said, since a
    row left out silently would hide its fault."""
    path = Path(folder) / name
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    missing = [column for column in columns if column not in header]
    if missing:
        sys.exit(f"{path} has no column {', '.join(missing)}: it does not follow the driver's contract.")
    rows = []
    for number, line in enumerate(lines[1:], 2):
        fields = line.split("\t")
        if len(fields) == len(header):
            rows.append({column: unescape(value) for column, value in zip(header, fields)})
        elif line:
            said.append(f"unreadable\t{path}\tline {number}\t{len(fields)} fields of {len(header)}: an unescaped tab")
    return rows


def number(value):
    try:
        return float(value)
    except ValueError:
        return 0.0


def screens(folder, said):
    """Each screen's drawn texts."""
    shown = collections.defaultdict(list)
    for row in table(folder, "labels.tsv", LABELS, said):
        shown[row["screen"]].append(
            {
                "box": row["box"],
                "text": row["text"],
                **{key: number(row[key]) for key in ("x", "y", "width", "height", "screen_height")},
            }
        )
    return shown


def overlaps(rows):
    """The pairs of texts of different boxes that cover each other, by the
    two boxes and the first one's row."""
    found = {}
    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            if a["box"] == b["box"]:
                continue
            across = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
            down = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
            if across > 4 and down > min(a["height"], b["height"]) / 2:
                found[a["box"], b["box"], a["y"]] = (across, a["text"], b["text"])
    return found


def faults(build, original=None):
    """The faults the build's output shows, as lines."""
    said, seen = [], set()
    before = screens(original, said) if original else {}
    for screen, rows in screens(build, said).items():
        own = overlaps(before.get(screen, []))
        reach = collections.defaultdict(float)
        for row in before.get(screen, []):
            reach[row["box"]] = max(reach[row["box"]], row["y"] + row["height"])
        for key, (across, a, b) in overlaps(rows).items():
            if key not in own and (a, b) not in seen:
                seen.add((a, b))
                said.append(f"overlap\t{screen}\t{key[0]} / {key[1]}\t{across:.0f} px\t{a!r} / {b!r}")
        for row in rows:
            bottom = row["y"] + row["height"]
            if bottom > max(row["screen_height"], reach[row["box"]]) and row["y"] < row["screen_height"] + row["height"] * 3:
                if (row["text"],) not in seen:
                    seen.add((row["text"],))
                    said.append(f"below the screen\t{screen}\t{row['box']}\t{bottom - row['screen_height']:.0f} px\t{row['text']!r}")
    for row in table(build, "messages.tsv", MESSAGES, said):
        width, room = number(row["width"]), number(row["room"])
        if width > room:
            said.append(f"wide\t{row['box']}\t{row['key']}\t{width:.0f} of {room:.0f} px\t{row['text']!r}")
    return said


def main(argv):
    if not argv or len(argv) > 2:
        sys.exit(__doc__)
    found = faults(argv[0], argv[1] if len(argv) > 1 else None)
    for line in found:
        print(line)
    print(f"{len(found)} faults" if found else "No faults found.")


if __name__ == "__main__":
    main(sys.argv[1:])
