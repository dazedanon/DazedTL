"""A runtime hook's coverage probes (translation/hook_probes): each line as the
game shows it, its placeholders filled, and what makes the game's answer for
one no clean English."""

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from dazedtl.translation import approval, hook_probes, launch_gate
from util.languages import UNTRANSLATED_TEXT
from util.paths import SKILLS_DIR

REWARD = "クエストクリア！\r\n報酬{0}ゴールドをもらった。"
PROBE = {"speaker": None, "text": "報酬101ゴールド", "values": ["101"]}


class ProbeTests(unittest.TestCase):
    def test_each_placeholder_takes_a_value_no_line_holds(self):
        probes = hook_probes.probes(
            [
                {"id": "reward", "source": REWARD, "speaker": None},
                # The lowest values are held: in a source, full-width, and
                # in a translation.
                {"id": "price", "source": "１０１円と102円", "speaker": "Shop"},
                {
                    "id": "count",
                    "source": "{0}匹と{1}匹、{0}匹",
                    "speaker": None,
                    "translation": "x103",
                },
            ]
        )
        self.assertEqual(
            probes["reward"],
            {
                "speaker": None,
                "text": "クエストクリア！\r\n報酬104ゴールドをもらった。",
                "values": ["104"],
            },
        )
        self.assertEqual(probes["count"]["text"], "104匹と105匹、104匹")
        self.assertEqual(probes["count"]["values"], ["104", "105"])
        self.assertEqual(
            probes["price"],
            {"speaker": "Shop", "text": "１０１円と102円", "values": []},
        )

    def test_a_format_item_shows_as_net_formats_it(self):
        probes = hook_probes.probes(
            [
                {"id": identity, "source": source, "speaker": None}
                for identity, source in {
                    "plain": "{0:F0}G",
                    "fixed": "{0:F2}%",
                    "grouped": "{0:N0}",
                    "padded": "[{0,5}]",
                    "zeros": "No.{0:D5}",
                    "custom": "{0:#,0}円",
                    "literal": "{{0}}は{0}",
                }.items()
            ]
        )
        shown = {identity: probe["text"] for identity, probe in probes.items()}
        self.assertEqual(
            shown,
            {
                "plain": "101G",
                "fixed": "101.00%",
                "grouped": "101",
                "padded": "[  101]",
                "zeros": "No.00101",
                "custom": "101円",
                # string.Format shows a doubled brace as one.
                "literal": "{0}は101",
            },
        )
        self.assertEqual(probes["padded"]["values"], ["101"])

    def test_a_token_is_filled_unless_it_is_markup(self):
        probe = hook_probes.probes(
            [
                {
                    "id": "line",
                    "source": "<color=red>[PLAYER]</color>は\\C[2]{0}\\C[0]を得た",
                    "speaker": None,
                    "tokens": ["<color=red>", "</color>", "[PLAYER]", "\\C[2]", "{0}"],
                }
            ]
        )["line"]
        self.assertEqual(probe["text"], "<color=red>102</color>は\\C[2]101\\C[0]を得た")
        self.assertEqual(probe["values"], ["101", "102"])


class ProblemTests(unittest.TestCase):
    def test_clean_english_holding_the_filled_value_passes(self):
        self.assertIsNone(hook_probes.problem(PROBE, "Received 101 gold."))

    def test_each_kind_of_unclean_answer_refuses(self):
        for shown, expected in {
            None: "no English",
            "Quest clear!\r\nReceived 101 gold.": "carriage return",
            "Received 101 ゴールド.": "still shows ゴールド",
            # A punctuation-only line is untranslated too.
            "……。": "still shows …。",
            "Received ───101": "still shows ─",
            "Received {0} gold.": "drops the value the game fills in (101)",
            "Received 1101 gold.": "drops the value the game fills in (101)",
            # A store that holds an empty English shows a blank line.
            " ": "no English",
        }.items():
            with self.subTest(shown=shown):
                self.assertIn(expected, hook_probes.problem(PROBE, shown))

    def test_a_line_without_untranslated_text_needs_no_english_of_its_own(self):
        # The hook's gate never looks it up, so the game shows it as it is.
        probe = {"speaker": None, "text": "HP 101/101", "values": ["101"]}
        self.assertIsNone(hook_probes.problem(probe, None))

    def test_marks_the_game_keeps_on_purpose_pass_and_no_others(self):
        # Labyrinth City Asylum draws ＜＞ around telepathy.
        self.assertIsNone(
            hook_probes.problem(PROBE, "＜Can you hear me? 101＞", kept="＜＞")
        )
        self.assertEqual(
            hook_probes.problem(PROBE, "＜……101＞", kept="＜＞"),
            "its English still shows …",
        )
        self.assertEqual(
            hook_probes.problem(PROBE, "＜Can you hear me? 101＞"),
            "its English still shows ＜＞",
        )

    def test_marks_a_translation_keeps_are_no_untranslated_text(self):
        # Ideographic space and the censor glyphs stay out of the class, and
        # so do the dash and wave dash DazedTL writes in English, which a
        # --keep naming them leaves as it is.
        self.assertIsNone(hook_probes.problem(PROBE, "Got 101　〇〇 ●"))
        self.assertIsNone(hook_probes.problem(PROBE, "Wait―101? Ahh～"))
        self.assertEqual(hook_probes._kept("～―＜＞"), "＜＞")
        self.assertEqual(
            hook_probes.problem(PROBE, "Wait…101〜"), "its English still shows …〜"
        )


class FactTests(unittest.TestCase):
    PLUGIN = ("BepInEx/plugins/Mod/Mod.dll",)

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.records = self.folder / "translation/projects/p"
        self.records.mkdir(parents=True)

    def fact(self, paths=PLUGIN):
        return hook_probes.view(self.folder, "p", self.folder, paths)

    def saved(self, value):
        path = self.records / hook_probes.EVIDENCE
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_only_a_patch_with_a_plugin_and_new_lines_says_anything(self):
        # One translated before there were probes says nothing until its next
        # new lines (the user, 2026-11-11), nor does one without a plugin.
        self.assertIsNone(self.fact())
        hook_probes.expected_from_now(self.folder, "p")
        self.assertEqual(
            (self.fact()["state"], self.fact()["status"]), ("not-run", "Not run")
        )
        self.assertIsNone(self.fact(["js/plugins/Mod.js"]))
        self.assertIsNone(self.fact(["BepInEx/config/Mod.cfg"]))

    def test_a_record_the_check_did_not_save_is_no_result(self):
        # One an earlier DazedTL left unsigned, a damaged one, one written by
        # hand, and one signed for another project.
        clean = {
            "version": hook_probes.VERSION,
            "kind": hook_probes.EVIDENCE,
            "project_id": "p",
            "at": "2026-11-29T00:00:00+00:00",
            "files": {},
            "kept": "",
            "lines": 1,
            "unclean": 0,
            "problems": [],
        }
        for value in (
            {key: clean[key] for key in ("version", "files", "kept", "lines")},
            {"version": hook_probes.VERSION},
            [],
            clean,
            {**clean, "signature": "0" * 64},
            approval.sealed(self.folder, {**clean, "project_id": "other"}),
        ):
            self.saved(value)
            fact = self.fact()
            self.assertEqual(
                (fact["state"], fact["reason"]),
                ("unjudged", "Its saved result can't be read."),
            )
            kept = hook_probes.packaged(self.folder, "p", self.folder, self.PLUGIN)
            self.assertEqual(
                hook_probes.delivered(kept),
                {"status": "Could not be judged", "at": None},
            )
        (self.records / hook_probes.EVIDENCE).write_text("{", encoding="utf-8")
        self.assertEqual(self.fact()["state"], "unjudged")
        # The check's own, of an export that is gone since.
        self.saved(approval.sealed(self.folder, clean))
        self.assertEqual(self.fact()["state"], "outdated")

    def test_another_checks_signed_record_is_no_result(self):
        # Signed by this profile for this project, in the other one's place:
        # it once failed the state and packaging with a KeyError.
        launch_gate._save(
            self.folder, "p", {"version": launch_gate.VERSION, "steps": {}}
        )
        probes = self.records / hook_probes.EVIDENCE
        looks = self.records / launch_gate.RECORD
        probes.write_bytes(looks.read_bytes())
        self.assertEqual(self.fact()["state"], "unjudged")
        kept = hook_probes.packaged(self.folder, "p", self.folder, self.PLUGIN)
        self.assertEqual(kept["state"], "unjudged")
        hook_probes._save(self.folder, "p", files={}, reason="No answers.")
        looks.write_bytes(probes.read_bytes())
        steps = launch_gate.view(self.folder, "p", self.folder)["steps"]
        self.assertEqual([step["state"] for step in steps], ["not-looked"])

    def test_each_fact_reads_in_its_own_words(self):
        fact = {"at": None, "lines": 0, "unclean": 0, "example": ""}
        for given, words in (
            ({"state": "clean", "lines": 1}, "The one line translated cleanly"),
            ({"state": "clean", "lines": 1200}, "All 1,200 lines translated cleanly"),
            (
                {
                    "state": "unclean",
                    "lines": 1200,
                    "unclean": 2,
                    "example": "あ\r\nい",
                },
                "2 of 1,200 lines not translated cleanly, such as “あ い”",
            ),
        ):
            self.assertEqual(hook_probes.delivered({**fact, **given})["status"], words)
        # A patch packaged before there was one, or without a plugin.
        self.assertIsNone(hook_probes.delivered(None))


class UntranslatedClassTests(unittest.TestCase):
    def test_the_skill_states_the_class_the_code_checks_by(self):
        # The guidance's copy, which assistants and hooks use, must match the
        # class coverage reads the game's answers by, character for character.
        skill = (SKILLS_DIR / "game-translation/SKILL.md").read_text(encoding="utf-8")
        block = skill.split("JP_TEXT = (", 1)[1].split("```", 1)[0]
        stated = re.compile("".join(re.findall(r'r"([^"]*)"', block)))
        code = re.compile(UNTRANSLATED_TEXT)
        self.assertEqual(
            [c for c in map(chr, range(0x10000)) if stated.match(c)],
            [c for c in map(chr, range(0x10000)) if code.match(c)],
        )


if __name__ == "__main__":
    unittest.main()
