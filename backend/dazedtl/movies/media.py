"""What DazedTL reads from and makes of a movie file, all through ffmpeg
(tools): its length, picture size and format, a poster frame, still frames
for reading printed text, a copy the app can play, and a copy with the
English drawn into its picture.

A drawn copy keeps the movie's container, video format, picture size, frame
rate and audio, so the game plays it as it played the original: only the
picture is encoded again, with the encoder of its own format, and the audio
is copied as it is.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from dazedtl import system

from . import tools
from .subtitles import Line

# The movie files a game plays as ordinary video, by extension. Formats only
# their engine's own player reads, such as CRI's .usm or Bink's .bik, are
# left out: ffmpeg can't write them again.
EXTENSIONS = (
    ".mp4",
    ".webm",
    ".ogv",
    ".avi",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".mkv",
    ".mov",
    ".m4v",
)
# The video formats the app's player plays as they are; any other movie is
# previewed from a copy (preview).
PLAYABLE = {"h264", "vp8", "vp9", "av1"}
# How each video format is encoded again in a drawn copy: the same format at
# a quality that keeps the picture, as the game's player expects it.
ENCODERS = {
    "mpeg1video": ["-c:v", "mpeg1video", "-q:v", "2"],
    "mpeg2video": ["-c:v", "mpeg2video", "-q:v", "2"],
    # WMV9 comes back as WMV8, which every Windows Media player plays.
    "wmv1": ["-c:v", "wmv2", "-q:v", "2"],
    "wmv2": ["-c:v", "wmv2", "-q:v", "2"],
    "wmv3": ["-c:v", "wmv2", "-q:v", "2"],
    "vc1": ["-c:v", "wmv2", "-q:v", "2"],
    "vp8": ["-c:v", "libvpx", "-crf", "8", "-b:v", "8M", "-auto-alt-ref", "0"],
    "vp9": ["-c:v", "libvpx-vp9", "-crf", "24", "-b:v", "0", "-row-mt", "1"],
    "h264": [
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-preset",
        "medium",
        "-pix_fmt",
        "yuv420p",
    ],
    "theora": ["-c:v", "libtheora", "-q:v", "8"],
    "mpeg4": ["-c:v", "libxvid", "-q:v", "2", "-vtag", "XVID"],
}


class MediaError(ValueError):
    """A movie ffmpeg can't read or write, with why."""


@dataclass(frozen=True)
class Info:
    duration: float
    width: int
    height: int
    codec: str
    fps: float
    audio: bool

    def view(self) -> dict:
        return asdict(self)


def is_movie(path: str | Path) -> bool:
    return Path(path).suffix.casefold() in EXTENSIONS


def _run(arguments: list[str], *, binary=False) -> subprocess.CompletedProcess:
    command = [tools.ffmpeg(), "-hide_banner", "-nostdin", *arguments]
    if binary:
        return system.run(command, capture_output=True)
    return system.run(command, capture_output=True, text=True, errors="replace")


def _why(stderr) -> str:
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else stderr
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "ffmpeg gave no reason"


def probe(path: str | Path) -> Info:
    """The movie at `path`'s length, picture and formats, read from what
    ffmpeg prints of it."""
    found = _run(["-i", str(path)])
    text = found.stderr
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    video = re.search(r"Stream #\d+:\d+[^\n]*?: Video: (\w+)([^\n]*)", text)
    if not duration or not video:
        raise MediaError(
            f"{Path(path).name} is not a movie ffmpeg can read: {_why(text)}"
        )
    size = re.search(r", (\d{2,5})x(\d{2,5})", video.group(2))
    rate = re.search(r", (\d+(?:\.\d+)?) (?:fps|tbr)", video.group(2))
    if not size:
        raise MediaError(f"{Path(path).name} has no picture size ffmpeg can read.")
    hours, minutes, seconds = duration.groups()
    return Info(
        duration=round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3),
        width=int(size.group(1)),
        height=int(size.group(2)),
        codec=video.group(1),
        fps=float(rate.group(1)) if rate else 0.0,
        audio=re.search(r"Stream #\d+:\d+[^\n]*?: Audio: ", text) is not None,
    )


def poster(path: str | Path, at: float, width: int = 320) -> bytes:
    """A JPEG of the movie's picture at `at` seconds, `width` pixels wide."""
    found = _run(
        [
            "-ss", f"{max(at, 0):.3f}", "-i", str(path), "-frames:v", "1",
            "-vf", f"scale={width}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-",
        ],
        binary=True,
    )  # fmt: skip
    if found.returncode or not found.stdout:
        raise MediaError(f"No picture of {Path(path).name}: {_why(found.stderr)}")
    return found.stdout


def stills(path: str | Path, folder: Path, every: float) -> list[tuple[float, Path]]:
    """A still frame every `every` seconds into `folder`, as JPEG files named
    by their time, such as 0012.5.jpg, so an assistant can read the text a
    movie prints; the frames, each with its time."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.jpg"):
        system.unlink(old, missing_ok=True)
    found = _run(
        [
            "-i", str(path), "-vf", f"fps=1/{every:g}", "-q:v", "2",
            str(folder / "frame-%05d.jpg"),
        ]
    )  # fmt: skip
    if found.returncode:
        raise MediaError(f"No stills of {Path(path).name}: {_why(found.stderr)}")
    frames = []
    for index, frame in enumerate(sorted(folder.glob("frame-*.jpg"))):
        # fps=1/n keeps the frame nearest each multiple of n seconds.
        at = round(index * every, 1)
        named = folder / f"{at:06.1f}.jpg"
        system.replace(frame, named)
        frames.append((at, named))
    return frames


def preview(path: str | Path, target: Path) -> None:
    """A copy of the movie the app's player plays, for a format it can't,
    such as MPEG-1 or WMV: VP8 and Vorbis in WebM, made quickly."""
    part = target.with_name(target.name + ".part.webm")
    found = _run(
        [
            "-y", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?",
            "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "3M",
            "-c:a", "libvorbis", "-q:a", "4", str(part),
        ]
    )  # fmt: skip
    if found.returncode:
        system.unlink(part, missing_ok=True)
        raise MediaError(f"No preview of {Path(path).name}: {_why(found.stderr)}")
    system.replace(part, target)


# ------------------------------------------------------------------ drawing


def _font(size: int):
    from PIL import ImageFont
    from util.imagetools.fonts import default_font

    return ImageFont.truetype(default_font(bold=True), size)


def _rows(text: str, font, width: float) -> list[str]:
    """`text`'s rows, each wrapped at spaces to fit `width` pixels."""
    rows = []
    for row in text.split("\n"):
        words, current = row.split(), ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if current and font.getlength(candidate) > width:
                rows.append(current)
                current = word
            else:
                current = candidate
        rows.append(current)
    return rows


def caption(text: str, width: int, height: int) -> bytes:
    """A transparent PNG the size of the picture with `text` at its bottom,
    white and outlined in black, as the game's subtitle add-on draws it:
    a line height 6% of the picture's, inside 90% of its width."""
    from io import BytesIO

    from PIL import Image, ImageDraw

    size = max(12, round(height * 0.06))
    room = width * 0.9
    while True:
        font = _font(size)
        rows = _rows(text, font, room)
        if len(rows) <= 3 or size <= 12:
            break
        size -= 1
    stroke = max(1, round(size / 10))
    picture = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(picture)
    step = round(size * 1.25)
    y = height - round(height * 0.06) - step * len(rows)
    for row in rows:
        x = (width - font.getlength(row)) / 2
        draw.text(
            (x, y),
            row,
            font=font,
            fill="white",
            stroke_width=stroke,
            stroke_fill="black",
        )
        y += step
    out = BytesIO()
    picture.save(out, "PNG")
    return out.getvalue()


def draw(
    source: Path, lines: list[Line], target: Path, info: Info, scratch: Path
) -> None:
    """Writes `target`, a copy of the movie at `source` with each line's
    translation drawn into its picture from its start to its end; `scratch` is
    a folder of DazedTL's own for the captions."""
    encoder = ENCODERS.get(info.codec)
    if encoder is None:
        raise MediaError(
            f"DazedTL can't draw into {source.name}: its video is {info.codec}, "
            "which it can't encode again."
        )
    scratch.mkdir(parents=True, exist_ok=True)
    inputs, chain, last = ["-y", "-i", str(source)], [], "0:v"
    for index, line in enumerate(lines, 1):
        picture = scratch / f"caption-{index:04d}.png"
        system.write_bytes(picture, caption(line.translation, info.width, info.height))
        inputs += ["-i", str(picture)]
        out = f"v{index}"
        chain.append(
            f"[{last}][{index}:v]overlay=0:0:eof_action=repeat:"
            f"enable='between(t,{line.start:.3f},{line.end:.3f})'[{out}]"
        )
        last = out
    script = scratch / "filters.txt"
    system.write_bytes(script, (";\n".join(chain) or "[0:v]null[v0]").encode("utf-8"))
    if not chain:
        last = "v0"
    part = target.with_name(target.stem + ".drawing" + target.suffix)
    found = _run(
        [
            *inputs, "-/filter_complex", str(script), "-map", f"[{last}]",
            "-map", "0:a?", *encoder, "-c:a", "copy", str(part),
        ]
    )  # fmt: skip
    if found.returncode:
        system.unlink(part, missing_ok=True)
        raise MediaError(
            f"DazedTL couldn't draw into {source.name}: {_why(found.stderr)}"
        )
    system.replace(part, target)
