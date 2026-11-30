"""Put the screen-proof driver and its inputs into a copy of a Bakin game.

    python -I proof.py install <copy> <script> [<script file>]
    python -I proof.py steps <copy> <steps file>
    python -I proof.py lines <copy> <lines file>

<copy> is the game folder `screen-proof begin` printed as `path`; nothing
outside it is written. It runs on Windows and Linux with Python alone.

install  Appends Driver.cs, beside this file, to <script>, a C# script the
         game runs on its title screen, named by its path in the project, such
         as script/TitleOverlay.cs, and calls ProofDriver.Arm() from that
         script's one `public override void Update()`. It writes the result,
         scrambled as the engine reads it, to the copy's
         data/translation/<script>, which the patch's hook copies over the
         folder the engine reads. The script's text comes from <script file>,
         plain or scrambled, or else from the copy's own
         data/translation/<script> where the patch ships one. The game's own
         script is in data.rbpack, so only that game's unpacker gets it out.
         Installing again replaces the driver.
steps    Writes the steps the driver runs to the copy's proof/steps.txt: one
         step a line, `kind|name|frames|argument`, `#` for a comment. A name
         saves a picture of the screen after the step's frames; a name that
         starts with @ records the screen's texts without a picture. In an
         argument, `text:` reads the rest as text, several joined by ##, with
         \\n for a line break.
lines    Writes the lines the driver measures to the copy's proof/lines.txt,
         from a tab-separated file: `kind`, `key`, `text`, no header, text
         escaped as \\t, \\n and \\\\. The kind is dialogue, message, or the
         name or guid of the layout whose panel draws the line.

Each prints the files `screen-proof save` keeps for later copies. The lines
are the build's and change with it, so write them into each new copy. A
box's room that a picture confirmed goes in proof/rooms.txt, `box` TAB
pixels, written by hand; the driver reports a box's own width otherwise.
"""

import base64
import json
import re
import sys
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
DRIVER = HERE / "Driver.cs"
MARK = DRIVER.read_text(encoding="utf-8").splitlines()[0]
UPDATE = re.compile(r"public\s+override\s+void\s+Update\s*\(\s*\)\s*\{")
CALL = "ProofDriver.Arm();"
# The engine's code table for loose files, seen on every Bakin game so far;
# install reads the table from a scrambled file of the copy where it can.
ENGINE_TABLE = 13
HOOK_FILES = (
    "data/BakinTranslationHook.dll",
    "data/bakinplayer.exe.config",
    "data/BakinTranslationHookWine.dll",
    "data/common.dll.config",
)


def codes(multiplier):
    table = list(range(16))
    for j in range(16):
        k = (j * multiplier + 1) % 16
        table[j], table[k] = table[k], table[j]
    return bytes((table[i] * i) & 0xFF for i in range(16))


def scramble(data, multiplier, sign=1):
    """Bakin's additive scramble of a loose file (engine-bakin.md)."""
    delta = codes(multiplier)
    return bytes((byte + sign * delta[i % 16]) & 0xFF for i, byte in enumerate(data))


def table(copy):
    """The code table the copy's patch scrambled its loose files with, from
    an .rbr's YUKAR magic or a script's text, or the engine's usual one."""
    folder = copy / "data" / "translation"
    for path in sorted(folder.rglob("*.rbr")) if folder.is_dir() else []:
        head = path.read_bytes()[:5]
        for multiplier in range(16):
            if scramble(head, multiplier, -1) == b"YUKAR":
                return multiplier, f"read from {path.relative_to(copy).as_posix()}"
    return ENGINE_TABLE, "the engine's usual one: no scrambled .rbr in the copy to read it from"


def text_of(data, multiplier):
    """A script's text from its bytes, plain or scrambled."""
    for candidate in (data, scramble(data, multiplier, -1)):
        try:
            text = candidate.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        if "class " in text or "using " in text:
            return text.replace("\r\n", "\n")
    sys.exit("That script is neither C# text nor scrambled with the copy's code table.")


def game_path(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".cs":
        sys.exit("Name the script as a .cs path in the game's project, such as script/Title.cs.")
    return path.as_posix()


def hooked(path):
    """Whether *path* is the hook's file as the patch ships it: a config
    file only once it names the hook, as the game's own does not."""
    if not path.is_file():
        return False
    return path.suffix != ".config" or b"BakinTranslationHook" in path.read_bytes()


def save(copy, names):
    """The `screen-proof save` line that keeps *names* of *copy*, naming
    the original copy where `begin --original` made it (its mark)."""
    try:
        kind = json.loads((copy.parent / "mark.json").read_text(encoding="utf-8")).get("kind")
    except (OSError, ValueError, AttributeError):
        kind = None
    return "  screen-proof save " + ("--copy original " if kind == "original" else "") + " ".join(names)


def install(copy, script, source=None):
    script = game_path(script)
    target = copy / "data" / "translation" / script
    multiplier, why = table(copy)
    origin = Path(source) if source else target
    if not origin.is_file():
        sys.exit(
            f"{origin} is missing: give the game's own {script}, from its unpacker, as the script file."
        )
    text = text_of(origin.read_bytes(), multiplier)
    # A script that holds the driver already loses it first.
    if MARK in text:
        text = text[: text.index(MARK)].rstrip("\n") + "\n"
    text = "\n".join(line for line in text.split("\n") if line.strip() != CALL)
    found = UPDATE.findall(text)
    if len(found) != 1:
        sys.exit(
            f"{script} has {len(found)} `public override void Update()` methods; pick a script the title screen runs "
            "with exactly one."
        )
    text = UPDATE.sub(lambda match: match.group(0) + "\n            " + CALL, text, count=1)
    text += "\n" + DRIVER.read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(scramble(b"\xef\xbb\xbf" + text.encode("utf-8"), multiplier))
    present = [name for name in HOOK_FILES if hooked(copy / name)]
    missing = [name for name in HOOK_FILES if name not in present]
    print(f"Driver installed in data/translation/{script}, code table {multiplier} ({why}).")
    print("Keep it and the patch's hook for every later copy, the original's included:")
    print(save(copy, [f"data/translation/{script}", *present]))
    if missing:
        print(
            "The copy lacks the patch's " + ", ".join(missing) + ": copy them from your built patch into the copy's "
            "data and install again, or the engine never reads data/translation."
        )


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def unescape(value):
    return re.sub(r"\\([tn\\])", lambda m: {"t": "\t", "n": "\r\n"}.get(m[1], m[1]), value)


def steps(copy, path):
    out = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        head = line.split("|", 3)
        if len(head) > 3 and head[3].startswith("text:"):
            head[3] = ",".join(b64(t.replace("\\n", "\r\n")) for t in head[3][5:].split("##"))
        out.append("|".join(head))
    target = copy / "proof" / "steps.txt"
    target.parent.mkdir(exist_ok=True)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(out)} steps written to proof/steps.txt. Keep them for later copies:")
    print(save(copy, ["proof/steps.txt"]))


def lines(copy, path):
    out = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) != 3:
            sys.exit(f"Line {number} of {path} has {len(fields)} fields, not kind, key and text.")
        kind, key, text = fields
        out.append(f"{kind}\t{key}\t{b64(unescape(text))}")
    target = copy / "proof" / "lines.txt"
    target.parent.mkdir(exist_ok=True)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(out)} lines written to proof/lines.txt, for this copy alone.")


def main(argv):
    if len(argv) < 3 or argv[0] not in ("install", "steps", "lines"):
        sys.exit(__doc__)
    copy = Path(argv[1])
    if not (copy / "data" / "data.rbpack").is_file():
        sys.exit(f"{copy} is not a copy of a Bakin game: it has no data/data.rbpack.")
    if argv[0] == "install":
        install(copy, argv[2], argv[3] if len(argv) > 3 else None)
    elif argv[0] == "steps":
        steps(copy, argv[2])
    else:
        lines(copy, argv[2])


if __name__ == "__main__":
    main(sys.argv[1:])
