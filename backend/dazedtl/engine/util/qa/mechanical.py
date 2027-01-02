"""Text QA's mechanical rule: the flags, runtime codes and visible numbers a
line's text gives before any reviewer reads it.

The inventory builder (util/rpgmaker_qa_manifest.py) records this evidence,
its verifier (util/rpgmaker_qa_verify.py) recomputes it, and QA's checks read
it again, all from this one definition. They call it as mechanical.evidence,
so a test that stands in for a changed rule patches it here once.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

from util import rpgmaker_blocks as blocks
from util.source_text import source_left

_RUNTIME_TOKEN_RE = re.compile(
    r"\\(?:[A-Za-z]+\[[^\]\r\n]*\]|[{}.!|^><])"
    # A name window code such as \n<Alice> or \nc<Alice>, counted without its
    # name, which translation changes.
    r"|\\n[A-Za-z]?<(?=[^<>\r\n]*>)"
    r"|__PROTECTED_\d+__"
    r"|%(?:\d+\$)?[-+#0]*(?:\d+|\*)?(?:\.\d+)?[A-Za-z]"
    # RPG Maker's numbered placeholders, as in "%1 uses %2!".
    r"|%\d+"
)
_UNSAFE_BARE_CENTER_RE = re.compile(
    r"\\(?:ac|cl)(?=[A-Za-z])", re.IGNORECASE
)
_CENTER_ALIGNMENT_RE = re.compile(r"\\ac", re.IGNORECASE)
# A stat or currency abbreviation beside a number is its unit, which English
# may move ("TP24増加" is "Increases TP by 24"); other letters beside digits
# make an identifier such as EV024, which shows no number.
_NUMBER_UNIT = r"(?:[HMST]P|EXP|ATK|DEF|MAT|MDF|AGI|LUK|L[Vv]|G)"
# A circled number, as ① or ❶, is a number of its own wherever it stands,
# never part of the word or number beside it: "Lesson①" shows the word
# Lesson and the number 1. Glossary checks read words by it too
# (util/rpgmaker_qa_glossary).
CIRCLED_NUMBERS = (
    "\u2460-\u2473\u24ea-\u24ff\u2776-\u2793\u3248-\u324f"
    "\u3251-\u325f\u32b1-\u32bf\U0001f10b\U0001f10c"
)
_CIRCLED_NUMBER_RE = re.compile(f"[{CIRCLED_NUMBERS}]")
_VISIBLE_NUMBER_RE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:{_NUMBER_UNIT}(?=\d))?([-+]?\d+(?:[.,]\d+)?)"
    rf"{_NUMBER_UNIT}?(?![A-Za-z0-9_])"
)
_CARDINALS = (
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen", "twenty",
)
_ORDINALS = (
    "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
    "eighth", "ninth", "tenth", "eleventh", "twelfth", "thirteenth",
    "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth",
    "nineteenth", "twentieth",
)
_NUMBER_WORDS = {
    **{word: str(value) for value, word in enumerate(_CARDINALS, start=1)},
    **{word: str(value) for value, word in enumerate(_ORDINALS, start=1)},
    **{
        word: str(value)
        for word, value in (
            ("thirty", 30), ("forty", 40), ("fifty", 50), ("sixty", 60),
            ("seventy", 70), ("eighty", 80), ("ninety", 90), ("hundred", 100),
            ("thousand", 1000),
        )
    },
}
# English number words and ordinals stand for a source number (第1層 as "First
# Stratum", 3体 as "three"), so they may match one; an unmatched one ("wait a
# second", "this one") is prose.
_ORDINAL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:(\d+)(?:st|nd|rd|th)|("
    + "|".join(_NUMBER_WORDS)
    + r"))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_NUMBER_WORD = "(?:" + "|".join(_NUMBER_WORDS) + ")"
_COMPOUND_RE = re.compile(
    rf"(?<![A-Za-z0-9_]){_NUMBER_WORD}(?:(?:[ -]|\s+and\s+){_NUMBER_WORD})+"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _compound_value(text: str) -> str:
    """The number a run of number words such as "two hundred and ten" says."""
    total = current = 0
    for word in re.findall(_NUMBER_WORD, text, re.IGNORECASE):
        value = int(_NUMBER_WORDS[word.casefold()])
        if value == 100:
            current = (current or 1) * 100
        elif value == 1000:
            total += (current or 1) * 1000
            current = 0
        else:
            current += value
    return str(total + current)


_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+$")
# A censor mask: 〇 or ● standing in for letters the author hid, as in ま〇こ
# or ●●●, which a translation keeps (pu〇sy) and never adds. A 〇 among other
# kanji numerals is a zero, as in 一〇〇.
_MASK_RE = re.compile(r"●|[〇一二三四五六七八九十百千万]+")
_KANJI_NUMERAL_RE = re.compile(r"[一二三四五六七八九十百千万]")
# A lone ● starting a row is a bullet, as in ●攻撃力アップ, not a mask.
_BULLET_RE = re.compile(r"^([ \t\u3000]*)●(?!●)", re.MULTILINE)


def _number(text: str) -> str:
    """A visible number as written, without a plus sign or thousands commas."""
    text = text.lstrip("+")
    return text.replace(",", "") if _THOUSANDS_RE.match(text) else text


def _numbers_match(source_numbers: list[str], live: str) -> bool:
    """Whether the live text shows the source's numbers in order.

    Every plain number in the live text must match the next source number;
    an ordinal may match one or be skipped.
    """
    tokens = [
        (match.start(1), _number(match.group(1)), False)
        for match in _VISIBLE_NUMBER_RE.finditer(live)
    ]
    for match in _ORDINAL_RE.finditer(live):
        digits, word = match.groups()
        value = digits or _NUMBER_WORDS[word.casefold()]
        tokens.append((match.start(), value, True))
    # A number spelled in words, as "twenty-five" or "two hundred and ten",
    # stands for one number; its words alone may still match or be skipped.
    for match in _COMPOUND_RE.finditer(live):
        tokens.append((match.start(), _compound_value(match.group(0)), True))
    tokens.sort()
    # matched[j]: the first j source numbers are matched by the tokens so far.
    matched = [True] + [False] * len(source_numbers)
    for _start, value, optional in tokens:
        following = [False] * len(matched)
        for count, reachable in enumerate(matched):
            if not reachable:
                continue
            if optional:
                following[count] = True
            if count < len(source_numbers) and source_numbers[count] == value:
                following[count + 1] = True
        matched = following
    return matched[-1]


def _masked(text: str) -> bool:
    """Whether *text* holds a censor mask."""
    return any(
        run == "●" or ("〇" in run and not _KANJI_NUMERAL_RE.search(run))
        for run in _MASK_RE.findall(_BULLET_RE.sub(r"\1", text))
    )


def row_codes(text: str):
    """*text*'s runtime codes counted per row (see rpgmaker_blocks.row_codes)."""
    return blocks.row_codes(text, _RUNTIME_TOKEN_RE)


def _runtime_tokens_match(source: str, live: str) -> bool:
    """Whether *live* keeps *source*'s runtime codes. A row wrapping adds may
    repeat the codes its row starts with; any other change still counts."""
    if Counter(_RUNTIME_TOKEN_RE.findall(source)) == Counter(
        _RUNTIME_TOKEN_RE.findall(live)
    ):
        return True
    return row_codes(source) == row_codes(live)


def _visible(text: str) -> str:
    """The text a player reads, for its numbers: without runtime codes, each
    circled number written as its value apart from its neighbours, in NFKC."""
    text = _CIRCLED_NUMBER_RE.sub(
        lambda match: f" {int(unicodedata.numeric(match.group()))} ",
        _RUNTIME_TOKEN_RE.sub(" ", text),
    )
    return unicodedata.normalize("NFKC", text)


def evidence(source: str, live: str, code: int | None) -> dict[str, Any]:
    """The flags, runtime codes and visible numbers of a line's source and
    live text."""
    source_tokens = _RUNTIME_TOKEN_RE.findall(source)
    live_tokens = _RUNTIME_TOKEN_RE.findall(live)
    source_visible = _visible(source)
    live_visible = _visible(live)
    source_numbers = [_number(n) for n in _VISIBLE_NUMBER_RE.findall(source_visible)]
    live_numbers = [_number(n) for n in _VISIBLE_NUMBER_RE.findall(live_visible)]
    flags = []
    if not live.strip():
        flags.append("empty-live")
    if source == live:
        flags.append("unchanged-source")
    # Read against its source in the game's pair: a Chinese translation of a
    # Japanese game writes hanzi of its own.
    if source_left(live, source):
        flags.append("source-language-residue")
    # Masks are kept by presence, not position, which English words move.
    if _masked(source) != _masked(live):
        flags.append("censor-mask-mismatch")
    if not _runtime_tokens_match(source, live):
        flags.append("runtime-token-mismatch")
    live_lines = [line for line in live.splitlines() if line.strip()]
    safe_centered_live = bool(live_lines) and all(
        re.match(r"^\s*\\ac(?=[^A-Za-z]|$)", line, re.IGNORECASE)
        for line in live_lines
    )
    if code == 401 and _CENTER_ALIGNMENT_RE.search(source) and not safe_centered_live:
        flags.append("missing-center-alignment")
    if _UNSAFE_BARE_CENTER_RE.search(live):
        flags.append("unsafe-bare-center-code")
    if source_numbers != live_numbers and not _numbers_match(
        source_numbers, live_visible
    ):
        flags.append("visible-number-mismatch")
    if len(source) >= 8 and len(live) >= 1:
        ratio = len(live) / len(source)
        if ratio < 0.35 or ratio > 3.0:
            flags.append("suspicious-length-ratio")
    return {
        "flags": flags,
        "source_runtime_tokens": source_tokens,
        "live_runtime_tokens": live_tokens,
        "source_visible_numbers": source_numbers,
        "live_visible_numbers": live_numbers,
    }
