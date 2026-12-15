"""The note tags of an RPG Maker MV/MZ database entry whose bodies players
read, such as SceneGlossary's library text: the one list Translate's
database pass sends and its estimate counts, and the fitter wraps.

Only a tag's captured body is translated or wrapped, so the tags themselves
stay exact for the plugins that read them.
"""

from __future__ import annotations

import re
from typing import NamedTuple


class Tag(NamedTuple):
    """One note tag: the pattern whose group 1 is its body; the tag as the
    setup prompts name it when translation and the fitter wrap its body as
    prose to noteWidth, else None; and whether it is a SceneGlossary info
    box, whose bullet lines stay headers and whose client part is sent apart
    from its header."""

    pattern: re.Pattern[str]
    wrapped: str | None = None
    info_box: bool = False


def _tag(pattern: str, wrapped: str | None = None, info_box: bool = False) -> Tag:
    return Tag(re.compile(pattern, re.DOTALL), wrapped, info_box)


# The tags of every database file but States, in the order they are sent.
DATABASE: tuple[Tag, ...] = (
    _tag(r"<note:(.*?)>"),
    _tag(r"<PE拡張:(.*?)>"),
    _tag(r"<[Hh]int:(.*?)>"),
    _tag(r"<SGDescription:(.*?)>"),
    _tag(r"<SG説明:\n?(.*?)>", "<SG説明:...>", info_box=True),
    _tag(r"<SG説明2:\n?(.*?)>"),
    _tag(r"<SG説明3:\n?(.*?)>"),
    _tag(r"<SG説明4:\n?(.*?)>"),
    _tag(r"<SG説明:.+?Client\s?:.+?\n\n(.*?)>", "<SG説明:...>", info_box=True),
    _tag(r"<SGカテゴリ:(.*?)>"),
    _tag(r"<Switch Shop Description>\n(.*)\n"),
    _tag(r"<MapText:(.*?)>"),
    _tag(r"WATs:(.+?)>"),
    _tag(r"ADTs?:(.+?)>"),
    _tag(r"<detail:(.*?)>"),
    _tag(r"<Name:(.*?)>"),
    _tag(r"<sub_1:([^>]+)", "<sub_1:...>"),
    _tag(r"<sub_2:([^>]+)", "<sub_2:...>"),
    _tag(r"<sub_3:([^>]+)", "<sub_3:...>"),
    _tag(r"<infowindow:(.*?)>", "<infowindow:...>"),
    _tag(r"<dPlnText:(.*?)>", "<dPlnText:...>"),
    _tag(r"<ExtendDesc:(.*?)>", "<ExtendDesc:...>"),
    _tag(r"<desc\d:(.*?)>"),
    _tag(r"<拡張説明:(.+?)>"),
    _tag(r"<STS DESC>\n(.+?)\n<"),
    _tag(r"text:(.+)>"),
    _tag(r"<Skill\d+:(?:\d+,)?([^,>\d][^,>]*)"),
    _tag(r"<ClassMessage>\n?(.*?)</ClassMessage>", "<ClassMessage>...</ClassMessage>"),
    _tag(r"<コメント:\n?(.*?)>", "<コメント:...>"),
)
# The tags of States.json.
STATES: tuple[Tag, ...] = (
    _tag(r"<help:([^>]*)>"),
    _tag(r"<STATE_HELP>\n(.*)\n"),
    _tag(r"<ShowHoverState:\s?(.+?)>"),
    _tag(r"<Detail:\s?(.+?)>"),
    _tag(r"<説明:([^>]*)>"),
    _tag(r"<dPlnText:(.*?)>", "<dPlnText:...>"),
)
# The tags whose bodies are wrapped, in any database file, each once.
WRAPPED: tuple[Tag, ...] = tuple(
    {tag.pattern.pattern: tag for tag in DATABASE + STATES if tag.wrapped}.values()
)
# Those tags as the setup prompts name them: noteWidth is measured on the
# window that draws them, since no other note text is wrapped.
WRAPPED_NOTE_TAGS = tuple(dict.fromkeys(tag.wrapped for tag in WRAPPED))


def bodies(note: str, filename: str) -> list[tuple[Tag, str]]:
    """Each tag body Translate sends from the *note* of an entry of the
    database file *filename*, with its tag, in the order it sends them. An
    info box holding a client header sends only the text after it."""
    tags = STATES if filename == "States.json" else DATABASE
    found = []
    for tag in tags:
        for match in tag.pattern.finditer(note):
            body = match.group(1)
            if tag.info_box and ("Client:" in body or "Client :" in body):
                continue
            found.append((tag, body))
    return found
