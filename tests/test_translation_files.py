"""Translation files carry a project's lines out of DazedTL and back, and a
Manual project translates the one its own extractor wrote."""

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from dazedtl.api.contracts.validation import check_response
from dazedtl.storage import write_json
from dazedtl.translation import exchange as exchange_module
from dazedtl.translation import (
    left_reason,
    progress_report,
    translation_file,
    unit_results,
)
from dazedtl.translation.exchange import Exchange
from dazedtl.translation.files import read_json
from dazedtl.translation.game_update import ABSENT
from dazedtl.translation.manual import Manual
from dazedtl.translation.manual import loaded as loaded_file
from dazedtl.translation.project import WORK
from dazedtl.translation.results import Results
from util import hand_edits
from util import rpgmaker_blocks as blocks
from util.rpgmaker_blocks import Reading

from tests import test_workflow

PAIR = {"source": "Japanese", "target": "English"}


def line(identity, source, translation=None, **fields):
    return {
        "id": identity,
        "scene": identity.split("/")[0],
        "source": source,
        "translation": translation,
        **fields,
    }


class TranslationFileTests(unittest.TestCase):
    prepared = test_workflow.WorkflowTests.prepared

    def setUp(self):
        test_workflow.WorkflowTests.setUp(self)
        # Game-shaped, so the suite's write check holds the glossary an
        # import adds to the game-write gateway.
        (self.game / "data").mkdir()

    def file(self, name, lines, **extra):
        path = self.root / name
        translation_file.write(
            path,
            {
                **translation_file.document(
                    {"source": "Japanese", "target": "English"}, lines
                ),
                **extra,
            },
        )
        return path

    def accept(self, run, translations):
        """Saves a provider's reply to each of the run's requests."""
        _job, plan = self.service.jobs.store.load(run, self.identity)
        for request in plan["requests"]:
            Results(self.game).accept(
                request,
                {identity: translations[identity] for identity in request["sources"]},
                {"kind": "fixture"},
            )

    def test_a_manual_project_translates_its_own_file_and_exports_every_line(self):
        # A Manual game has no Git baseline and no census: its own extractor
        # decides the scope and writes the game.
        self.engine.git_status = lambda *_args: {}
        self.projects.choose_method(self.identity, "manual")
        # Options Assistant-led saved as Assistant only, which Manual lacks.
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        manual = Manual(self.service)
        # The example Text saves for the user's own extractor loads as is.
        example = manual.example(self.identity, str(self.root / "example.json"))
        check_response("manual_example", example)
        shown = manual.load(self.identity, example["path"])
        self.assertEqual(
            (shown["loaded"]["lines"], shown["added"], shown["glossary"]["added"]),
            (2, 1, 1),
        )
        source = self.file(
            "extracted.json",
            [
                line("a/1", "はい。", "Yes.", kind="dialogue", speaker="リリ"),
                line("b/1", "いいえ。", kind="dialogue", speaker="リリ"),
                line("b/2", "「……」"),
            ],
        )
        loaded = manual.load(self.identity, str(source))
        check_response("manual_load", loaded)
        self.assertEqual(
            (loaded["added"], loaded["empty"], loaded["loaded"]["lines"]), (1, 2, 3)
        )
        self.assertEqual(
            self.service.state(self.identity)["manual"]["loaded"]["scenes"], 2
        )
        organized = self.prepared(manual.estimate(self.identity))
        run = organized["run"]["id"]
        # Only the line without a translation is sent; the file's own
        # translation and the punctuation-only line need no request.
        self.assertEqual(organized["run"]["requests"], 1)
        self.assertEqual(
            (organized["summary"]["translated"], organized["summary"]["converted"]),
            (1, 1),
        )
        _job, plan = self.service.jobs.store.load(run, self.identity)
        self.assertEqual(plan["method"], "manual")
        # Its estimate reads current, so Approve takes it.
        view = next(
            job for job in self.service.state(self.identity)["jobs"] if job["id"] == run
        )
        self.assertFalse(view["settings_changed"] or view["pricing_changed"])
        self.service.validate_current(self.identity, plan, compiled=False)
        # Estimating again after a settings change prepares a Manual run again.
        self.settings_data["connections"][0]["endpoint"] = "https://other.invalid/v1"
        run = self.prepared(self.service.reestimate(self.identity, run))["run"]["id"]
        _job, plan = self.service.jobs.store.load(run, self.identity)
        self.assertEqual(
            (plan["method"], plan["configuration"]["endpoint"]),
            ("manual", "https://other.invalid/v1"),
        )
        self.accept(run, {"b/1": "No."})
        self.assertFalse(progress_report.kept(self.profile, self.identity).exists())
        exchange = Exchange(self.service, None)
        exported = exchange.export(self.identity, str(self.root / "out.json"))
        check_response("project_translation_export", exported)
        self.assertEqual((exported["lines"], exported["translated"]), (3, 3))
        written = read_json(self.root / "out.json")
        self.assertEqual(
            [(row["id"], row["translation"]) for row in written["lines"]],
            [("a/1", "Yes."), ("b/1", "No."), ("b/2", '"..."')],
        )
        self.assertEqual(written["lines"][0]["speaker"], "リリ")
        with self.assertRaisesRegex(ValueError, "outside the game folder"):
            exchange.export(self.identity, str(self.game / "out.json"))
        # A new extraction keeps each line's translation while its ID and
        # source stay; a changed source is translated again.
        manual.load(
            self.identity,
            str(
                self.file(
                    "again.json",
                    [line("a/1", "はい。"), line("b/1", "いいや。")],
                )
            ),
        )
        again = self.prepared(manual.estimate(self.identity))
        self.assertEqual(
            (again["run"]["requests"], again["summary"]["translated"]), (1, 1)
        )
        store = self.service.jobs.store
        # The new file discarded the first file's estimate, and Progress no
        # longer owns that run.
        self.assertEqual(store.record(run, self.identity)["status"], "canceled")
        views = {job["id"]: job for job in self.service.state(self.identity)["jobs"]}
        self.assertFalse(views[run]["own"])
        self.assertTrue(views[again["run"]["id"]]["own"])
        # An approved run stopped before it finished. While the provider may
        # still answer one of its requests, a load that changes its lines is
        # refused before it writes anything.
        stopped = store.record(again["run"]["id"], self.identity)
        store.authorize(stopped)
        stopped = store.record(again["run"]["id"], self.identity)
        request = next(iter(stopped["states"]))
        stopped["states"][request]["state"] = "queued"
        stopped["status"] = "stopped"
        store.save(stopped)
        mine = self.file(
            "mine.json", [line("a/1", "はい。"), line("b/1", "いいや。", "Nope, mine.")]
        )
        with self.assertRaisesRegex(ValueError, "may still be answered"):
            manual.load(self.identity, str(mine))
        self.assertEqual(loaded_file(self.game)["name"], "again.json")
        # So is one whose glossary the game-write gateway refuses, such as
        # during a stopped game update.
        stopped["states"][request]["state"] = "pending"
        store.save(stopped)

        def refused(*_args):
            raise ValueError("Finish or cancel the game update first.")

        self.engine.glossary_add = refused
        glossary = [{"section": "Game Terms", "source": "村", "translation": "Village"}]
        with self.assertRaisesRegex(ValueError, "game update"):
            manual.load(
                self.identity,
                str(
                    self.file(
                        "terms.json",
                        [line("a/1", "はい。"), line("b/1", "いいや。", "Nope, mine.")],
                        glossary=glossary,
                    )
                ),
            )
        self.assertEqual(loaded_file(self.game)["name"], "again.json")
        self.assertNotIn("superseded", store.record(again["run"]["id"], self.identity))
        del self.engine.glossary_add
        # Once it holds none, the load supersedes it, so neither its approval
        # nor Resume pays for the line again or replaces it.
        manual.load(self.identity, str(mine))
        self.assertTrue(store.record(again["run"]["id"], self.identity)["superseded"])
        with self.assertRaisesRegex(ValueError, "sends nothing more"):
            self.service.start(self.identity, again["run"]["id"])
        # Assistant-led's pages don't own Manual's runs.
        self.projects.choose_method(self.identity, "len")
        views = {job["id"]: job for job in self.service.state(self.identity)["jobs"]}
        self.assertFalse(views[run]["own"])

    def test_a_manual_projects_gameupdate_box_copies_it_into_the_game(self):
        self.engine.git_status = lambda *_args: {}
        manual = Manual(self.service)
        # Assistant-led's assistant installs GameUpdate itself.
        with self.assertRaisesRegex(ValueError, "isn't translated Manually"):
            manual.gameupdate(self.identity, True)
        self.projects.choose_method(self.identity, "manual")
        # Manual has none, so ticking the box copies GameUpdate into the game
        # at once, whatever its engine, and unticking takes it out; the
        # player README stays.
        # The engine's status says whether the game holds GameUpdate.
        self.engine.game_update = lambda source, *_args: {
            **ABSENT,
            "installed": (Path(source) / "gameupdate/patch.sh").is_file(),
        }
        shown = manual.gameupdate(self.identity, True)
        check_response("manual_gameupdate", shown)
        self.assertTrue(shown["installed"])
        self.assertTrue((self.game / "gameupdate/patch.sh").is_file())
        self.assertFalse(manual.gameupdate(self.identity, False)["installed"])
        self.assertFalse((self.game / "GameUpdate.bat").exists())
        self.assertFalse((self.game / "gameupdate").exists())
        self.assertTrue((self.game / "README.md").is_file())

    def test_lines_lists_a_units_files_and_finds_their_lines(self):
        exchange = Exchange(self.service, None)
        # Until the assistant organizes the text there is nothing to list,
        # which is no error: the page says what the method still lacks.
        self.assertEqual(
            exchange.files(self.identity),
            {"lacks": "organize", "files": [], "more": False, "types": []},
        )
        self.assertEqual(
            exchange.rows(self.identity, None, "はい"),
            {
                "rows": [],
                "more": False,
                "next": None,
                "left": 0,
                "reasons": None,
                "types": None,
                "code": None,
            },
        )
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"
        said = {"kind": "dialogue", "group": "Map001", "speaker": "村長"}
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "m/1", "scene": "Map001/event3/page0", "source": "はい。"}
                    | said,
                    {"id": "m/2", "scene": "Map001/event3/page0", "source": "いいえ。"}
                    | said,
                    {"id": "m/3", "scene": "Map001/event4/page0", "source": "うん。"}
                    | {**said, "speaker": None},
                    {"id": "n/1", "scene": "Map002/event1/page0", "source": "ねえ。"}
                    | {**said, "group": "Map002"},
                    {"id": "i/1", "scene": "Items", "group": "Items", "source": "薬"},
                ],
            },
        )
        run = self.prepared(self.service.organize(self.identity, units))["run"]["id"]
        # The second map's request gets no reply, so its line stays
        # untranslated.
        english = {"m/1": "Yes.", "m/2": "No.", "m/3": "Yeah.", "i/1": "Herb"}
        _job, plan = self.service.jobs.store.load(run, self.identity)
        for request in plan["requests"]:
            if "n/1" not in request["sources"]:
                Results(self.game).accept(
                    request,
                    {identity: english[identity] for identity in request["sources"]},
                    {"kind": "fixture"},
                )
        listed = exchange.files(self.identity)
        check_response("project_lines_files", listed)
        self.assertIsNone(listed["lacks"])
        self.assertEqual(
            [
                (file["name"], file["lines"], file["translated"])
                for file in listed["files"]
            ],
            [("Map001", 3, 3), ("Map002", 1, 0), ("Items", 1, 1)],
        )
        shown = exchange.rows(self.identity, "Map001")
        check_response("project_lines", shown)
        # A scene is named under its file without the file's own name, and a
        # table that is its own scene has none.
        self.assertEqual(
            [
                (row["scene"], row["label"], row["source"], row["translation"])
                for row in shown["rows"]
            ],
            [
                ("event3/page0", "村長", "はい。", "Yes."),
                ("event3/page0", "村長", "いいえ。", "No."),
                ("event4/page0", "", "うん。", "Yeah."),
            ],
        )
        self.assertEqual(exchange.rows(self.identity, "Items")["rows"][0]["scene"], "")
        # A search reads every file, by source or by translation whatever
        # its case, and a filter keeps the lines still to translate.
        found = exchange.rows(self.identity, None, " YE ")
        self.assertEqual([row["id"] for row in found["rows"]], ["m/1", "m/3"])
        self.assertEqual(
            [row["id"] for row in exchange.rows(self.identity, None, "薬")["rows"]],
            ["i/1"],
        )
        self.assertEqual(
            [
                row["id"]
                for row in exchange.rows(self.identity, None, untranslated=True)["rows"]
            ],
            ["n/1"],
        )
        self.assertEqual(
            [
                [row["id"] for row in exchange.rows(self.identity, *asked)["rows"]]
                for asked in (("Map001", "はい"), ("Map001", "", True))
            ],
            [["m/1"], []],
        )
        # The Type menu offers every kind of unit across files, an opened
        # file counts the types it holds whatever narrows its rows, and a
        # type alone lists its lines in every file.
        self.assertEqual(
            listed["types"], ["Dialogue", "Narration", "Interface text", "Unsorted"]
        )
        self.assertEqual(
            exchange.rows(self.identity, "Map001", "はい")["types"],
            [{"type": "Dialogue", "lines": 3}],
        )
        self.assertEqual(
            [
                [row["id"] for row in exchange.rows(self.identity, *asked)["rows"]]
                for asked in (
                    (None, "", False, None, False, "Dialogue"),
                    (None, "", True, None, False, "Dialogue"),
                    ("Map001", "", False, None, False, "Interface text"),
                )
            ],
            [["m/1", "m/2", "m/3", "n/1"], ["n/1"], []],
        )
        # Every file's lines are asked for only by a search or the filter.
        self.assertEqual(
            exchange.rows(self.identity),
            {
                "rows": [],
                "more": False,
                "next": None,
                "left": 0,
                "reasons": None,
                "types": None,
                "code": None,
            },
        )
        # A line that is not translated says why, an opened file sums its
        # lines by reason, and a search's rows say theirs too.
        unsent = left_reason.sentence(left_reason.NOT_SENT)
        asked = exchange.rows(self.identity, "Map002")
        self.assertEqual(
            (asked["rows"][0]["reason"], asked["reasons"]),
            (unsent, "1 line left: not sent yet"),
        )
        self.assertEqual((shown["rows"][0]["reason"], shown["reasons"]), (None, None))
        self.assertEqual((found["rows"][0]["reason"], found["reasons"]), (None, None))
        self.assertEqual(
            exchange.rows(self.identity, None, "ねえ")["rows"][0]["reason"], unsent
        )
        with self.assertRaisesRegex(ValueError, "doesn't list this file"):
            exchange.rows(self.identity, "Map999")
        # A search across files stops at its limit and says more matched.
        with patch.object(exchange_module, "SEARCH_LIMIT", 1):
            self.assertEqual(
                (
                    [
                        row["id"]
                        for row in exchange.rows(self.identity, None, "ye")["rows"]
                    ],
                    exchange.rows(self.identity, None, "ye")["more"],
                    exchange.rows(self.identity, None, "薬")["more"],
                ),
                (["m/1"], True, False),
            )
        # A large game's search answers a few files per read, each naming
        # where the next goes on, and together they find what one read does.
        with patch.object(exchange_module, "BUDGET", 0):
            found, after = [], None
            for _read in range(3):
                part = exchange.rows(self.identity, None, "e", after=after)
                found.append(([row["id"] for row in part["rows"]], part["left"]))
                after = part["next"]
            self.assertEqual(
                (found, after), ([(["m/1", "m/3"], 2), ([], 1), (["i/1"], 0)], None)
            )
            with patch.object(exchange_module, "SEARCH_LIMIT", 2):
                part = exchange.rows(self.identity, None, "e")
                last = exchange.rows(self.identity, None, "e", after=part["next"])
                last = exchange.rows(self.identity, None, "e", after=last["next"])
            self.assertEqual(
                (last["rows"], last["more"], last["next"]), ([], True, None)
            )
        counts = lambda value: [file["translated"] for file in value["files"]]
        # A large game's files are counted a few per read, so no read holds
        # the backend long: each gives the counts so far and says more are
        # left, and the last one is complete.
        with patch.object(exchange_module, "BUDGET", 0):
            slow = Exchange(self.service, None)
            reads = [slow.files(self.identity) for _read in range(3)]
        self.assertEqual(
            [(counts(read), read["more"]) for read in reads],
            [([3, None, None], True), ([3, 0, None], True), ([3, 0, 1], False)],
        )
        # Each file's translations are read once and kept until a receipt
        # holding its lines is saved: the second map's reply costs only that
        # map's lines, and every file reads as the whole game's export does.
        read = []
        whole = unit_results._translations

        def spy(results, listing, found, units, *rest):
            read.append({unit["group"] for unit in units})
            return whole(results, listing, found, units, *rest)

        with patch.object(unit_results, "_translations", spy):
            exchange.files(self.identity)
            exchange.rows(self.identity, "Map001")
            self.assertEqual(read, [])
            for request in plan["requests"]:
                if "n/1" in request["sources"]:
                    Results(self.game).accept(
                        request, {"n/1": "Hey."}, {"kind": "fixture"}
                    )
            self.assertEqual(counts(exchange.files(self.identity)), [3, 1, 1])
            self.assertEqual(read, [{"Map002"}])
        _record, _root, _pair, lines = exchange._found(self.identity)
        self.assertEqual(
            {
                row["id"]: row["translation"]
                for name in ("Map001", "Map002", "Items")
                for row in lines.rows(name)
            },
            {row["id"]: row["translation"] for row in lines.lines()},
        )
        # A units file written again is read again.
        document = read_json(self.game / units)
        document["units"].append(
            {"id": "i/2", "scene": "Items", "group": "Items", "source": "剣"}
        )
        write_json(self.game / units, document)
        self.assertEqual(
            [file["lines"] for file in exchange.files(self.identity)["files"]],
            [3, 1, 2],
        )

    def test_lines_shows_a_manual_projects_file_once_it_is_loaded(self):
        self.engine.git_status = lambda *_args: {}
        self.projects.choose_method(self.identity, "manual")
        exchange = Exchange(self.service, None)
        self.assertEqual(
            exchange.files(self.identity),
            {"lacks": "file", "files": [], "more": False, "types": []},
        )
        source = self.file(
            "extracted.json",
            [
                line("a/1", "はい。", "Yes.", kind="dialogue", speaker="リリ"),
                line("b/1", "いいえ。", kind="dialogue", speaker="リリ"),
            ],
        )
        Manual(self.service).load(self.identity, str(source))
        listed = exchange.files(self.identity)["files"]
        self.assertEqual(
            [(file["name"], file["lines"], file["translated"]) for file in listed],
            [("a", 1, 1), ("b", 1, 0)],
        )
        self.assertEqual(
            [
                (row["label"], row["source"], row["translation"], row["translated"])
                for name in ("a", "b")
                for row in exchange.rows(self.identity, name)["rows"]
            ],
            [("リリ", "はい。", "Yes.", True), ("リリ", "いいえ。", None, False)],
        )

    def assistant_lines(self, units):
        """Organizes *units* of the file "a" in an Assistant only project;
        how to organize them again and read a line everywhere it shows."""
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        relative = WORK + "/work/source-units.json"
        said = {"kind": "dialogue", "group": "a", "scene": "a", "speaker": None}
        write_json(
            self.game / relative,
            {"version": 1, "units": [said | unit for unit in units]},
        )
        exchange = Exchange(self.service, None)

        def organize():
            return self.prepared(self.service.organize(self.identity, relative))["run"][
                "id"
            ]

        def shown(run, identity):
            """The line's translation in the progress export, in the results
            the injector writes and on Lines."""
            _job, plan = self.service.jobs.store.load(run, self.identity)
            exported, _changed = Results(self.game).export(plan)
            given = self.service.results(self.identity, run)["path"]
            return (
                next(
                    row.get("translation")
                    for part in read_json(self.game / exported)["parts"]
                    for row in read_json(self.game / part)["units"]
                    if row["source_id"] == identity
                ),
                read_json(self.game / given)["translations"].get(identity),
                next(
                    row["translation"]
                    for row in exchange.rows(self.identity, "a")["rows"]
                    if row["id"] == identity
                ),
            )

        def edit(identity, text, remove=False):
            loaded = next(
                row["translation"]
                for row in exchange.rows(self.identity, "a")["rows"]
                if row["id"] == identity
            )
            parts = [{"id": identity, "text": text, "loaded": loaded}]
            saved = exchange.edit(self.identity, "a", identity, parts, remove)
            self.assertFalse(saved["problem"])

        return organize, shown, edit

    def test_the_export_and_results_give_what_answers_an_edited_line_now(self):
        # A hand edit answers its line in the progress export, which progress
        # and packaging read, as in the results the injector writes, through
        # an organize, a second edit and taking the edit back.
        organize, shown, edit = self.assistant_lines(
            [{"id": "a/1", "source": "はい。"}, {"id": "a/2", "source": "いいえ。"}]
        )
        run = organize()
        self.accept(run, {"a/1": "Yes.", "a/2": "No."})
        # Before any organize since, then once one reuses the edit, then
        # edited again and taken back.
        edit("a/1", "Yep.")
        self.assertEqual(shown(run, "a/1"), ("Yep.",) * 3)
        run = organize()
        edit("a/1", "Sure.")
        self.assertEqual(shown(run, "a/1"), ("Sure.",) * 3)
        edit("a/1", "", remove=True)
        self.assertEqual(shown(run, "a/1"), ("Yes.",) * 3)

    def test_a_reused_or_edited_line_keeps_its_protected_tokens_as_written(self):
        # The cleanup every translation gets, which drops a small ッ and
        # writes 【】 as [], leaves a line's protected tokens alone however
        # its translation was given: by its request, reused by a later
        # organize, or edited by hand.
        organize, shown, edit = self.assistant_lines(
            [
                {"id": "a/1", "source": "【KEY】を使う", "tokens": ["【KEY】"]},
                {
                    "id": "a/2",
                    "source": "\\$[pitchッ]を見る",
                    "tokens": ["\\$[pitchッ]"],
                },
            ]
        )
        run = organize()
        self.accept(run, {"a/1": "Use 【KEY】", "a/2": "Look at \\$[pitchッ]"})
        self.assertEqual(shown(run, "a/1"), ("Use 【KEY】",) * 3)
        run = organize()
        self.assertEqual(shown(run, "a/1"), ("Use 【KEY】",) * 3)
        self.assertEqual(shown(run, "a/2"), ("Look at \\$[pitchッ]",) * 3)
        edit("a/2", "See \\$[pitchッ]")
        self.assertEqual(shown(run, "a/2"), ("See \\$[pitchッ]",) * 3)
        run = organize()
        self.assertEqual(shown(run, "a/2"), ("See \\$[pitchッ]",) * 3)

    def test_an_import_lands_on_lines_whose_id_and_source_match(self):
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "a/1", "scene": "a", "source": "\\C[2]はい\\C[0]。"},
                    {"id": "a/2", "scene": "a", "source": "いいえ。"},
                    {"id": "a/3", "scene": "a", "source": "ー第一章ー"},
                    {"id": "b/1", "scene": "b", "source": "うん。"},
                ],
            },
        )
        run = self.prepared(self.service.organize(self.identity, units))["run"]["id"]
        self.accept(
            run,
            {
                "a/1": "\\C[2]Yes\\C[0].",
                "a/2": "No.",
                "a/3": "-Chapter One-",
                "b/1": "Yeah.",
            },
        )
        (self.game / ".dazedtl").mkdir(exist_ok=True)
        (self.game / ".dazedtl/glossary.txt").write_text(
            "# Game Characters\nリリ (Lili) - female\n\n# Speakers\nサキ (Saki)\n",
            encoding="utf-8",
        )
        exchange = Exchange(self.service, None)
        # Two lines edited by hand: the import gives one other words, the
        # user's newer word on it, and refuses the other, whose edit stays.
        for identity, loaded, text in (
            ("a/2", "No.", "Nah."),
            ("a/1", "\\C[2]Yes\\C[0].", "\\C[2]Yes\\C[0]!"),
        ):
            said = exchange.edit(
                self.identity,
                "a",
                identity,
                [{"id": identity, "loaded": loaded, "text": text}],
            )
            self.assertEqual(said["problem"], "", identity)
        exchange.export(self.identity, str(self.root / "shared.json"))
        shared = read_json(self.root / "shared.json")
        self.assertEqual(
            shared["glossary"],
            [
                {
                    "section": "Game Characters",
                    "source": "リリ",
                    "translation": "Lili",
                    "note": "female",
                },
                {
                    "section": "Speakers",
                    "source": "サキ",
                    "translation": "Saki",
                    "note": "",
                },
            ],
        )
        rows = {row["id"]: row for row in shared["lines"]}
        rows["a/1"]["translation"] = "Sure."  # drops its colour codes
        rows["a/2"]["translation"] = "Nope."
        # A spreadsheet read "-Chapter One-" as a formula.
        rows["a/3"]["translation"] = "#NAME?"
        rows["b/1"]["source"] = "うんうん。"
        shared["lines"].append(line("c/1", "ほう。", "Oh."))
        shared["glossary"] += [
            {"section": "Game Characters", "source": "ミカ", "translation": "Mika"},
            # A name another section holds stays the game's, since the
            # character section would outrank it in requests.
            {"section": "Game Characters", "source": "サキ", "translation": "Sakki"},
        ]
        path = self.root / "edited.json"
        path.write_text(json.dumps(shared, ensure_ascii=False), encoding="utf-8")
        preview = exchange.preview(self.identity, str(path))
        check_response("project_translation_preview", preview)
        self.assertEqual(
            {
                key: preview[key]
                for key in ("replaced", "refused", "changed", "unknown", "unchanged")
            },
            {"replaced": 1, "refused": 2, "changed": 1, "unknown": 1, "unchanged": 0},
        )
        self.assertEqual(
            [row["id"] for row in preview["skipped"]], ["b/1", "c/1", "a/1", "a/3"]
        )
        self.assertIn("control codes", preview["skipped"][2]["reason"])
        self.assertIn("spreadsheet", preview["skipped"][3]["reason"])
        self.assertEqual(preview["glossary"], {"added": 1, "same": 2, "differs": 1})
        with self.assertRaisesRegex(ValueError, "changed after it was checked"):
            exchange.apply(self.identity, str(path), "0" * 64)
        check_response(
            "project_translation_import",
            exchange.apply(self.identity, str(path), preview["sha256"]),
        )
        exchange.export(self.identity, str(self.root / "after.json"))
        exported = {
            row["id"]: row["translation"]
            for row in read_json(self.root / "after.json")["lines"]
        }
        self.assertEqual(
            exported,
            {
                "a/1": "\\C[2]Yes\\C[0]!",
                "a/2": "Nope.",
                "a/3": "-Chapter One-",
                "b/1": "Yeah.",
            },
        )
        self.assertEqual(list(hand_edits.read(self.game, "len")), ["a/1"])
        glossary = (self.game / ".dazedtl/glossary.txt").read_text(encoding="utf-8")
        self.assertIn("ミカ (Mika)", glossary)
        self.assertIn("リリ (Lili) - female", glossary)
        self.assertNotIn("Sakki", glossary)
        # Importing an earlier file again wins over a later one, as its
        # newest import.
        later = self.file("later.json", [line("a/2", "いいえ。", "Nah.")])
        for name in (later, path):
            exchange.apply(
                self.identity,
                str(name),
                exchange.preview(self.identity, str(name))["sha256"],
            )
        exchange.export(self.identity, str(self.root / "again.json"))
        self.assertEqual(
            {
                row["id"]: row["translation"]
                for row in read_json(self.root / "again.json")["lines"]
            }["a/2"],
            "Nope.",
        )
        # A later organize keeps the imported line, and its request reads as
        # a run's does, to review or correct it.
        again = self.prepared(self.service.organize(self.identity, units))["run"]["id"]
        _job, plan = self.service.jobs.store.load(again, self.identity)
        imported = [
            fingerprint
            for fingerprint, value in plan["reused"]["requests"].items()
            if value["id"].startswith("imported-")
        ]
        self.assertTrue(imported)
        fingerprint = imported[0]
        self.assertTrue(
            self.service.request(self.identity, again, request_sha256=fingerprint)
        )
        # A correction through that run keeps the request, even once the
        # index beside the receipts is lost.
        held = unit_results.held(
            self.service.jobs.store, self.identity, {fingerprint}, self.game
        )[fingerprint]
        fix = WORK + "/work/fix.json"
        write_json(
            self.game / fix,
            {
                "request_sha256": fingerprint,
                "translations": {"a/2": "Nah, fixed."},
                "replaces_sha256": Results(self.game).get(held)["result_sha256"],
            },
        )
        self.service.accept(
            self.identity, again, plan["reused"]["requests"][fingerprint]["id"], fix
        )
        (self.game / unit_results.INDEX).unlink()
        self.assertTrue(
            self.service.request(self.identity, again, request_sha256=fingerprint)
        )
        # The corrected import is read like a run's with the index lost.
        self.assertEqual(
            unit_results.translations(
                self.service.jobs.store,
                self.identity,
                self.game,
                [
                    {
                        "id": "a/2",
                        "source": "いいえ。",
                        "kind": "unknown",
                        "speaker": None,
                        "constraints": {},
                    }
                ],
                "Japanese",
                "English",
            ),
            {"a/2": "Nah, fixed."},
        )


class FileFormatTests(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_csv_carries_multiline_japanese_and_reads_back_as_written(self):
        lines = [
            line("a/1", "一行目\n二行目", 'He said, "Hi."\nThen left.', speaker="リリ"),
            line("a/2", "メニュー", None, kind="ui", max_characters=12),
        ]
        path = self.root / "lines.csv"
        translation_file.write(
            path,
            translation_file.document(
                {"source": "Japanese", "target": "English"}, lines
            ),
        )
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
        read = translation_file.read(path)
        self.assertIsNone(read["languages"])
        self.assertEqual(
            [
                {key: value for key, value in row.items() if value is not None}
                for row in read["lines"]
            ],
            [
                {
                    "id": "a/1",
                    "scene": "a",
                    "speaker": "リリ",
                    "source": "一行目\n二行目",
                    "translation": 'He said, "Hi."\nThen left.',
                },
                {
                    "id": "a/2",
                    "scene": "a",
                    "kind": "ui",
                    "source": "メニュー",
                    "max_characters": 12,
                },
            ],
        )
        self.assertEqual(len(translation_file.units(read["lines"])), 2)

    def test_a_file_that_is_not_one_is_refused_with_what_to_fix(self):
        cases = [
            ("bad.csv", "id,source,transaltion\na,は,Yes\n", "Found transaltion"),
            (
                "twice.json",
                json.dumps(
                    {
                        "format": translation_file.FORMAT,
                        "version": 1,
                        "lines": [line("a", "は"), line("a", "ひ")],
                    }
                ),
                "unique: a",
            ),
            (
                "newer.json",
                json.dumps({"format": translation_file.FORMAT, "version": 2}),
                "newer DazedTL",
            ),
            ("other.json", json.dumps({"lines": []}), "not a translation file"),
        ]
        for name, text, problem in cases:
            with self.subTest(name):
                (self.root / name).write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, problem):
                    translation_file.read(self.root / name)
        units = self.root / "units.json"
        write_json(
            units,
            {"version": 1, "units": [{"id": "x", "scene": "s", "source": "は"}]},
        )
        self.assertEqual(translation_file.read(units)["lines"][0]["translation"], None)
        with self.assertRaisesRegex(ValueError, "this game translates Japanese"):
            translation_file.check_languages(
                {"source": "Japanese", "target": "Spanish"},
                {"source": "Japanese", "target": "English"},
            )


def _command(code, *parameters, indent=0, **extra):
    return {"code": code, "indent": indent, "parameters": list(parameters), **extra}


def _map(commands):
    return {
        "displayName": "",
        "events": [
            None,
            {"id": 1, "name": "EV001", "note": "", "pages": [{"list": commands}]},
        ],
    }


def _choosing(choices, **original):
    """A map of one two-choice list."""
    return _map(
        [
            _command(102, choices, 1, 0, 2, 0, **original),
            _command(402, 0, choices[0]),
            _command(0, indent=1),
            _command(402, 1, choices[1]),
            _command(0, indent=1),
            _command(404),
            _command(0),
        ]
    )


# A map as the game ships it: a named two-row message, a choice, and a
# message left untranslated.
ORIGINAL = _map(
    [
        _command(101, "", 0, 0, 2, "リリ"),
        _command(401, "こんにちは。"),
        _command(401, "元気？"),
        _command(102, ["はい", "いいえ"], 1, 0, 2, 0),
        _command(402, 0, "はい"),
        _command(0, indent=1),
        _command(402, 1, "いいえ"),
        _command(0, indent=1),
        _command(404),
        _command(101, "", 0, 0, 2, ""),
        _command(401, "さようなら。"),
        _command(0),
    ]
)
# The same map as Guided translated it: the first message joined into one
# row, so every command after it moved up one.
TRANSLATED = _map(
    [
        _command(101, "", 0, 0, 2, "Lili", _original="リリ"),
        _command(401, "Hello.\nHow are you?", _original="こんにちは。\n元気？"),
        _command(102, ["Yes", "No"], 1, 0, 2, 0, _original=["はい", "いいえ"]),
        _command(402, 0, "Yes"),
        _command(0, indent=1),
        _command(402, 1, "No"),
        _command(0, indent=1),
        _command(404),
        _command(101, "", 0, 0, 2, ""),
        _command(401, "さようなら。"),
        _command(0),
    ]
)


class _Inputs:
    """Guided's working copies of one game (guided_inputs), in a folder."""

    def __init__(self, folder, game, original):
        self.folder, self.game, self.original = folder, game, original

    def path(self, group, name):
        return self.folder / group / name

    def saved(self, group, name):
        return self.path(group, name).is_file()

    def newest(self, name):
        for group in ("translated", "files"):
            if self.saved(group, name):
                return self.path(group, name)
        return self.game / "data" / name

    def game_copy(self, name):
        return self.game / "data" / name

    def original_document(self, _name):
        return self.original

    def original_names(self, names, **_options):
        return {name: self.original["displayName"] or None for name in names}

    def identities(self, names):
        return {name: {"original": "blob"} for name in names}

    def drawn_variables(self, _names):
        return frozenset()

    def actor_changes(self, _names, _options):
        from util.rpgmaker_scope import Names

        return Names()

    def prepare(self, names):
        for name in names:
            self.path("files", name).parent.mkdir(parents=True, exist_ok=True)
            self.path("files", name).write_bytes(
                (self.game / "data" / name).read_bytes()
            )


class _Guided:
    def __init__(self, game, folder, original=ORIGINAL, options=None):
        self.native = {
            "id": "game",
            "source": str(game),
            "engine": "MVMZ",
            "phase1_comments": False,
            "engine_options": options or {},
        }
        self.working = _Inputs(folder, game, original)
        self.backend = type(
            "Backend",
            (),
            {
                "phase_files": lambda _self, _native, phase: [],
                "guided_titles": lambda _self, _native: {"Map001.json": "Village"},
                "workflows": type(
                    "Workflows", (), {"folder": lambda _self, _id: folder}
                )(),
            },
        )()
        self.idled = 0
        self.batch_monitor = type(
            "BatchMonitor", (), {"retire": lambda _self, _native, _names: None}
        )()

    def record(self, _project_id):
        return {}, self.native

    def inputs(self, _native):
        return self.working

    def supported_files(self, _native):
        return {"Map001.json"}

    def idle(self):
        self.idled += 1


class GuidedLineTests(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def game(self, name, document, original=ORIGINAL, options=None):
        game = self.root / name
        write_json(game / "data/Map001.json", document)
        return _Guided(game, self.root / (name + "-work"), original, options)

    def test_a_translated_and_an_untranslated_copy_name_their_lines_alike(self):
        from dazedtl.translation.guided_lines import GuidedLines

        mine = GuidedLines(self.game("mine", TRANSLATED), "mine", PAIR, True)
        theirs = GuidedLines(self.game("theirs", ORIGINAL), "theirs", PAIR, True)
        exported = {row["id"]: row for row in mine.lines()}
        head = "Map001.json#/events/1/pages/0/list"
        self.assertEqual(
            {identity: row["translation"] for identity, row in exported.items()},
            {
                f"{head}/0/parameters/4": "Lili",
                f"{head}/0": "Hello.\nHow are you?",
                f"{head}/3/parameters/0/0": "Yes",
                f"{head}/3/parameters/0/1": "No",
                f"{head}/9": None,
            },
        )
        self.assertEqual(exported[f"{head}/0"]["speaker"], "リリ")
        self.assertEqual(
            {row["id"]: row["source"] for row in theirs.lines()},
            {identity: row["source"] for identity, row in exported.items()},
        )
        # Their copy takes the translations into its working copy, as a run's
        # output, keeping each source as Guided does.
        current = {
            row["id"]: {"source": row["source"], "translation": row["translation"]}
            for row in theirs.lines()
        }
        write, summary = translation_file.matched(
            [{**row, "translation": row["translation"]} for row in exported.values()],
            current,
            theirs.problems,
        )
        self.assertEqual((summary["added"], summary["empty"]), (4, 1))
        # A line the file adds is written as Guided writes a reply's, its
        # corner brackets as quotes.
        write[f"{head}/9"] = "「Goodbye.」"
        theirs.save(write, "mine.json")
        working = read_json(self.root / "theirs-work/translated/Map001.json")
        commands = working["events"][1]["pages"][0]["list"]
        self.assertEqual(
            (commands[0]["parameters"][4], commands[0]["_original"]), ("Lili", "リリ")
        )
        self.assertEqual(
            [commands[1]["parameters"][0], commands[2]["parameters"][0]],
            ["Hello.", "How are you?"],
        )
        self.assertEqual(commands[1]["_original"], "こんにちは。\n元気？")
        self.assertEqual(commands[3]["_original"], ["はい", "いいえ"])
        self.assertEqual(commands[10]["parameters"][0], '"Goodbye."')
        self.assertEqual(
            {row["id"]: row["translation"] for row in theirs.lines()},
            {
                **{identity: row["translation"] for identity, row in exported.items()},
                f"{head}/9": '"Goodbye."',
            },
        )

    def test_an_import_waits_for_a_batch_of_any_task_that_writes_its_file(self):
        # An Update comparisons Batch held at the provider writes the maps
        # too: an import into one is refused until the Batch is collected, or
        # collecting it writes over the imported lines.
        from contextlib import nullcontext
        from types import SimpleNamespace

        from dazedtl.translation.guided_lines import GuidedLines

        guided = self.game("held", ORIGINAL)
        guided.observations = SimpleNamespace(read=nullcontext)
        guided.owned_runs = lambda _native: ["comparisons"]
        guided.run_configuration = lambda _identity: {
            "workflow": {"phase": "variables"}
        }
        guided.backend.manual = SimpleNamespace(
            jobs={
                "comparisons": {
                    "mode": "batch",
                    "files": ["Map001.json"],
                    "status": "complete",
                }
            }
        )
        guided.inspection = SimpleNamespace(working=lambda _identity: False)
        watched = {"state": "monitoring"}
        guided.batch_monitor = SimpleNamespace(view=lambda _identity: watched)
        guided.working.record = dict
        line = next(
            row["id"] for row in GuidedLines(guided, "held", PAIR, True).lines()
        )
        with self.assertRaisesRegex(ValueError, "Map001.json is with the provider"):
            GuidedLines(guided, "held", PAIR, True).idle([line])
        watched["state"] = "collected"
        GuidedLines(guided, "held", PAIR, True).idle([line])

    def test_lines_shows_a_file_as_translate_counts_its_lines(self):
        from dazedtl.translation import file_lines
        from dazedtl.translation.guided_lines import GuidedLines

        # The map's own name is translated, so only the original game file
        # says what it was.
        translated = {**copy.deepcopy(TRANSLATED), "displayName": "Village"}
        original = {**copy.deepcopy(ORIGINAL), "displayName": "はじまりの村"}
        lines = GuidedLines(self.game("mine", translated, original), "mine", PAIR, True)
        self.assertEqual(
            lines.listing(),
            [
                {
                    "name": "Map001.json",
                    "title": "Village",
                    "section": "Maps & events",
                    "lines": None,
                    "translated": None,
                }
            ],
        )
        rows = lines.rows("Map001.json")
        # A message is one row headed by its name box, the name and its
        # translation shown as the game holds them, each choice is a row,
        # and the lines of an event page share its heading.
        page = "EV001 \u00b7 Page 1"
        self.assertEqual(rows[0]["name"], {"source": "リリ", "translation": "Lili"})
        self.assertEqual([row["name"] for row in rows[1:]], [None] * 4)
        self.assertEqual(
            [
                (row["scene"], row["label"], row["source"], row["translation"])
                for row in rows
            ],
            [
                (page, "", "こんにちは。\n元気？", "Hello.\nHow are you?"),
                (page, "Choice", "はい", "Yes"),
                (page, "Choice", "いいえ", "No"),
                (page, "", "さようなら。", None),
                ("Map properties", "Map name", "はじまりの村", "Village"),
            ],
        )
        # Each row says its type, which Lines' Type menu narrows by.
        self.assertEqual(
            [row["type"] for row in rows],
            [
                "Messages (401)",
                "Choices (102)",
                "Choices (102)",
                "Messages (401)",
                "Map names",
            ],
        )
        counted = file_lines.count(
            "Map001.json", translated, "dialogue", frozenset(), lambda: original
        )
        # The count's own reader adds the translated map name it keeps
        # apart, as these rows do.
        self.assertEqual(
            (len(rows), sum(row["translated"] for row in rows), counted["mapName"]),
            (counted["lines"] + 1, counted["translated"] + 1, "Village"),
        )
        # An event is numbered by its own ID, which a VX Ace map's list
        # doesn't hold it at, after the name the game gives it.
        ace = copy.deepcopy(ORIGINAL)
        ace["events"] = [{**ace["events"][1], "id": 7, "name": "村長"}]
        shown = GuidedLines(self.game("ace", ace, ace), "ace", PAIR, True)
        self.assertEqual(
            {row["scene"] for row in shown.rows("Map001.json")},
            {"村長 (EV007) \u00b7 Page 1"},
        )
        with self.assertRaisesRegex(ValueError, "doesn't list this file"):
            lines.rows("Map002.json")
        # A file's rows are read once and kept, for a search across a large
        # game's files, until the file is written again.
        guided = self.game("kept", translated, original)
        first = GuidedLines(guided, "kept", PAIR, True).rows("Map001.json")
        self.assertIs(
            GuidedLines(guided, "kept", PAIR, True).rows("Map001.json"), first
        )
        retitled = {**translated, "displayName": "Hamlet"}
        write_json(guided.working.newest("Map001.json"), retitled)
        self.assertEqual(
            GuidedLines(guided, "kept", PAIR, True).rows("Map001.json")[-1][
                "translation"
            ],
            "Hamlet",
        )

    def test_lines_lists_game_code_after_its_command_apart_from_the_count(self):
        from types import SimpleNamespace

        from dazedtl.translation import left_reason
        from dazedtl.translation.guided_lines import GuidedLines

        def script(variable, text, **extra):
            return _command(122, variable, variable, 0, 4, f'"{text}"', **extra)

        # Between two messages, text Other event text reads: a variable
        # translated, one whose reply kept a kanji, so every run sends it
        # again, one not sent yet, and a comment the engine reads again for
        # its Japanese marker but sends no provider, its reply holding none,
        # and a plugin command two handlers read, each line its own.
        popup = _command(356, "PushGab LL_InfoPopupWIndowMV showWindow 金貨 3")
        original = _map(
            [
                _command(401, "変数を見てみよう。"),
                script(11, "森の奥の祠"),
                script(12, "祠"),
                script(13, "洞窟"),
                _command(108, "NW名前指定 村長"),
                popup,
                _command(401, "さようなら。"),
                _command(0),
            ]
        )
        translated = _map(
            [
                _command(401, "Let's look.", _original="変数を見てみよう。"),
                script(11, "The shrine"),
                script(12, "The 祠"),
                script(13, "洞窟"),
                _command(108, "NW名前指定 Elder"),
                popup,
                _command(401, "Goodbye.", _original="さようなら。"),
                _command(0),
            ]
        )
        on = {
            "CODE122": True,
            "CODE122_VAR_RANGES": "11-13",
            "CODE108": True,
            "CODE356": True,
        }

        def read(options):
            lines = GuidedLines(
                self.game("code", translated, original, options), "code", PAIR, True
            )
            # Maps & events' run left nothing, and Other event text's still
            # works on the file.
            lines._runs = SimpleNamespace(
                key=lambda _name, phase=None: phase,
                of=lambda _name, phase=None: (
                    {"active": True} if phase == "advanced" else None
                ),
            )
            rows = lines.rows("Map001.json")
            self.assertEqual(len({row["id"] for row in rows}), len(rows))
            reasons = [
                reason and left_reason.sentence(reason)
                for reason in lines.reasons("Map001.json")
            ]
            # A code line's type is its family, and the Type menu offers
            # only the families the options read.
            offered = lines.types()
            self.assertTrue(
                all(row["type"] == row["family"] for row in rows if row["family"])
            )
            self.assertEqual(
                [
                    key
                    for key, family in (
                        ("CODE122", "Variable assignments (122)"),
                        ("CODE356", "MV plugin commands (356)"),
                        ("CODE108", "Comment labels (108)"),
                    )
                    if family in offered
                ],
                [key for key in ("CODE122", "CODE356", "CODE108") if options[key]],
            )
            return (
                [
                    (row["label"], row.get("family"), row["source"], row["translation"])
                    for row in rows
                ],
                reasons,
                lines.code("Map001.json"),
            )

        rows, reasons, code = read(on)
        family = "Variable assignments (122)"
        plugins = "MV plugin commands (356)"
        self.assertEqual(
            rows,
            [
                ("", None, "変数を見てみよう。", "Let's look."),
                ("Variable 11", family, "森の奥の祠", "The shrine"),
                ("Variable 12", family, "祠", "The 祠"),
                ("Variable 13", family, "洞窟", None),
                ("NW名前指定", "Comment labels (108)", "村長", "Elder"),
                ("PushGab", plugins, "LL InfoPopupWIndowMV showWindow 金貨 3", None),
                ("LL_InfoPopupWIndowMV", plugins, "金貨", None),
                ("", None, "さようなら。", "Goodbye."),
            ],
        )
        self.assertEqual(
            reasons,
            [
                None,
                None,
                (
                    "Translate sends this line again on every run: its game code "
                    "still holds Japanese with the reply written in."
                ),
                "The run is still working on it.",
                None,
                "The run is still working on it.",
                "The run is still working on it.",
                None,
            ],
        )
        self.assertEqual(code, {"lines": 6, "translated": 2})
        # Off, the file lists its own lines alone, as Translate counts them.
        off = {"CODE122": False, "CODE108": False, "CODE356": False}
        rows, reasons, code = read({**on, **off})
        self.assertEqual(
            [row[2] for row in rows], ["変数を見てみよう。", "さようなら。"]
        )
        self.assertEqual((reasons, code), ([None, None], None))

    def test_a_file_without_game_code_has_no_code_lines_unread(self):
        from dazedtl.translation import file_lines
        from util.engine_options import engine_options

        settings = {
            field["key"]: field["default"]
            for field in engine_options()["rpgmakermvmz"]["fields"]
        }
        settings.update(CODE122=True, CODE108=True)

        def unread():
            raise AssertionError("The original game file or notes were read.")

        # Messages and a choice, none of which a source reads: Lines reads
        # most files of a game so, and needs neither the original nor notes.
        copy = file_lines.Copy(TRANSLATED, unread, differs=unread)
        self.assertEqual(file_lines.code("Map001.json", copy, settings), [])

    def test_a_script_pattern_that_does_not_compile_reads_no_line(self):
        from dazedtl.translation import file_lines
        from util import rpgmaker_code_text as code_text
        from util.engine_options import engine_options

        settings = {
            field["key"]: field["default"]
            for field in engine_options()["rpgmakermvmz"]["fields"]
        }
        settings.update(
            CODE355655=True, ENABLED_PATTERNS_355655=["BrokenLog", "MobNameSet"]
        )
        # A pattern that fails to compile, as this.BLogAdd's once did: its
        # line reads as none, and the file's other lines are listed still.
        document = _map(
            [
                _command(355, 'BrokenLog("村に着いた")'),
                _command(355, 'MobNameSet("村長")'),
                _command(0),
            ]
        )
        broken = {"BrokenLog": (r'BrokenLog\?(.+?"(.+?)"\)', False)}
        with patch.dict(code_text.PATTERNS_355655, broken):
            found = file_lines.code("Map001.json", file_lines.Copy(document), settings)
        self.assertEqual(
            [(line.label, line.source) for line in found], [("MobNameSet", "村長")]
        )

    def test_a_plugin_commands_reply_reads_as_its_source_was_sent(self):
        from dazedtl.translation import file_lines
        from util.engine_options import engine_options

        settings = {
            field["key"]: field["default"]
            for field in engine_options()["rpgmakermvmz"]["fields"]
        }
        settings.update(CODE356=True)
        # The engine writes a built-in handler's reply with its spaces as
        # underscores, and sends its source with a line break and its
        # underscores as spaces: Lines reads the reply so too.
        popup = "LL_InfoPopupWIndowMV showWindow"
        document = _map(
            [
                _command(356, "D_TEXT See_you 24", _original="D_TEXT またね 24"),
                _command(356, f"{popup} Old_map 3", _original=f"{popup} 古い\n地図 3"),
                _command(0),
            ]
        )
        found = file_lines.code("Map001.json", file_lines.Copy(document), settings)
        self.assertEqual(
            [(line.source, line.text, line.state) for line in found],
            [
                ("またね", "See you", "translated"),
                ("古い 地図", "Old map", "translated"),
            ],
        )

    def test_lines_keeps_text_qas_corrections_and_a_translation_file_none(self):
        from dazedtl.translation import guided_lines

        guided = self.game("qa", TRANSLATED)
        guided.working.prepare(["Map001.json"])
        game = guided.working.game_copy("Map001.json")

        def said(document):
            return document["events"][1]["pages"][0]["list"][1]["parameters"]

        def correct(text):
            held = read_json(game)
            said(held)[0] = text
            write_json(game, held)

        def carry(document, held, operations):
            self.assertEqual(operations, [{"file": "Map001.json"}])
            said(document)[0] = said(held)[0]

        def shown():
            lines = guided_lines.GuidedLines(guided, "qa", PAIR, True)
            exported = {row["id"]: row["translation"] for row in lines.lines()}
            return (
                lines.rows("Map001.json")[0]["translation"],
                exported["Map001.json#/events/1/pages/0/list/0"],
            )

        correct("Hi.\nAll well?")
        applied = {"Map001.json": [{"file": "Map001.json"}]}
        with (
            patch.object(guided_lines, "qa_corrections", return_value=applied),
            patch("util.qa.apply.carry", carry),
        ):
            # The page shows the game's corrected line, and the file a
            # translator takes away the working copy's, as before.
            self.assertEqual(shown(), ("Hi.\nAll well?", "Hello.\nHow are you?"))
            # The game's copy changing shows at the next read.
            correct("Hey.\nAll well?")
            self.assertEqual(shown()[0], "Hey.\nAll well?")
        # A file Text QA never corrected reads no game copy.
        self.assertEqual(shown()[0], "Hello.\nHow are you?")

    def test_a_database_line_is_headed_by_its_field_and_labeled_by_its_entry(self):
        from types import SimpleNamespace

        from dazedtl.translation.guided_lines import _where

        def where(name, document, *path, kind="text"):
            return _where(name, document, SimpleNamespace(paths=[path], kind=kind))

        # A database file lists a field's lines together, so the field heads
        # them and each names its entry, by its translated name once it has
        # one, beside the shipped name in the Name field's own row.
        items = [None, {"id": 1, "name": "Herb", "_original": {"name": "薬草"}}]
        self.assertEqual(
            where("Items.json", items, 1, "description"), ("Description", "Herb (1)")
        )
        # VX Ace keys its map list by ID.
        self.assertEqual(
            where("MapInfos.json", {"3": {"name": "村"}}, "3", "name"),
            ("Name", "村 (3)"),
        )
        self.assertEqual(
            where("System.json", {}, "terms", "messages", "actionFailure"),
            ("Terms \u00b7 Messages", "Action failure"),
        )
        self.assertEqual(where("System.json", {}, "gameTitle"), ("", "Game title"))
        events = [None, {"id": 1, "name": "宿屋", "list": []}]
        self.assertEqual(
            where("CommonEvents.json", events, 1, "list", 0),
            ("宿屋 (Common event 1)", ""),
        )
        troops = [None, {"id": 1, "name": "", "pages": [{"list": []}]}]
        self.assertEqual(
            where("Troops.json", troops, 1, "pages", 2, "list", 0, kind="choice"),
            ("Troop 1 \u00b7 Page 3", "Choice"),
        )

    def test_a_first_line_speaker_is_its_own_line_and_stays_one_on_apply(self):
        # The export read a first-line name and its speech as one line with
        # no speaker, so an import saved them as one text and Apply wrapped
        # the name into the speech.
        from dazedtl.translation.guided_lines import GuidedLines
        from util.rpgmaker_rewrap import Layout, fit_document

        name, speech = (
            "新米警察官",
            "「すいません‼ちょっと目を離したすきに\n　入り込みまして…‼",
        )
        english = "\"I'm sorry! They slipped in when I took my eyes off for a moment…!"
        original = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, name),
                *(_command(401, row) for row in speech.split("\n")),
                _command(0),
            ]
        )
        # As a run writes it: the name and the speech apart, each with its
        # source, the speech joined into one row.
        translated = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "Rookie Police Officer", _original=name),
                _command(401, english, _original=speech),
                _command(0),
            ]
        )
        # As an import wrote it before: one text over the rows, here all on
        # the first, which a split would read as the name.
        whole = f"Rookie Police Officer: {english}"
        joined = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, whole, _original=f"{name}\n{speech}"),
                _command(401, ""),
                _command(401, ""),
                _command(0),
            ]
        )
        on = {"FIRSTLINESPEAKERS": True}
        head = "Map001.json#/events/1/pages/0/list/0"

        def rows(guided):
            return {
                row["id"]: (
                    row["kind"],
                    row["speaker"],
                    row["source"],
                    row["translation"],
                )
                for row in GuidedLines(guided, "game", PAIR, True).lines()
            }

        expected = {
            head: ("ui", None, name, "Rookie Police Officer"),
            f"{head}~1": ("dialogue", name, speech, english),
        }
        self.assertEqual(rows(self.game("run", translated, original, on)), expected)
        # Lines heads the speech with its nameplate and the nameplate's
        # translation, which it had left out.
        shown = GuidedLines(
            self.game("run", translated, original, on), "game", PAIR, True
        )
        self.assertEqual(
            [
                (row["name"], row["source"], row["translation"])
                for row in shown.rows("Map001.json")
            ],
            [
                (
                    {"source": name, "translation": "Rookie Police Officer"},
                    speech,
                    english,
                )
            ],
        )
        self.assertEqual(
            rows(self.game("joined", joined, original, on)),
            {head: ("unknown", None, f"{name}\n{speech}", whole)},
        )
        untranslated = {key: (*row[:3], None) for key, row in expected.items()}
        theirs = self.game("theirs", original, original, on)
        self.assertEqual(rows(theirs), untranslated)
        self.assertEqual(
            rows(self.game("off", original, original)),
            {head: ("unknown", None, f"{name}\n{speech}", None)},
        )

        lines = GuidedLines(theirs, "theirs", PAIR, True)
        lines.save({key: row[3] for key, row in expected.items()}, "file.json")
        working = read_json(self.root / "theirs-work/translated/Map001.json")
        commands = working["events"][1]["pages"][0]["list"]
        self.assertEqual(
            [command.get("_original") for command in commands[1:4]],
            [name, speech, None],
        )
        self.assertEqual(rows(theirs), expected)
        fit_document(working, "Map001.json", Layout(55, 45, 60, 60, 4, "English"))
        self.assertEqual(commands[1]["parameters"], ["Rookie Police Officer"])

        # A run that wrote the name and left the speech untranslated lists the
        # speech apart, so an import writes each over its own rows; writing
        # the name over all three blanked the speech.
        half = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "Rookie Police Officer", _original=name),
                *(_command(401, row) for row in speech.split("\n")),
                _command(0),
            ]
        )
        halfway = self.game("half", half, original, on)
        self.assertEqual(
            rows(halfway),
            {head: expected[head], f"{head}~1": untranslated[f"{head}~1"]},
        )
        GuidedLines(halfway, "half", PAIR, True).save(
            {head: "Officer", f"{head}~1": english}, "file.json"
        )
        commands = read_json(self.root / "half-work/translated/Map001.json")["events"][
            1
        ]["pages"][0]["list"]
        self.assertEqual(
            [
                (command["parameters"][0], command.get("_original"))
                for command in commands[1:4]
            ],
            [("Officer", name), (english, speech), ("", None)],
        )
        # With the setting off, the speech left in Japanese is still a line
        # of its own, as Translate sends it, never part of the name's.
        toggled = self.game("toggled", half, original)
        self.assertEqual(
            rows(toggled),
            {
                head: ("unknown", None, name, "Rookie Police Officer"),
                f"{head}~1": ("unknown", None, speech, None),
            },
        )
        GuidedLines(toggled, "toggled", PAIR, True).save(
            {f"{head}~1": english}, "file.json"
        )
        commands = read_json(self.root / "toggled-work/translated/Map001.json")[
            "events"
        ][1]["pages"][0]["list"]
        self.assertEqual(
            [
                (command["parameters"][0], command.get("_original"))
                for command in commands[1:4]
            ],
            [("Rookie Police Officer", name), (english, speech), ("", None)],
        )
        # The speech alone leaves the name row as the game has it.
        alone = self.game("alone", original, original, on)
        GuidedLines(alone, "alone", PAIR, True).save(
            {f"{head}~1": english}, "file.json"
        )
        commands = read_json(self.root / "alone-work/translated/Map001.json")["events"][
            1
        ]["pages"][0]["list"]
        self.assertEqual(commands[1], _command(401, name))

        # An import before the name kept its own source wrote one over its
        # rows, a row each: it lists as a run's copy does, Apply keeps the
        # name on its row without importing again, and an import there gives
        # each text its own source.
        laid = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "Rookie Police Officer", _original=f"{name}\n{speech}"),
                _command(401, english),
                _command(401, ""),
                _command(0),
            ]
        )
        legacy = self.game("legacy", laid, original, on)
        self.assertEqual(rows(legacy), expected)
        applied = copy.deepcopy(laid)
        fit_document(
            applied,
            "Map001.json",
            Layout(55, 45, 60, 60, 4, "English"),
            reading=Reading.of(on),
        )
        self.assertEqual(
            applied["events"][1]["pages"][0]["list"][1]["parameters"],
            ["Rookie Police Officer"],
        )
        GuidedLines(legacy, "legacy", PAIR, True).save(
            {f"{head}~1": f"{english[:-1]}!"}, "file.json"
        )
        commands = read_json(self.root / "legacy-work/translated/Map001.json")[
            "events"
        ][1]["pages"][0]["list"]
        self.assertEqual(
            [command.get("_original") for command in commands[1:4]],
            [name, speech, None],
        )

    def test_a_choices_condition_clauses_stay_out_of_its_line_and_survive_an_import(
        self,
    ):
        # The export listed a choice with its plugin condition clauses, and
        # an import wrote a translation without them, so the game showed the
        # choice whatever its condition.
        from dazedtl.translation.guided_lines import GuidedLines

        japanese = ["if(s[1])はい", "いいえ en(v[3]<=50)"]
        original = _choosing(japanese)
        # As a run writes them.
        ran = _choosing(["if(s[1])Yes", "No en(v[3]<=50)"], _original=japanese)
        head = "Map001.json#/events/1/pages/0/list/0/parameters/0"
        lines = GuidedLines(self.game("ran", ran, original), "ran", PAIR, True)
        exported = [(row["source"], row["translation"]) for row in lines.lines()]
        self.assertEqual(exported, [("はい", "Yes"), ("いいえ", "No")])
        theirs = GuidedLines(
            self.game("theirs", original, original), "theirs", PAIR, True
        )
        # A translation holding a clause of its own, where the plugin reads
        # one, anywhere in it, would add a condition.
        self.assertEqual(
            list(theirs.problems({f"{head}/0": "Yes if(s[2]) now", f"{head}/1": "No"})),
            [f"{head}/0"],
        )
        # A condition mixed with a label's text stays in it, so its
        # translation keeps that one and no other.
        mixed = _choosing(["はいen(v[3]<=50)(条件)", "いいえ"])
        mixed = GuidedLines(self.game("mixed", mixed, mixed), "mixed", PAIR, True)
        self.assertEqual(
            list(
                mixed.problems(
                    {f"{head}/0": "Yesen(v[3]<=50)(cond)", f"{head}/1": "No(cond)"}
                )
            ),
            [],
        )
        self.assertEqual(
            list(mixed.problems({f"{head}/0": "Yes(cond)"})), [f"{head}/0"]
        )
        theirs.save({f"{head}/0": "Yes", f"{head}/1": "No"}, "file.json")
        working = read_json(self.root / "theirs-work/translated/Map001.json")
        choice = working["events"][1]["pages"][0]["list"][0]
        self.assertEqual(
            (choice["parameters"][0], choice["_original"]),
            (ran["events"][1]["pages"][0]["list"][0]["parameters"][0], japanese),
        )
        self.assertEqual(
            [(row["source"], row["translation"]) for row in theirs.lines()], exported
        )
        # A file exported before lists the clauses in its source: its lines
        # read as changed, so an import skips them.
        _write, summary = translation_file.matched(
            [
                {"id": f"{head}/{index}", "source": source, "translation": "Maybe"}
                for index, source in enumerate(japanese)
            ],
            {row["id"]: row for row in theirs.lines()},
            theirs.problems,
        )
        self.assertEqual(summary["changed"], 2)

    def test_apply_puts_back_the_choice_conditions_an_earlier_import_left_out(self):
        # An import before it kept them wrote if(s[1])はい as Yes, which the
        # export lists as translated, a re-import reads as unchanged and
        # Translate skips, so the game lost the condition for good.
        from types import ModuleType

        from dazedtl.compatibility.text import prepare_publication
        from dazedtl.translation import publication
        from dazedtl.translation.guided_lines import GuidedLines

        from tests.engine import replaced_modules

        japanese = ["if(s[1])はい", "いいえ en(v[3]<=50)"]
        original = _choosing(japanese)
        stripped = _choosing(["Yes", "No en(v[3]<=50)"], _original=japanese)
        guided = self.game("stripped", original, original)
        game, work = Path(guided.native["source"]), guided.working.folder
        write_json(work / "translated/Map001.json", stripped)
        # A copy whose clauses are right is published as it is.
        ran = _choosing(["if(s[1])Yes", "No en(v[3]<=50)"], _original=japanese)
        write_json(game / "data/Map002.json", original)
        write_json(work / "translated/Map002.json", ran)
        exported = [
            (row["source"], row["translation"])
            for row in GuidedLines(guided, "stripped", PAIR, True).lines()
        ]
        self.assertEqual(exported, [("はい", "Yes"), ("いいえ", "No")])

        actions = ModuleType("desktop.backend.workflow_actions")
        actions.validate_plan = lambda _plan: None
        plan = {
            "project": {
                "source": str(game),
                "data": str(game / "data"),
                "engine": "MVMZ",
            },
            "folder": str(work),
            "action": "export_selected",
            "options": {"files": ["Map001.json", "Map002.json"]},
        }
        with replaced_modules({actions.__name__: actions}):
            prepare_publication(plan)
        publication.publish(work, game, plan["publication"])
        stripped["events"][1]["pages"][0]["list"][0]["parameters"][0][0] = "if(s[1])Yes"
        self.assertEqual(read_json(game / "data/Map001.json"), stripped)
        self.assertEqual(
            (game / "data/Map002.json").read_bytes(),
            (work / "translated/Map002.json").read_bytes(),
        )

    def test_a_nameplate_names_the_speaker_of_the_text_after_it_alone(self):
        # A nameplate's speaker went on to every later text of its message,
        # so narration after the speech listed as that speaker's dialogue.
        from dazedtl.translation.guided_lines import GuidedLines

        original = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "アリス"),
                _command(401, "「やあ」"),
                _command(401, "\\SE[1]ドアが開いた。"),
                _command(0),
            ]
        )
        guided = self.game("named", original, original, {"FIRSTLINESPEAKERS": True})
        self.assertEqual(
            [
                (row["kind"], row["speaker"])
                for row in GuidedLines(guided, "named", PAIR, True).lines()
            ],
            [("ui", None), ("dialogue", "アリス"), ("unknown", None)],
        )
        # Rows the engine skips as holding nothing it sends leave the name
        # box's speaker to the text after them.
        boxed = _map(
            [
                _command(101, "", 0, 0, 2, "リリ"),
                _command(401, "……"),
                _command(401, "\\SE[1]「やめて」"),
                _command(0),
            ]
        )
        guided = self.game("boxed", boxed, boxed)
        self.assertEqual(
            [
                (row["kind"], row["speaker"])
                for row in GuidedLines(guided, "boxed", PAIR, True).lines()
            ],
            [("ui", None), ("dialogue", "リリ")],
        )

    def test_an_import_keeps_the_texts_a_writer_kept_one_source_over_apart(self):
        # Writing one text of a message a writer kept one source over left
        # the others under that source, so a text the file doesn't list took
        # the next one's Japanese and its line, and the file no longer
        # matched; and the import rewrote the Japanese of texts it didn't
        # write, without their blank rows.
        from dazedtl.translation.guided_lines import GuidedLines

        original = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "……"),
                _command(401, "\\SE[1]ああ"),
                _command(101, "", 0, 0, 2, ""),
                _command(401, "あ"),
                _command(401, ""),
                _command(401, "い"),
                _command(401, "\\SE[2]う"),
                _command(0),
            ]
        )
        laid = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "...", _original="……\n\\SE[1]ああ"),
                _command(401, "\\SE[1]Ah"),
                _command(101, "", 0, 0, 2, ""),
                _command(401, "A", _original="あ\n\nい\n\\SE[2]う"),
                _command(401, ""),
                _command(401, "I"),
                _command(401, "\\SE[2]U"),
                _command(0),
            ]
        )
        guided = self.game("laid", laid, original)
        before = [row["id"] for row in GuidedLines(guided, "laid", PAIR, True).lines()]
        head = "Map001.json#/events/1/pages/0/list"
        self.assertEqual(before, [f"{head}/0", f"{head}/3", f"{head}/3~1"])
        GuidedLines(guided, "laid", PAIR, True).save(
            {f"{head}/0": "\\SE[1]Oh", f"{head}/3~1": "\\SE[2]Oh"}, "file.json"
        )
        commands = read_json(self.root / "laid-work/translated/Map001.json")["events"][
            1
        ]["pages"][0]["list"]
        self.assertEqual(
            [
                (command.get("_original"), command.get("_rows"))
                for command in commands[1:8]
            ],
            [
                ("……", 1),
                ("\\SE[1]ああ", 1),
                (None, None),
                ("あ\n\nい", 3),
                (None, None),
                (None, None),
                ("\\SE[2]う", 1),
            ],
        )
        self.assertEqual(
            [row["id"] for row in GuidedLines(guided, "laid", PAIR, True).lines()],
            before,
        )

    def test_an_assistant_led_write_lists_and_imports_as_its_laid_message_did(self):
        # Assistant-led's writer kept one source over a name, its speech and
        # a row opening with \SE[1]; it keeps each text's own now. Keeping
        # them so by the project's speaker settings, as an import and a run
        # do, lists every line as before; Assistant-led's own split, by every
        # speaker form, lists the name apart where First-line names is off,
        # and an older file's lines there no longer match their source.
        from dazedtl.translation.guided_lines import GuidedLines
        from util.len_originals import preserve_originals, preserve_texts

        rows = ["新米警察官", "「すいません‼", "　入り込みまして…‼", "\\SE[1]またね。"]
        english = ["Rookie Officer", "\"I'm sorry!", 'They slipped in!"', "\\SE[1]Bye."]

        def page(values):
            return _map(
                [
                    _command(101, "", 0, 0, 2, ""),
                    *(_command(401, value) for value in values),
                    _command(0),
                ]
            )

        original = page(rows)
        laid = preserve_originals(page(rows), page(english), filename="Map001.json")
        written = preserve_texts(page(rows), page(english), filename="Map001.json")
        head = "Map001.json#/events/1/pages/0/list/0"

        def lines(name, document, options):
            guided = self.game(name, document, original, options)
            return {
                row["id"].removeprefix(head): (row["source"], row["translation"])
                for row in GuidedLines(guided, name, PAIR, True).lines()
            }

        speech = "\n".join(rows[1:3])
        for options in ({}, {"FIRSTLINESPEAKERS": True}):
            reading = Reading.of(options)
            before = lines(f"laid{len(options)}", laid, options)
            kept = copy.deepcopy(laid)
            for _path, commands in blocks.command_lists(kept):
                blocks.keep_texts(commands, reading)
            self.assertEqual(lines(f"kept{len(options)}", kept, options), before)
            after = lines(f"written{len(options)}", written, options)
            if options:
                self.assertEqual(after, before)
            else:
                self.assertEqual(
                    (before[""][0], after[""][0], after["~1"][0]),
                    (f"{rows[0]}\n{speech}", rows[0], speech),
                )
        # An import writes the speech over its own rows, under its own
        # source, and leaves the name's.
        guided = self.game("import", written, original, {})
        GuidedLines(guided, "import", PAIR, True).save(
            {f"{head}~1": '"Sorry! They got in!"'}, "file.json"
        )
        commands = read_json(self.root / "import-work/translated/Map001.json")[
            "events"
        ][1]["pages"][0]["list"]
        self.assertEqual(
            [(blocks.text(row), row.get("_original")) for row in commands[1:5]],
            [
                (english[0], rows[0]),
                ('"Sorry! They got in!"', speech),
                ("", None),
                (english[3], rows[3]),
            ],
        )

    def test_a_messages_texts_list_alike_in_every_copy_and_import_as_a_run_writes(self):
        # The export read a message's parts by its sources: a row the engine
        # sends apart, opening with a code, listed as one line in an
        # untranslated copy and two in a translated one; a run that left its
        # later rows in Japanese listed them with its first text, so an
        # import blanked them; an import kept a blank row in a source no
        # other copy has; and a nameplate after the first text stayed in the
        # line before it.
        from dazedtl.translation.guided_lines import GuidedLines
        from util.rpgmaker_rewrap import Layout, fit_document

        first, later, name, speech = (
            "こんにちは。\n元気？",
            "\\SE[1]よろしく。\nまたね。",
            "\\F[tt07]アリス",
            "「やあ」",
        )
        original = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, "こんにちは。"),
                _command(401, ""),
                _command(401, "元気？"),
                *(_command(401, row) for row in later.split("\n")),
                _command(401, name),
                _command(401, speech),
                _command(0),
            ]
        )
        english = (
            "Hello.\nHow are you?",
            "\\SE[1]Nice to meet you.\nSee you.",
            "\\F[tt07]Alice",
            '"Hi."',
        )
        run = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                *(
                    _command(401, text, _original=source)
                    for text, source in zip(english, (first, later, name, speech))
                ),
                _command(0),
            ]
        )
        partly = _map(
            [
                _command(101, "", 0, 0, 2, ""),
                _command(401, english[0], _original=first),
                *(_command(401, row) for row in later.split("\n")),
                _command(401, name),
                _command(401, speech),
                _command(0),
            ]
        )
        on = {"FIRSTLINESPEAKERS": True}
        head = "Map001.json#/events/1/pages/0/list/0"
        ids = (head, f"{head}~1", f"{head}~2", f"{head}~3")
        kinds = (
            ("unknown", None),
            ("unknown", None),
            ("ui", None),
            ("dialogue", "アリス"),
        )

        def rows(guided):
            return {
                row["id"]: (
                    row["kind"],
                    row["speaker"],
                    row["source"],
                    row["translation"],
                )
                for row in GuidedLines(guided, "game", PAIR, True).lines()
            }

        def listed(translations):
            return {
                identity: (*kind, source, translation)
                for identity, kind, source, translation in zip(
                    ids, kinds, (first, later, name, speech), translations
                )
            }

        self.assertEqual(rows(self.game("run", run, original, on)), listed(english))
        theirs = self.game("theirs", original, original, on)
        self.assertEqual(rows(theirs), listed((None,) * 4))
        half = self.game("half", partly, original, on)
        self.assertEqual(rows(half), listed((english[0], None, None, None)))

        # Writing the first text again leaves the run's Japanese rows; the
        # later one keeps its own source.
        GuidedLines(half, "half", PAIR, True).save(
            {head: "Hi there.\nHow are you?", f"{head}~1": english[1]}, "file.json"
        )
        commands = read_json(self.root / "half-work/translated/Map001.json")["events"][
            1
        ]["pages"][0]["list"]
        self.assertEqual(
            [
                (blocks.text(command), command.get("_original"))
                for command in commands[1:6]
            ],
            [
                ("Hi there.\nHow are you?", first),
                ("\\SE[1]Nice to meet you.", later),
                ("See you.", None),
                (name, None),
                (speech, None),
            ],
        )

        # Imported, each text keeps its source on its first row, and the copy
        # lists and fits as the run's.
        GuidedLines(theirs, "theirs", PAIR, True).save(
            dict(zip(ids, english)), "f.json"
        )
        working = read_json(self.root / "theirs-work/translated/Map001.json")
        commands = working["events"][1]["pages"][0]["list"]
        self.assertEqual(
            [command.get("_original") for command in commands[1:8]],
            [first, None, None, later, None, name, speech],
        )
        self.assertEqual(rows(theirs), listed(english))

        def shown(document):
            fit_document(
                document,
                "Map001.json",
                Layout(30, 30, 60, 60, 4, "English"),
                reading=Reading.of(on),
            )
            return [
                row
                for command in document["events"][1]["pages"][0]["list"]
                if command["code"] == 401
                for row in blocks.text(command).split("\n")
                if row
            ]

        self.assertEqual(shown(working), shown(copy.deepcopy(run)))
        self.assertEqual(shown(working)[2], "\\SE[1]Nice to meet you.")


class ActorChangeTests(unittest.TestCase):
    def test_maps_and_events_translate_the_actor_changes_findings_turn_on(self):
        # Event text sources decide name, nickname and profile changes, and
        # Maps & events translates and counts only those they turn on, but
        # for the names of an actor the game tests.
        from dazedtl.translation import file_lines
        from util.rpgmaker_profiles import phase_options
        from util.rpgmaker_scope import Names

        def step(code, *parameters):
            return {"code": code, "indent": 0, "parameters": list(parameters)}

        page = [
            step(320, 1, "アレックス"),
            step(320, 3, "通常立ち"),
            step(324, 1, "勇者"),
            step(0),
        ]
        game = {"events": [None, {"id": 1, "pages": [{"list": page}]}]}
        found = {"CODE320": True, "CODE324": False, "CODE325": False}
        for options, counted in (
            ({}, 0),
            ({"CODE320": False, "CODE324": False, "CODE325": False}, 0),
            (found, 1),
            ({**found, "CODE324": True}, 2),
        ):
            run = phase_options(options, "dialogue", False, False)
            self.assertEqual(
                [run.get(key) is True for key in ("CODE320", "CODE324")],
                [options.get(key) is True for key in ("CODE320", "CODE324")],
            )
            self.assertEqual(
                file_lines.count(
                    "Map001.json",
                    game,
                    "dialogue",
                    frozenset(),
                    actors=Names.of(options, frozenset({3})),
                )["lines"],
                counted,
            )
