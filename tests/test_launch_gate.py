"""The launch check's three steps: the one fact each look ends in, and the
user's override. The look itself is stood in for; its windows are
test_launch_check's."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch
from dazedtl.api.local import AGENT_METHODS
from dazedtl.storage import write_json
from dazedtl.translation import approval, launch_check, launch_gate
from dazedtl.translation.files import read_json
from dazedtl.translation.launch_gate import CANARY, FINAL, UNTOUCHED
from PIL import Image

PROJECT = "a" * 32
PAIR = {"source": "Japanese", "target": "English"}
SEEN = {
    "outcome": "seen",
    "summary": "Game.exe showed a window.",
    "window": {"caption": "生贄聖女", "width": 4, "height": 4, "seconds": 1.0},
    "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
}
BLANK = {**SEEN, "picture": {**SEEN["picture"], "drawn": 0.03, "blank": True}}
LOCKED = {
    "outcome": "cannot-look",
    "summary": "DazedTL cannot look at windows here: the screen is off or locked.",
    "window": SEEN["window"],
    "hidden": True,
}


# A look at each outcome game_launch.look returns, with the fact it ends in.
LOOKS = {
    "seen": [
        (SEEN, "drew"),
        (BLANK, "blank"),
        ({**SEEN, "closed": True}, "closed"),
        ({**BLANK, "closed": True}, "blank"),
    ],
    "no-window": [({"outcome": "no-window", "summary": "None came."}, "no-window")],
    "not-started": [
        (
            {"outcome": "not-started", "summary": "Exit code 3.", "cause": "game"},
            "did-not-start",
        ),
        (
            {"outcome": "not-started", "summary": "No opener.", "cause": "computer"},
            "could-not-look",
        ),
        # Kept before the cause was, so it says only that the start failed.
        ({"outcome": "not-started", "summary": "It failed."}, "did-not-start"),
    ],
    "running": [({"outcome": "running", "summary": "Open."}, "could-not-look")],
    "cannot-look": [(LOCKED, "could-not-look")],
}


def titled(caption):
    return {**SEEN, "window": {**SEEN["window"], "caption": caption}}


class LaunchGateTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(os.path.realpath(scratch.name))
        self.workspace, self.game = root / "profile", root / "game"
        (self.workspace / "translation").mkdir(parents=True)
        (self.game / "data").mkdir(parents=True)
        (self.game / "Game.exe").write_bytes(b"MZ")
        self.patched = self.game / "data/Map001.json"
        self.patched.write_text("{}", encoding="utf-8")

    def check(self, step, answer=SEEN, texts=(), read=()):
        def look(_program, _root, capture, **_options):
            if answer["outcome"] == "seen":
                Image.new("RGB", (4, 4), "red").save(capture)
            return {"screen": "real screen", **answer}

        with mock.patch.object(game_launch, "look", look):
            saw = launch_gate.run(
                self.workspace,
                PROJECT,
                self.game,
                step,
                list(texts),
                "Game.exe",
                ["data/Map001.json"],
                lambda: False,
                lambda _message: None,
            )
        if not read:
            return saw
        return launch_gate.look(self.workspace, PROJECT, self.game, step, list(read))

    def packaged(self):
        kept = launch_gate.packaged(self.workspace, PROJECT, self.game)
        return launch_gate.delivered(kept)["status"]

    def answer(self, choice="checked"):
        launch_gate.answer(
            self.workspace, PROJECT, self.game, choice, ["data/Map001.json"]
        )

    def view(self):
        return launch_gate.view(self.workspace, PROJECT, self.game)

    def step(self, name):
        return next(row for row in self.view()["steps"] if row["step"] == name)

    def named(self, step, texts):
        return launch_gate.named(self.workspace, PROJECT, step, texts, PAIR)

    def look(self, step, read):
        return launch_gate.look(self.workspace, PROJECT, self.game, step, read)

    def test_every_outcome_of_a_look_ends_in_one_status(self):
        self.assertEqual(set(LOOKS), set(launch_check.OUTCOMES))
        reached = {"not-looked"}
        for looks in LOOKS.values():
            for answer, state in looks:
                for step in launch_gate.STEPS:
                    with self.subTest(step=step, answer=answer):
                        launch_gate.forget(self.workspace, PROJECT)
                        texts = [] if step == UNTOUCHED else ["New Game"]
                        saw = self.check(step, answer, texts)
                        reached.add(saw["state"])
                        self.assertEqual(saw["state"], state)
                        self.assertEqual(saw["status"], launch_gate.STATUS[state])
                        self.assertEqual(
                            saw["where"],
                            ["the working folder", "this computer", "real screen"],
                        )
                        self.assertNotRegex(saw["next"], "blocker|wait|pass")
                        shown = self.step(step)
                        self.assertEqual(shown["state"], state)
                        self.assertEqual(shown["summary"], answer["summary"])
                        self.assertEqual(shown["executable"], "Game.exe")
                        # Words are read only of a window that drew and stayed.
                        if state != "drew":
                            with self.assertRaisesRegex(ValueError, "no picture"):
                                self.look(step, ["New Game"])
        for read, state in ((["New Game"], "seen"), ([], "not-shown")):
            self.check(FINAL, texts=["New Game"])
            reached.add(self.look(FINAL, read)["state"])
        self.assertEqual(reached, set(launch_gate.STATUS))

    def test_a_named_word_shows_only_by_being_read_in_the_picture(self):
        # Sacrificial Saint Charlotte was packaged on a simulated start, and on
        # VX Ace a title read English while the game still showed Japanese.
        texts = ["Sacrificial Saint", "New Game"]
        saw = self.check(CANARY, titled("Sacrificial  SAINT Charlotte"), texts)
        self.assertEqual((saw["state"], saw["unread"]), ("drew", texts))
        saw = self.look(CANARY, ["はじめから"])
        self.assertEqual((saw["state"], saw["unread"]), ("not-shown", texts))
        self.assertEqual(saw["status"], "Translation not shown")
        # One of them is enough for the fact, which names the others.
        saw = self.look(CANARY, ["New Game / Continue"])
        self.assertEqual((saw["state"], saw["unread"]), ("seen", texts[:1]))
        self.assertIn("“Sacrificial Saint” was not read", saw["next"])
        # A look again keeps the texts it named, and reads afresh.
        saw = self.check(CANARY, titled("Sacrificial Saint"))
        self.assertEqual((saw["state"], saw["unread"]), ("drew", texts))
        # A look in which no text was read at all is one too.
        saw = self.look(CANARY, [])
        self.assertEqual((saw["state"], saw["unread"]), ("not-shown", texts))
        # The untouched game has no translation to see.
        self.check(UNTOUCHED)
        self.assertEqual(self.look(UNTOUCHED, ["はじめから"])["state"], "drew")
        # With nothing named, nothing can be looked for.
        self.check(FINAL)
        with self.assertRaisesRegex(ValueError, "No text was named"):
            self.look(FINAL, [])

    def test_a_look_that_could_not_look_replaces_none_that_drew(self):
        # Behind a locked screen every game's window is hidden.
        for step in launch_gate.STEPS:
            saw = self.check(step, LOCKED)
            self.assertIn("says nothing about the game", saw["next"])
            self.assertTrue(self.step(step)["hidden"])
            texts = [] if step == UNTOUCHED else ["New Game"]
            read = self.check(step, texts=texts, read=["New Game"])
            for answer in (LOCKED, {"outcome": "running", "summary": "Already open."}):
                saw = self.check(step, answer)
                self.assertEqual(saw["state"], read["state"])
                self.assertIn("could not look this time", saw["next"])
            # One that reads a window does, whatever it shows.
            self.check(step, BLANK)
            self.assertEqual(self.step(step)["state"], "blank")

    def test_the_final_step_stands_only_for_the_files_it_saw(self):
        self.assertEqual(self.packaged(), "Not looked")
        self.check(FINAL, texts=["New Game"], read=["New Game"])
        self.assertEqual(self.packaged(), "Translation seen")
        # As a game update or another correction changes them.
        self.patched.write_text('{"line": "Corrected"}', encoding="utf-8")
        self.assertEqual(self.packaged(), "Not looked")
        shown = self.step(FINAL)
        self.assertEqual(
            (shown["state"], shown["summary"], shown["checked_at"], shown["picture"]),
            ("not-looked", launch_gate.CHANGED, None, False),
        )
        # A bad look is its fact in the patch's record too.
        self.check(FINAL, BLANK)
        self.assertEqual(self.packaged(), "Blank picture")
        # So do both overrides; a new look at the same files keeps them.
        for choice, words in launch_gate.ANSWERS.items():
            self.answer(choice)
            self.assertEqual(self.packaged(), words)
            self.check(FINAL, SEEN)
            self.assertEqual(self.packaged(), words)
            self.patched.write_text(f'"{choice}"', encoding="utf-8")
            self.assertEqual(self.packaged(), "Not looked")

    def test_a_patch_packaged_before_looks_were_facts_reads_as_no_more(self):
        at = "2026-11-29T09:00:00+00:00"
        for seen, status in (
            # A pass held a drawn window, but maybe its title alone.
            ("passed", "A window drew"),
            ("checked", "You checked it yourself"),
            ("without", "You went on without it"),
        ):
            self.assertEqual(
                launch_gate.delivered({"seen": seen, "at": at}),
                {"status": status, "at": at},
            )
        self.assertIsNone(launch_gate.delivered({"seen": "unseen", "at": None}))
        self.assertIsNone(launch_gate.delivered(None))

    def test_records_from_before_looks_were_facts_show_one(self):
        # As dev wrote them: no cause, no `looked`, texts the title passed.
        path = self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
        for answer, texts, read, state in (
            (titled("New Game"), ["New Game"], ["Continue"], "not-shown"),
            (SEEN, ["New Game"], ["New Game"], "seen"),
            (SEEN, ["New Game"], [], "drew"),
            (SEEN, [], [], "drew"),
            ({"outcome": "not-started", "summary": "x"}, ["x"], [], "did-not-start"),
        ):
            with self.subTest(state=state, read=read):
                launch_gate.forget(self.workspace, PROJECT)
                self.check(FINAL, answer, texts)
                self.answer("checked")
                record = approval.opened(self.workspace, read_json(path))
                saved = record["steps"][FINAL]
                saved.pop("looked", None)
                saved["check"].pop("screen")
                saved["read"] = read
                write_json(path, approval.sealed(self.workspace, record))
                shown = self.step(FINAL)
                # It names no screen, which it did not keep.
                self.assertEqual((shown["state"], shown["where"]), (state, []))
                self.assertEqual(shown["answer"]["status"], "You checked it yourself")

    def test_the_users_override_is_the_finished_builds_alone_and_kept(self):
        self.assertEqual([row["step"] for row in self.view()["steps"]], [FINAL])
        self.check(FINAL, BLANK)
        self.answer("without")
        kept = self.step(FINAL)
        self.assertEqual(
            (kept["answer"]["choice"], kept["answer"]["by"], kept["state"]),
            ("without", "user", "blank"),
        )
        self.assertRegex(kept["answer"]["at"], r"^\d{4}-\d\d-\d\dT")
        # It stands over any status, and the user may change it.
        self.check(FINAL, texts=["New Game"], read=["New Game"])
        self.answer("checked")
        kept = self.step(FINAL)
        self.assertEqual(
            (kept["state"], kept["answer"]["status"]),
            ("seen", "You checked it yourself"),
        )
        with self.assertRaises(ValueError):
            self.answer("yes")
        self.check(CANARY, BLANK)
        self.assertEqual(
            [(row["step"], row["state"]) for row in self.view()["steps"]],
            [(CANARY, "blank"), (FINAL, "seen")],
        )
        # Start over drops what was seen and answered.
        launch_gate.forget(self.workspace, PROJECT)
        self.assertEqual([row["step"] for row in self.view()["steps"]], [FINAL])
        self.assertEqual(self.packaged(), "Not looked")

    def test_no_file_an_assistant_writes_stands_in_for_a_check_or_an_answer(self):
        self.answer()
        path = self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
        signed = read_json(path)
        for forged in (
            {**signed, "steps": {**signed["steps"], CANARY: {}}},
            {**signed, "signature": ""},
            {key: value for key, value in signed.items() if key != "signature"},
            [],
        ):
            write_json(path, forged)
            self.assertEqual(self.packaged(), "Not looked")
        path.write_text("{", encoding="utf-8")
        self.assertEqual(self.packaged(), "Not looked")
        write_json(path, signed)
        self.assertEqual(self.packaged(), "You checked it yourself")
        # Nor one this profile signed for another project.
        other = path.parent.with_name("b" * 32)
        other.mkdir()
        write_json(other / launch_gate.RECORD, signed)
        row = launch_gate.packaged(self.workspace, "b" * 32, self.game)
        self.assertIsNone(row["answer"])
        # A picture put in the place of the one a check saved is not read.
        self.check(CANARY, texts=["New Game"])
        (self.game / launch_gate.capture_path(CANARY)).write_bytes(b"another")
        for read in (
            lambda: launch_gate.look(
                self.workspace, PROJECT, self.game, CANARY, ["New Game"]
            ),
            lambda: launch_gate.picture(self.workspace, PROJECT, self.game, CANARY),
        ):
            with self.assertRaisesRegex(ValueError, "gone or changed"):
                read()

    def test_only_text_the_translation_shows_is_named(self):
        self.assertEqual(self.named(CANARY, [" New  Game "]), ["New Game"])
        for texts in (None, [], [""], ["x" * 201], ["a", " "], "New Game"):
            with self.subTest(texts=texts), self.assertRaises(ValueError):
                self.named(CANARY, texts)
        with self.assertRaisesRegex(ValueError, "not translated"):
            self.named(CANARY, ["生贄聖女"])
        with self.assertRaisesRegex(ValueError, "no translated text"):
            self.named(UNTOUCHED, ["New Game"])
        # A game that already had an English title proves nothing by it.
        self.check(UNTOUCHED, titled("Slime Hunter Nena"), read=["はじめから"])
        with self.assertRaisesRegex(ValueError, "already shows"):
            self.named(CANARY, ["Hunter Nena"])
        # A step checked before keeps the texts it had.
        self.check(CANARY, texts=["New Game"])
        self.assertEqual(self.named(CANARY, None), [])
        self.assertEqual(self.step(CANARY)["texts"], ["New Game"])

    def test_the_users_own_check_says_no_more_than_that_a_window_drew(self):
        saw = self.check(FINAL)
        self.assertEqual(saw["state"], "drew")
        url = launch_gate.picture(self.workspace, PROJECT, self.game, FINAL)["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    def test_no_helper_command_answers_for_the_user(self):
        from dazedtl.api.contracts import methods

        reached = {
            name
            for name in methods.METHODS
            if "launch" in name
            and (name.startswith("translation_") or name in AGENT_METHODS)
        }
        self.assertEqual(reached, {"translation_launch_check"})
        self.assertNotIn("choice", methods.LaunchCheckRequest.__annotations__)
        self.assertIn("project_launch_answer", methods.METHODS)

    def test_a_check_stopped_midway_changes_no_step(self):
        self.check(CANARY, titled("New Game"), ["New Game"], ["New Game"])
        kept = self.step(CANARY)
        for error in (InterruptedError, ValueError):
            with (
                mock.patch.object(game_launch, "look", side_effect=error),
                self.assertRaises(error),
            ):
                launch_gate.run(
                    self.workspace,
                    PROJECT,
                    self.game,
                    CANARY,
                    ["Other"],
                    "Game.exe",
                    [],
                    lambda: True,
                    lambda _message: None,
                )
        self.assertEqual(self.step(CANARY), kept)
        launch_gate.picture(self.workspace, PROJECT, self.game, CANARY)

    def test_the_last_check_is_the_steps_own_afterwards(self):
        # A plain check, or another step's, leaves a step's picture to it.
        self.check(UNTOUCHED)
        kept = (self.game / launch_gate.capture_path(UNTOUCHED)).read_bytes()
        self.check(CANARY, LOCKED)
        self.assertFalse((self.game / launch_check.CAPTURE).exists())
        self.assertEqual(
            (self.game / launch_gate.capture_path(UNTOUCHED)).read_bytes(), kept
        )
        self.assertFalse(self.step(CANARY)["picture"])


if __name__ == "__main__":
    unittest.main()
