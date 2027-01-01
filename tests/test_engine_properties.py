"""Properties the engine's text handling keeps for any input, checked over
inputs Hypothesis generates rather than a hand-written table, so a change
that breaks them on a case nobody listed still fails.

Each draws game-like text from control codes, Japanese and English words,
spaces and line breaks. The seed is fixed (`derandomize`), so a run is
repeatable and a failure names its smallest input.
"""

import re
import struct
import tempfile
import unittest
from pathlib import Path

from gameupdate.gameupdate import enigma
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from util.dazedwrap import measure_words, wrapText
from util.runtime_text import (
    extract_control_codes,
    protect_script_codes,
    restore_script_codes,
    split_protected_codes,
)
from util.vocab import glossary_row, split_glossary_row

from tests import enigma_packing

checked = settings(
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=200,
    suppress_health_check=[HealthCheck.too_slow],
)

# Codes as games write them: colors, icons, variables, waits, sounds, a
# doubled slash, and a stray slash before a Japanese name.
CODES = [
    "\\C[2]",
    "\\c[0]",
    "\\I[5]",
    "\\\\V[1]",
    "\\N[3]",
    "\\FS[24]",
    "\\px[3]",
    "\\{",
    "\\}",
    "\\.",
    "\\|",
    "\\!",
    "\\^",
    "\\>",
    "\\<",
    "\\$",
    "\\SE[タイプライター]",
    "\\BGM[town]",
    "\\VS[voice]",
    "_pum[name]",
    "\\ヘレン",
    "\\\\",
]
# Curly quotes and half-width kana are left out: protect_script_codes
# rewrites them on purpose, so they never round-trip unchanged.
WORD_LETTERS = (
    "あいうえおかきくけこアイウエオ勇者魔王村"
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJ0123456789"
    "。、！？「」…ー.,!?%[]"
)
words = st.text(alphabet=WORD_LETTERS, min_size=1, max_size=8)
game_text = st.lists(
    st.one_of(st.sampled_from(CODES), words, st.sampled_from([" ", " ", "\n"])),
    max_size=24,
).map("".join)
# wrapText keeps a blank line, written \n\n or as the escaped \\n\\n, as
# its paragraph break, so the words it keeps are those of this text.
_PARAGRAPH = re.compile(r"\\n\\n")


def _width(line, target):
    measured = measure_words(line, target=target)
    return sum(measured.sizes) + sum(measured.gaps)


class ControlCodeProperties(unittest.TestCase):
    @checked
    @given(game_text)
    def test_restoring_protected_text_gives_back_the_source(self, text):
        # A code lost or changed here is a code the game no longer runs.
        protected, replacements = protect_script_codes(text)
        self.assertEqual(restore_script_codes(protected, replacements), text)

    @checked
    @given(game_text)
    def test_splitting_around_codes_keeps_every_character_and_finds_the_protected_codes(
        self, text
    ):
        parts = split_protected_codes(text)
        self.assertEqual("".join(parts), text)
        self.assertEqual(parts[1::2], list(protect_script_codes(text)[1].values()))


class WrapProperties(unittest.TestCase):
    @checked
    @given(game_text, st.integers(min_value=4, max_value=60))
    def test_wrapping_english_keeps_words_and_codes_in_order_within_the_width(
        self, text, width
    ):
        wrapped = wrapText(text, width, "English")
        source = _PARAGRAPH.sub("\n\n", text)
        self.assertEqual(wrapped.split(), source.split())
        self.assertEqual(extract_control_codes(wrapped), extract_control_codes(source))
        for line in wrapped.split("\n"):
            # A word wider than the width has a line of its own.
            if len(line.split()) > 1:
                self.assertLessEqual(_width(line, "English"), width, line)

    @checked
    @given(game_text, st.integers(min_value=4, max_value=60))
    def test_wrapping_japanese_changes_only_whitespace_within_the_width(
        self, text, width
    ):
        # Text that breaks between characters may drop a space, where a line
        # now breaks and, for now, beside a code (the bug list's "CJK wrap
        # drops a space next to a control code"), so the other characters
        # must all stay, in order, and no line may break inside a code.
        source = _PARAGRAPH.sub("\n\n", text)
        wrapped = wrapText(text, width, "Japanese")
        self.assertEqual(re.sub(r"\s", "", wrapped), re.sub(r"\s", "", source))
        at = 0
        for code in extract_control_codes(source):
            found = wrapped.find(code, at)
            self.assertGreaterEqual(found, 0, f"{code} is no longer whole")
            at = found + len(code)
        for line in wrapped.split("\n"):
            if len(measure_words(line, target="Japanese").words) > 1:
                self.assertLessEqual(_width(line, "Japanese"), width, line)


# Glossary sources never hold ASCII parentheses (a nameplate's own are
# full-width), and translations hold only balanced ones.
_SOURCE = (
    st.text(alphabet="勇者魔王村（）アイウ ab", min_size=1, max_size=8)
    .map(str.strip)
    .filter(bool)
)
_TRANSLATION = st.recursive(
    st.text(alphabet="Hero Demon King-'", max_size=8),
    lambda inner: st.tuples(inner, inner, inner).map(
        lambda parts: f"{parts[0]}({parts[1]}){parts[2]}"
    ),
    max_leaves=4,
).map(str.strip)
_NOTES = st.text(alphabet="Male Female()- ", max_size=12).map(str.strip)


class GlossaryProperties(unittest.TestCase):
    @checked
    @given(_SOURCE, _TRANSLATION, _NOTES)
    def test_a_written_glossary_row_splits_back_into_its_parts(
        self, source, translation, notes
    ):
        self.assertEqual(
            split_glossary_row(glossary_row(source, translation, notes)),
            (source, translation, f" - {notes}" if notes else ""),
        )


# Packed games' file names: Japanese and ASCII, in folders.
_PART = st.text(alphabet="あい勇者abcXYZ09_-. ", min_size=1, max_size=6).filter(
    lambda name: name.strip(" .") == name and name not in (".", "..")
)
_PACKED_FILES = st.dictionaries(
    st.lists(_PART, min_size=1, max_size=3).map("/".join),
    st.one_of(st.binary(max_size=600), st.binary(max_size=8).map(lambda b: b * 90)),
    max_size=6,
).filter(
    # A folder and a file can't share a name.
    lambda files: (
        not any(other.startswith(path + "/") for path in files for other in files)
    )
)


class PackedGameProperties(unittest.TestCase):
    @settings(checked, max_examples=30)
    @given(
        _PACKED_FILES,
        st.booleans(),
        st.sampled_from(["10_70", "9_70", "7_80"]),
        st.booleans(),
        st.booleans(),
    )
    def test_unpacking_gives_back_every_packed_file_and_the_program(
        self, files, wide, version, legacy, compress
    ):
        # A misread table or header writes the game's files wrong or leaves
        # an exe that doesn't start, and a packed game can't be read at all.
        program = enigma_packing.program(wide)
        try:
            raw = enigma_packing.packed(
                files, program, version=version, legacy=legacy, compress=compress
            )
        except ValueError:
            assume(False)
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder, "Game.exe")
            exe.write_bytes(raw)
            names = enigma.unpack(exe, Path(folder, "out"))
            self.assertEqual(sorted(names[:-1]), sorted(files))
            for name, data in files.items():
                self.assertEqual(Path(folder, "out", name).read_bytes(), data)
            restored = Path(folder, "out/Game.exe").read_bytes()
        # The program comes back whole, but for its image size, which
        # Windows only reserves memory by.
        nt = struct.unpack_from("<I", program, 0x3C)[0]
        size_of_image = range(nt + 24 + 56, nt + 24 + 60)
        self.assertEqual(len(restored), len(program))
        self.assertEqual(
            [
                i
                for i in range(len(program))
                if restored[i] != program[i] and i not in size_of_image
            ],
            [],
        )


if __name__ == "__main__":
    unittest.main()
