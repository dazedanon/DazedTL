"""The two tools movie subtitles need and a fresh DazedTL lacks: ffmpeg, which
reads movies and draws subtitles into them, and a speech model, which hears
a movie's Japanese and times it.

Neither ships with DazedTL, since most games have no movies and the speech
model alone is some 1.6 GB, so each is fetched the first time it is needed,
the way the image tools fetch theirs (`util.imagetools.resources`): ffmpeg
as pip's imageio-ffmpeg, whose builds for Windows, Linux and macOS carry
every encoder a game's movie format needs (MPEG-1, WMV, VP8 and VP9,
Theora, H.264 and Xvid), and the speech model's files pinned to one
revision and checked against their SHA-256, so a model replaced upstream is
refused rather than loaded.
"""

from __future__ import annotations

import os
from pathlib import Path

from util.imagetools import resources
from util.imagetools.resources import Resource
from util.paths import DATA_DIR

FFMPEG = Resource(
    key="ffmpeg",
    label="Movie tools",
    detail="ffmpeg, which reads movies and draws subtitles into them",
    pips=("imageio-ffmpeg==0.6.0",),
    modules=("imageio_ffmpeg",),
)

# faster-whisper's CTranslate2 build of Whisper large-v3-turbo (MIT),
# whose four-layer decoder hears Japanese about as well as large-v3 at
# about six times its speed on a CPU and half its download.
SPEECH_REPOSITORY = "dropbox-dash/faster-whisper-large-v3-turbo"
SPEECH_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
SPEECH_DIR = DATA_DIR / "models" / "faster-whisper-large-v3-turbo"
_SPEECH_FILES = (
    ("model.bin", 1_617_884_929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
    ("config.json", 2_263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
    ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
    ("tokenizer.json", 2_710_337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
    ("vocabulary.json", 1_068_114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
)  # fmt: skip
SPEECH = tuple(
    Resource(
        key="speech",
        label="Speech model",
        detail="Whisper large-v3-turbo, which hears a movie's Japanese on this computer",
        # Its voice detection runs on onnxruntime, which needs Microsoft's
        # C++ runtime on Windows. PyAV, which decodes the movie's sound, is
        # pinned too: faster-whisper leaves it open, and PyAV 19 refuses the
        # keyword faster-whisper 1.2.1 opens a movie with.
        pips=("faster-whisper==1.2.1", "av==16.1.0") if index == 0 else (),
        modules=("faster_whisper", "av") if index == 0 else (),
        cpp_runtime=index == 0,
        url=resources.HUGGINGFACE.format(
            repo=SPEECH_REPOSITORY, revision=SPEECH_REVISION, filename=name
        ),
        dest=SPEECH_DIR / name,
        size=size,
        sha256=sha256,
    )
    for index, (name, size, sha256) in enumerate(_SPEECH_FILES)
)


def missing(kind: str) -> list[Resource]:
    """The parts of `kind`, "ffmpeg" or "speech", that aren't here yet."""
    return [part for part in _parts(kind) if not resources.installed(part)]


def size(kind: str) -> str:
    """About how much fetching what's missing of `kind` downloads, as
    people read it, such as "1.7 GB"."""
    return resources.human(resources.estimate(missing(kind)))


def download() -> str:
    """What subtitling movies still downloads, as people read it, such as
    "1.7 GB", or "" once both tools are here."""
    parts = [*([] if _named() else missing("ffmpeg")), *missing("speech")]
    return resources.human(resources.estimate(parts)) if parts else ""


def ensure(kind: str, log=print) -> None:
    """Fetches whatever of `kind` isn't here yet, saying what it fetches."""
    parts = missing(kind)
    if parts:
        log(f"Downloading {parts[0].label.lower()} once ({size(kind)}).")
        resources.install(parts, log=log)


def ffmpeg() -> str:
    """The ffmpeg program, fetched the first time it's needed, unless
    IMAGEIO_FFMPEG_EXE names one, as imageio-ffmpeg itself reads it, such
    as a test scenario's system ffmpeg."""
    named = _named()
    if named:
        return named
    ensure("ffmpeg", log=lambda _line: None)
    # Fetched on first use (ensure), so not installed with the app.
    import imageio_ffmpeg  # pyright: ignore[reportMissingImports]

    return imageio_ffmpeg.get_ffmpeg_exe()


def _named() -> str:
    """The ffmpeg IMAGEIO_FFMPEG_EXE names, if it is there."""
    named = os.environ.get("IMAGEIO_FFMPEG_EXE", "")
    return named if named and Path(named).is_file() else ""


def _parts(kind: str) -> tuple[Resource, ...]:
    if kind == "ffmpeg":
        return (FFMPEG,)
    if kind == "speech":
        return SPEECH
    raise ValueError(f"No movie tool named {kind!r}.")
