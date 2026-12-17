"""Lines handed to the user's coding assistant from Lines (translation/
line_tasks): which lines go, how long each waits, the requests the
assistant reads and how its translations are saved as the user's edits."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from dazedtl.storage import write_json
from dazedtl.translation import hand_edits, left_reason, line_tasks
from dazedtl.translation.assistant_tasks import AssistantTasks
from dazedtl.translation.exchange import Exchange
from dazedtl.translation.guided_lines import GuidedLines, LineReader
from dazedtl.translation.line_tasks import LineTasks
from desktop.backend.workflow import stored

from tests.engine import replaced_modules
from tests.test_hand_edits import _Editing
from tests.test_translation_files import (
    ORIGINAL,
    PAIR,
    TRANSLATED,
    _command,
    _Inputs,
    _map,
)

NAME = "Map001.json"
PROJECT = "0123456789abcdef0123456789abcdef"
# The fixture map with two more messages left untranslated after its last:
# one whose colour codes the game reads, and a plain one.
CODED = "\\C[2]またね。\\C[0]"
# A message naming an actor by its code, which a request shows as the name.
NAMED = "\\N[1]が来た。"
EXTRA = [
    _command(101, "", 0, 0, 2, ""),
    _command(401, CODED),
    _command(101, "", 0, 0, 2, ""),
    _command(401, "おやすみ。"),
    _command(101, "", 0, 0, 2, ""),
    _command(401, NAMED),
]
ORIGINAL_MAP = _map(
    ORIGINAL["events"][1]["pages"][0]["list"][:-1] + EXTRA + [_command(0)]
)
TRANSLATED_MAP = _map(
    TRANSLATED["events"][1]["pages"][0]["list"][:-1] + EXTRA + [_command(0)]
)


def _compiled(_tasks, _project_id, _root, raw):
    """Each batch of a source plan as a request, as the compiler gives it
    without the engine: its lines, speakers and the lines it quotes."""
    return [
        {
            "id": batch["id"],
            "sources": batch["sources"],
            "constraints": {},
            "context": {
                "system": "SYSTEM",
                "glossary": "",
                "preceding_japanese_source_context": batch.get("source_context", ""),
                "speakers": batch["speakers"],
                "line_kinds": batch["kinds"],
                "request_sha256": "x",
            },
        }
        for batch in raw["batches"]
    ]


def _texts(request):
    """A printed request's lines' texts by ID."""
    return {identity: line["text"] for identity, line in request["lines"].items()}


class LineTaskTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game, self.folder = self.root / "game", self.root / "work"
        self.workspace = self.root / "workspace"
        actions = ModuleType("desktop.backend.workflow_actions")
        actions.validate_plan = lambda _: None
        actions.action_guard = lambda *_: {}
        modules = replaced_modules({"desktop.backend.workflow_actions": actions})
        modules.__enter__()
        self.addCleanup(modules.__exit__, None, None, None)
        # Why each row was left, by its ID, as its file's last run says.
        self.reasons = {}
        for target, value in (
            (
                GuidedLines,
                lambda lines, name: [
                    self.reasons.get(row["id"]) for row in lines.rows(name)
                ],
            ),
        ):
            patcher = patch.object(target, "reasons", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(LineTasks, "_compiled", _compiled)
        patcher.start()
        self.addCleanup(patcher.stop)
        from dazedtl.compatibility.text import engine_json

        for path, value in (
            (self.game / "data" / NAME, ORIGINAL_MAP),
            (self.folder / "translated" / NAME, TRANSLATED_MAP),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(engine_json(value, newline=True))
        self.guided = _Editing(self.game, self.folder, ORIGINAL_MAP)
        self.guided.backend.operations.jobs = {}
        self.guided.working.prepare([NAME])
        write_json(self.folder / "project.json", stored(self.guided.native))
        reader = patch.object(
            LineReader,
            "of_plan",
            classmethod(
                lambda _cls, plan: LineReader(
                    plan["project"],
                    _Inputs(self.folder, Path(plan["project"]["source"]), ORIGINAL_MAP),
                    {NAME: "dialogue"},
                )
            ),
        )
        reader.start()
        self.addCleanup(reader.stop)
        self.publish("export_selected", {"files": [NAME]})
        self.tasks = AssistantTasks(self.workspace, lambda _project: str(self.game))
        self.line_tasks = self.instance()

    def instance(self):
        """The project's line tasks, as the app makes them each start."""
        test = self

        class _Exchange:
            translation = SimpleNamespace(workspace=self.workspace)
            guided = self.guided

            def _found(self, _project_id):
                return {}, test.game, PAIR, test.lines()

            _lines = _found
            edit_lines = Exchange.edit_lines

        return LineTasks(_Exchange(), self.tasks)

    def publish(self, action, options):
        from dazedtl.compatibility.text import prepare_publication, run_publication

        plan = {
            "project_id": "game",
            "project": deepcopy(self.guided.native),
            "folder": str(self.folder),
            "action": action,
            "label": action,
            "options": options,
            "guard": {},
        }
        prepare_publication(plan)
        return run_publication(plan, lambda _: None)

    def lines(self):
        return GuidedLines(self.guided, "game", PAIR, True)

    def rows(self):
        """The map's rows as Lines shows them, with the handed lines' words
        (line_tasks `overlay`) and whether each can be handed."""
        lines = self.lines()
        rows, reasons = line_tasks.overlay(
            self.workspace,
            PROJECT,
            "guided",
            NAME,
            lines.rows(NAME),
            lines.reasons(NAME),
        )
        return {
            row["source"]: {
                **row,
                "reason": reason and left_reason.sentence(reason),
                "handable": line_tasks.handable(row, reason),
            }
            for row, reason in zip(rows, reasons, strict=True)
        }

    def hand(self, *sources):
        rows = self.rows()
        return self.line_tasks.hand(
            PROJECT, [{"file": NAME, "line": rows[source]["id"]} for source in sources]
        )

    def saved(self, translations, worker="lines-1"):
        """Saves *translations* as the worker does, running the operation a
        save starts; the save's reply and the next one."""
        reply = self.line_tasks.ask(PROJECT, "save", worker, translations=translations)
        if reply["saving"]:
            plan = self.guided.started.pop()
            hand_edits.save(plan, lambda _: None)
            self.guided.backend.operations.jobs["operation"] = {"status": "complete"}
        return reply, self.line_tasks.ask(PROJECT, "next", worker)

    def test_a_handed_line_waits_until_its_assistant_saves_it_in_the_game(self):
        handed = self.hand("さようなら。")
        self.assertEqual(handed["handed"], 1)
        self.assertTrue(
            handed["text"].startswith(
                "This is one user-requested DazedTL task, Lines for your assistant"
            )
        )
        row = self.rows()["さようなら。"]
        self.assertEqual(row["reason"], "Waiting for your assistant.")
        self.assertFalse(row["handable"])
        self.assertEqual(
            line_tasks.current(self.workspace, PROJECT, self.lines()),
            {"lines": 1, "saved": 0, "files": [NAME]},
        )
        reply = self.line_tasks.ask(PROJECT, "next", "lines-1")
        self.assertEqual(set(reply["guidance"]), {"system", "lines_note"})
        [request] = reply["requests"]
        identity = next(iter(request["lines"]))
        self.assertEqual(_texts(request), {identity: "さようなら。"})
        # The lines before it in its page, with the English they have now.
        self.assertIn(
            "こんにちは。", request["context"]["preceding_japanese_source_context"]
        )
        self.assertIn("Hello.\nHow are you?", request["delivered"])
        saved, following = self.saved({identity: "Goodbye."})
        self.assertEqual(saved["refused"], [])
        self.assertEqual(following["last_save"], f"Saved 1 line of {NAME}.")
        self.assertEqual(following["left"], 0)
        row = self.rows()["さようなら。"]
        self.assertEqual((row["translation"], row["edited"]), ("Goodbye.", True))
        self.assertIsNone(line_tasks.current(self.workspace, PROJECT, self.lines()))
        [record] = self.tasks.view(PROJECT)
        self.assertFalse(record["unfinished"])

    def test_a_reply_that_drops_a_code_is_refused_and_its_line_keeps_waiting(self):
        self.hand(CODED, "おやすみ。")
        reply = self.line_tasks.ask(PROJECT, "next", "lines-1")
        ids = {
            text: identity
            for request in reply["requests"]
            for identity, text in _texts(request).items()
        }
        saved, following = self.saved(
            {ids[CODED]: "See you.", ids["おやすみ。"]: "Good night."}
        )
        [refused] = saved["refused"]
        self.assertEqual(refused["id"], ids[CODED])
        self.assertIn("\\C[2]", refused["problem"])
        self.assertEqual(self.rows()["おやすみ。"]["translation"], "Good night.")
        self.assertEqual(self.rows()[CODED]["reason"], "Waiting for your assistant.")
        self.assertEqual(
            [next(iter(_texts(request).values())) for request in following["requests"]],
            [CODED],
        )
        self.saved({ids[CODED]: "\\C[2]See you.\\C[0]"})
        self.assertEqual(self.rows()[CODED]["translation"], "\\C[2]See you.\\C[0]")

    def test_a_name_a_request_showed_for_a_code_is_saved_as_the_code(self):
        def shown(tasks, project_id, root, raw):
            requests = _compiled(tasks, project_id, root, raw)
            for request in requests:
                for identity, text in request["sources"].items():
                    if "\\N[1]" in text:
                        request["context"]["actor_names"] = {
                            identity: {
                                "text": text.replace("\\N[1]", "Harold"),
                                "codes": {"Harold": "\\N[1]"},
                            }
                        }
            return requests

        with patch.object(LineTasks, "_compiled", shown):
            self.hand(NAMED)
            [request] = self.line_tasks.ask(PROJECT, "next", "lines-1")["requests"]
            [(identity, text)] = _texts(request).items()
            self.assertEqual(text, "Haroldが来た。")
            saved, _following = self.saved({identity: "Harold came."})
        self.assertEqual(saved["refused"], [])
        self.assertEqual(self.rows()[NAMED]["translation"], "\\N[1] came.")

    def test_a_translated_name_box_stays_and_its_speaker_names_the_line(self):
        self.hand("こんにちは。\n元気？")
        [request] = self.line_tasks.ask(PROJECT, "next", "lines-1")["requests"]
        [(identity, text)] = _texts(request).items()
        self.assertEqual(text, "こんにちは。\n元気？")
        self.assertEqual(request["lines"][identity]["speaker"], "リリ")
        saved, _following = self.saved({identity: "Hi.\nHow's it going?"})
        self.assertEqual(saved["refused"], [])
        row = self.rows()["こんにちは。\n元気？"]
        self.assertEqual(
            (row["translation"], row["name"]["translation"]),
            ("Hi.\nHow's it going?", "Lili"),
        )

    def test_each_stretch_of_lines_quotes_the_lines_before_it(self):
        self.hand("さようなら。", "おやすみ。")
        reply = self.line_tasks.ask(PROJECT, "next", "lines-1")
        self.assertEqual(
            [list(_texts(request).values()) for request in reply["requests"]],
            [["さようなら。"], ["おやすみ。"]],
        )
        # The line between them has no English yet.
        self.assertIn(line_tasks.NOT_YET, reply["requests"][1]["delivered"])

    def test_a_line_saved_back_unchanged_no_longer_waits(self):
        source = "こんにちは。\n元気？"
        self.hand(source)
        [request] = self.line_tasks.ask(PROJECT, "next", "lines-1")["requests"]
        identity = next(iter(request["lines"]))
        reply = self.line_tasks.ask(
            PROJECT,
            "save",
            "lines-1",
            translations={identity: self.rows()[source]["translation"]},
        )
        self.assertEqual(reply["saved"], 1)
        self.assertIsNone(line_tasks.current(self.workspace, PROJECT, self.lines()))
        row = self.rows()[source]
        self.assertNotIn(line_tasks.WAITING_NOTE, row.get("note") or "")
        self.assertIsNone(row["reason"])
        self.assertTrue(row["handable"])

    def test_a_line_edited_by_hand_or_declined_no_longer_waits(self):
        self.hand("さようなら。", "おやすみ。")
        reply = self.line_tasks.ask(PROJECT, "next", "lines-1")
        ids = {
            text: identity
            for request in reply["requests"]
            for identity, text in _texts(request).items()
        }
        # The user saves their own words meanwhile.
        lines = self.lines()
        row = self.rows()["さようなら。"]
        view = hand_edits.view(lines, NAME, row["id"])
        parts = [{**part, "text": "Bye, mine."} for part in view["parts"]]
        hand_edits.start(self.guided, lines, "game", NAME, row["id"], parts)
        hand_edits.save(self.guided.started.pop(), lambda _: None)
        self.line_tasks.ask(
            PROJECT, "decline", "lines-1", lines=[ids["おやすみ。"]], reason="Not mine."
        )
        rows = self.rows()
        self.assertEqual(rows["さようなら。"]["translation"], "Bye, mine.")
        self.assertEqual(
            rows["おやすみ。"]["reason"], "Your assistant declined it: Not mine."
        )
        self.assertTrue(rows["おやすみ。"]["handable"])
        saved, following = self.saved({ids["さようなら。"]: "Goodbye."})
        self.assertIn("no longer waits", saved["refused"][0]["problem"])
        self.assertEqual(self.rows()["さようなら。"]["translation"], "Bye, mine.")
        self.assertEqual(following["left"], 0)
        self.assertNotIn("requests", following)
        # Handed again, it waits again.
        self.hand("おやすみ。")
        self.assertEqual(
            self.rows()["おやすみ。"]["reason"], "Waiting for your assistant."
        )

    def test_lines_handed_while_others_wait_join_them_and_cancel_takes_them_back(self):
        self.hand("さようなら。")
        self.tasks.task(PROJECT, "lines", worker="lines-1")
        self.hand("おやすみ。")
        self.assertEqual(
            line_tasks.current(self.workspace, PROJECT, self.lines())["lines"], 2
        )
        # The newer copy names another worker, and the first is told to stop.
        with self.assertRaisesRegex(ValueError, "You were released"):
            self.line_tasks.ask(PROJECT, "next", "lines-1")
        # The record outlives the app: a new instance reads the same task.
        self.line_tasks = self.instance()
        self.assertEqual(
            line_tasks.current(self.workspace, PROJECT, self.lines())["lines"], 2
        )
        self.line_tasks.cancel(PROJECT)
        self.assertIsNone(line_tasks.current(self.workspace, PROJECT, self.lines()))
        self.assertNotEqual(
            self.rows()["さようなら。"]["reason"], "Waiting for your assistant."
        )
        reply = self.line_tasks.ask(PROJECT, "next", "lines-2")
        self.assertIn("No line waits for you", reply["next"])
        with self.assertRaisesRegex(ValueError, "No line waits"):
            self.line_tasks.copy(PROJECT)

    def test_lines_a_run_holds_and_lines_lines_cant_edit_stay_out(self):
        rows = self.rows()
        self.reasons[rows["さようなら。"]["id"]] = left_reason.Reason(
            left_reason.WORKING
        )
        self.assertFalse(self.rows()["さようなら。"]["handable"])
        with self.assertRaisesRegex(ValueError, "a run is still working on it"):
            self.hand("さようなら。")
        handed = self.hand("さようなら。", "おやすみ。")
        self.assertEqual(handed["handed"], 1)
        self.assertEqual(handed["left"], "1 line: a run is still working on it.")
        self.assertEqual(
            line_tasks.cause({"family": "Variable assignments (122)"}, None), "code"
        )
        self.assertEqual(line_tasks.cause({"type": "Choice help"}, None), "locked")


if __name__ == "__main__":
    unittest.main()
