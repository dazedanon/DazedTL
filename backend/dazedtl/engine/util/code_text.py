"""Changing the words of text an RPG Maker game reads as code, such as a
plugin command's argument or a string in a script, and nothing around them.

A hand edit of such a line (dazedtl.translation.unit_edits) replaces only
its text's span of the value at its pointer: `written` gives the new value,
which the game reads the same way but for those words, or refuses with why
in a plain sentence, so nothing is written. How the game reads a value
comes from the command that holds it (`kind`):

- a script (355 and 655, a Conditional Branch's or Control Variables'
  script, a move route's Script): the text must stay inside the string
  literal it sits in, so it can't hold that literal's quote, a backslash
  that changes where the literal ends, a line break, or ``${`` in a
  template literal;
- a command its plugin splits at spaces (356, a comment's 108; util
  word_spacing): the text keeps its number of spaces, written with the
  joiner the command already joins its words with, or where its text shows
  none, the underscore a translation's words are joined with by default,
  and adds none of the characters a plugin may read as syntax (`_SYNTAX`);
- an MZ plugin command's argument (357): one stored as JSON keeps parsing to
  the same structure with only that string changed; one that is all text
  is written as it is, since the game keeps each argument apart; any other
  adds no syntax characters;
- any other text: written as it is.

A line break always ends a command's or script's text, so code text holds
none.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

SCRIPT = "script"
WORDS = "words"
ARGUMENT = "argument"
PLAIN = "plain"
# The joiners a plugin command's words may already be kept together with
# (util/word_spacing CHOICES), tried in this order, and the one of text
# that shows none, as a translation's words are joined by default.
_JOINERS = (" ", "_", " ")
_DEFAULT_JOINER = "_"
# Characters a plugin may read as part of how its command is written.
_SYNTAX = frozenset("\"'`\\[]{}()<>,;:=|")

_BREAK = (
    "Not saved. The game reads this line as code, where a line break would "
    "end it, so keep the text on one row."
)
_OUTSIDE = (
    "Not saved. Only the words inside the script's quotes can change here, "
    "and this text isn't inside them. Ask your assistant to change it."
)
_UNREAD = (
    "Not saved. DazedTL can't read the code around this text, so it can't "
    "be changed here. Ask your assistant to change it."
)


class Refused(ValueError):
    """Why a code line's text can't be written, as a plain sentence."""


def kind(document: Any, pointer: str, code: bool = False) -> str:
    """How the game reads the value at *pointer* in *document*: SCRIPT,
    WORDS, ARGUMENT or PLAIN, the last ARGUMENT where *code* says the
    line's extractor marked it code."""
    parts = [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]
    chain, node = [], document
    try:
        for part in parts:
            chain.append(node)
            node = node[int(part)] if isinstance(node, list) else node[part]
    except (KeyError, IndexError, TypeError, ValueError):
        return ARGUMENT if code else PLAIN
    found = PLAIN
    if "parameters" in parts:
        at = len(parts) - 1 - parts[::-1].index("parameters")
        command = chain[at]
        rest = parts[at + 1 :]
        index = int(rest[0]) if rest and rest[0].isdigit() else None
        found = _command(command, index)
    return ARGUMENT if found == PLAIN and code else found


def _command(command: Any, index: int | None) -> str:
    if not isinstance(command, dict) or not isinstance(command.get("parameters"), list):
        return PLAIN
    code, parameters = command.get("code"), command["parameters"]
    if code in (355, 655) or (code == 45 and index == 0):
        return SCRIPT
    if code == 111 and index == 1 and parameters[:1] == [12]:
        return SCRIPT
    if code == 122 and index == 4 and len(parameters) > 3 and parameters[3] == 4:
        return SCRIPT
    if code in (356, 108):
        return WORDS
    if code == 357:
        return ARGUMENT
    return PLAIN


def span(value: str, texts, how: str) -> tuple[int, int, str] | None:
    """Where the line's text sits in *value*: the first of *texts*, such
    as its translation and then its source, found exactly once, as its
    start, end and the joiner its words are kept together with (`_JOINERS`,
    tried for WORDS only, `_DEFAULT_JOINER` for text of one word); None
    where none is found once."""
    for text in texts:
        for joiner, shown in _shown(text, how):
            if value.count(shown) == 1:
                start = value.index(shown)
                if how == WORDS and " " not in text:
                    joiner = _DEFAULT_JOINER
                return start, start + len(shown), joiner
    return None


def holds(value: str, text: str, how: str) -> bool:
    """Whether *value* holds *text* as `span` finds it, there once or more."""
    return any(shown in value for _joiner, shown in _shown(text, how))


def _shown(text: str, how: str):
    """Each joiner *text*'s words may be kept together with in a value read
    as *how* (`_JOINERS`, for WORDS only), with the text as it reads so."""
    if not text:
        return
    for joiner in _JOINERS if how == WORDS else (" ",):
        if joiner == " " or " " in text:
            yield joiner, text.replace(" ", joiner)


def written(value: str, start: int, end: int, text: str, how: str, joiner: str = " ") -> str:
    """*value* with its span from *start* to *end* replaced by *text*, read
    by the game as *how* says (`kind`), its words joined by *joiner* where
    its plugin splits it at spaces; raises Refused with why it can't be."""
    if how == PLAIN:
        return value[:start] + text + value[end:]
    if "\n" in text or "\r" in text:
        raise Refused(_BREAK)
    if how == WORDS:
        text = text.replace(" ", joiner)
        before = value[start:end].count(" ")
        if text.count(" ") != before:
            raise Refused(
                "Not saved. The plugin reads this command's words split at "
                f"spaces, so this text must hold {_spaces(before)}, as before. "
                "Join its words with _ instead."
            )
        _syntax(value[start:end], text)
        return value[:start] + text + value[end:]
    if how == SCRIPT:
        return _in_literal(value, start, end, text, script=True)
    stripped = value.strip()
    if stripped[:1] in ('{', '[', '"'):
        try:
            json.loads(stripped)
        except ValueError:
            pass
        else:
            new = _in_literal(value, start, end, text, script=False)
            try:
                json.loads(new)
            except ValueError:
                raise Refused(_UNREAD) from None
            return new
    if (start, end) != (0, len(value)):
        _syntax(value[start:end], text)
    return value[:start] + text + value[end:]


def _spaces(count: int) -> str:
    return "no spaces" if count == 0 else "one space" if count == 1 else f"{count} spaces"


def _syntax(old: str, new: str) -> None:
    """Refuses *new* where it holds more of a syntax character than *old*."""
    added = sorted(char for char, count in Counter(new).items() if char in _SYNTAX and count > old.count(char))
    if added:
        listed = " ".join(f"“{char}”" for char in added)
        raise Refused(
            f"Not saved. The game may read {listed} in this command as part of "
            "its code, so this text can't hold more of "
            f"{'it' if len(added) == 1 else 'them'} than before."
        )


def _literals(code: str, script: bool) -> list[tuple[int, int]] | None:
    """The string literals of *code*, each as the index of its opening and
    its closing quote, skipping a script's comments; None where one is
    unterminated or holds what can't be read, such as a template's ``${``."""
    found, at, size = [], 0, len(code)
    quotes = "'\"`" if script else '"'
    while at < size:
        char = code[at]
        if char in quotes:
            start, at = at, at + 1
            while at < size and code[at] != char:
                if code[at] == "\\":
                    at += 2
                    continue
                if code[at] in "\r\n" and char != "`":
                    return None
                if char == "`" and code.startswith("${", at):
                    return None
                at += 1
            if at >= size:
                return None
            found.append((start, at))
        elif script and code.startswith("//", at):
            stop = code.find("\n", at)
            at = size if stop < 0 else stop
        elif script and code.startswith("/*", at):
            stop = code.find("*/", at + 2)
            if stop < 0:
                return None
            at = stop + 1
        at += 1
    return found


def _in_literal(value: str, start: int, end: int, text: str, script: bool) -> str:
    """*value* with *text* in place of its span, which must sit inside one
    string literal and leave every literal where it was."""
    literals = _literals(value, script)
    if literals is None:
        raise Refused(_UNREAD)
    hit = next(((open_, close) for open_, close in literals if open_ < start and end <= close), None)
    if hit is None:
        raise Refused(_OUTSIDE)
    new = value[:start] + text + value[end:]
    shift = len(text) - (end - start)
    expected = [
        (open_ + (shift if open_ >= end else 0), close + (shift if close >= end else 0))
        for open_, close in literals
    ]
    if _literals(new, script) == expected:
        return new
    quote, held = value[hit[0]], "script's string" if script else "command's string"
    if quote == "`" and "${" in text:
        raise Refused(
            "Not saved. The script's text is a template, where ${ starts code, so this text can't hold it."
        )
    if quote in text:
        raise Refused(
            f"Not saved. The {held} this text is in ends at a {quote}, "
            f"so the text can't hold one. Write \\{quote} for it."
        )
    if "\\" in text:
        raise Refused(
            f"Not saved. A backslash here would change where the {held} ends. "
            "Write \\\\ for a backslash."
        )
    raise Refused(_UNREAD)
