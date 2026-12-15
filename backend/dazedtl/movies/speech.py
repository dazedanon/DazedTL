"""Hearing what a movie says or sings on this computer, with the speech model the
tools fetch, and timing each line from what it hears.

What it hears is a draft: a speech model hears singing over music worst,
and invents words in silence or applause, so every line it gives is marked
heard, for the assistant to check against what the movie prints and the
game's files, and for the user to listen to.
"""

from __future__ import annotations

from pathlib import Path

from . import tools

# Whisper repeats itself and invents text when each window is conditioned on
# the last one's words, which songs make worse; voice detection skips the
# stretches of music alone, keeping half a second around each voice.
OPTIONS = {
    "task": "transcribe",
    "beam_size": 5,
    "condition_on_previous_text": False,
    "vad_filter": True,
    "vad_parameters": {"speech_pad_ms": 500},
}


def listen(
    path: Path, language: str, log=print, should_stop=lambda: False
) -> list[dict]:
    """The lines the speech model hears in the movie at `path`, in
    `language`, a code such as "ja", each with its start and end in seconds
    and its text as `source`."""
    tools.ensure("speech", log=log)
    # Fetched on first use (tools.ensure), so not installed with the app.
    from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports]

    # int8 on the processor runs on every computer; a graphics card needs
    # NVIDIA's libraries, which DazedTL doesn't fetch.
    model = WhisperModel(str(tools.SPEECH_DIR), device="cpu", compute_type="int8")
    segments, _info = model.transcribe(str(path), language=language, **OPTIONS)
    heard = []
    for segment in segments:
        if should_stop():
            break
        text = segment.text.strip()
        if text and segment.end > segment.start:
            heard.append(
                {
                    "start": round(segment.start, 2),
                    "end": round(segment.end, 2),
                    "source": text,
                }
            )
    return heard
