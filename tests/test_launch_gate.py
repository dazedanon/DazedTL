"""The launch check's three steps: the one fact each look ends in, and the
problem with the finished build the assistant reports. The look itself is
stood in for; its windows are test_launch_check's."""

import base64
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from dazedtl import game_launch
from dazedtl.api.local import AGENT_METHODS
from dazedtl.compatibility import original_files
from dazedtl.storage import write_json
from dazedtl.translation import approval, launch_check, launch_gate
from dazedtl.translation.files import read_json
from dazedtl.translation.launch_gate import CANARY, FINAL, UNTOUCHED
from PIL import Image

PROJECT = "a" * 32
PAIR = {"source": "Japanese", "target": "English"}
PATHS = ["data/Map001.json"]


def printed(level):
    """A picture's print, as game_launch keeps it, of one grey *level*."""
    return base64.b64encode(bytes([level]) * 64 * 36).decode("ascii")


SEEN = {
    "outcome": "seen",
    "summary": "Game.exe showed a window.",
    "window": {"caption": "生贄聖女", "width": 4, "height": 4, "seconds": 1.0},
    "picture": {
        "drawn": 0.9,
        "blank": False,
        "width": 4,
        "height": 4,
        "print": printed(90),
    },
    "took": 6.0,
}
BLANK = {**SEEN, "picture": {**SEEN["picture"], "drawn": 0.03, "blank": True}}
LOCKED = {
    "outcome": "cannot-look",
    "summary": "DazedTL cannot look at windows here: the screen is off or locked.",
    "window": SEEN["window"],
    "hidden": True,
}
# The same look with the start's own evidence, which a record from before it
# was kept lacks: the game's program came up, so the look started the game
# and took no picture of it.
STARTED = {
    **LOCKED,
    "start": {"ran": True, "seconds": 9.0, "ended": "asked"},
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
    ],
    "running": [({"outcome": "running", "summary": "Open."}, "could-not-look")],
    "cannot-look": [(LOCKED, "could-not-look"), (STARTED, "started")],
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
        # The games each look started, and what the last was told to wait.
        # The games each look started, what the last was told to wait, and
        # whether the game rewrites a patch file whenever it runs.
        self.starts, self.waits, self.rewrites = 0, None, False

    def check(self, step, answer=SEEN, texts=(), read=()):
        def look(_program, _root, capture, **options):
            self.waits = options.get("waits")
            if self.rewrites:
                self.patched.write_text(f'"{self.starts}"', encoding="utf-8")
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
                PATHS,
                lambda: False,
                lambda _message: None,
            )
        if not read:
            return saw
        return launch_gate.look(self.workspace, PROJECT, self.game, step, list(read))

    def asked(self, step, texts=(), again=False, executable="Game.exe"):
        return launch_gate.asked(
            self.workspace,
            PROJECT,
            self.game,
            step,
            list(texts),
            executable,
            PATHS,
            again,
        )

    def ask(self, step, answer=SEEN, texts=(), again=False):
        """Asks for a look at *step* as the service does: the assistant's
        ask is answered from the record where it answers, else a look
        starts, which `starts` counts."""
        if (recorded := self.asked(step, texts, again)) is not None:
            return recorded
        self.starts += 1
        return self.check(step, answer, texts)

    def update_game(self):
        """Records an official update of the game, applied."""
        original_files.ensure_found(self.game)
        original_files.record(self.game, original_files.UPDATE, "1.1")
        original_files.record(self.game, original_files.PREPARED, "1.1")

    def final(self):
        """The finished build's status, as the helper reads it."""
        return self.step(FINAL)["status"]

    def report(self, text):
        return launch_gate.report(self.workspace, PROJECT, self.game, text, PATHS)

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
                        # What its start showed, the same in the report and
                        # the row; a look from before it was kept has none.
                        self.assertEqual(shown["start"], answer.get("start"))
                        self.assertEqual(saw.get("start"), answer.get("start"))
                        # Words are read only of a window that drew and stayed.
                        if state != "drew":
                            with self.assertRaisesRegex(
                                ValueError, f"ended in “{saw['status']}”"
                            ):
                                self.look(step, ["New Game"])
        for read, state in ((["New Game"], "seen"), ([], "not-shown")):
            self.check(FINAL, texts=["New Game"])
            reached.add(self.look(FINAL, read)["state"])
        self.assertEqual(reached, set(launch_gate.STATUS))

    def test_an_ask_while_nothing_changed_starts_no_game_and_twice_at_most(self):
        # The user: "it needs to be efficiently used as we don't want to
        # bottleneck screenchecking every little thing".
        for step in launch_gate.STEPS:
            with self.subTest(step=step):
                launch_gate.forget(self.workspace, PROJECT)
                self.starts = 0
                texts = [] if step == UNTOUCHED else ["New Game"]
                self.assertNotIn("recorded", self.ask(step, texts=texts))
                saw = self.ask(step, texts=texts)
                checked = self.step(step)["checked_at"]
                self.assertEqual(saw["recorded"], {"at": checked, "why": "unchanged"})
                self.assertEqual((self.starts, saw["state"]), (1, "drew"))
                self.assertEqual(saw["summary"], SEEN["summary"])
                self.assertIn(
                    f"started nothing: {launch_gate.NAMES[step]}'s files", saw["next"]
                )
                self.assertIn("--again", saw["next"])
                if step != UNTOUCHED:
                    # Each fact read in its picture answers too.
                    for read, state in (([], "not-shown"), (["New Game"], "seen")):
                        self.look(step, read)
                        self.assertEqual(self.ask(step)["state"], state)
                    # Texts named anew are read in the same picture again.
                    saw = self.ask(step, texts=["Continue"])
                    self.assertEqual(
                        (saw["state"], saw["unread"]), ("drew", ["Continue"])
                    )
                self.assertEqual(self.starts, 1)
                # --again looks, and counts: a third look does not start.
                self.assertNotIn("recorded", self.ask(step, again=True))
                saw = self.ask(step, again=True)
                self.assertEqual(saw["recorded"]["why"], "limit")
                self.assertIn(f"started {launch_gate.NAMES[step]} twice", saw["next"])
                self.assertIn(launch_gate.AGAIN[step], saw["next"])
                self.assertIn("go on", saw["next"])
                self.assertEqual((self.starts, saw["state"]), (2, "drew"))
                # What starts the count again: what it looks at changing, as
                # a new build or a game update does.
                if step == UNTOUCHED:
                    self.update_game()
                else:
                    self.patched.write_text(f'"{step}"', encoding="utf-8")
                # The finished build's look ends; an early step's shows what
                # it saw at its point of the work.
                self.assertEqual(
                    self.step(step)["state"], "not-looked" if step == FINAL else "drew"
                )
                self.assertNotIn("recorded", self.ask(step, again=True))
                self.assertNotIn("recorded", self.ask(step, again=True))
                saw = self.ask(step, again=True)
                self.assertEqual(saw["recorded"]["why"], "limit")
                self.assertNotIn("own look", saw["next"])
                self.assertEqual(self.starts, 4)
                # Start over forgets what each look saw.
                launch_gate.forget(self.workspace, PROJECT)
                self.assertIsNone(self.asked(step))

    def test_a_record_without_a_window_that_drew_and_stayed_never_answers(self):
        for answer, state in [
            *LOOKS["no-window"],
            *LOOKS["not-started"][:1],
            (BLANK, "blank"),
            ({**SEEN, "closed": True}, "closed"),
        ]:
            for step in launch_gate.STEPS:
                with self.subTest(state=state, step=step):
                    launch_gate.forget(self.workspace, PROJECT)
                    self.starts = 0
                    for _ in range(2):
                        self.assertEqual(self.ask(step, answer)["state"], state)
                    saw = self.ask(step, answer)
                    self.assertEqual((saw["state"], self.starts), (state, 2))
                    self.assertEqual(saw["recorded"]["why"], "limit")
        # A look that took no picture spends none of the two, whether it
        # started the game or not, and leaves the window that drew before it
        # answering.
        for nothing, state in LOOKS["cannot-look"]:
            with self.subTest(state=state):
                launch_gate.forget(self.workspace, PROJECT)
                self.starts = 0
                for _ in range(3):
                    self.assertEqual(self.ask(FINAL, nothing)["state"], state)
                self.ask(FINAL)
                for answer in (nothing, SEEN):
                    self.assertNotIn("recorded", self.ask(FINAL, answer, again=True))
                self.assertEqual(
                    self.ask(FINAL, again=True)["recorded"]["why"], "limit"
                )
                self.assertEqual(self.starts, 6)
        # Nor does another program, which the record does not answer for.
        self.assertEqual(
            self.asked(FINAL, executable="Launcher.exe")["recorded"]["why"], "limit"
        )
        # A game that rewrites a patch file whenever it runs is answered for
        # the files as it left them.
        launch_gate.forget(self.workspace, PROJECT)
        self.starts, self.rewrites = 0, True
        self.assertIn("as it ran", self.ask(FINAL)["next"])
        self.assertEqual(self.ask(FINAL)["recorded"]["why"], "unchanged")
        self.ask(FINAL, again=True)
        self.assertEqual(self.ask(FINAL, again=True)["recorded"]["why"], "limit")
        self.assertEqual((self.starts, self.step(FINAL)["state"]), (2, "drew"))

    def test_a_later_look_is_compared_with_the_untouched_games_as_facts(self):
        saw = self.check(CANARY, texts=["New Game"])
        self.assertIsNone(saw["compared"]["at"])
        self.assertIn("nothing to compare with", saw["compared"]["facts"][0])
        self.assertEqual(self.waits, {})
        self.assertNotIn("compared", self.check(UNTOUCHED))
        untouched = self.step(UNTOUCHED)["checked_at"]
        # The same screen, and another one, larger and later.
        other = {
            **SEEN,
            "window": {**SEEN["window"], "width": 8, "seconds": 3.0},
            "picture": {**SEEN["picture"], "print": printed(200)},
        }
        same = "Its window is 4 x 4 pixels, as the untouched game's was."
        for answer, facts in (
            (
                SEEN,
                [
                    same,
                    (
                        "It showed its window after 1 second, and the untouched "
                        "game after 1 second."
                    ),
                    "Its picture is the same as the untouched game's.",
                ],
            ),
            (
                other,
                [
                    (
                        "Its window is 8 x 4 pixels, and the untouched game's "
                        "was 4 x 4 pixels."
                    ),
                    (
                        "It showed its window after 3 seconds, and the untouched "
                        "game after 1 second."
                    ),
                    "Its picture is not the same as the untouched game's.",
                ],
            ),
            (
                {"outcome": "no-window", "summary": "None came."},
                [
                    (
                        "The untouched game showed a window of 4 x 4 pixels after "
                        "1 second; this look showed none."
                    )
                ],
            ),
        ):
            saw = self.check(FINAL, answer)
            # A later look waits at least as long as the untouched one took.
            self.assertEqual(self.waits, {"real screen": 6.0})
            self.assertEqual(saw["compared"], {"at": untouched, "facts": facts})
        # Answered from its record, a look says what it was compared with.
        self.check(FINAL)
        self.assertEqual(self.asked(FINAL)["compared"]["facts"][0], same)
        # Another way of looking compares with none of this way's.
        hidden = self.check(CANARY, {**SEEN, "screen": "hidden display"})
        self.assertIsNone(hidden["compared"]["at"])
        # Recording the original and staging an update leave the untouched
        # look standing; once the update is applied there is nothing to
        # compare with, and no status changes with that.
        original_files.ensure_found(self.game)
        original_files.record(self.game, original_files.PREPARED, "1.0")
        self.assertEqual(self.check(CANARY)["compared"]["at"], untouched)
        official = self.game.parent / "official"
        official.mkdir()
        (official / "Game.exe").write_bytes(b"MZ 1.1")
        original_files.record(self.game, original_files.UPDATE, "1.1", folder=official)
        self.assertEqual(self.check(CANARY)["compared"]["at"], untouched)
        self.update_game()
        saw = self.check(CANARY)
        self.assertEqual((saw["compared"]["at"], self.waits), (None, {}))
        self.assertEqual(
            (saw["state"], self.step(UNTOUCHED)["state"]), ("drew", "drew")
        )

    def test_a_look_that_tried_both_ways_compares_each_way_with_its_own(self):
        self.both_ways("hidden display")

    def test_a_hidden_desktop_and_the_real_screen_follow_the_same_rules(self):
        # Windows 10 and later, by the one rule.
        self.both_ways("hidden desktop")

    def both_ways(self, way):
        # Plan section 8: a hidden way first, then the real screen; each
        # way compares only with an untouched look taken the same way.
        hidden = {
            **BLANK,
            "screen": way,
            "picture": {**BLANK["picture"], "print": printed(10)},
            "took": 9.0,
        }
        real = {**SEEN, "screen": "real screen"}
        both = {**real, "summary": f"{way.capitalize()}: Blank. Real screen: Drew."}
        self.check(UNTOUCHED, {**both, "tried": [hidden, real]})
        ways = self.record()["steps"][UNTOUCHED]["ways"]
        self.assertEqual(set(ways), {way, "real screen"})
        self.assertEqual(
            (ways[way]["print"], ways["real screen"]["print"]),
            (printed(10), printed(90)),
        )
        # Blank on the hidden way, the real screen locked: compared with the
        # hidden way's own untouched look, and the report and the row name it.
        locked = {
            "outcome": "cannot-look",
            "summary": "DazedTL cannot look at windows here: the real screen is "
            "locked, so DazedTL did not look there.",
            "screen": "real screen",
            "dark": "locked",
        }
        saw = self.check(FINAL, {**hidden, "tried": [hidden, locked]}, ["New Game"])
        self.assertEqual(self.waits, {way: 9.0, "real screen": 6.0})
        self.assertEqual(saw["state"], "blank")
        self.assertEqual(saw["where"][-1], way)
        self.assertEqual(
            saw["compared"]["facts"][-1],
            "Its picture is the same as the untouched game's.",
        )
        self.assertIn(f"only on a {way}", saw["next"])
        self.assertIn("don't tell the user", saw["next"])
        # The helper prints what each way returned, without the prints.
        self.assertEqual(
            [(entry["screen"], entry["outcome"]) for entry in saw["tried"]],
            [(way, "seen"), ("real screen", "cannot-look")],
        )
        self.assertFalse(any("print" in entry for entry in saw["tried"]))
        # A look that tried both ways counts once.
        self.assertEqual(self.record()["steps"][FINAL]["looks"], 1)
        # While the real screen is still locked a new look would see no
        # more, so the record answers the assistant and the second look is
        # kept for the real screen; --again still looks.
        for now, why in (("locked", "dark"), ("off", "dark"), ("", None)):
            with mock.patch.object(game_launch, "dark", lambda now=now: now):
                saw = self.asked(FINAL)
                self.assertEqual((saw or {}).get("recorded", {}).get("why"), why)
                if why:
                    self.assertIn(f"the real screen is still {now}", saw["next"])
                    self.assertEqual(saw["state"], "blank")
                self.assertIsNone(self.asked(FINAL, again=True))
        # Once a second look spent the step's looks, the texts say which look
        # reaches the real screen.
        with mock.patch.object(game_launch, "dark", lambda: "locked"):
            saw = self.check(FINAL, {**hidden, "tried": [hidden, locked]})
            self.assertIn("a new build or any change", saw["next"])
            saw = self.asked(FINAL)
            self.assertEqual(saw["recorded"]["why"], "dark")
            self.assertIn("a new build or any change", saw["next"])
            self.assertNotIn("ask again once", saw["next"])
        # A game already open answers for every way and names none.
        saw = self.check(
            CANARY, {"outcome": "running", "summary": "Open.", "screen": ""}
        )
        self.assertEqual(saw["where"], ["the working folder", "this computer"])
        # A window that drew on the real screen compares with the real
        # screen's untouched look alone.
        saw = self.check(FINAL, {**both, "tried": [hidden, real]})
        self.assertEqual(saw["where"][-1], "real screen")
        self.assertEqual(
            saw["compared"]["facts"][-1],
            "Its picture is the same as the untouched game's.",
        )
        self.assertNotIn(way, saw["next"])
        self.assertEqual(self.record()["steps"][FINAL]["looks"], 3)
        # Neither way could look: each reason is the assistant's to report.
        saw = self.check(
            CANARY,
            {**locked, "tried": [{**locked, "screen": way}, locked]},
        )
        self.assertEqual(saw["state"], "could-not-look")
        self.assertIn("each reason", saw["next"])

    def test_the_records_names_for_the_hidden_ways_are_game_launchs(self):
        # launch_check keeps its own copy, so it never loads game_launch.
        self.assertEqual(launch_check.HIDDEN_WAYS, game_launch.HIDDEN_WAYS)

    def record(self):
        return approval.opened(
            self.workspace,
            read_json(
                self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
            ),
        )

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
            for answer, said in (
                (LOCKED, "could not look"),
                ({"outcome": "running", "summary": "Already open."}, "could not look"),
                (STARTED, "took no picture"),
            ):
                saw = self.check(step, answer)
                self.assertEqual(saw["state"], read["state"])
                self.assertIn(f"{said} this time", saw["next"])
                # The report still gives what this look's own start showed.
                self.assertEqual(saw.get("start"), answer.get("start"))
            # One that reads a window does, whatever it shows.
            self.check(step, BLANK)
            self.assertEqual(self.step(step)["state"], "blank")

    def test_a_record_from_before_the_starts_evidence_reads_as_it_did(self):
        # dev at f3b55e58 kept no `start`: its look that took no picture reads
        # "Could not look" with its own sentence still, through the API too.
        from dazedtl.api.contracts import validation

        check = {
            **LOCKED,
            "screen": "real screen",
            "checked_at": "2026-11-30T00:00:00+00:00",
            "executable": "Game.exe",
        }
        launch_gate._save(
            self.workspace,
            PROJECT,
            {
                "version": launch_gate.VERSION,
                "steps": {
                    FINAL: {
                        "check": check,
                        "texts": ["New Game"],
                        "read": [],
                        "basis": launch_gate._basis(self.game, FINAL, PATHS),
                        "looks": 0,
                    }
                },
            },
        )
        shown = self.step(FINAL)
        self.assertEqual(
            (shown["status"], shown["summary"], shown["start"], shown["probes"]),
            ("Could not look", LOCKED["summary"], None, None),
        )
        self.assertEqual(self.final(), "Could not look")
        validation.check_response(
            "translation_launch_check", {"check": None, "launch": self.view()}
        )
        # A look that keeps them reads through the API as well.
        self.check(FINAL, STARTED, ["New Game"])
        self.assertEqual(self.step(FINAL)["status"], "Started, no picture")
        validation.check_response(
            "translation_launch_check", {"check": None, "launch": self.view()}
        )

    def test_the_final_step_stands_only_for_the_files_it_saw(self):
        self.assertEqual(self.final(), "Not looked")
        self.check(FINAL, texts=["New Game"], read=["New Game"])
        self.assertEqual(self.final(), "Translation seen")
        # As a game update or another correction changes them.
        self.patched.write_text('{"line": "Corrected"}', encoding="utf-8")
        self.assertEqual(self.final(), "Not looked")
        shown = self.step(FINAL)
        self.assertEqual(
            (shown["state"], shown["summary"], shown["checked_at"], shown["picture"]),
            ("not-looked", launch_gate.CHANGED, None, False),
        )
        self.check(FINAL, BLANK)
        self.assertEqual(self.final(), "Blank picture")

    def test_records_from_before_looks_were_facts_show_one(self):
        # As dev wrote them: no cause, no `looked`, texts the title passed.
        path = self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
        for answer, texts, read, state in (
            (titled("New Game"), ["New Game"], ["Continue"], "not-shown"),
            (SEEN, ["New Game"], ["New Game"], "seen"),
            (SEEN, ["New Game"], [], "drew"),
            (SEEN, [], [], "drew"),
            ({"outcome": "not-started", "summary": "x"}, ["x"], [], "not-looked"),
        ):
            with self.subTest(state=state, read=read):
                launch_gate.forget(self.workspace, PROJECT)
                self.check(FINAL, answer, texts)
                record = approval.opened(self.workspace, read_json(path))
                saved = record["steps"][FINAL]
                for key in ("looked", "looks", "compared"):
                    saved.pop(key, None)
                saved["check"].pop("screen")
                saved["read"] = read
                write_json(path, approval.sealed(self.workspace, record))
                shown = self.step(FINAL)
                # It names no screen, which it did not keep.
                self.assertEqual((shown["state"], shown["where"]), (state, []))
                # It is looked at again rather than answered from.
                self.assertIsNone(self.asked(FINAL))
        # The early steps kept no record of what they looked at, so a change
        # leaves the status they showed, and an ask looks again.
        for step in (UNTOUCHED, CANARY):
            self.check(step, texts=[] if step == UNTOUCHED else ["New Game"])
            record = approval.opened(self.workspace, read_json(path))
            for key in ("basis", "looks", "compared", "ways"):
                record["steps"][step].pop(key, None)
            write_json(path, approval.sealed(self.workspace, record))
            self.patched.write_text('"changed"', encoding="utf-8")
            self.assertEqual(self.step(step)["state"], "drew")
            self.assertIsNone(self.asked(step))

    def test_a_reported_problem_shows_while_the_build_it_concerns_stands(self):
        # The user, 2026-11-30: "Nothing unless a problem". Only the
        # assistant's report reaches the screens, never a look's own status.
        self.assertEqual([row["step"] for row in self.view()["steps"]], [FINAL])
        self.assertIsNone(self.view()["problem"])
        self.check(FINAL, BLANK)
        self.assertIsNone(self.view()["problem"])
        shown = self.report("  The game closes two seconds after\nits window opens. ")
        self.assertEqual(
            (shown["text"], shown["picture"]),
            ("The game closes two seconds after its window opens.", True),
        )
        self.assertRegex(shown["at"], r"^\d{4}-\d\d-\d\dT")
        self.assertEqual(self.view()["problem"], shown)
        # A new look at the same files keeps it.
        self.check(FINAL, SEEN)
        self.assertEqual(self.view()["problem"]["text"], shown["text"])
        # Its picture is the finished build's look's, when that kept one.
        launch_gate.forget(self.workspace, PROJECT)
        self.assertIsNone(self.view()["problem"])
        self.check(FINAL, LOCKED)
        self.assertFalse(self.report("It never opened a window.")["picture"])
        # The assistant takes it back, once; with nothing to take back it
        # saves nothing.
        self.assertIsNone(self.report(""))
        self.assertIsNone(self.view()["problem"])
        self.assertIsNone(self.report(" "))
        # A change to the patch's files ends it: it described the build as it
        # was, which only those files coming back restores.
        self.report("The menu is still in Japanese.")
        self.patched.write_text('"rebuilt"', encoding="utf-8")
        self.assertIsNone(self.view()["problem"])
        self.patched.write_text("{}", encoding="utf-8")
        self.assertEqual(
            self.view()["problem"]["text"], "The menu is still in Japanese."
        )
        for given in (None, ["x"], "x" * (launch_gate.PROBLEM_LENGTH + 1)):
            with self.subTest(given=given), self.assertRaises(ValueError):
                self.report(given)
        # Start over drops what was seen and reported.
        launch_gate.forget(self.workspace, PROJECT)
        self.assertIsNone(self.view()["problem"])
        self.assertEqual(self.final(), "Not looked")

    def test_a_problem_stands_as_a_look_does_for_a_game_that_rewrites_its_files(
        self,
    ):
        # Found by SC9's evaluator: the problem went with the second look of
        # a game that rewrites a patch file whenever it runs, while the look
        # itself still stood.
        self.rewrites = True
        self.starts = 1
        self.check(FINAL, BLANK)
        self.report("It shows a blank picture.")
        self.starts = 2
        self.check(FINAL, BLANK)
        self.assertEqual(self.final(), "Blank picture")
        self.assertEqual(self.view()["problem"]["text"], "It shows a blank picture.")
        # A change of its own still ends both.
        self.patched.write_text('"rebuilt"', encoding="utf-8")
        self.assertEqual(self.final(), "Not looked")
        self.assertIsNone(self.view()["problem"])

    def test_a_record_of_2_76_with_the_users_answers_reads_as_its_looks(self):
        # 2.76.0 kept the user's override of the finished build and whether
        # they went on without the notice; nothing reads either any more.
        from dazedtl.api.contracts import validation

        self.check(FINAL, BLANK)
        path = self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
        record = approval.opened(self.workspace, read_json(path))
        record["quiet"] = True
        record["steps"][FINAL]["answer"] = {
            "choice": "checked",
            "by": "user",
            "at": "2026-11-30T09:00:00+00:00",
            "basis": launch_gate._basis(self.game, FINAL, PATHS),
        }
        write_json(path, approval.sealed(self.workspace, record))
        view = self.view()
        self.assertEqual(set(view), {"steps", "problem"})
        self.assertNotIn("answer", self.step(FINAL))
        self.assertEqual(self.final(), "Blank picture")
        self.assertNotIn("answered", self.ask(FINAL)["next"])
        validation.check_response(
            "translation_launch_check", {"check": None, "launch": view}
        )
        # A look after it leaves the answer behind.
        self.check(FINAL, SEEN)
        record = approval.opened(self.workspace, read_json(path))
        self.assertNotIn("answer", record["steps"][FINAL])

    def test_no_file_an_assistant_writes_stands_in_for_a_check_or_a_report(self):
        self.report("The title menu is still in Japanese.")
        path = self.workspace / "translation/projects" / PROJECT / launch_gate.RECORD
        signed = read_json(path)
        for forged in (
            {**signed, "steps": {**signed["steps"], CANARY: {}}},
            {**signed, "signature": ""},
            {key: value for key, value in signed.items() if key != "signature"},
            [],
        ):
            write_json(path, forged)
            self.assertIsNone(self.view()["problem"])
        path.write_text("{", encoding="utf-8")
        self.assertIsNone(self.view()["problem"])
        write_json(path, signed)
        self.assertEqual(
            self.view()["problem"]["text"], "The title menu is still in Japanese."
        )
        # Nor one this profile signed for another project.
        other = path.parent.with_name("b" * 32)
        other.mkdir()
        write_json(other / launch_gate.RECORD, signed)
        self.assertIsNone(
            launch_gate.view(self.workspace, "b" * 32, self.game)["problem"]
        )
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

    def test_a_looks_picture_reads_as_a_data_url(self):
        saw = self.check(FINAL)
        self.assertEqual(saw["state"], "drew")
        url = launch_gate.picture(self.workspace, PROJECT, self.game, FINAL)["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    def test_the_helper_reaches_the_launch_check_and_no_picture(self):
        from dazedtl.api.contracts import methods

        reached = {
            name
            for name in methods.METHODS
            if "launch" in name
            and (name.startswith("translation_") or name in AGENT_METHODS)
        }
        self.assertEqual(reached, {"translation_launch_check"})
        # The user's answers and the copied task went with the row.
        self.assertEqual(
            {name for name in methods.METHODS if name.startswith("project_launch")},
            {"project_launch_picture"},
        )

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

    def test_a_stopped_look_is_no_status_counts_as_none_and_answers_no_ask(self):
        def stopped(step, why, closed=True):
            return launch_gate.stopped(self.workspace, PROJECT, step, why, closed)

        said = stopped(FINAL, "yielded")
        self.assertEqual(
            (said["step"], said["status"], said["stopped"]),
            (FINAL, "Not looked", "yielded"),
        )
        row = self.step(FINAL)
        self.assertEqual((row["status"], row["checked_at"]), ("Not looked", None))
        self.assertEqual(row["summary"], said["summary"])
        self.assertIn("other work started in DazedTL", row["summary"])
        self.assertIn("was closed first", row["summary"])
        self.assertIn("says nothing about the game", row["summary"])
        self.assertEqual(self.final(), "Not looked")
        # It is no look: the next ask starts one, which ends the note.
        self.ask(FINAL, titled("New Game"), ["New Game"])
        self.assertEqual(self.starts, 1)
        self.assertNotIn("stopped", self.step(FINAL)["summary"])
        # Stopped after a look that still stands, it changes nothing of it:
        # that look's record answers, and one more look may start.
        stopped(FINAL, "asked")
        row = self.step(FINAL)
        self.assertEqual(row["status"], "A window drew")
        self.assertIn("Game.exe showed a window.", row["summary"])
        self.assertIn("A later look was stopped before it saw anything", row["summary"])
        self.assertIn("a stop was asked for in DazedTL", row["summary"])
        self.assertEqual(self.ask(FINAL)["recorded"]["why"], "unchanged")
        self.ask(FINAL, again=True)
        self.assertEqual(self.starts, 2)
        self.assertEqual(self.ask(FINAL, again=True)["recorded"]["why"], "limit")
        # A look that could not look ends the note too, and keeps the status.
        stopped(FINAL, "yielded")
        self.check(FINAL, LOCKED)
        row = self.step(FINAL)
        self.assertEqual(row["status"], "A window drew")
        self.assertNotIn("stopped", row["summary"])
        # Stopped after the build changed, it is not the look the changed
        # files are measured from.
        stopped(FINAL, "yielded")
        self.patched.write_text('{"changed": true}', encoding="utf-8")
        row = self.step(FINAL)
        self.assertEqual(row["status"], "Not looked")
        self.assertTrue(
            row["summary"].startswith(launch_gate.CHANGED + " A later look")
        )
        # An early step whose only look was stopped shows as that, and a
        # worker that had to be ended does not say its game was closed.
        stopped(CANARY, "closed", closed=False)
        row = self.step(CANARY)
        self.assertEqual(row["status"], "Not looked")
        self.assertIn("anything: DazedTL closed.", row["summary"])
        self.assertIn("may still be open", row["summary"])
        # A check for no step leaves none.
        self.assertNotIn("step", stopped(None, "asked"))
        self.assertEqual([row["step"] for row in self.view()["steps"]], [CANARY, FINAL])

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
