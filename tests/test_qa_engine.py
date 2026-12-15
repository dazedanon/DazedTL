"""Text QA's engine: its mechanical rules, and its pipeline on a generated game."""

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.engine import engine_module
from tests.probe import Probe

# The journeys run in their own interpreters, alongside the rest of the suite,
# because the engine's `util` package would clash with the fakes other tests
# install.
probe = Probe("qa_engine.py")
declines = Probe("qa_declines.py")
scenes = Probe("qa_scene.py")
interface = Probe("qa_interface.py")
glossary = Probe("qa_glossary.py")
reviewed = Probe("qa_reviewed.py")
voices = Probe("qa_voice.py")
unit_lines = Probe("qa_units.py")
manifest = engine_module("util/rpgmaker_qa_manifest.py")
verify = engine_module("util/rpgmaker_qa_verify.py")
preflight = engine_module("util/rpgmaker_qa_preflight.py")
lint = engine_module("util/rpgmaker_qa_lint.py")
checks = engine_module("util/rpgmaker_qa_checks.py")
headers = engine_module("util/rpgmaker_header_check.py")
pronouns = engine_module("util/qa/pronouns.py")
pace = engine_module("util/qa/pace.py")
apply = engine_module("util/qa/apply.py")

WORDS = (
    "りんご",
    "みかん",
    "さくら",
    "うみ",
    "やま",
    "かぜ",
    "ほし",
    "つき",
    "はな",
    "くも",
)


def box(name, *lines, face=""):
    return [
        {"code": 101, "parameters": [face, 0, 0, 2, name]},
        *({"code": 401, "parameters": [line]} for line in lines),
    ]


def header_game():
    """Scenes in one game's conventions, with a slip of each kind beside the
    ordinary boxes each rule must leave alone."""
    arina = lambda word: box("アリナ", f"あたし、{word}が好きだよ！♥", face="arina")
    yuki = lambda word: box("ユーキ", f"ぼくは{word}が苦手なんだよね…", face="yuki")
    narration = lambda word: box("", f"{word}の部屋は静かだった。")
    effect = lambda word, name="": box(name, f"\\NK[1]{word}ぬちゅ\\NK[0]")
    common = [
        command
        for word in WORDS
        for command in (
            *arina(word),
            *box("アリナ", f"あたしも{word}を見たよ！♥", face="arina"),
            *box("アリナ", f"\\C[2]あたし\\C[0]、{word}が欲しいな！♥", face="arina"),
            *box("エリカ", f"私は{word}が好きよ！", face="erika"),
            *box("旅人", f"{word}を探しているの。", face="traveler"),
            *yuki(word),
            *narration(word),
            *effect(word),
            *effect(word),
            *effect(word),
            # A speaker who calls themself by name does it on purpose, even
            # when others call them the same.
            *box("ミナ", f"ミナちゃんはね、{word}が好き！", face="mina"),
            *box("エリカ", f"ミナちゃん、{word}よ！", face="erika"),
        )
    ]
    pages = [
        common,
        [
            *box("ユーキ", "ぼくもりんごが好きだよ！", face="arina"),  # face
            *box("ユーキ", "アリナちゃん、また明日ね…", face="yuki"),
            *box(
                "アリナ", "アリナちゃん、いらっしゃい！", face="arina"
            ),  # self-address, said as ユーキ says it
            *box("ユーキ", "私、もう帰るね…♥", face="yuki"),  # pronoun
            *effect("さくら", "ユーキ"),  # sound-effect
            *box("", "あたし、もうだめだよ！♥"),  # unnamed-line
            *arina("やま"),
            *yuki("ほし"),
        ],
        [
            # Names before a reveal, one shared by several characters, an
            # alias that recurs with another's face, a speaker naming or
            # introducing themself, 私 from a speaker who says あたし, a
            # pronoun no one in the scene says, unnamed speech and narration
            # between named boxes, and named boxes beside them.
            *box("謎の少年", "ぼくは誰でしょう…", face="yuki"),
            *box("？？？", "ぼくは誰でしょう…", face="yuki"),
            *box("？？？", "私は誰かしら…", face="erika"),
            *box("？？？", "ミナは誰でしょう！", face="mina"),
            *[
                command
                for word in WORDS[:3]
                for command in box("旅人", f"{word}を探しているの。", face="arina")
            ],
            *box("ユーキ", "おれについて来い！なんてね", face="yuki"),
            *box("エリカ", "ユーキ…どこ？", face="erika"),
            *box("ユーキ", "ユーキ、参上！", face="yuki"),
            *box("ユーキ", "エリカ様、お願い！", face="yuki"),
            *box("アリナ", "エリカちゃん、おはよう！♥", face="arina"),
            *box("エリカ", "このエリカ様に任せなさい！", face="erika"),
            *box("エリカ", "エリカちゃん、言うな！", face="erika"),
            *box("アリナ", "アリナはね、元気だよ！", face="arina"),
            *box("アリナ", "アリナちゃんがお手伝いするね！", face="arina"),
            *box("エリカ", "私はりんごが好きよ！", face="erika"),
            *box("アリナ", "私もりんごが好きだよ！♥", face="arina"),
            *box("アリナ", "\\C[2]あたし\\C[0]もだよ！♥", face="arina"),
            *box("", "あたし、うみに行きたいな！♥"),
            *arina("かぜ"),
            *narration("つき"),
            *effect("ほし", "アリナ"),
            *yuki("はな"),
            *effect("くも", "アリナ"),
            *arina("くも"),
        ],
    ]
    return {"events": [None, {"id": 1, "pages": [{"list": page} for page in pages]}]}


class QAEngineTests(unittest.TestCase):
    def test_review_journey_gates_and_findings(self):
        returncode, output = probe.result()
        self.assertEqual(returncode, 0, output)

    def test_declined_items_stay_within_their_helper(self):
        returncode, output = declines.result()
        self.assertEqual(returncode, 0, output)

    def test_a_waiting_bundle_says_which_reviewer_may_claim_it(self):
        # Only the two reviewers that wrote an editorial bundle's corrections
        # ran, so it waits for a name of its own; another waits for the one
        # that did not write it, and a declined one for another helper.
        def row(bundle, status="pending", **fields):
            return {"id": bundle, "status": status, "item_count": 1, **fields}

        checkpoint = {
            "stage": "editorial",
            "workers": {"deep-a": {}, "sweep-a": {}},
            "deep": {"bundles": [row("deep-0001", "accepted", assigned_to="deep-a")]},
            "sweep": {
                "bundles": [row("sweep-0001", "accepted", assigned_to="sweep-a")]
            },
            "editorial": {
                "bundles": [
                    row("editorial-0001", authors=["deep-a", "sweep-a"]),
                    row("editorial-0002", authors=["deep-a"]),
                    row(
                        "editorial-0003",
                        declined_by=["sweep-a"],
                        declined_helpers=["default"],
                    ),
                ]
            },
        }
        found = pace.waiting(checkpoint, pace.handed_out("editorial"))
        self.assertEqual(found.new_name, ["editorial-0001"])
        self.assertEqual(
            (found.claimable, found.claimers), (["editorial-0002"], ["sweep-a"])
        )
        self.assertEqual(found.declined, ["editorial-0003"])
        held = pace.holds(checkpoint, ["editorial"])
        self.assertIn("1 for a reviewer under a new name (editorial-0001)", held)
        self.assertIn("1 that only sweep-a may claim with next (editorial-0002)", held)
        self.assertIn("(editorial-0003)", held)
        # Set aside on request, the declined bundle holds nothing.
        self.assertNotIn("editorial-0003", pace.holds(checkpoint, ["editorial"], True))

    def test_a_worker_of_a_kind_takes_only_bundles_of_its_kind(self):
        def row(bundle, status="pending", **fields):
            return {"id": bundle, "status": status, "item_count": 1, **fields}

        screener = pace.Reviewer("screen-1", "default", "screening")
        checker = pace.Reviewer("review-1", "default", "review")
        unkinded = pace.Reviewer("rev-1", "default")
        screen = row("screen-0002")
        check = row(
            "screen-0001-c1", check_of="screen-0001", independent_of=["screen-1"]
        )
        deep = row("deep-0001")
        # A check of a screening worker's lines is a review worker's, and a
        # worker that gave no kind, as before kinds, takes either.
        self.assertIn(
            "screen-1 is a screening worker, and screen-0001-c1 is for a review worker",
            pace.refusal("screen", check, screener),
        )
        self.assertIn(
            "is for a screening worker", pace.refusal("screen", screen, checker)
        )
        self.assertIn("is for a review worker", pace.refusal("deep", deep, screener))
        self.assertTrue(
            pace.may_claim("screen", check, checker)
            and pace.may_claim("screen", screen, screener)
            and pace.may_claim("screen", screen, unkinded)
            and pace.may_claim("deep", deep, unkinded)
        )
        # A declined screen waits for a screening worker on another helper.
        declined = row(
            "screen-0003", declined_by=["screen-1"], declined_helpers=["default"]
        )
        self.assertTrue(
            pace.may_claim("screen", declined, pace.Reviewer("o", "codex", "screening"))
        )
        self.assertFalse(
            pace.may_claim("screen", declined, pace.Reviewer("o", "codex", "review"))
        )
        self.assertFalse(pace.may_claim("screen", declined, screener))

        # Only screening workers started: the check and the early deep bundle
        # wait for a review worker, which status counts and the wait names, and
        # a stalled screen for any other screening worker.
        long_ago = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        checkpoint = {
            "stage": "screen",
            "workers": {
                "screen-1": {"kind": "screening"},
                "screen-2": {"kind": "screening", "last_seen": long_ago},
            },
            "screen": {
                "total_items": 3,
                "accepted_items": 1,
                "bundles": [
                    row("screen-0001", "accepted", assigned_to="screen-1"),
                    check,
                    screen,
                    row(
                        "screen-0004",
                        "assigned",
                        assigned_to="screen-2",
                        assigned_at=long_ago,
                    ),
                ],
            },
            "deep": {"bundles": [deep]},
        }
        found = pace.waiting(checkpoint, pace.handed_out("screen"))
        self.assertEqual(found.unstaffed, ["screen-0001-c1", "deep-0001"])
        self.assertEqual(found.claimable, ["screen-0002", "screen-0004"])
        held = pace.holds(checkpoint, pace.handed_out("screen"))
        self.assertIn(
            "2 that any screening worker may claim with next (screen-0002, screen-0004)",
            held,
        )
        self.assertIn(
            "2 for a review worker (screen-0001-c1, deep-0001), and no review "
            "worker has started: start one",
            held,
        )
        # Two targets left to screen and two to check: two workers of each.
        self.assertEqual(
            pace._kinds(pace._work_left(checkpoint), found),
            {
                "screening": {"workers": 2, "claimable": 2},
                "review": {"workers": 2, "claimable": 0},
            },
        )
        # Observations, such as the playtest's, reopen deep review once only
        # review workers ran in it: they take it, and every worker is theirs.
        checkpoint["stage"] = "deep"
        checkpoint["workers"]["review-1"] = {"kind": "review"}
        checkpoint["screen"]["bundles"] = [checkpoint["screen"]["bundles"][0]]
        checkpoint["screen"]["accepted_items"] = 3
        checkpoint["deep"] = {"total_items": 1, "accepted_items": 0, "bundles": [deep]}
        found = pace.waiting(checkpoint, pace.handed_out("deep"))
        self.assertEqual(
            pace.holds(checkpoint, ["deep"]),
            "the deep stage waits for 1 bundle: 1 that any review worker may "
            "claim with next (deep-0001)",
        )
        self.assertEqual(
            pace._kinds(pace._work_left(checkpoint), found),
            {
                "screening": {"workers": 0, "claimable": 0},
                "review": {"workers": 4, "claimable": 1},
            },
        )

    def test_status_shares_four_workers_by_the_work_of_each_kind(self):
        self.assertEqual(
            pace._staffing({"screening": 300.0, "review": 100.0}),
            {"screening": 3, "review": 1},
        )
        # Each kind with work left keeps a worker, and a kind without none.
        self.assertEqual(
            pace._staffing({"screening": 10.0, "review": 1000.0}),
            {"screening": 1, "review": 3},
        )
        self.assertEqual(
            pace._staffing({"screening": 0.0, "review": 50.0}),
            {"screening": 0, "review": 4},
        )
        # A bundle that waits keeps one of its kind, though no work is counted.
        self.assertEqual(
            pace._staffing({"screening": 0.0, "review": 0.0}, {"review"}),
            {"screening": 0, "review": 4},
        )
        self.assertEqual(
            pace._staffing({"screening": 0.0, "review": 0.0}),
            {"screening": 0, "review": 0},
        )

    def test_time_left_follows_the_slower_kind(self):
        # One screening worker took screens one at a time while three review
        # workers checked them, four bundles at once in all: the screening
        # left goes at one bundle at a time, though workers of no kind would
        # share it.
        now = datetime.now(UTC)

        def took(bundle, worker, start, **fields):
            return {
                "id": bundle,
                "status": "accepted",
                "item_count": 10,
                "assigned_to": worker,
                "assigned_at": (now - timedelta(minutes=start)).isoformat(),
                "accepted_at": (now - timedelta(minutes=start - 2)).isoformat(),
                **fields,
            }

        rows = []
        for index in range(6):
            screened = f"screen-{index:04d}"
            rows.append(took(screened, "screen-1", 13 - 2 * index))
            rows += [
                took(
                    f"{screened}-c{n}", f"review-{n}", 13 - 2 * index, check_of=screened
                )
                for n in (1, 2, 3)
            ]
        seen = {"last_seen": now.isoformat()}
        checkpoint = {
            "workers": {
                "screen-1": {**seen, "kind": "screening"},
                **{f"review-{n}": {**seen, "kind": "review"} for n in (1, 2, 3)},
            },
            "screen": {"bundles": rows, "total_items": 70, "accepted_items": 60},
        }
        kinded = pace._estimate(checkpoint)
        # Ten targets to screen and three to check, twelve seconds each.
        self.assertEqual(kinded["remaining"]["screen"], 13)
        self.assertEqual(kinded["in_review_at_once"], 4.0)
        self.assertEqual(kinded["eta_seconds"], 10 * 12)
        for record in checkpoint["workers"].values():
            del record["kind"]
        self.assertEqual(pace._estimate(checkpoint)["eta_seconds"], round(13 * 12 / 4))

        # A helper that runs one worker at a time: workers of both kinds took
        # turns, so a bundle waits while they do, and the time left is all of
        # the work one bundle at a time.
        turns = []
        for index in range(6):
            screened = f"screen-{index:04d}"
            turns.append(took(screened, "screen-1", 25 - 4 * index))
            turns.append(
                took(f"{screened}-c1", "review-1", 23 - 4 * index, check_of=screened)
            )
        turns.append({"id": "screen-0099", "status": "pending", "item_count": 10})
        checkpoint["screen"]["bundles"] = turns
        checkpoint["workers"] = {
            "screen-1": {**seen, "kind": "screening"},
            "review-1": {**seen, "kind": "review"},
        }
        alone = pace._estimate(checkpoint)
        self.assertTrue(alone["one_at_a_time"], alone)
        self.assertEqual(alone["in_review_at_once"], 1.0)
        self.assertEqual(alone["eta_seconds"], 13 * 12, alone)

    def test_scene_corrections_apply_and_undo_as_one(self):
        returncode, output = scenes.result()
        self.assertEqual(returncode, 0, output)

    def test_squeezed_screen_text_is_reviewed_on_its_captures(self):
        returncode, output = interface.result()
        self.assertEqual(returncode, 0, output)

    def test_glossary_fixes_only_renderings_and_applies_accepted_ones(self):
        returncode, output = glossary.result()
        self.assertEqual(returncode, 0, output)

    def test_earlier_reviews_leave_only_changed_text(self):
        returncode, output = reviewed.result()
        self.assertEqual(returncode, 0, output)

    def test_a_speakers_lines_are_read_across_scenes_and_corrected(self):
        returncode, output = voices.result()
        self.assertEqual(returncode, 0, output)

    def test_an_assistant_led_games_units_are_reviewed_as_a_game_is(self):
        # Text QA read RPG Maker data alone, so an Assistant-led game on any
        # other engine got only the text-only checks, and Char's voice drift
        # in Labyrinth City Asylum stayed until a separate review.
        returncode, output = unit_lines.result()
        self.assertEqual(returncode, 0, output)

    def test_the_inventory_and_its_verifier_read_one_mechanical_rule(self):
        # A flag changed in one of two copies of the rule failed every new
        # inventory with "mechanical evidence mismatch", so QA could not prepare.
        rule = manifest.mechanical.evidence

        def changed(*arguments):
            value = rule(*arguments)
            return {**value, "flags": [*value["flags"], "changed-rule"]}

        commands = [
            {"code": 101, "parameters": ["", 0, 0, 2, ""]},
            {"code": 401, "parameters": ["Hello."], "_original": "こんにちは。"},
            {"code": 0, "parameters": []},
        ]
        game = {"events": [None, {"id": 1, "pages": [{"list": commands}]}]}
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(manifest.mechanical, "evidence", changed),
        ):
            data = Path(folder)
            (data / "Map001.json").write_text(
                json.dumps(game, ensure_ascii=False), encoding="utf-8"
            )
            built = manifest.build_manifest(data, "release")
            verified = verify.verify_manifest(data, built)
        self.assertTrue(verified["valid"], verified["errors"])
        (record,) = built["records"]
        self.assertIn("changed-rule", record["mechanical"]["flags"])

    def test_a_laid_name_and_its_speech_are_reviewed_and_corrected_apart(self):
        # Assistant-led's writer laid one source over a name on its own row
        # and its speech, which QA read as one record, so a correction was
        # fitted as one text and the name wrapped into the speech. From rules
        # version 5 each text is a record of its own, as the writer now keeps
        # them; a task of an earlier version reads and applies as it did.
        from util import rpgmaker_blocks as blocks
        from util.game_settings import normalize_wrap_widths
        from util.len_originals import preserve_originals, preserve_texts
        from util.qa import apply, fitting, prepare
        from util.qa.schema import CORRECTION_MAP_SCHEMA, _canonical_bytes, _sha256

        rows = [
            "新米警察官",
            "「すいません‼ちょっと目を離したすきに",
            "　入り込みまして…‼",
        ]
        english = [
            "Rookie Officer",
            "\"I'm sorry! They slipped in",
            'when I looked away...!"',
        ]

        def game(values):
            return {
                "events": [
                    None,
                    {
                        "id": 1,
                        "pages": [
                            {
                                "list": [
                                    {"code": 101, "parameters": ["", 0, 0, 2, ""]},
                                    *(
                                        {"code": 401, "parameters": [row]}
                                        for row in values
                                    ),
                                    {"code": 0, "parameters": []},
                                ]
                            }
                        ],
                    },
                ]
            }

        laid = preserve_originals(game(rows), game(english), filename="Map001.json")
        written = preserve_texts(game(rows), game(english), filename="Map001.json")
        layout = {"widths": normalize_wrap_widths({"width": 30, "faceWidth": 30})}
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder, "data")
            data.mkdir()
            path = data / "Map001.json"

            def inventory(document, rules):
                path.write_text(json.dumps(document, ensure_ascii=False), "utf-8")
                built = manifest.build_manifest(data, "release", rules)
                verified = verify.verify_manifest(data, built, rules)
                self.assertTrue(verified["valid"], verified["errors"])
                return built

            def lines(built):
                return [
                    (record["source"], record["live_pointers"])
                    for record in built["records"]
                ]

            def corrected(built, rules, replacements):
                task = {
                    "data_root": str(data),
                    "focus": "release",
                    "manifest_sha256": built["content_sha256"],
                    "rules_version": rules,
                }
                operations = []
                for record in built["records"]:
                    if record["source"] not in replacements:
                        continue
                    pointers = record["live_pointers"]
                    operations.append(
                        {
                            "finding_id": f"QA-{len(operations) + 1:04d}",
                            "identity": record["identity"],
                            "file": record["file"],
                            "live_pointers": pointers,
                            "live_transform": record["live_transform"],
                            "expected": record["live"],
                            "replacement": fitting._written(
                                record, replacements[record["source"]], layout
                            ),
                            "allowed_flags": [],
                            "message": len(pointers) > 1,
                        }
                    )
                document = {
                    "schema": CORRECTION_MAP_SCHEMA,
                    "manifest_sha256": built["content_sha256"],
                    "operations": operations,
                }
                document["content_sha256"] = _sha256(_canonical_bytes(document))
                Path(folder, "inventory.json").write_text(json.dumps(built), "utf-8")
                regression = apply.apply_loaded_correction_map(
                    Path(folder),
                    task,
                    document,
                    built,
                    dry_run_name="dry-run.json",
                    regression_name="regression.json",
                )
                self.assertTrue(regression["valid"], regression["errors"])
                commands = json.loads(path.read_text("utf-8"))["events"][1]["pages"][0]
                return [
                    (blocks.text(row), row.get("_original"))
                    for row in commands["list"][1:4]
                ]

            pointer = "/events/1/pages/0/list/{}/parameters/0".format
            speech = "\n".join(rows[1:])
            # The task of an earlier version reads the message as one line.
            self.assertEqual(
                lines(inventory(laid, 4)),
                [("\n".join(rows), [pointer(1), pointer(2), pointer(3)])],
            )
            # Now each text is a line, as the writer keeps them.
            self.assertEqual(
                lines(inventory(laid, 5)),
                [(rows[0], [pointer(1)]), (speech, [pointer(2), pointer(3)])],
            )
            self.assertEqual(lines(inventory(written, 5)), lines(inventory(laid, 5)))
            # A blank first row before a row opening with \SE[1] is the
            # game's own, so no record holds an empty source QA can't read,
            # laid or written.
            blank = ["", "\\SE[1]またね。"]
            for document in (
                preserve_originals(
                    game(blank), game(["", "\\SE[1]Bye."]), filename="Map001.json"
                ),
                preserve_texts(
                    game(blank), game(["", "\\SE[1]Bye."]), filename="Map001.json"
                ),
            ):
                self.assertEqual(
                    lines(inventory(document, 5)), [(blank[1], [pointer(2)])]
                )
            # The game's text a task of the earlier version reviewed still
            # reads as it was, so the task stays current.
            reviewed = prepare.text_digest(inventory(laid, 4))
            self.assertEqual(prepare.game_text(data, "release", rules=4), reviewed)
            # A correction of each is fitted apart: the speech wraps in its
            # own rows and the name keeps its row. The game then keeps each
            # text's source.
            sorry = '"I\'m so sorry! They slipped in while I looked away!"'
            self.assertEqual(
                corrected(
                    inventory(laid, 5), 5, {rows[0]: "New Officer", speech: sorry}
                ),
                [
                    ("New Officer", rows[0]),
                    ("\"I'm so sorry! They slipped", speech),
                    ('in while I looked away!"', None),
                ],
            )
            # A correction an earlier version's task made over the message
            # still applies to it as one text, leaving it laid.
            whole = "\n".join(rows)
            self.assertEqual(
                corrected(inventory(laid, 4), 4, {whole: f"New Officer\n{sorry}"})[0][
                    1
                ],
                whole,
            )

    def test_names_and_notices_read_as_guided_reads_them_from_rules_6(self):
        # Assistant-led's writer and Text QA read \N[2] or ？？？ before speech
        # as text and a coloured notice as a speaker, where Guided runs read
        # the name as one and the notice as text, so voice review left such
        # speech unnamed. From rules version 6 QA reads them as Guided does;
        # a task of an earlier version reads as it was made.
        from util import rpgmaker_blocks as blocks
        from util.len_originals import (
            preserve_originals,
            preserve_texts,
            write_rpgmaker_json,
        )
        from util.qa import apply, selection
        from util.qa.schema import CORRECTION_MAP_SCHEMA, _canonical_bytes, _sha256

        def game(values):
            listed = [{"code": 401, "parameters": [row]} for row in values]
            commands = [{"code": 101, "parameters": ["", 0, 0, 2, ""]}, *listed]
            page = {"list": [*commands, {"code": 0, "parameters": []}]}
            return {"events": [None, {"id": 1, "pages": [page]}]}

        notice = "\\c[20]研究所内に異形生命体が放牧されました。\\c[0]"
        speech = "「待ってよ！」"
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder, "data")
            data.mkdir()

            def records(document, rules):
                path = data / "Map001.json"
                path.write_text(json.dumps(document, ensure_ascii=False), "utf-8")
                built = manifest.build_manifest(data, "release", rules)
                verified = verify.verify_manifest(data, built, rules)
                self.assertTrue(verified["valid"], verified["errors"])
                return built["records"]

            for rows, english, earlier, now in (
                (["\\N[2]", speech], ["\\N[2]", '"Wait!"'], 1, 2),
                (["？？？", speech], ["???", '"Wait!"'], 1, 2),
                (
                    [notice, "気をつけて。"],
                    ["\\c[20]Lifeforms roam.\\c[0]", "Careful."],
                    2,
                    1,
                ),
            ):
                laid = preserve_originals(
                    game(rows), game(english), filename="Map001.json"
                )
                self.assertEqual(len(records(laid, 5)), earlier, rows)
                read = records(laid, 6)
                self.assertEqual(len(read), now, rows)
                # The speech after a name is that name's in voice review.
                named = [speaker for _record, speaker in selection._speeches(read)]
                self.assertEqual(named, [rows[0]] if now == 2 else [], rows)
                # Assistant-led's writer keeps each text its own source so,
                # and both versions read what it wrote.
                written = preserve_texts(
                    game(rows), game(english), filename="Map001.json"
                )
                kept = [
                    row.get("_original")
                    for row in written["events"][1]["pages"][0]["list"][1:3]
                ]
                self.assertEqual(kept, rows if now == 2 else ["\n".join(rows), None])
                for rules in (5, 6):
                    records(written, rules)
                if now == 1:
                    continue
                # A correction a task of the earlier version applied over the
                # name and its speech stays when Assistant-led writes the
                # file again, keeping them apart now.
                (line,) = records(laid, 5)
                operation = {
                    "finding_id": "QA-0001",
                    "file": "Map001.json",
                    "rules": 5,
                    "message": True,
                    "allowed_flags": [],
                    "expected": line["live"],
                    "replacement": f'{english[0]}\n"Thou art late."',
                    **{
                        key: line[key]
                        for key in ("identity", "live_pointers", "live_transform")
                    },
                }
                applied = game(english)
                applied["events"][1]["pages"][0]["list"][2]["parameters"] = [
                    '"Thou art late."'
                ]
                applied = preserve_originals(
                    game(rows), applied, filename="Map001.json"
                )
                target = data / "Map001.json"
                target.write_text(json.dumps(applied, ensure_ascii=False), "utf-8")
                staged = {"source": game(rows), "staged": game(english)}
                for name, document in staged.items():
                    Path(folder, f"{name}.json").write_text(
                        json.dumps(document, ensure_ascii=False), "utf-8"
                    )
                kept = write_rpgmaker_json(
                    Path(folder, "source.json"),
                    Path(folder, "staged.json"),
                    target,
                    corrections=[operation],
                )
                listed = json.loads(target.read_bytes())["events"][1]["pages"][0][
                    "list"
                ]
                self.assertEqual(
                    (kept.get("text_qa_kept"), blocks.text(listed[2])),
                    (1, '"Thou art late."'),
                    rows,
                )
                # Its task still undoes it, reading the texts the writer
                # split as the line it reviewed; the check that the game
                # still holds every line the task read failed every apply
                # and undo of the task once the file was written again.
                rewritten = target.read_bytes()
                target.write_text(json.dumps(laid, ensure_ascii=False), "utf-8")
                built = manifest.build_manifest(data, "release", 5)
                target.write_bytes(rewritten)
                Path(folder, "inventory.json").write_text(json.dumps(built), "utf-8")
                task = {
                    "data_root": str(data),
                    "focus": "release",
                    "manifest_sha256": built["content_sha256"],
                    "rules_version": 5,
                }
                undo = {
                    **operation,
                    "expected": operation["replacement"],
                    "replacement": operation["expected"],
                }
                document = {
                    "schema": CORRECTION_MAP_SCHEMA,
                    "manifest_sha256": built["content_sha256"],
                    "operations": [undo],
                }
                document["content_sha256"] = _sha256(_canonical_bytes(document))

                def undone(before):
                    return apply.apply_loaded_correction_map(
                        Path(folder),
                        task,
                        document,
                        before,
                        dry_run_name="dry-run.json",
                        regression_name="regression.json",
                    )

                # A line the game no longer holds still fails it.
                gone = {**built["records"][0], "identity": "Map001.json#/gone@0"}
                with self.assertRaisesRegex(apply.RegressionError, "coverage"):
                    undone({**built, "records": [*built["records"], gone]})
                self.assertTrue(undone(built)["valid"], rows)
                listed = json.loads(target.read_bytes())["events"][1]["pages"][0][
                    "list"
                ]
                self.assertEqual(blocks.text(listed[2]), english[1], rows)

    def test_censor_masks_keep_their_presence(self):
        # Len measured 7 of 11 masked lines of a finished game wrong: masks
        # dropped, as レイ〇 spelled out, or added where the source had none.
        for source, live, mismatch in (
            ("ま〇こ", "pu〇sy", False),
            ("ま〇こ", "pussy", True),
            ("レイ〇されちゃう", "I'll get r〇ped!", False),
            ("レイ〇されちゃう", "I'll get raped!", True),
            ("まんこ", "pu〇sy", True),
            ("●●●が来た", "●●● is here.", False),
            ("●●●が来た", "Someone is here.", True),
            # A zero among kanji numerals is no mask, nor is a bullet.
            ("一〇〇ゴールド", "100 gold", False),
            ("●攻撃力アップ", "ATK Up", False),
        ):
            flags = manifest.mechanical.evidence(source, live, None)["flags"]
            self.assertEqual("censor-mask-mismatch" in flags, mismatch, (source, live))

    def test_pronouns_follow_the_glossary_gender_until_the_next_name(self):
        characters = pronouns.cast(
            "# Characters\n"
            "ミナ (Mina / Mina-chan) - Female - The hero's sister.\n"
            "ケン (Ken) - Male\n"
            "# Places\n"
            "森 (Forest) - Where Mina lives\n",
            "English",
        )
        self.assertEqual(
            characters.genders, {"Mina": "Female", "Mina-chan": "Female", "Ken": "Male"}
        )
        found = pronouns.slips(
            [
                # Another name closes Mina's window, so "He" is Ken's.
                "Mina looked at Ken. He nodded.",
                "Mina drew his sword.",
                # A speaker label names no one in its text.
                "Ken: She's late again.\n\\n<Mina>He promised...",
                # A paragraph closes the window, and so do 180 characters.
                "Ken waved.\n\nShe smiled.",
                "Ken " + "waited " * 30 + "for her.",
                # Each character and pronoun once per document.
                "Mina lost his way.",
                "Mina-chan, he said.",
            ],
            characters,
        )
        self.assertEqual(
            found,
            [
                pronouns.Slip(1, "Mina", "Female", "his"),
                pronouns.Slip(6, "Mina-chan", "Female", "he"),
            ],
        )
        self.assertEqual(
            pronouns.note(found[0]),
            'The glossary gives Mina as Female, and "his" follows the name '
            "before any other name does.",
        )
        # Only English pronouns are read.
        self.assertIsNone(pronouns.cast("ミナ (Mina) - Female", "French").pattern)

    def test_numbers_beside_stat_letters_count(self):
        # Skill descriptions from a release, where English moves the stat away
        # from its number.
        for source, live in (
            (
                "敵全体へ90%威力の旋風斬り。TP24増加。",
                "A whirlwind slash against all enemies at 90% power. Increases TP by 24.",
            ),
            ("ＴＰ２０増加", "Increases TP by 20."),
            ("1000Gを手に入れた", "Obtained 1,000 G."),
        ):
            evidence = manifest.mechanical.evidence(source, live, None)
            self.assertNotIn("visible-number-mismatch", evidence["flags"], source)
        # Runtime codes and identifiers still show no number.
        evidence = manifest.mechanical.evidence(
            "\\V[5]でHP30回復、EV024", "Restores 30 HP with \\V[5], EV024", None
        )
        self.assertEqual(evidence["source_visible_numbers"], ["30"])

    def test_a_circled_number_is_a_number_of_its_own(self):
        # Choices from a report: a space before ① was refused beside Latin
        # letters only, and a correct Lesson① was flagged.
        for source, live in (
            ("SEX①", "Sex ①"),
            ("SEX①", "Sex①"),
            ("フェラ①", "Blowjob ①"),
            ("レッスン①", "Lesson①"),
        ):
            evidence = manifest.mechanical.evidence(source, live, 102)
            self.assertEqual(evidence["live_visible_numbers"], ["1"], live)
            self.assertNotIn("visible-number-mismatch", evidence["flags"], live)
        dropped = manifest.mechanical.evidence("SEX①", "Sex", 102)
        self.assertIn("visible-number-mismatch", dropped["flags"])
        # The glossary fix read Lesson① as one word and wrote "Lesson" over
        # it, dropping the ①.
        source = "今日はレッスン①の時間。"
        records = [
            {"file": "Map001.json", "source": source, "live": live, "event_code": 401}
            for source, live in (
                (source, "Today is Lesson① time."),
                ("レッスンを始めよう。", "Let's start the Lesson."),
            )
        ]
        game = lint.game(
            {"clusters": [], "records": records}, "レッスン (Lesson)\n", "English"
        )
        self.assertEqual(lint.proposals(source, "Today is Lesson① time.", game), {})
        self.assertEqual(
            lint.proposals(source, "Today is Lessen① time.", game),
            {"lint:glossary-term": "Today is Lesson① time."},
        )

    def test_a_decision_file_keeps_its_quotes(self):
        # Windows PowerShell 5.1 drops the double quotes inside an argument,
        # so decide reads a file, written as its `>` writes one.
        decision = {"key": "labels", "choice": 'Quote "Recover"', "source": "「回復」"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decision.json"
            path.write_bytes(json.dumps(decision, ensure_ascii=False).encode("utf-16"))
            self.assertEqual(apply.read_decision(path), decision)
            path.write_text('{"key": "labels"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "decision file holds"):
                apply.read_decision(path)

    def test_a_code_argument_is_not_japanese_left_to_translate(self):
        # A plugin code's argument names an asset, never text, so the line
        # counts read such a line done (engine util/source_text); Text QA
        # reported it as residue, and as never translated when the engine,
        # finding nothing to send, kept no `_original`.
        source, live = "\\SA[びっくり]えっ、本当に？", "\\SA[びっくり]Huh, really?"
        evidence = manifest.mechanical.evidence(source, live, 401)
        self.assertNotIn("source-language-residue", evidence["flags"])
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            commands = [
                {"code": 101, "parameters": ["", 0, 0, 2, ""]},
                {"code": 401, "parameters": [live]},
                {"code": 101, "parameters": ["", 0, 0, 2, ""]},
                {"code": 401, "parameters": ["まだ訳されていない"]},
                {"code": 0, "parameters": []},
            ]
            game = {"events": [None, {"id": 1, "pages": [{"list": commands}]}]}
            (data / "Map001.json").write_text(
                json.dumps(game, ensure_ascii=False), encoding="utf-8"
            )
            report = preflight.preflight(data, {"records": []})
        texts = [text["text"] for item in report["sources"] for text in item["texts"]]
        self.assertEqual(texts, ["まだ訳されていない"], report["sources"])

    def test_text_without_a_source_reads_against_the_original_files(self):
        # A Chinese translation keeps no source in plugin settings, custom
        # data files or a map name translated before names kept one, and
        # read without one its hanzi are Japanese left: the report listed
        # them all. Read against the game's original files they are
        # translated, and only the Japanese never translated is left.
        import sys

        reading = sys.modules["util.languages"].reading

        def game(folder, title, intro, quest, place):
            root = Path(folder)
            (root / "data").mkdir(parents=True)
            (root / "js").mkdir()
            plugins = [
                {"name": name, "status": True, "parameters": {"Text": text}}
                for name, text in (("TitleMessage", title), ("Intro", intro))
            ]
            (root / "js/plugins.js").write_text(
                f"var $plugins =\n{json.dumps(plugins, ensure_ascii=False)};\n",
                encoding="utf-8",
            )
            for name, document in (
                ("Quests.json", {"quests": [{"title": quest}]}),
                ("Map001.json", {"displayName": place, "events": []}),
            ):
                (root / "data" / name).write_text(
                    json.dumps(document, ensure_ascii=False), encoding="utf-8"
                )
            return root

        def texts(report):
            return sorted(
                text["text"] for item in report["sources"] for text in item["texts"]
            )

        with (
            tempfile.TemporaryDirectory() as current,
            tempfile.TemporaryDirectory() as original,
            reading("Japanese", "Simplified Chinese"),
        ):
            data = (
                game(current, "欢迎来到魔法世界！", "はじめに", "寻找魔王", "起始之村")
                / "data"
            )
            originals = preflight.Originals(
                game(
                    original,
                    "ようこそ、魔法の世界へ！",
                    "はじめに",
                    "魔王をさがせ",
                    "はじまりの村",
                )
            )
            self.assertEqual(
                texts(preflight.preflight(data, {"records": []})),
                ["はじめに", "寻找魔王", "欢迎来到魔法世界！", "起始之村"],
            )
            self.assertEqual(
                texts(preflight.preflight(data, {"records": []}, (), originals)),
                ["はじめに"],
            )

    def test_plugin_settings_follow_what_the_game_loads(self):
        # The game loads only the first enabled entry of a plugin, so a
        # repeated entry's settings show nothing: the report listed its
        # Japanese, and a later turned-off entry made the plugin read off.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "data").mkdir()
            (root / "js/plugins").mkdir(parents=True)
            (root / "js/plugins/Hud.js").write_text(
                "Window_Base.prototype.drawText = function() {};", encoding="utf-8"
            )
            plugins = [
                {"name": "Message", "status": True, "parameters": {"Text": "Hello"}},
                {"name": "Message", "status": True, "parameters": {"Text": "未使用"}},
                {"name": "Hud", "status": True, "parameters": {"Label": "所持金"}},
                {"name": "Hud", "status": False, "parameters": {}},
            ]
            (root / "js/plugins.js").write_text(
                f"var $plugins =\n{json.dumps(plugins, ensure_ascii=False)};\n",
                encoding="utf-8",
            )
            report = preflight.preflight(root / "data", {"records": []})
        found = {
            text["text"]: item["reach"]
            for item in report["sources"]
            for text in item["texts"]
        }
        self.assertEqual(list(found), ["所持金"], report["sources"])
        self.assertEqual(found["所持金"], "runs", report["sources"])

    def test_wrapped_rows_may_repeat_their_row_start_codes(self):
        # Fuuma's banner: fitting the second row to its window repeats its \>,
        # which refused every correction that wrapped it.
        source = "\\>\\ac\\i[322]種付けプレス追加\n\\>\\C[27]解放条件:\\C[0]イベント2を見る。"
        for live, flagged in (
            ("\\>\\ac\\i[322]Added\n\\>\\C[27]Unlock:\\C[0]See\n\\>Event 2.", False),
            ("\\>\\ac\\i[322]Added \\C[27]Unlock:\\C[0]See Event 2.", False),
            # A row that loses its code, or a code anywhere else, still counts.
            ("\\>\\ac\\i[322]Added\n\\C[27]Unlock:\\C[0]See Event 2.", True),
            ("\\>\\ac\\i[322]Added\n\\>\\C[27]Unlock:\\C[0]See\n\\>\\>Event 2.", True),
            (
                "\\>\\ac\\i[322]Added\n\\>\\C[27]Unlock:\\C[0]See\n\\>\\i[1]Event 2.",
                True,
            ),
        ):
            evidence = manifest.mechanical.evidence(source, live, 401)
            self.assertEqual(
                "runtime-token-mismatch" in evidence["flags"], flagged, live
            )

    def test_a_correction_may_keep_the_japanese_its_line_holds(self):
        # CBR_EroStatus draws a script line's text after its Japanese key,
        # テキスト-, which the translation keeps; Text QA refused every
        # correction of such a line as leftover Japanese. Japanese the line
        # does not hold, a whole untranslated line's included, is still
        # refused, as is a unit's line, which apply's receipt check reads.
        from util.qa.fitting import correction_problems

        def problems(source, live, correction, constraints=None):
            return correction_problems(
                source,
                live,
                correction,
                355,
                ["/list/1/parameters/0"],
                "identity",
                box=None,
                constraints=constraints,
            )

        source, live = "テキスト-体力が満タンだ", "テキスト-Stamina is full"
        self.assertEqual(problems(source, live, "テキスト-Your stamina is full"), [])
        for correction in ("テキスト-体力 is full", "テキスト-Full テキスト"):
            self.assertEqual(len(problems(source, live, correction)), 1, correction)
        self.assertEqual(len(problems(source, source, "テキスト-体力 is full")), 1)
        self.assertEqual(
            len(problems(source, live, "テキスト-Your stamina is full", {})), 1
        )
        # The editor's accept of a reviewer's correction reads the same rule.
        from util.qa.editorial import _accepted_problems

        def accepted(correction):
            finding = {"source": source, "current": live, "correction": correction}
            return _accepted_problems({"finding": finding, "targets": [{}]})

        self.assertEqual(accepted("テキスト-Your stamina is full"), [])
        self.assertEqual(len(accepted("テキスト-体力 is full")), 1)

    def test_a_typed_line_break_before_a_word_is_refused(self):
        # A reviewer typed "\n" for a line break in a Show Text correction;
        # Text QA wrote it, and the game read "\nWhat" as a code, hiding the
        # word and joining the rows. A real break, a code the source holds
        # and a repeated row-start code still pass.
        from util.qa.fitting import correction_problems

        def problems(source, live, correction):
            return correction_problems(
                source,
                live,
                correction,
                401,
                ["/list/1/parameters/0"],
                "identity",
                box={"wraps": True, "rows": 4, "width": 54},
            )

        source, live = "誰だ？\n何をしている？", "Who's there?\nWhat are you doing?"
        self.assertEqual(
            problems(source, live, "Who are you?\\nWhat are you doing here?"),
            [
                (
                    "holds \\nWhat, which the game reads as a code and does not "
                    "show; start a new line with a line break, not a typed \\n"
                )
            ],
        )
        self.assertEqual(
            problems(source, live, "Who are you?\nWhat are you doing here?"), []
        )
        # A name window code is the source's; a typed break after it is not.
        named = "\\n<アリス>誰だ？", "\\n<Alice>Who's there?"
        self.assertEqual(problems(*named, "\\n<Alice>Who are you?"), [])
        self.assertEqual(len(problems(*named, "\\n<Alice>Who are you?\\nWhat?")), 1)
        banner = "\\>\\C[27]解放条件:\\C[0]イベント2を見る。"
        self.assertEqual(
            problems(
                banner,
                "\\>\\C[27]Unlock:\\C[0]See Event 2.",
                "\\>\\C[27]Unlock Condition:\\C[0] See\n\\>the Generic Event 2.",
            ),
            [],
        )

    def test_header_check_flags_slips_but_not_the_games_conventions(self):
        game = header_game()
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            (data / "Map001.json").write_text(json.dumps(game), encoding="utf-8")
            found = headers.check(data)
            flagged = {
                (flag["pointer"].rsplit("/", 1)[-1], flag["kind"])
                for flag in found["flags"]
                if flag["pointer"].startswith("/events/1/pages/1/")
            }
            self.assertEqual(
                flagged,
                {
                    ("0", "face"),
                    ("4", "self-address"),
                    ("6", "pronoun"),
                    ("8", "sound-effect"),
                    ("10", "unnamed-line"),
                },
                found["flags"],
            )
            self.assertEqual(found["total"], len(flagged), found["flags"])
            # Once translated, the check reads each header's and line's
            # Japanese, and a nameplate the translation already gave another
            # speaker is not flagged again.
            for page in game["events"][1]["pages"]:
                for command in page["list"]:
                    parameters = command["parameters"]
                    if command["code"] == 401:
                        command["_original"] = parameters[0]
                        parameters[0] = "English"
                    elif command["code"] == 101 and parameters[4]:
                        command["_original"] = parameters[4]
                        parameters[4] = "Speaker " + parameters[4]
            game["events"][1]["pages"][1]["list"][4]["parameters"][4] = "Speaker 店主"
            (data / "Map001.json").write_text(json.dumps(game), encoding="utf-8")
            again = headers.check(data)
            self.assertEqual(
                [flag["kind"] for flag in again["flags"]],
                ["face", "pronoun", "sound-effect", "unnamed-line"],
                again["flags"],
            )

    def test_dakuten_apostrophes_spare_slurs_and_moans(self):
        # Lines from a release whose reviewer rejected the proposed fixes.
        for source, live in (
            ("頭がぐるぐるしゅる゛…", "My head'sh shpinning"),
            ("うおぉ゛…お゛ぉ", "Whoa'…o'oh"),
        ):
            self.assertEqual(lint.proposals(source, live, lint.Game()), {}, live)
        # An apostrophe inside or after an ordinary word is still a leftover.
        self.assertEqual(
            lint.proposals("な゛んで…や゛めて", "Wh'y… Sto'p it'…", lint.Game()),
            {"lint:dakuten-apostrophe": "Why… Stop it…"},
        )

    def test_new_translations_keep_an_inline_speaker_without_a_colon(self):
        # A paid probe saw about 1 line in 10 of Name「...」 come back as
        # Name: "...", which both methods wrote into the game unflagged;
        # Dazed's released games write Name "...".
        for source, text, fixed in (
            ("ニーナ「おっ…ごぉ…！」", 'Nena: "Oh...ghh...!"', 'Nena "Oh...ghh...!"'),
            # Guided sends the line with its 「 already an ASCII quote.
            ('老人"よく来た"', 'Old Man:"Welcome."', 'Old Man "Welcome."'),
            # A name in color, or a code that stands for it.
            (
                r"\C[27]小町「ふー…っ♥」",
                r'\C[27]Komachi: "Fuu…♥"',
                r'\C[27]Komachi "Fuu…♥"',
            ),
            (
                r"\N[2]「おっまかせ～」",
                r'\N[2]: "Leave it to me~"',
                r'\N[2] "Leave it to me~"',
            ),
            # Speech going on to the message's next row.
            (
                "村長「よく来たな、",
                'Village Chief: "Welcome,',
                'Village Chief "Welcome,',
            ),
        ):
            self.assertEqual(lint.normalize(source, text), fixed, source)
        for source, text in (
            ("リナ：「こんにちは」", 'Rina: "Hello!"'),
            ("こんにちは", 'Note: "Hello."'),
            # A label before a title or a word, which ends no sentence.
            ("その名も「エクスカリバー」", 'Its name: "Excalibur"'),
            ("戦闘BGM変更「森」", 'Change Battle BGM: "Forest"'),
            ("小説「願いを天にかざして」", 'Novel: "Hold Your Wish Up to the Heavens"'),
            # A row whose quote closes speech from the rows before.
            ('旅の者よ"', 'Traveler: "Welcome."'),
            # A color code alone names no one.
            (r"\C[2]「重要」", r'\C[2]: "Important!"'),
            # Speech whose quotes were dropped too, in a notification that
            # reads well as it is; quotes would widen it.
            (
                "エリカ「こんなところで服は脱げない」",
                "Erica: I can't take my clothes off here.",
            ),
            # A fix changes no row.
            ("リナ「こんにちは！」", 'Rina:\n"Hello!"'),
            ("リナ「こんにちは」", 'Then, Rina: "Hello!"'),
        ):
            self.assertEqual(lint.normalize(source, text), text, source)

    def test_merged_list_fix_adds_no_blank_row(self):
        # A Fuuma banner whose head already ends its row: the fix put a blank
        # row between the head and its items.
        self.assertEqual(
            lint.proposals(
                "真・リリスの瘴気\n・毎ターンSAN値が-9される。\n・3ターンに一度+1される。",
                "True Lilith's Miasma\n・SAN -9 every turn. ・Once every\n3 turns +1.",
                lint.Game(),
            ),
            {
                "lint:merged-list": "True Lilith's Miasma\n・SAN -9 every turn.\n"
                "・Once every 3 turns +1."
            },
        )

    def test_quoted_titles_spare_lines_that_are_speech(self):
        # Released lines: speech in 「」 that another line's translation of a
        # shorter source would have overwritten.
        titles = lint.Game(
            titles={
                "神！": {"God!!"},
                "トレイタースライム！": {"The Traitor Slime!!"},
                "魔法の書": {"Book of Magic"},
            }
        )
        for source, live in (
            ("「神！」", '"God!"'),
            (
                "「あ、そ、そうだ…！\n　トレイタースライム！」",
                '"Oh, r-right...! The Traitor Slime!"',
            ),
        ):
            self.assertEqual(lint.proposals(source, live, titles), {}, live)
        # A title quoted inside a sentence still follows the title it names.
        self.assertEqual(
            lint.proposals("『魔法の書』を読んだ", 'I read "Book of Magics".', titles),
            {"lint:quoted-title": 'I read "Book of Magic".'},
        )

    def test_label_numbers_spare_runtime_codes(self):
        # Released lines put a color or plugin code right before a number,
        # and lint used to space every one of them.
        self.assertEqual(
            lint.proposals(
                "_PUM[0]1\\G 手に入れた！", "_PUM[0]1\\G obtained!", lint.Game()
            ),
            {},
        )
        self.assertEqual(
            lint.proposals(
                "【噂Lv】3で\\c[14]25000G",
                "[Rumor Lv.]3 for \\c[14]25000G",
                lint.Game(),
            ),
            {"lint:level-tag-spacing": "[Rumor Lv.] 3 for \\c[14]25000G"},
        )

    def test_database_checks_find_what_reviewers_read_apart(self):
        # Defects a release's reviewers found only by luck: a skill named like
        # another and an MZ message without its subject.
        rows = [
            ("Skills.json", 42, "name", "払い斬り", "Sweeping Slash"),
            ("Skills.json", 173, "name", "薙ぎ払い", "Sweeping Slash"),
            (
                "States.json",
                42,
                "message4",
                "の幻惑が解けた",
                "was freed from the Illusion.",
            ),
            # A capital hides a missing subject only after a source that
            # starts with a particle.
            ("Skills.json", 341, "message1", "は仲間を呼んだ！", "Called for allies!"),
            ("Skills.json", 342, "message1", "仲間を呼んだ！", "Called for allies!"),
            # Map names players never see, a complete sentence and a message
            # with its %1 all pass.
            ("MapInfos.json", 1, "name", "森", "Sweeping Slash"),
            ("MapInfos.json", 2, "name", "林", "Sweeping Slash"),
            ("States.json", 43, "message4", "の毒が消えた", "The poison wore off."),
            ("States.json", 44, "message1", "%1は倒れた！", "%1 fell!"),
        ]
        records = [
            {
                "identity": f"{file}#{entry}/{field}",
                "file": file,
                "classification": "database",
                "database_entity": {"id": entry, "field": field},
                "source": source,
                "live": live,
            }
            for file, entry, field, source, live in rows
        ]
        manifest = {
            "records": records,
            "clusters": [
                {
                    "representative": record["identity"],
                    "identities": [record["identity"]],
                }
                for record in records
            ],
        }
        found = checks.database_checks(manifest, "MZ")
        self.assertEqual(
            {
                identity: [entry["check"] for entry in entries]
                for identity, entries in found.items()
            },
            {
                "Skills.json#42/name": ["name-collision"],
                "Skills.json#173/name": ["name-collision"],
                "States.json#42/message4": ["battler-name"],
                "Skills.json#341/message1": ["battler-name"],
            },
        )
        self.assertIn(
            "Skills.json 173 薙ぎ払い", found["Skills.json#42/name"][0]["note"]
        )
        # MV writes the name right before the message, so only a glued one fails.
        for live, failing in (("collapsed!", True), (" collapsed!", False)):
            records[2]["live"] = live
            found = checks.database_checks(manifest, "MV")
            self.assertEqual("States.json#42/message4" in found, failing, live)
