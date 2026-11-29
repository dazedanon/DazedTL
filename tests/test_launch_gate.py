"""The launch check's three steps: what each passes by, what the patch waits
for and what stands in for it. The look itself is stood in for; its windows
are test_launch_check's."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch
from dazedtl.api.local import AGENT_METHODS
from dazedtl.storage import write_json
from dazedtl.translation import launch_check, launch_gate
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
            return dict(answer)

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

    def package(self):
        refusal = launch_gate.package(self.workspace, PROJECT, self.game)
        return refusal and refusal[1]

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

    def test_a_step_passes_once_its_picture_is_read_and_shows_every_named_text(self):
        # Sacrificial Saint Charlotte was packaged on a simulated start, so
        # neither its Japanese title nor its black picture held anything.
        saw = self.check(UNTOUCHED)
        # A drawn picture may be an error message, so someone reads it.
        self.assertEqual(saw["state"], "look")
        self.assertEqual(self.check(UNTOUCHED, read=["はじめから"])["state"], "passed")
        # The title stays Japanese: what the assistant reads must show it.
        texts = ["Sacrificial Saint", "New Game"]
        saw = self.check(CANARY, texts=texts)
        self.assertEqual((saw["state"], saw["unread"]), ("look", texts))
        self.assertIn("doesn't show", saw["next"])
        saw = self.check(CANARY, texts=texts, read=["はじめから"])
        self.assertEqual((saw["state"], saw["unread"]), ("look", texts))
        # A check again keeps the texts it named, and reads afresh.
        saw = self.check(CANARY, titled("Sacrificial  SAINT Charlotte"))
        self.assertEqual((saw["state"], saw["unread"]), ("look", ["New Game"]))
        saw = launch_gate.look(
            self.workspace, PROJECT, self.game, CANARY, ["New Game / Continue"]
        )
        self.assertEqual((saw["state"], saw["unread"]), ("passed", []))
        # A title alone never passes: the picture is looked at too.
        saw = self.check(FINAL, titled("New Game"), texts=["New Game"])
        self.assertEqual((saw["state"], saw["unread"]), ("look", []))
        self.assertEqual(self.package(), launch_gate.PACKAGE["look"])

    def test_a_game_that_does_not_run_or_draw_fails_and_holds_only_the_patch(self):
        for step in launch_gate.STEPS:
            for answer in (
                BLANK,
                {**SEEN, "closed": True},
                {"outcome": "no-window", "summary": "It showed no window."},
                {"outcome": "not-started", "summary": "It did not start."},
            ):
                with self.subTest(step=step, answer=answer):
                    saw = self.check(step, answer)
                    self.assertEqual(saw["state"], "failed")
                    # Translation never waits for a check (user, 2026-11-29);
                    # the user hears of an early one, and packaging waits for
                    # the last.
                    final = step == FINAL
                    self.assertEqual("go on without waiting" in saw["next"], not final)
                    self.assertEqual("progress blocker" in saw["next"], final)
                    with self.assertRaisesRegex(ValueError, "no picture"):
                        launch_gate.look(
                            self.workspace, PROJECT, self.game, step, ["Title"]
                        )
            # One that passed before and fails now no longer passes.
            texts = [] if step == UNTOUCHED else ["New Game"]
            self.check(step, texts=texts, read=["New Game"])
            self.assertEqual(self.step(step)["state"], "passed")
            self.check(step, BLANK)
            self.assertEqual(self.step(step)["state"], "failed")
        self.assertEqual(self.package(), launch_gate.PACKAGE["failed"])

    def test_a_look_at_nothing_reads_as_that_and_takes_no_pass_away(self):
        # Behind a locked screen every game's window is hidden.
        for step in launch_gate.STEPS:
            saw = self.check(step, LOCKED)
            self.assertEqual(saw["state"], "cannot-look")
            self.assertIn("says nothing about the game", saw["next"])
            shown = self.step(step)
            self.assertTrue(shown["hidden"])
            self.assertEqual(shown["summary"], LOCKED["summary"])
            texts = [] if step == UNTOUCHED else ["New Game"]
            self.check(step, texts=texts, read=["New Game"])
            for answer in (LOCKED, {"outcome": "running", "summary": "Already open."}):
                self.assertEqual(self.check(step, answer)["state"], "passed")
            self.assertEqual(self.step(step)["state"], "passed")

    def test_the_final_step_stands_only_for_the_files_it_saw(self):
        self.assertEqual(self.package(), launch_gate.PACKAGE["missing"])
        title = titled("Saint Charlotte")
        self.check(FINAL, title, texts=["Saint"], read=["New Game"])
        self.assertIsNone(self.package())
        self.assertEqual(
            launch_gate.packaged(self.workspace, PROJECT, self.game)["seen"], "passed"
        )
        # As a game update or another correction changes them.
        self.patched.write_text('{"line": "Corrected"}', encoding="utf-8")
        self.assertEqual(self.package(), launch_gate.PACKAGE["outdated"])
        self.assertEqual(
            launch_gate.packaged(self.workspace, PROJECT, self.game)["seen"], "unseen"
        )
        self.check(FINAL, BLANK)
        self.assertEqual(self.package(), launch_gate.PACKAGE["failed"])
        # So do both answers; a new check of the same files keeps them.
        for choice in launch_gate.CHOICES:
            self.answer(choice)
            self.assertIsNone(self.package())
            self.check(FINAL, BLANK)
            self.assertIsNone(self.package())
            self.assertEqual(
                launch_gate.packaged(self.workspace, PROJECT, self.game)["seen"],
                choice,
            )
            self.patched.write_text(f'"{choice}"', encoding="utf-8")
            self.assertIsNotNone(self.package())

    def test_the_users_answer_is_the_finished_builds_alone_and_kept(self):
        # A project prepared before this is asked once, at its next package.
        self.assertEqual([row["step"] for row in self.view()["steps"]], [FINAL])
        self.check(FINAL, BLANK)
        self.answer("without")
        kept = self.step(FINAL)
        self.assertEqual(
            (kept["answer"]["choice"], kept["answer"]["by"], kept["state"]),
            ("without", "user", "failed"),
        )
        self.assertRegex(kept["answer"]["at"], r"^\d{4}-\d\d-\d\dT")
        self.assertIsNone(self.package())
        # One that needs none takes none, whatever it would be.
        for choice in ("checked", "yes"):
            with self.assertRaises(ValueError):
                self.answer(choice)
        # An early check the user heard of reads as it was, never as passed.
        self.check(CANARY, BLANK)
        self.assertEqual(
            [(row["step"], row["state"]) for row in self.view()["steps"]],
            [(CANARY, "failed"), (FINAL, "failed")],
        )
        # Start over drops what was seen and answered.
        launch_gate.forget(self.workspace, PROJECT)
        self.assertEqual([row["step"] for row in self.view()["steps"]], [FINAL])
        self.assertEqual(self.package(), launch_gate.PACKAGE["missing"])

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
            self.assertEqual(self.package(), launch_gate.PACKAGE["missing"])
        path.write_text("{", encoding="utf-8")
        self.assertEqual(self.package(), launch_gate.PACKAGE["missing"])
        write_json(path, signed)
        self.assertIsNone(self.package())
        # Nor one this profile signed for another project.
        other = path.parent.with_name("b" * 32)
        other.mkdir()
        write_json(other / launch_gate.RECORD, signed)
        self.assertIsNotNone(launch_gate.package(self.workspace, "b" * 32, self.game))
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

    def test_the_users_own_check_again_never_passes_by_itself(self):
        # They look themselves; without texts nothing says what must show.
        saw = self.check(FINAL)
        self.assertEqual(saw["state"], "look")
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
