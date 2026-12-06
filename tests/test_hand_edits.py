"""Editing a Guided game's lines by hand (translation/hand_edits): what a
save writes and refuses, and the rule that keeps an edit through every later
write of its line."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from dazedtl.storage import write_json
from dazedtl.translation import hand_edits
from dazedtl.translation.files import digest, read_json
from dazedtl.translation.guided_lines import GuidedLines, LineReader
from desktop.backend.workflow import stored

from tests.engine import replaced_modules
from tests.test_translation_files import (
    ORIGINAL,
    PAIR,
    TRANSLATED,
    _command,
    _Guided,
    _Inputs,
    _map,
)

NAME = "Map001.json"
HEAD = NAME + "#/events/1/pages/0/list"
MESSAGE, SPEAKER, LEFT = f"{HEAD}/0", f"{HEAD}/0/parameters/4", f"{HEAD}/9"
YES = f"{HEAD}/3/parameters/0/0"
RECORD = ".dazedtl/guided/hand-edits.json"


class _Editing(_Guided):
    """A Guided project whose lines can be edited, with the operation a
    save starts kept instead of run."""

    def __init__(self, game, folder, original):
        super().__init__(game, folder, original)
        self.native.update(
            {
                "data": str(game / "data"),
                "engine": "MVMZ",
                "widths": {
                    "width": 50,
                    "faceWidth": 40,
                    "listWidth": 50,
                    "noteWidth": 50,
                },
            }
        )
        self.started = []
        self.changed = []
        self.backend.operations = SimpleNamespace(
            start=lambda plan: self.started.append(plan) or {"id": "operation"}
        )
        self.backend.guided_guard = lambda _native, _folder: {}
        self.translation = SimpleNamespace(ready=lambda _project: None)

    def idle(self, isolated_workers=False):
        self.idled += 1

    def checkout_waiting(self, _project_id):
        return ""

    def changed_sources(self, _native, files=None):
        return self.changed


class HandEditTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game, self.folder = self.root / "game", self.root / "work"
        actions = ModuleType("desktop.backend.workflow_actions")
        actions.validate_plan = lambda _: None
        actions.action_guard = lambda *_: {}
        modules = replaced_modules({"desktop.backend.workflow_actions": actions})
        modules.__enter__()
        self.addCleanup(modules.__exit__, None, None, None)
        # Why each row was left, by its ID, as its file's last run says.
        self.reasons = {}
        reasons = patch.object(
            GuidedLines,
            "reasons",
            lambda lines, name: [
                self.reasons.get(row["id"]) for row in lines.rows(name)
            ],
        )
        reasons.start()
        self.addCleanup(reasons.stop)

    def project(self, document=TRANSLATED, original=ORIGINAL, applied=True):
        """A game whose map was translated to *document*, and applied."""
        from dazedtl.compatibility.text import engine_json

        # Written as the engine writes a file, as a run's output is.
        for path, value in (
            (self.game / "data" / NAME, original),
            (self.folder / "translated" / NAME, document),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(engine_json(value, newline=True))
        self.guided = _Editing(self.game, self.folder, original)
        self.guided.working.prepare([NAME])
        # The workspace's record, as the app saves one: without its game.
        write_json(self.folder / "project.json", stored(self.guided.native))
        reader = patch.object(
            LineReader,
            "of_plan",
            classmethod(
                lambda _cls, plan: LineReader(
                    plan["project"],
                    _Inputs(self.folder, Path(plan["project"]["source"]), original),
                    {NAME: "dialogue"},
                )
            ),
        )
        reader.start()
        self.addCleanup(reader.stop)
        if applied:
            self.run_action("export_selected", {"files": [NAME]})
        return self.guided

    def plan(self, action, options):
        return {
            "project_id": "game",
            "project": deepcopy(self.guided.native),
            "folder": str(self.folder),
            "action": action,
            "label": action,
            "options": options,
            "guard": {},
        }

    def run_action(self, action, options):
        from dazedtl.compatibility.text import prepare_publication, run_publication

        plan = self.plan(action, options)
        prepare_publication(plan)
        return run_publication(plan, lambda _: None)

    def lines(self):
        return GuidedLines(self.guided, "game", PAIR, True)

    def edit(self, identity, texts=None, remove=False):
        """Saves *texts*, by part ID, as the line *identity*'s editor would;
        the refusal, or the worker's result."""
        lines = self.lines()
        view = hand_edits.view(lines, NAME, identity)
        parts = [
            {**part, "text": (texts or {}).get(part["id"], part["text"])}
            for part in view["parts"]
        ]
        started = hand_edits.start(
            self.guided, lines, "game", NAME, identity, parts, remove
        )
        if started["operation"] is None:
            return started
        return hand_edits.save(self.guided.started.pop(), lambda _: None)

    def commands(self, where="game"):
        path = (
            self.game / "data" / NAME
            if where == "game"
            else self.folder / "translated" / NAME
        )
        return read_json(path)["events"][1]["pages"][0]["list"]

    def texts(self, where="game"):
        return [
            command["parameters"][0]
            for command in self.commands(where)
            if command["code"] == 401
        ]

    def record(self):
        path = self.game / RECORD
        return read_json(path)["edits"] if path.is_file() else {}

    def test_a_saved_edit_is_in_the_game_as_typed_and_refusals_write_nothing(self):
        self.project()
        before = (self.game / "data" / NAME).read_bytes()
        # An editor opened and saved unchanged writes nothing.
        self.assertEqual(self.edit(MESSAGE)["operation"], None)
        self.assertEqual(self.guided.started, [])
        result = self.edit(MESSAGE, {MESSAGE: "Hello there.\r\nHow have you been?\n"})
        self.assertTrue(result["saved"])
        for where in ("game", "working"):
            # The file keeps the message in the one command it had.
            self.assertEqual(
                self.texts(where), ["Hello there.\nHow have\nyou been?", "さようなら。"]
            )
        self.assertEqual(self.commands()[1]["_original"], "こんにちは。\n元気？")
        entry = self.record()[MESSAGE]
        self.assertEqual(
            (entry["source"], entry["text"], entry["prior"]),
            (
                "こんにちは。\n元気？",
                "Hello there.\nHow have\nyou been?",
                "Hello.\nHow are you?",
            ),
        )
        self.assertNotEqual((self.game / "data" / NAME).read_bytes(), before)
        after = (self.game / "data" / NAME).read_bytes()
        for text, problem in (
            ("", "empty"),
            ("こんにちは。\n元気？", "."),
        ):
            with self.subTest(text):
                refused = self.edit(MESSAGE, {MESSAGE: text})
                self.assertIn(problem, refused["problem"])
        self.assertEqual((self.game / "data" / NAME).read_bytes(), after)
        self.assertEqual(self.guided.started, [])

    def test_an_edit_keeps_codes_conditions_and_the_rest_of_its_line(self):
        original = _map(
            [
                _command(101, "", 0, 0, 2, "リリ"),
                _command(401, "\\C[2]リリ\\C[0]は元気。"),
                _command(102, ["はい if(v[1]>0)", "いいえ"], 1, 0, 2, 0),
                _command(402, 0, "はい if(v[1]>0)"),
                _command(0, indent=1),
                _command(402, 1, "いいえ"),
                _command(0, indent=1),
                _command(404),
                _command(0),
            ]
        )
        translated = deepcopy(original)
        rows = translated["events"][1]["pages"][0]["list"]
        rows[0]["parameters"][4], rows[0]["_original"] = "Lili", "リリ"
        rows[1]["parameters"][0] = "\\C[2]Lili\\C[0] is well."
        rows[1]["_original"] = "\\C[2]リリ\\C[0]は元気。"
        rows[2]["parameters"][0] = ["Yes if(v[1]>0)", "No"]
        rows[2]["_original"] = ["はい if(v[1]>0)", "いいえ"]
        rows[3]["parameters"][1], rows[5]["parameters"][1] = "Yes if(v[1]>0)", "No"
        self.project(translated, original)
        choice = f"{HEAD}/2/parameters/0/0"
        before = (self.game / "data" / NAME).read_bytes()
        view = hand_edits.view(self.lines(), NAME, MESSAGE)
        self.assertEqual(
            [(part["name"], part["codes"], part["breaks"]) for part in view["parts"]],
            [(True, [], False), (False, ["\\C[0]", "\\C[2]"], True)],
        )
        # A code the game reads can't be dropped, changed or added.
        refused = self.edit(MESSAGE, {MESSAGE: "\\C[2]Lili is well."})
        self.assertIn("must keep the codes", refused["problem"])
        self.assertEqual((refused["missing"], refused["part"]), (["\\C[0]"], MESSAGE))
        self.assertIn(
            "doesn't have: \\V[1]",
            self.edit(MESSAGE, {MESSAGE: "\\C[2]Lili\\C[0] is \\V[1]."})["problem"],
        )
        # A choice's editor holds its label alone: the condition a choice
        # plugin reads stays where it is, and the label can't hold another.
        view = hand_edits.view(self.lines(), NAME, choice)["parts"][0]
        self.assertEqual(
            (view["text"], view["before"], view["after"]), ("Yes", "", " if(v[1]>0)")
        )
        self.assertIn(
            "condition", self.edit(choice, {choice: "Yeah en(s[2])"})["problem"]
        )
        self.assertIn("line break", self.edit(choice, {choice: "Ye\nah"})["problem"])
        self.assertIn("line break", self.edit(MESSAGE, {SPEAKER: "Li\nli"})["problem"])
        self.assertEqual((self.game / "data" / NAME).read_bytes(), before)
        self.assertEqual(self.record(), {})
        # A code may move, and each text changes alone.
        self.assertTrue(
            self.edit(MESSAGE, {MESSAGE: "Lili is \\C[2]well\\C[0]."})["saved"]
        )
        self.assertTrue(self.edit(choice, {choice: "Yeah"})["saved"])
        self.assertTrue(self.edit(MESSAGE, {SPEAKER: "Lily"})["saved"])
        wanted = deepcopy(rows)
        wanted[0]["parameters"][4] = "Lily"
        wanted[1]["parameters"][0] = "Lili is \\C[2]well\\C[0]."
        wanted[1]["_rows"] = 1
        # The game reads a choice from its list: the branch's label under
        # it is the editor's, and stays.
        wanted[2]["parameters"][0][0] = "Yeah if(v[1]>0)"
        self.assertEqual(self.commands(), wanted)
        self.assertEqual(self.commands("working"), wanted)

    def test_a_row_too_wide_is_wrapped_and_the_rows_before_it_stay(self):
        from util.hand_edits import lay
        from util.rpgmaker_rewrap import Box

        box = Box(20, 4, False, "message", "width", "English")
        cases = [
            # Rows that fit stay as typed, however short.
            ("Hi.\nHow are\nyou?", "Hi.\nHow are\nyou?"),
            # The first row too wide is wrapped with what follows it.
            (
                "Hi.\nThis row is much too wide for it.\nBye.",
                "Hi.\nThis row is much too\nwide for it. Bye.",
            ),
        ]
        for text, wanted in cases:
            with self.subTest(text):
                laid = lay(text, box, "こんにちは")
                self.assertEqual(laid, wanted)
                self.assertEqual(laid.split(), text.split())
        # Text DazedTL lays out in no window is written as typed.
        self.assertEqual(lay("a\nb", None, "あ"), "a\nb")
        self.assertEqual(
            hand_edits.typed("a\r\nb\rc\u2028d\u2029e\n\n"), "a\nb\nc\nd\ne"
        )

    def test_an_edit_holds_through_every_later_write_of_its_line(self):
        from dazedtl.compatibility.text import engine_json, run_fit

        self.project()
        self.edit(MESSAGE, {MESSAGE: "Hey.\nHow are you?"})
        edited = (self.folder / "translated" / NAME).read_bytes()
        # A run that answers later, for the text it was sent before the edit:
        # its collected output keeps the edit and takes the rest.
        answered = deepcopy(TRANSLATED)
        rows = answered["events"][1]["pages"][0]["list"]
        rows[1]["parameters"][0] = "Good day.\nAre you well?"
        rows[9]["parameters"][0], rows[9]["_original"] = "Goodbye.", "さようなら。"
        output = engine_json(answered, newline=edited.endswith(b"\n"))
        held = hand_edits.collected(self.guided.native, self.folder, NAME, output)
        self.assertEqual(
            [
                command["parameters"][0]
                for command in read_json_bytes(held)["events"][1]["pages"][0]["list"]
                if command["code"] == 401
            ],
            ["Hey.\nHow are you?", "Goodbye."],
        )
        # The run that saved the output still knows the copy as its own.
        self.assertIn(digest(output), hand_edits.under(self.folder)(NAME, digest(held)))
        self.assertEqual(hand_edits.under(self.folder)(NAME, "other"), {"other"})
        # Apply, and Reapply of an output saved before the edit, write it.
        (self.folder / "translated" / NAME).write_bytes(output)
        self.run_action("export_selected", {"files": [NAME]})
        self.assertEqual(self.texts(), ["Hey.\nHow are you?", "Goodbye."])
        # Text QA's apply leaves out the finding that corrects a line the
        # user edited, by its place in the game's copy, and not another's.
        plan = self.plan("qa_apply", {})

        def correction(finding, place):
            return {
                "finding_id": finding,
                "file": NAME,
                "live_pointers": [f"/events/1/pages/0/list/{place}/parameters/0"],
            }

        self.assertEqual(
            hand_edits.kept_from(
                plan,
                [correction("mine", 1), correction("other", 9)],
                self.folder / "inventory.json",
            ),
            {"mine": "Hey.\nHow are you?"},
        )
        # New Line widths rewrap the edit like any line, and keep its words.
        self.edit(MESSAGE, {MESSAGE: "Hey there, how are you doing on this fine day?"})
        self.guided.native["widths"] = {**self.guided.native["widths"], "width": 24}
        write_json(self.folder / "project.json", stored(self.guided.native))
        run_fit(
            self.plan("fit_text", {"areas": ["width"], "files": [NAME]}),
            lambda _: None,
        )
        fitted = self.texts()[0]
        self.assertIn("\n", fitted)
        self.assertEqual(
            " ".join(fitted.split()), "Hey there, how are you doing on this fine day?"
        )
        self.assertEqual(self.lines().rows(NAME)[0]["edited"], True)

    def test_an_edit_that_keeps_source_text_is_finished(self):
        self.project()
        self.assertTrue(self.edit(LEFT, {LEFT: "Goodbye (さようなら)."})["saved"])
        self.assertEqual(self.texts()[1], "Goodbye (さようなら).")
        row = next(row for row in self.lines().rows(NAME) if row["id"] == LEFT)
        self.assertEqual((row["translated"], row["edited"]), (True, True))
        # Without its record the same text is left, as before.
        (self.game / RECORD).unlink()
        row = next(row for row in self.lines().rows(NAME) if row["id"] == LEFT)
        self.assertEqual((row["translated"], row["edited"]), (False, False))

    def test_a_record_it_cannot_read_is_never_written_over(self):
        # A damaged record, or one a newer DazedTL saved, read as no edits,
        # and the next save replaced it with only its own edit.
        self.project()
        self.assertTrue(self.edit(MESSAGE, {MESSAGE: "Hey."})["saved"])
        path, game = self.game / RECORD, self.game / "data" / NAME
        written = game.read_bytes()
        for saved in (b'{"version": 1, "edits": {', b'{"version": 2, "edits": {}}\n'):
            with self.subTest(saved):
                path.write_bytes(saved)
                refused = self.edit(MESSAGE, {MESSAGE: "Hi!"})
                self.assertIn("newer DazedTL", refused["problem"])
                with self.assertRaisesRegex(ValueError, "newer DazedTL"):
                    hand_edits._record().write(self.game, {})
                self.assertEqual(
                    (path.read_bytes(), game.read_bytes()), (saved, written)
                )
        self.assertEqual(self.guided.started, [])

    def test_a_second_edit_and_taking_the_edit_back_replace_the_first(self):
        self.project()
        working = self.folder / "translated" / NAME
        copies = [digest(working.read_bytes())]
        self.edit(MESSAGE, {MESSAGE: "Hey."})
        copies.append(digest(working.read_bytes()))
        self.edit(MESSAGE, {MESSAGE: "Hi!\nAll well?"})
        # The twice-edited copy is still that of a run that started from
        # either copy under it, such as a run of another task that held it.
        copies.append(digest(working.read_bytes()))
        self.assertEqual(hand_edits.under(self.folder)(NAME, copies[2]), set(copies))
        self.assertEqual(self.texts()[0], "Hi!\nAll well?")
        self.assertEqual(
            (self.record()[MESSAGE]["text"], self.record()[MESSAGE]["prior"]),
            ("Hi!\nAll well?", "Hello.\nHow are you?"),
        )
        self.assertTrue(hand_edits.view(self.lines(), NAME, MESSAGE)["edited"])
        # Taking it back puts the line back as it was before the first.
        self.assertTrue(self.edit(MESSAGE, remove=True)["saved"])
        self.assertEqual(self.record(), {})
        for where in ("game", "working"):
            self.assertEqual(self.texts(where)[0], "Hello.\nHow are you?")
        self.assertIn("changed since", self.edit(MESSAGE, remove=True)["problem"])

    def test_an_edit_waits_only_for_a_request_that_holds_its_line(self):
        from dazedtl.translation import left_reason

        self.project()
        self.reasons[LEFT] = left_reason.Reason(left_reason.WORKING)
        refused = self.edit(LEFT, {LEFT: "Goodbye."})
        self.assertIn("with the provider", refused["problem"])
        self.assertEqual(self.texts()[1], "さようなら。")
        self.assertTrue(self.edit(MESSAGE, {MESSAGE: "Hey."})["saved"])
        self.reasons[LEFT] = left_reason.Reason(left_reason.UNSURE)
        self.assertIn("with the provider", self.edit(LEFT, {LEFT: "Bye."})["problem"])
        # Any other reason a line was left is no request at the provider.
        self.reasons[LEFT] = left_reason.Reason(left_reason.STOPPED)
        self.assertTrue(self.edit(LEFT, {LEFT: "Goodbye."})["saved"])
        # A file the game changed since its working copy is reloaded first.
        self.guided.changed = [NAME]
        self.assertIn("Reload it", self.edit(MESSAGE, {MESSAGE: "Yo."})["problem"])

    def test_undoing_a_save_takes_the_edit_back_everywhere(self):
        from dazedtl.translation import publication

        self.project()
        game, working = self.game / "data" / NAME, self.folder / "translated" / NAME
        before = game.read_bytes(), working.read_bytes()
        self.edit(MESSAGE, {MESSAGE: "Hey."})
        after = game.read_bytes(), working.read_bytes()
        saved = publication.history(self.folder)[0]
        self.assertEqual(saved["kind"], hand_edits.ACTION)
        # The checkpoint's restore puts the game's file back, and its record
        # takes the edit out of the working copy and the record too.
        game.write_bytes(before[0])
        publication._restored(self.folder, str(self.game), saved, "restore")
        self.assertEqual(working.read_bytes(), before[1])
        self.assertEqual(self.record(), {})
        # Undoing that restore brings the edit back.
        restore = publication.history(self.folder)[0]
        game.write_bytes(after[0])
        publication._restored(self.folder, str(self.game), restore, "again")
        self.assertEqual(working.read_bytes(), after[1])
        self.assertEqual(self.record()[MESSAGE]["text"], "Hey.")

    def test_a_line_whose_source_changed_drops_its_edit_and_says_so(self):
        self.project()
        self.edit(MESSAGE, {MESSAGE: "Hey."})
        self.edit(LEFT, {LEFT: "Bye."})
        # A game update moved the lines down and reworded the first.
        updated = deepcopy(ORIGINAL)
        rows = updated["events"][1]["pages"][0]["list"]
        rows[1]["parameters"][0] = "おはよう。"
        rows[:0] = [_command(101, "", 0, 0, 2, ""), _command(401, "新しい行。")]
        merged = deepcopy(updated)
        merged["events"][1]["pages"][0]["list"][-2] = _command(
            401, "Bye.", _original="さようなら。"
        )
        write_json(self.game / "data" / NAME, merged)
        write_json(self.folder / "files" / NAME, updated)
        write_json(self.folder / "translated" / NAME, merged)
        self.guided.working.original = updated
        rows = {row["id"]: row for row in self.lines().rows(NAME)}
        moved, reworded = f"{HEAD}/11", f"{HEAD}/2"
        self.assertEqual(
            (rows[moved]["edited"], rows[moved]["translation"]), (True, "Bye.")
        )
        self.assertEqual(
            (rows[reworded]["edited"], rows[reworded].get("dropped")), (False, None)
        )
        # The dropped edit is said on the line it was made on, while that
        # line is still there to say it.
        self.assertEqual(rows[MESSAGE]["dropped"], "Hey.")


class CodeTextTests(unittest.TestCase):
    """A code line's hand edit (util/code_text) changes only its words, or
    is refused with why and writes nothing."""

    def test_an_edit_keeps_the_command_reading_the_same_or_is_refused(self):
        import json

        from util import code_text

        def command(code, *parameters):
            return {"code": code, "indent": 0, "parameters": list(parameters)}

        page = [
            command(355, "Notice.show('Chest');"),
            command(356, "Popup add text:Bond_up+3 count:60"),
            command(
                357, "Pop", "show", "", {"text": "Chest", "rows": '["Chest","Key"]'}
            ),
            command(122, 1, 1, 0, 4, '"Chest"'),
            command(355, "Notice.show(`Chest`);"),
            command(401, "Chest"),
            command(108, "Name Bond up"),
            command(356, "Popup add text:共鳴度+3"),
        ]
        # Each edit is written as the value given, or refused with a reason
        # holding the words given.
        written, refused = "written", "refused"
        cases = {
            "/0/parameters/0": (
                "Chest",
                [
                    ("It's here", refused, "ends at a '"),
                    ("It\\'s here", written, "Notice.show('It\\'s here');"),
                    ("Chest\\", refused, "backslash"),
                    ("Chest\nKey", refused, "one row"),
                    (
                        'A "big", [old] chest',
                        written,
                        "Notice.show('A \"big\", [old] chest');",
                    ),
                ],
            ),
            "/1/parameters/0": (
                "Bond up",
                [
                    ("Bond, up", refused, "\u201c,\u201d"),
                    ("Bond [up]", refused, "\u201c[\u201d \u201c]\u201d"),
                    ("Bond's", refused, "\u201c'\u201d"),
                    ("Bond\\up", refused, "\u201c\\\u201d"),
                    ("Bond\nup", refused, "one row"),
                    # Its words stay joined as the command joins them.
                    ("Bond up more", written, "Popup add text:Bond_up_more+3 count:60"),
                ],
            ),
            # Words that show no joiner are joined as a translation's are.
            "/7/parameters/0": (
                "共鳴度",
                [
                    ("Bond up", written, "Popup add text:Bond_up+3"),
                    ("Bond: up", refused, "\u201c:\u201d"),
                ],
            ),
            "/6/parameters/0": (
                "Bond up",
                [
                    ("Bond up more", refused, "one space"),
                    ("Bond more", written, "Name Bond more"),
                ],
            ),
            # A whole argument is written as typed: the game keeps each apart.
            "/2/parameters/3/text": (
                "Chest",
                [
                    ('A "big", [old] chest\\', written, 'A "big", [old] chest\\'),
                    ("Chest\nKey", refused, "one row"),
                ],
            ),
            "/2/parameters/3/rows": (
                "Chest",
                [
                    ('A "big" chest', refused, 'ends at a "'),
                    ("Chest\\", refused, "backslash"),
                    ("Big, [old] chest", written, '["Big, [old] chest","Key"]'),
                ],
            ),
            "/3/parameters/4": (
                "Chest",
                [
                    ('A "big" chest', refused, 'ends at a "'),
                    ("Chest\\", refused, "backslash"),
                    ("Chest\nKey", refused, "one row"),
                    ("Big, [old] 'chest'", written, "\"Big, [old] 'chest'\""),
                ],
            ),
            "/4/parameters/0": (
                "Chest",
                [
                    ("Chest ${gold}", refused, "template"),
                    ("Big 'chest'", written, "Notice.show(`Big 'chest'`);"),
                ],
            ),
            # Text the game shows is written as typed, a row break and all.
            "/5/parameters/0": ("Chest", [("It's\n[here]", written, "It's\n[here]")]),
        }
        for pointer, (source, edits) in cases.items():
            how = code_text.kind(page, pointer)
            value = page
            for part in pointer[1:].split("/"):
                value = value[int(part)] if isinstance(value, list) else value[part]
            found = code_text.span(value, ["Tested", source], how)
            assert found is not None
            start, end, joiner = found
            for text, outcome, wanted in edits:
                with self.subTest(pointer=pointer, text=text):
                    if outcome == refused:
                        with self.assertRaises(code_text.Refused) as caught:
                            code_text.written(value, start, end, text, how, joiner)
                        message = str(caught.exception)
                        self.assertTrue(message.startswith("Not saved."), message)
                        self.assertIn(wanted, message)
                        continue
                    new = code_text.written(value, start, end, text, how, joiner)
                    self.assertEqual(new, wanted)
                    # Only the text changed around its span.
                    self.assertEqual(
                        (new[:start], new[len(new) - (len(value) - end) :]),
                        (value[:start], value[end:]),
                    )
                    # A JSON value still reads as the same shape.
                    try:
                        before = json.loads(value)
                    except ValueError:
                        continue
                    after = json.loads(new)
                    self.assertEqual(type(after), type(before))
                    if isinstance(before, list):
                        self.assertEqual(after[1:], before[1:])
        self.assertEqual(
            [code_text.kind(page, f"/{at}/parameters/0") for at in (0, 1, 5, 6)],
            [code_text.SCRIPT, code_text.WORDS, code_text.PLAIN, code_text.WORDS],
        )
        self.assertEqual(code_text.kind(page, "/3/parameters/4"), code_text.SCRIPT)
        # A 401 its extractor marked code is read as an argument.
        self.assertEqual(
            code_text.kind(page, "/5/parameters/0", True), code_text.ARGUMENT
        )


class UnlocatedEditTests(unittest.TestCase):
    """An Assistant-led edit saved where no unit placed it, which its
    assistant's injection wrote into the game (unit_edits `kept_findings`)."""

    def test_text_qa_leaves_out_a_correction_of_a_line_that_holds_it(self):
        from util import hand_edits as record
        from util.rpgmaker_qa_manifest import build_manifest

        def command(code, parameters, original):
            return {
                "code": code,
                "indent": 0,
                "parameters": parameters,
                "_original": original,
            }

        # Each command as the injection writes it, its source beside it
        # (util/len_originals); the edits' sources are their units', a row
        # of a message, or a code line's words alone.
        commands = [
            {"code": 101, "indent": 0, "parameters": ["", 0, 0, 2, ""]},
            command(401, ["Mika! Welcome."], "おお、ミカよ。\n杖が眠っている。"),
            {"code": 401, "indent": 0, "parameters": ["A wand sleeps."]},
            command(
                356,
                ["CommonPopup add text:Resonance+3 count:60"],
                "CommonPopup add text:共鳴度+3 count:60",
            ),
            command(
                108, ["text_indicator : Map_edge"], "text_indicator : 世界地図の端"
            ),
            command(355, ["Notice.show('A chest');"], "Notice.show('宝箱を見つけた');"),
            command(
                357,
                [
                    "TorigoyaMZ_NotifyMessage",
                    "notify",
                    "Notify",
                    {"message": "Gold +5: Opened a chest"},
                ],
                {"parameters": {"3": {"message": "Gold +5: 宝箱を開けた"}}},
            ),
            command(122, [4, 4, 0, 4, '"The old shrine"'], "森の奥の祠"),
            command(356, ["D_TEXT Now 24"], "D_TEXT 現在の時刻 24"),
            # Commands whose rows hold the edited words twice, their source
            # on their first row.
            command(
                355,
                ["Notice.show('Gem');"],
                "Notice.show('宝石');\nNotice.show('宝石');",
            ),
            {"code": 655, "indent": 0, "parameters": ["Notice.show('Jewel');"]},
            command(108, ["text_indicator : Altar"], "text_indicator : 祭壇\n祭壇"),
            {"code": 408, "indent": 0, "parameters": ["Shrine"]},
            {"code": 0, "indent": 0, "parameters": []},
        ]
        edits = {
            "おお、ミカよ。": "Mika! Welcome.",
            "共鳴度": "Resonance",
            "世界地図の端": "Map edge",
            "宝箱を見つけた": "A chest",
            "宝箱を開けた": "Opened a chest",
            "森の奥の祠": "The old shrine",
            "宝石": "Jewel",
            "祭壇": "Altar",
        }
        with TemporaryDirectory() as folder:
            game = Path(folder)
            write_json(
                game / "data" / NAME,
                {"events": [None, {"id": 1, "pages": [{"list": commands}]}]},
            )
            record.write(
                game,
                {
                    f"Map001#{number}": {
                        "file": "Map001",
                        "source": source,
                        "text": text,
                    }
                    for number, (source, text) in enumerate(edits.items())
                },
                "len",
            )
            records = build_manifest(game / "data", "release")["records"]
            write_json(game / "inventory.json", {"records": records})
            operations = [
                {
                    "finding_id": line["live"],
                    "identity": line["identity"],
                    "file": line["file"],
                    "live_pointers": line["live_pointers"],
                    "expected": line["live"],
                }
                for line in records
            ]
            plan = {"project": {"source": str(game), "data": str(game / "data")}}
            self.assertEqual(
                hand_edits.kept_from(plan, operations, game / "inventory.json"),
                {
                    "Mika! Welcome.\nA wand sleeps.": "Mika! Welcome.",
                    "CommonPopup add text:Resonance+3 count:60": "Resonance",
                    "text_indicator : Map_edge": "Map edge",
                    "Notice.show('A chest');": "A chest",
                    "Gold +5: Opened a chest": "Opened a chest",
                    "The old shrine": "The old shrine",
                    "Notice.show('Gem');\nNotice.show('Jewel');": "Jewel",
                    "text_indicator : Altar\nShrine": "Altar",
                },
            )

    def test_text_qa_leaves_out_corrections_wherever_the_game_holds_an_edit(self):
        """Each shape of line the leave-out once missed or over-matched
        (DazedTL-notes/qa-leave-out-study.md, cases A to I): a correction
        is left out when it writes where the game holds an edit, and only
        then."""
        from dazedtl.translation import unit_edits
        from util import hand_edits as record
        from util.rpgmaker_qa_manifest import build_manifest

        def command(code, parameters, original=None):
            line = {"code": code, "indent": 0, "parameters": parameters}
            return line if original is None else {**line, "_original": original}

        head = "/events/1/pages/0/list"
        commands = [
            # A: a Show Text whose name was edited; its header's correction
            # names the command's parameters.
            command(101, ["", 0, 0, 2, "Mika"], "ミカ"),
            command(401, ["Hello."], "こんにちは。"),
            # B: code the injector escaped the edit's quotes in.
            command(355, ["Notice.show('It\\'s a chest');"], "Notice.show('宝箱だ');"),
            command(
                357,
                ["P", "notify", "Notify", {"message": 'Say \\"hi\\"'}],
                {"parameters": {"3": {"message": 'Say \\"やあ\\"'}}},
            ),
            # C: an edit of a part of a row.
            command(401, ['Yu: "Mika! Welcome."'], "ユウ「おお、ミカよ。」"),
            # D: one unit over a name and its speech, which QA reads as two.
            command(101, ["", 0, 0, 2, "Rin"], "リン"),
            command(401, ["Goodbye."], "さようなら。"),
            # E: located code whose value holds the edit's words twice.
            command(
                355,
                ["Notice.show('Jewel'); Notice.log('Jewel');"],
                "Notice.show('宝石'); Notice.log('宝石');",
            ),
            # G: a located text variable the fitter wrapped with an escape.
            command(122, [4, 4, 0, 4, '"The old\\nshrine"'], "森の奥の祠"),
            # F: a row holding a skill's name, not the skill's own line.
            command(401, ["Cast Fire!"], "ファイアを唱えた！"),
            command(
                355,
                ["Notice.show('Cast Fire!');"],
                "Notice.show('ファイアを唱えた！');",
            ),
            # I: a line whose source changed since it was edited, as a game
            # update changes it.
            command(401, ["Farewell."], "さよなら。"),
            # An item's name in a script, which other maps' rows mention.
            command(355, ["Notice.show('Herb');"], "Notice.show('薬草');"),
            command(0, []),
        ]
        mentions = [
            command(401, ["Got a Herb!"], "薬草を手に入れた！"),
            command(401, ["A Herb heals you."], "薬草で回復する。"),
            command(401, ["Drink a Potion."], "ポーションを飲む。"),
            command(0, []),
        ]
        located = f"data/{NAME}"
        edits = {
            "A": {"source": "ミカ", "text": "Mika"},
            "B1": {"source": "宝箱だ", "text": "It's a chest"},
            "B2": {"source": "やあ", "text": '"hi"'},
            "C": {"source": "おお、ミカよ。", "text": "Mika! Welcome."},
            "D": {"source": "リン\nさようなら。", "text": "Rin\nGoodbye."},
            "E": {
                "source": "宝石",
                "text": "Jewel",
                "location": {"file": located, "pointers": [f"{head}/7/parameters/0"]},
                "code": True,
            },
            "G": {
                "source": "森の奥の祠",
                "text": "The old shrine",
                "location": {"file": located, "pointers": [f"{head}/8/parameters/4"]},
            },
            "F": {"file": "Skills", "source": "ファイア", "text": "Fire"},
            "I": {"source": "またね。", "text": "Farewell."},
            "herb": {"source": "薬草", "text": "Herb"},
            # A located edit whose line a game update changed: only its own
            # file is searched, not other maps that mention its words.
            "stale": {
                "source": "ポーション",
                "text": "Potion",
                "location": {"file": located, "pointers": [f"{head}/1/parameters/0"]},
            },
            "closed": {
                "source": "店は閉まっています。",
                "text": "The shop is closed, sorry!",
            },
            # Its script too, while an item's name reads the edit's words.
            "sign": {"source": "閉店！", "text": "Closed!"},
        }
        with TemporaryDirectory() as folder:
            game = Path(folder)
            write_json(
                game / "data" / NAME,
                {"events": [None, {"id": 1, "pages": [{"list": commands}]}]},
            )
            # A common event its unit's group names by the map it plays in.
            write_json(
                game / "data" / "CommonEvents.json",
                [
                    None,
                    {
                        "id": 1,
                        "list": [
                            command(
                                401,
                                ["The shop is closed, sorry!"],
                                "店は閉まっています。",
                            ),
                            command(
                                355,
                                ["Notice.show('Closed!');"],
                                "Notice.show('閉店！');",
                            ),
                            command(0, []),
                        ],
                    },
                ],
            )
            write_json(
                game / "data" / "Map002.json",
                {"events": [None, {"id": 1, "pages": [{"list": mentions}]}]},
            )
            records = build_manifest(game / "data", "release")["records"]
            skill = {
                "identity": "Skills.json#/1/name@x",
                "file": "Skills.json",
                "live_pointers": ["/1/name"],
                "source": "ファイア",
                "live": "Fire",
            }
            # An item whose name has the source of the script's edit, which
            # is not where the edit is.
            item = {
                "identity": "Items.json#/1/name@x",
                "file": "Items.json",
                "live_pointers": ["/1/name"],
                "source": "薬草",
                "live": "Herb",
            }
            sign = {
                **item,
                "identity": "Items.json#/2/name@x",
                "live_pointers": ["/2/name"],
                "source": "閉店！",
                "live": "Closed!",
            }
            write_json(
                game / "inventory.json", {"records": [*records, skill, item, sign]}
            )
            record.write(
                game,
                {key: {"file": "Map001", **edit} for key, edit in edits.items()},
                "len",
            )
            operations = [
                {"finding_id": line["live"], "expected": line["live"], **line}
                for line in [*records, skill, item, sign]
                if line["live"] != "Hello."
            ] + [
                {
                    "finding_id": "header",
                    "kind": "show-text",
                    "file": NAME,
                    "pointer": f"{head}/0/parameters",
                },
            ]
            plan = {"project": {"source": str(game), "data": str(game / "data")}}
            # H: the same with no assistant run; and the units' sources are
            # no test, as an extractor reading the edited game takes the
            # skill's words for its source (F).
            units = [
                {"id": identity, "source": edit["source"]}
                for identity, edit in edits.items()
            ]
            units[list(edits).index("F")]["source"] = "Fire"
            kept = {
                "header": "Mika",
                "Mika": "Mika",
                "Notice.show('It\\'s a chest');": "It's a chest",
                'Say \\"hi\\"': '"hi"',
                'Yu: "Mika! Welcome."': "Mika! Welcome.",
                "Rin": "Rin\nGoodbye.",
                "Goodbye.": "Rin\nGoodbye.",
                "Notice.show('Jewel'); Notice.log('Jewel');": "Jewel",
                "The old\\nshrine": "The old shrine",
                "Fire": "Fire",
                "Notice.show('Herb');": "Herb",
                "The shop is closed, sorry!": "The shop is closed, sorry!",
                "Notice.show('Closed!');": "Closed!",
                "Closed!": "Closed!",
            }
            linked = {**plan, "translation": {"workspace": folder, "project_id": "p"}}
            for found in [(units, {}), None]:
                with patch.object(unit_edits, "_assistant_units", return_value=found):
                    self.assertEqual(
                        hand_edits.kept_from(
                            linked, operations, game / "inventory.json"
                        ),
                        kept,
                    )


def read_json_bytes(data):
    import json

    return json.loads(data.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
