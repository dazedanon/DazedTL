"""Shared request acceptance and paid-work recovery, with no provider or game dependencies."""

import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dazedtl.api.contracts.translation import TranslationBatch
from dazedtl.api.contracts.validation import _close_contracts
from dazedtl.compatibility.translation import TranslationEngine
from dazedtl.projects.store import SCHEMA_VERSION
from dazedtl.storage import WorkspaceLock, write_json
from dazedtl.translation import jobs, organize, unit_reasons, unit_results
from dazedtl.translation import results as result_files
from dazedtl.translation.files import (
    MARKER_LIMIT,
    digest,
    project_path,
    read_json,
    size,
)
from dazedtl.translation.jobs import Jobs, Progress, RunStore, scratch
from dazedtl.translation.left_reason import (
    DECLINED,
    FAILED,
    REFUSED,
    STOPPED,
    UNKEPT,
    UNSURE,
    WORKING,
    Reason,
)
from dazedtl.translation.project import ProjectWorkspace, scope
from dazedtl.translation.requests import (
    LINE_KEYS,
    assistant_guidance,
    assistant_view,
    delivered_params,
    logical_request,
    plan_input,
    provider_view,
    result_value,
)
from dazedtl.translation.results import Results, review_digest
from dazedtl.translation.runner import SHARED_PAYLOADS, Runner, askers
from pydantic import TypeAdapter


def request(identity="scene", speaker="Lili"):
    return logical_request(
        {
            "id": identity,
            "sources": {"line": "はい。⟦P0⟧"},
            "constraints": {"line": {"tokens": ["⟦P0⟧"], "max_lines": 1}},
        },
        {"speakers": {"line": speaker}},
    )


class LiveProvider:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error

    def live(self, _params):
        self.calls += 1
        if self.error:
            raise self.error
        return {
            "text": '{"line":"Yes. ⟦P0⟧"}',
            "prompt_tokens": 5,
            "completion_tokens": 4,
        }


class BatchProvider:
    def __init__(self, error=None):
        self.calls = 0
        self.items = []
        self.error = error
        self.ended = False
        self.unrelated = False

    def check_submit(self):
        pass

    def submit(self, items):
        self.calls += 1
        self.items = items
        if self.error:
            raise self.error
        return {"id": "provider-job"}

    def status(self, _identity):
        return {
            "ended": self.ended,
            "terminal_failure": False,
            "api_status": "complete" if self.ended else "running",
            "counts": {},
        }

    def collect(self, _identity, mapping):
        if self.unrelated:
            return {}, [], {}
        return (
            {
                key: {"text": '{"line":"Yes. ⟦P0⟧"}'}
                for key in reversed(list(mapping.values()))
            },
            [],
            {"input_tokens": 10},
        )


def register(profile, project_id, game):
    """The project list, which says where the game of project_id's runs is."""
    write_json(
        Path(profile) / "projects.json",
        {
            "version": SCHEMA_VERSION,
            "current_id": "",
            "screen": "project",
            "projects": [
                {
                    "id": project_id,
                    "name": "game",
                    "source": str(game),
                    "engine": "MVMZ",
                    "method": "len",
                    "phase": "database",
                }
            ],
        },
    )


class TranslationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = self.root / "game"
        self.game.mkdir()
        # Runs find their game through their project's record.
        register(self.root / "profile", "project", self.game)
        self.store = RunStore(self.root / "profile")

    def run_record(self, mode="live", requests=None, method=None):
        rows = deepcopy(requests or [request()])
        for row in rows:
            row["params"] = {"model": "fixture", "messages": []}
        plan = {
            "version": 1,
            "kind": "translation",
            "source": str(self.game),
            "complete": True,
            "requests": rows,
            "configuration": {"mode": mode, "model": "fixture"},
            "batch_limits": [50, 100000],
            **({"method": method} if method else {}),
        }
        job = self.store.create("project", plan, {"cost": 1})
        self.store.authorize(job)
        return job, plan

    def test_a_run_with_a_corrupt_frozen_cache_read_multiple_is_left_out_alone(self):
        # The project's run views price each run's usage at its frozen cache
        # read multiple, so one corrupt value raised for every run's view.
        kept, _ = self.run_record()
        corrupt, _ = self.run_record()
        path = self.store.folder(corrupt["id"]) / "job.json"
        job = json.loads(path.read_text(encoding="utf-8"))
        job["configuration"]["rates"] = {
            "input": 1,
            "output": 2,
            "cache_read_multiple": -1,
        }
        path.write_text(json.dumps(job), encoding="utf-8")
        self.assertEqual(
            [run["id"] for run in self.store.list("project")], [kept["id"]]
        )
        self.assertEqual(len(self.store.warnings), 1)
        self.assertIn(corrupt["id"], self.store.warnings[0])

    def test_a_saved_run_s_record_is_read_again_only_once_its_file_changes(self):
        # Every poll read and checked every saved run's record twice, most of
        # an Assistant-led poll with a long history.
        job, _ = self.run_record()
        path = self.store.folder(job["id"]) / "job.json"

        def settle():
            past = time.time() - 60
            os.utime(path, (past, past))

        settle()
        mine = self.store.record(job["id"])
        mine["states"].clear()
        # Each caller changes its own copy, as retire and withdraw do.
        self.assertTrue(self.store.record(job["id"])["states"])
        with patch.object(jobs, "read_json", side_effect=AssertionError("read")):
            self.assertEqual(
                [run["id"] for run in self.store.list("project")], [job["id"]]
            )
        # A saved change is seen at once, before its file has settled.
        saved = self.store.record(job["id"])
        saved["message"] = "Saved later."
        self.store.save(saved)
        self.assertEqual(self.store.list("project")[0]["message"], "Saved later.")
        settle()
        self.assertEqual(self.store.list("project")[0]["message"], "Saved later.")
        # A new run is listed, a removed one no longer is.
        other, _ = self.run_record()
        self.assertEqual(
            {run["id"] for run in self.store.list("project")}, {job["id"], other["id"]}
        )
        shutil.rmtree(self.store.folder(other["id"]))
        self.assertEqual([run["id"] for run in self.store.list("project")], [job["id"]])
        # One that can't be read warns on every listing.
        path.write_text("{", encoding="utf-8")
        settle()
        for _ in range(2):
            self.assertEqual(self.store.list("project"), [])
            self.assertEqual(len(self.store.warnings), 1)
        with self.assertRaises(ValueError):
            self.store.record(job["id"])

    def test_result_validation_preserves_ids_masks_and_distinct_speakers(self):
        first = request()
        second = request(speaker="Theo")
        results = Results(self.game)
        results.accept(first, {"line": "Yes. ⟦P0⟧"}, {"mode": "agent"})
        self.assertIsNone(results.get(second))
        relocated = logical_request(
            {
                "id": first["id"],
                "sources": first["sources"],
                "constraints": first["constraints"],
            },
            {
                **first["context"],
                "context_sha256": "relocated-guidance-path",
                "request_sha256": "new-bookkeeping-hash",
            },
        )
        self.assertIsNotNone(results.get(relocated))
        for invalid in (
            {"other": "Yes. ⟦P0⟧"},
            {"line": "Yes."},
            {"line": "Yes. ⟦P0⟧\nExtra"},
            '{"line":"Yes. ⟦P0⟧","line":"No. ⟦P0⟧"}',
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                result_value(first, invalid)
        with self.assertRaises(ValueError):
            results.accept(first, {"line": "Different. ⟦P0⟧"}, {})
        self.assertEqual(results.get(first)["translations"]["line"], "Yes. ⟦P0⟧")
        # An assistant's refusal note never becomes a saved translation.
        with self.assertRaises(ValueError):
            results.accept(second, {"line": "[Not translated] ⟦P0⟧"}, {})
        self.assertIsNone(results.get(second))

    def test_results_pass_guided_content_check_and_export_its_cleanup(self):
        # Assistant-led accepted any nonempty text with its tokens kept, so a
        # reply collapsed to a mark or repeating without end reached the game.
        sources = {"line": "今日はとても良い天気ですね。", "moan": "ん♥っ…"}
        row = logical_request({"id": "scene", "sources": sources}, {"user": ""})
        results = Results(self.game)
        for invalid in (".", "a" * 50, "It hurts. " * 30):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                results.accept(row, {**sources, "line": invalid}, {})
        # Masks are no text: a line collapsed to its masks and a mark is
        # as short as the mark.
        masked = logical_request(
            {
                "id": "masked",
                "sources": {"line": "⟦P0⟧今日はとても良い天気ですね。⟦P1⟧"},
            },
            {"user": ""},
        )
        with self.assertRaisesRegex(ValueError, "unusually short"):
            results.accept(masked, {"line": "⟦P0⟧.⟦P1⟧"}, {})
        self.assertIsNone(results.get(row))
        # A Live reply with one failing line keeps that line in its source
        # text, as Guided keeps it, and the lines that passed, so no retry
        # pays for them again; nothing is sent twice.
        live = logical_request({"id": "scene", "sources": sources}, {"user": "Live"})
        reply = {"text": json.dumps({"line": ".", "moan": "Mm♥Ah"})}
        provider = LiveProvider()
        provider.live = lambda _params: (
            provider.__dict__.update(calls=provider.calls + 1) or deepcopy(reply)
        )
        job, _plan = self.run_record(requests=[live])
        Runner(self.store, job["id"], provider, lambda: None).step()
        current, _plan = self.store.load(job["id"])
        self.assertEqual(current["status"], "complete")
        self.assertIn(
            "line (Translation unusually short", current["states"]["scene"]["message"]
        )
        self.assertEqual(provider.calls, 1)
        self.assertEqual(
            results.get(live)["translations"],
            {"line": sources["line"], "moan": "Mm♥Ah"},
        )
        # A line given back as its source is saved, as Guided keeps it, but
        # is no translation: the export reads it left.
        accepted = {"line": sources["line"], "moan": "Mm♥Ah...h"}
        saved = results.accept(row, accepted, {})
        # The export gets Guided's automatic lint fixes; the receipt and a
        # review of it stay as accepted.
        saved["reviewed"] = {
            identity: review_digest(sources[identity], text)
            for identity, text in accepted.items()
        }
        write_json(project_path(self.game, results.relative(row)), saved)
        self.assertEqual(results.get(row)["translations"], accepted)
        units = {
            unit["source_id"]: unit for unit in results.units([row], results.listing())
        }
        self.assertEqual(units["moan"]["translation"], "Mm♥ Ah...")
        self.assertNotIn("translation", units["line"])
        self.assertEqual(
            units["moan"]["reviewed_sha256"],
            review_digest(sources["moan"], "Mm♥ Ah..."),
        )
        # A moan's stranded small kana pass the check once repaired, as
        # Guided reads a reply, and reach the game repaired.
        moan = logical_request({"id": "moan", "sources": sources}, {"user": ""})
        results.accept(moan, {"line": "Lovely weather.", "moan": "Mm゛ぅぅっ♥"}, {})
        units = {
            unit["source_id"]: unit for unit in results.units([moan], results.listing())
        }
        self.assertEqual(units["moan"]["translation"], "Mm゛uu♥")

    def test_results_keep_their_sources_control_codes_as_guided_does(self):
        # Assistant-led checked only the tokens an extractor listed, so a
        # reply that dropped a colour code, broke its scope or translated a
        # sound's name reached the game.
        sources = {
            "colour": "\\C[2]名前\\C[0]はここにいる。",
            "sound": "\\SE[タイプライター]カタカタと音がする。",
            "wolf": "\\c[2]勇者\\c[0]がやって来た。",
            "ruby": "\\r[漢字,かんじ]を読めるかな？",
            # A name in a code's argument is kept as written, as Guided
            # keeps it; _pum has no backslash.
            "font": "\\fn[和風]名前はここにいる。",
            "face": "\\face[主人公]こんにちは。",
            "pum": "_pum[名前]音がする。",
            # A stray slash before a name, a source typo MV/MZ draws nothing
            # for, which a model leaves out as often as not.
            "stray": "\\F[k5]\\AA[F]\\カナデさん……。",
            "stray_first": "\\ヘレン\\C[1]の体力は高い。",
            # A system term's or MZ message's placeholders, which the game
            # fills with a value or a battler's name.
            "term": "%1を手に入れた！",
            "stat": "%1の%2が上がった！",
            # MV writes the name before such a message; a fix may add the %1
            # MZ fills, as Text QA allows.
            "fell": "は倒れた！",
            # A percentage before a number is no placeholder.
            "rate": "攻撃力が10%2回上がる。",
        }
        row = logical_request({"id": "scene", "sources": sources}, {"user": ""})
        checked = partial(result_files.translated, row, codes=True)
        good = {
            # Codes may move with the translation's word order.
            "colour": "Here is \\C[2]Name\\C[0].",
            "sound": "\\SE[タイプライター]Clack, clack, it goes.",
            "wolf": "\\c[2]The hero\\c[0] has come.",
            # A ruby's reading is source text, translated with its line.
            "ruby": "Can you read \\r[kanji,kanji]?",
            "font": "\\fn[和風]Name is here.",
            "face": "\\face[主人公]Hello.",
            "pum": "_pum[名前]A sound plays.",
            # It may be left out, and a real code after it keeps its own
            # slash.
            "stray": "\\F[k5]\\AA[F]Kanade-san...",
            "stray_first": "Helen's \\C[1]stamina is high.",
            "term": "Obtained %1!",
            "stat": "%1's %2 rose!",
            "fell": "%1 fell!",
            "rate": "Attack rises 10% twice.",
        }
        for identity, reply in [
            ("colour", "\\C[2]Name is here."),
            ("sound", "\\SE[Typewriter]Clack, clack, it goes."),
            ("wolf", "The hero has come."),
            ("font", "Name is here."),
            ("font", "\\fn[Wafu]\\fn[Wafu]Name is here."),
            ("face", "\\face[Hero]Hello."),
            ("pum", "A sound plays."),
            ("pum", "_pum[名前]_pum[名前]A sound plays."),
            ("ruby", "Can you read \\r[kanji,kanji] \\r[kan,ji]?"),
            ("stray", "\\F[k5]Kanade-san..."),
            # A slash it adds is still an extra code.
            ("stray", "\\F[k5]\\AA[F]\\Kanade-\\San..."),
            ("stray", "\\F[k5]\\AA[F]Kanade-san\\."),
            ("stray", "\\F[k5]\\AA[F]Kanade-san...\\I[5]"),
            ("term", "Obtained!"),
            ("stat", "%1's stat rose!"),
        ]:
            with (
                self.subTest(identity=identity, reply=reply),
                self.assertRaisesRegex(
                    ValueError,
                    f"{identity} is no usable translation: its control codes",
                ),
            ):
                checked({**good, identity: reply})
        with self.assertRaisesRegex(ValueError, "formatting scope order changed"):
            checked({**good, "colour": "\\C[0]Name\\C[2] is here."})
        self.assertEqual(checked(good), good)
        # The one save check, which imports and hand edits on Lines pass too.
        self.assertIn(
            "term",
            result_files.line_problems(row, {"term": "Obtained!"}, codes=True),
        )
        self.assertEqual(
            checked({**good, "ruby": "Can you read this kanji?"})["ruby"],
            "Can you read this kanji?",
        )
        # Kept, as the source spells it or as Guided escapes it, the slash
        # passes too.
        for stray in ["\\", "\\\\"]:
            reply = {**good, "stray": f"\\F[k5]\\AA[F]{stray}Kanade-san..."}
            self.assertEqual(checked(reply), reply)
        # Where the game's text reads no backslash codes, the slash is text,
        # such as a path's, which the translation keeps.
        with self.assertRaisesRegex(ValueError, "\n- stray: its control codes"):
            result_files.translated(row, good, codes=False)
        kept_slash = {
            **good,
            "stray": "\\F[k5]\\AA[F]\\Kanade-san...",
            "stray_first": "\\Helen's \\C[1]stamina is high.",
        }
        self.assertEqual(
            result_files.translated(row, kept_slash, codes=False), kept_slash
        )
        # A paid result keeps such a line in its source text, as for any
        # line that fails the content check.
        output, failing = result_files.kept(
            row, {**good, "wolf": "The hero has come."}, codes=True
        )
        self.assertEqual(output, {**good, "wolf": sources["wolf"]})
        self.assertEqual(list(failing), ["wolf"])

    def test_a_refused_result_names_every_line_that_fails(self):
        # A worker whose save named only the first bad line, or no line for a
        # changed protected token, found the others one save at a time.
        row = logical_request(
            {
                "id": "scene",
                "sources": {
                    "u1": "⟦P0⟧が来た。",
                    "u2": "\\C[2]名前\\C[0]です。",
                    "u3": "こんにちは。",
                },
            },
            {"user": ""},
        )
        row["constraints"] = {"u1": {"tokens": ["⟦P0⟧"]}}
        good = {"u1": "⟦P0⟧ came.", "u2": "\\C[2]Name\\C[0] it is.", "u3": "Hello."}
        checked = partial(result_files.translated, row, codes=True)
        self.assertEqual(checked(good), good)
        with self.assertRaises(ValueError) as refused:
            checked({**good, "u1": "Someone came.", "u2": "Name it is."})
        message = str(refused.exception)
        self.assertRegex(
            message,
            r"^2 lines are no usable translation:\n"
            r"- u1: it changed a protected token\.\n"
            r"- u2: its control codes differ from the source's \(.+\)\.\n"
            r"Translate them again, or decline the request",
        )
        self.assertEqual(
            result_files.finding(message),
            (False, message.split("\n", 1)[1].rsplit("\n", 1)[0]),
        )
        # One bad line keeps the form a run's Lines reason reads back.
        with self.assertRaises(ValueError) as refused:
            checked({**good, "u1": "Someone came."})
        message = str(refused.exception)
        self.assertTrue(
            message.startswith(
                "u1 is no usable translation: it changed a protected token. "
            )
        )
        self.assertEqual(
            result_files.finding(message), (False, "it changed a protected token")
        )
        # A refusal note among them reads back as a refusal.
        note = "I can't help with translating this content."
        for reply in [{**good, "u3": note}, {**good, "u2": "Name it is.", "u3": note}]:
            with self.subTest(reply=reply), self.assertRaises(ValueError) as refused:
                checked(reply)
            self.assertIn("u3", str(refused.exception))
            self.assertEqual(result_files.finding(str(refused.exception)), (True, ""))

    def test_a_stray_backslash_is_written_as_the_game_draws_it(self):
        # Guided restored a stray slash before a name doubled, \Kanade, which
        # MV/MZ draw as a backslash where the Japanese drew none. Each slash
        # pair the source drew stays, its codes stay byte for byte, and a
        # value Guided cached in the doubled form is written so too.
        from util.runtime_text import (
            protect_script_codes,
            restore_script_codes,
            written_orphan_backslashes,
        )

        for source, reply, written in [
            # The Alvatia line: the slash after the face codes draws nothing.
            (
                "\\F[k5]\\AA[F]\\カナデさん……。",
                "{0}{1}{2}Kanade-san...",
                "\\F[k5]\\AA[F]Kanade-san...",
            ),
            # A deliberate drawn backslash and a real code after a stray slash.
            ("\\\\ヘレン\\C[1]だ。", "{0}Helen {1}it is.", "\\\\Helen \\C[1]it is."),
            ("\\ヘレン\\C[1]だ。", "{0}Helen {1}it is.", "Helen \\C[1]it is."),
            # An odd run of three draws one backslash.
            ("\\\\\\ヘレン", "{0}Helen", "\\\\Helen"),
            # A code without an argument before it keeps the name apart,
            # where \\fbKanade would read one code.
            ("\\fb\\カナデ", "{0}{1}Kanade", "\\fb Kanade"),
        ]:
            with self.subTest(source=source):
                _protected, replacements = protect_script_codes(source)
                placeholders = list(replacements)
                self.assertEqual(
                    restore_script_codes(
                        reply.format(*placeholders), replacements, as_written=True
                    ),
                    written,
                )
        # A Guided value cached before the fix, and any spelling the code
        # check accepts, is written as the game draws it; a line kept in its
        # source is left as it is.
        source = "\\F[k5]\\AA[F]\\カナデさん……。"
        for cached in [
            "\\F[k5]\\AA[F]\\\\Kanade-san...",
            "\\F[k5]\\AA[F]\\Kanade-san...",
            "\\F[k5]\\AA[F]Kanade-san...",
        ]:
            self.assertEqual(
                written_orphan_backslashes(source, cached),
                "\\F[k5]\\AA[F]Kanade-san...",
            )
        self.assertEqual(written_orphan_backslashes(source, source), source)
        # A cached line with a stray slash and a drawn backslash, the first
        # escaped the same as the second, is written by their order.
        self.assertEqual(
            written_orphan_backslashes(
                "\\ヘレンと\\\\マーク", "\\\\Helen and \\\\mark"
            ),
            "Helen and \\\\mark",
        )
        # A deliberate drawn backslash stays, also one a written line holds
        # after its name, and two names each lose their slash alike.
        for source, cached, written in [
            ("\\\\ヘレン", "\\\\Helen", "\\\\Helen"),
            ("\\ヘレン\\\\", "Helen\\\\", "Helen\\\\"),
            (" \\カナデ\\カナデ", " \\Kanade\\Kanade", " KanadeKanade"),
        ]:
            self.assertEqual(written_orphan_backslashes(source, cached), written)

    def test_results_export_lines_as_guided_cleans_every_reply_line(self):
        # Assistant-led exported curly apostrophes, 「」, 。 and stray っ that
        # Guided's reply cleanup writes as ', ", . and nothing, and a stray
        # slash before a name, which MV/MZ read as an unknown code once
        # translated. It was then written doubled, which MV/MZ draw as a
        # backslash the source never drew, so it is left out, as the source's
        # slash draws nothing. The game is MV/MZ, whose text reads backslash
        # codes, so its export is pinned byte for byte.
        (self.game / "data").mkdir()
        (self.game / "data/System.json").write_text("{}", "utf-8")
        (self.game / "js").mkdir()
        (self.game / "js/plugins.js").write_text("var $plugins = [];", "utf-8")
        sources = {
            "apostrophe": "大丈夫だよ。",
            "quote": "「待って！」と彼女は言った。",
            "stop": "ここで休もう。",
            "sokuon": "あっ、【P0】を見て。",
            "slash": "\\ヘレンが来た。",
        }
        accepted = {
            "apostrophe": "It’s fine.",
            "quote": "「Wait!」 she said.",
            "stop": "Let's rest here。",
            "sokuon": "Ahっ, look at 【P0】.",
            "slash": "\\Helen has come.",
        }
        row = logical_request(
            {
                "id": "scene",
                "sources": sources,
                # A protected token keeps its spelling.
                "constraints": {"sokuon": {"tokens": ["【P0】"]}},
            },
            {"user": ""},
        )
        results = Results(self.game)
        saved = results.accept(row, accepted, {})
        saved["reviewed"] = {
            identity: review_digest(sources[identity], text)
            for identity, text in accepted.items()
        }
        write_json(project_path(self.game, results.relative(row)), saved)
        cleaned = {
            "apostrophe": "It's fine.",
            "quote": '"Wait!" she said.',
            "stop": "Let's rest here.",
            "sokuon": "Ah, look at 【P0】.",
            "slash": "Helen has come.",
        }

        def exported(quotes=True):
            plan = {"requests": [row], "complete": True, "convertQuotes": quotes}
            relative, changed = results.export(plan)
            index = json.loads(project_path(self.game, relative).read_text("utf-8"))
            part = project_path(self.game, index["parts"][0])
            units = json.loads(part.read_text("utf-8"))["units"]
            return {unit["source_id"]: unit for unit in units}, changed, part

        units, changed, part = exported()
        self.assertTrue(changed)
        self.assertEqual(
            {key: unit["translation"] for key, unit in units.items()}, cleaned
        )
        # The receipt keeps what was accepted, and a review of it covers the
        # cleaned text.
        self.assertEqual(results.get(row)["translations"], accepted)
        self.assertEqual(
            units["quote"]["reviewed_sha256"],
            review_digest(sources["quote"], cleaned["quote"]),
        )
        # A run frozen with convertQuotes off keeps the corner brackets.
        self.assertEqual(
            exported(quotes=False)[0]["quote"]["translation"], "「Wait!」 she said."
        )
        # An export written by the older rules is written again, and a run
        # already in the game reads no new translation.
        older = json.loads(part.read_text("utf-8"))
        for unit in older["units"]:
            unit["translation"] = accepted[unit["source_id"]]
        part.write_text(json.dumps(older), "utf-8")
        index = part.parent.with_suffix(".json")
        document = json.loads(index.read_text("utf-8"))
        del document["version"]
        index.write_text(json.dumps(document), "utf-8")
        # As after a restart, which forgets the parts this process wrote.
        result_files._PARTS.clear()
        units, changed, _part = exported()
        self.assertFalse(changed)
        self.assertEqual(units["stop"]["translation"], cleaned["stop"])
        # A translation corrected while the rules moved still counts.
        older = json.loads(part.read_text("utf-8"))
        older["units"][0]["translation"] = "It's all right."
        part.write_text(json.dumps(older), "utf-8")
        document = json.loads(index.read_text("utf-8"))
        del document["version"]
        index.write_text(json.dumps(document), "utf-8")
        result_files._PARTS.clear()
        self.assertTrue(exported()[1])

    def test_results_export_keeps_a_slash_where_the_game_reads_no_codes(self):
        # A Unity readme's save path, C:\Users\ユーザー名\AppData, was
        # exported as C:\Users\\Username\AppData: the slash RPG Maker needs
        # doubled before text no code names was doubled on every engine.
        source = "セーブ先: C:\\Users\\ユーザー名\\AppData"
        accepted = "Save path: C:\\Users\\Username\\AppData"
        row = logical_request(
            {"id": "readme", "sources": {"path": source}}, {"user": ""}
        )
        results = Results(self.game)
        results.accept(row, {"path": accepted}, {})
        relative, _changed = results.export({"requests": [row], "complete": True})
        index = json.loads(project_path(self.game, relative).read_text("utf-8"))
        part = json.loads(project_path(self.game, index["parts"][0]).read_text("utf-8"))
        self.assertEqual(part["units"][0]["translation"], accepted)
        self.assertEqual(results.exported(row, results.get(row)), {"path": accepted})

    def test_a_manual_run_says_why_a_request_was_not_saved_and_what_to_do(self):
        # A Manual run whose reply broke a line's max_lines ended Blocked
        # with "Review unresolved requests", which named no reason, and a
        # Manual project has no assistant to review them.
        job, _plan = self.run_record(method="manual")

        class TooLong(LiveProvider):
            def live(self, _params):
                return {
                    "text": '{"line":"Yes.\\nYes. ⟦P0⟧"}',
                    "prompt_tokens": 5,
                    "completion_tokens": 4,
                }

        Runner(self.store, job["id"], TooLong(), lambda: None).step()
        current, _plan = self.store.load(job["id"])
        self.assertEqual(current["status"], "failed")
        self.assertIn("max_lines", current["message"])
        self.assertIn("Estimate again", current["message"])
        # A reply whose failing line keeps its source text saves the rest,
        # which leaves that line untranslated, not every line translated.
        sources = {"line": "今日はとても良い天気ですね。", "moan": "ん♥っ…"}
        job, _plan = self.run_record(
            requests=[logical_request({"id": "partly", "sources": sources}, {})],
            method="manual",
        )

        class Repeats(LiveProvider):
            def live(self, _params):
                return {
                    "text": json.dumps({"line": "a" * 50, "moan": "Mm♥Ah"}),
                    "prompt_tokens": 5,
                    "completion_tokens": 4,
                }

        Runner(self.store, job["id"], Repeats(), lambda: None).step()
        current, _plan = self.store.load(job["id"])
        self.assertEqual(current["status"], "complete")
        self.assertIn("Estimate again", current["message"])

    def test_a_batch_keeps_the_passing_lines_of_a_reply_and_goes_on(self):
        # One failing line failed its packed Batch request, which stopped the
        # run before its later provider jobs, and the retry paid for every
        # line of the request again.
        sources = {"line": "今日はとても良い天気ですね。", "moan": "ん♥っ…"}
        rows = [
            logical_request({"id": name, "sources": sources}, {"user": name})
            for name in ("partly", "later", "whole")
        ]
        replies = {
            "partly": {"line": "a" * 50, "moan": "Mm♥Ah"},
            # With no line that passes, the request fails, and a retry
            # sends only lines that failed.
            "whole": {"line": ".", "moan": "ん♥っ…"},
            "later": {"line": "Lovely weather today.", "moan": "Mm♥Ah"},
        }
        job, plan = self.run_record("batch", rows)
        # Two requests per provider job, so the last is sent only after the
        # first two are collected.
        plan["batch_limits"] = [2, 100000]
        write_json(self.store.folder(job["id"]) / "plan.json", plan)
        job["plan_sha256"] = digest(plan)
        self.store.save(job)

        class Provider(BatchProvider):
            def collect(self, _identity, mapping):
                return (
                    {
                        name: {"text": json.dumps(replies[name])}
                        for name in mapping.values()
                    },
                    [],
                    {"input_tokens": 10},
                )

        provider = Provider()
        provider.ended = True
        Runner(self.store, job["id"], provider, lambda: None).step()
        current, _plan = self.store.load(job["id"])
        self.assertEqual(provider.calls, 2)
        self.assertEqual(
            {name: row["state"] for name, row in current["states"].items()},
            {"partly": "accepted", "later": "accepted", "whole": "failed"},
        )
        # The run said only "Review unresolved requests", which read as a
        # provider failure, and Assistant-led's prompt then quoted the rest
        # Live at about twice the Batch price.
        self.assertEqual(current["status"], "failed")
        self.assertEqual(
            current["message"],
            "1 request failed validation, so its lines were not saved; 2 others "
            "are saved. Estimate its lines again in the same mode.",
        )
        results = Results(self.game)
        self.assertEqual(
            results.get(rows[0])["translations"],
            {"line": sources["line"], "moan": "Mm♥Ah"},
        )
        self.assertIn(
            "Excessive character repetition", current["states"]["partly"]["message"]
        )
        # A later poll recovers the run and keeps that note.
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(
            self.store.load(job["id"])[0]["states"]["partly"],
            current["states"]["partly"],
        )

    def test_api_requests_key_lines_by_position_and_save_replies_by_unit_id(self):
        # Unit IDs can be long paths, and a request repeated each in every
        # list it held and the reply; API payloads now key lines 1 to N.
        line = "www/data/Map001.json/events/1/pages/0/list/"
        units = organize.units_input(
            {
                "version": 1,
                "units": [
                    {
                        "id": line + "3",
                        "group": "Map001",
                        "scene": "A",
                        "source": "\\C[2]行こう。",
                        "kind": "dialogue",
                        "speaker": "リリ",
                        "tokens": ["\\C[2]"],
                    },
                    {
                        "id": line + "5",
                        "group": "Map001",
                        "scene": "A",
                        "source": "夜が明けた。",
                        "kind": "narration",
                    },
                    {
                        "id": line + "9",
                        "group": "Map001",
                        "scene": "B",
                        "source": "戻る",
                        "kind": "ui",
                    },
                ],
            }
        )
        batch = organize.plan(units, "work/units.json", True, 50)["batches"][0]
        row = logical_request(
            batch, {"user": "", "scene_context": batch["scene_context"]}
        )
        configuration = {"mode": "live", "model": "fixture", "lineKeys": LINE_KEYS}
        view = provider_view(row, configuration)
        self.assertEqual(
            view["sources"], {"1": "\\C[2]行こう。", "2": "夜が明けた。", "3": "戻る"}
        )
        self.assertEqual(view["constraints"], {"1": {"tokens": ["\\C[2]"]}})
        # Only named lines are listed; kinds and scenes go by line range.
        self.assertIn("\nリリ: 1\n\n", view["user"])
        self.assertIn("dialogue 1; narration 2; ui 3", view["user"])
        self.assertTrue(view["scene_context"].endswith("\n- A: lines 1-2\n- B: line 3"))
        self.assertNotIn("www/data", view["user"] + view["scene_context"])
        # Earlier runs, and scene notes written another way, keep unit IDs.
        foreign = logical_request(batch, {"user": "", "scene_context": "At the gate"})
        for kept, policy in ((row, {}), (foreign, configuration)):
            self.assertEqual(provider_view(kept, policy)["sources"], row["sources"])
        row["params"] = {"model": "fixture", "messages": []}
        replies = iter(
            [
                '{"1": "\\\\C[2]Let\'s go.", "2": "Dawn broke.", "3": "Back"}',
                '{"1": "\\\\C[2]Let\'s go.", "2": "Dawn broke."}',
            ]
        )

        class Keyed(LiveProvider):
            def live(self, _params):
                return {"text": next(replies)}

        accepted = None
        for state in ("accepted", "failed"):
            (self.game / state).mkdir()
            # Each attempt is a game of its own.
            register(self.root / "profile", state, self.game / state)
            plan = {
                "version": 1,
                "kind": "translation",
                "source": str(self.game / state),
                "complete": True,
                "requests": [row],
                "configuration": configuration,
                "batch_limits": [50, 100000],
            }
            job = self.store.create(state, plan, {"cost": 1})
            self.store.authorize(job)
            Runner(self.store, job["id"], Keyed(), lambda: None).step()
            current, _plan = self.store.load(job["id"])
            self.assertEqual(current["states"][row["id"]]["state"], state)
            accepted = accepted or Results(self.game / state).get(row)
        self.assertEqual(
            accepted["translations"],
            {
                line + "3": "\\C[2]Let's go.",
                line + "5": "Dawn broke.",
                line + "9": "Back",
            },
        )

    def test_name_codes_reach_the_model_as_actors_names_and_come_back_as_codes(self):
        # Assistant-led sent \N[1] as it is, so the English around it lost its
        # grammar and the model could not tell the actor's gender; Guided
        # shows the actor's name and puts the code back.
        from types import SimpleNamespace

        from util import actor_names, len_translation

        actors = {1: "Mika", 2: "Rio"}
        # Adjacent codes stay apart, a variable a script set to an actor's
        # name shows it, and an actor no glossary row names stays a code.
        self.assertEqual(
            actor_names.shown("\\N[1]と\\N[2]\\N[1]が来た。", actors, {}),
            ("MikaとRio Mikaが来た。", {"Mika": "\\N[1]", "Rio": "\\N[2]"}),
        )
        self.assertEqual(
            actor_names.shown("\\V[4]と\\N[3]だ。", actors, {4: 1}),
            ("Mikaと\\N[3]だ。", {"Mika": "\\V[4]"}),
        )
        self.assertIsNone(actor_names.shown("\\N[3]だ。", actors, {}))
        # One name for two spellings could not be told apart again.
        self.assertIsNone(actor_names.shown("\\N[1]と\\V[4]", actors, {4: 1}))
        # Guided's blank, player-named slot takes the first free given name.
        assigned = {}
        self.assertEqual(actor_names.fallback_name(5, {"Alex"}, assigned), "Blake")
        self.assertEqual(actor_names.fallback_name(5, set(), assigned), "Blake")

        sources = {"u1": "\\N[1]と\\N[2]\\N[1]が来た。", "u2": "\\N[3]は残った。"}
        shared = {
            "system": "Translate.",
            "glossary": "# Game Characters\n"
            "ミカ (Mika) - Female, actor ID 1\nリオ (Rio) - Male, actor ID 2\n",
            "content_sha256": "guidance",
        }
        references = {"status": "none", "matches": {}}

        def compiled(**options):
            with (
                patch.object(len_translation, "shared_context", lambda *_a: shared),
                patch.object(
                    len_translation, "reference_context", lambda *_a: references
                ),
            ):
                (row,) = len_translation.request_contexts(
                    SimpleNamespace(game_root=self.game),
                    [{"id": "scene", "sources": sources}],
                    "English",
                    **options,
                )
            return row

        # The model reads the names, and the actors' glossary entries join.
        context = compiled(actor_variables={})["context"]
        self.assertIn("ミカ (Mika) - Female", context["glossary"])
        self.assertIn('"MikaとRio Mikaが来た。"', context["user"])
        self.assertEqual(
            context["actor_names"],
            {
                "u1": {
                    "text": "MikaとRio Mikaが来た。",
                    "codes": {"Mika": "\\N[1]", "Rio": "\\N[2]"},
                }
            },
        )
        # A run frozen without the policy compiles the request it did.
        older = compiled()["context"]
        self.assertNotIn("actor_names", older)
        self.assertEqual(older["glossary"], "")

        batch = {
            "id": "scene",
            "sources": sources,
            "kinds": {"u1": "narration", "u2": "narration"},
            "speakers": {"u1": None, "u2": None},
            "constraints": {
                "u1": {"tokens": ["\\N[1]", "\\N[2]"], "max_characters": 60},
                "u2": {"tokens": ["\\N[3]"]},
            },
        }
        row = logical_request(batch, {**context, "user": ""})
        configuration = {"mode": "live", "model": "fixture", "lineKeys": LINE_KEYS}
        view = provider_view(row, configuration)
        self.assertEqual(
            view["sources"], {"1": "MikaとRio Mikaが来た。", "2": "\\N[3]は残った。"}
        )
        # The model keeps each name in place of its code, which the restored
        # reply must hold, and its bound counts the names.
        self.assertEqual(
            view["constraints"],
            {
                "1": {"tokens": ["Mika", "Rio"], "max_characters": 57},
                "2": {"tokens": ["\\N[3]"]},
            },
        )
        # An assistant reads each line as the model does, its bounds beside it.
        self.assertEqual(
            assistant_view(row)["lines"],
            {
                "u1": {
                    "text": "MikaとRio Mikaが来た。",
                    "kind": "narration",
                    "tokens": ["Mika", "Rio"],
                    "max_characters": 57,
                },
                "u2": {
                    "text": "\\N[3]は残った。",
                    "kind": "narration",
                    "tokens": ["\\N[3]"],
                },
            },
        )
        self.assertEqual(
            result_files.translated(
                row,
                {"u1": "Mika came with Rio and Mika.", "u2": "\\N[3] stayed."},
                codes=True,
            )["u1"],
            "\\N[1] came with \\N[2] and \\N[1].",
        )
        # Only the codes a reply lacks are restored, so a name it adds stays
        # a word.
        self.assertEqual(
            result_value(
                row,
                {"u1": "\\N[1] came, Mika said, with Rio Mika.", "u2": "\\N[3]."},
            )["u1"],
            "\\N[1] came, \\N[1] said, with \\N[2] Mika.",
        )
        # A name inside another word is restored only for a missing code.
        self.assertEqual(
            actor_names.restore("Ann met MaryAnn.", {"Ann": "\\N[1]"}, {"Ann": 1}),
            "\\N[1] met MaryAnn.",
        )
        # A request compiled without the policy restores nothing.
        plain = logical_request(batch, {**older, "user": ""})
        self.assertEqual(
            provider_view(plain, configuration)["sources"]["1"], sources["u1"]
        )
        with self.assertRaisesRegex(ValueError, "changed a protected token"):
            result_value(plain, {"u1": "Mika came with Rio and Mika.", "u2": "\\N[3]."})

        # An API run's receipt and export hold the game's codes.
        row["params"] = {"model": "fixture", "messages": []}

        class Named(LiveProvider):
            def live(self, _params):
                return {
                    "text": '{"1": "Mika came with Rio and Mika.", '
                    '"2": "\\\\N[3] stayed."}'
                }

        register(self.root / "profile", "names", self.game)
        plan = {
            "version": 1,
            "kind": "translation",
            "source": str(self.game),
            "complete": True,
            "requests": [row],
            "configuration": configuration,
            "batch_limits": [50, 100000],
        }
        job = self.store.create("names", plan, {"cost": 1})
        self.store.authorize(job)
        Runner(self.store, job["id"], Named(), lambda: None).step()
        self.assertEqual(
            Results(self.game).get(row)["translations"],
            {"u1": "\\N[1] came with \\N[2] and \\N[1].", "u2": "\\N[3] stayed."},
        )

    def test_reviewed_correction_retains_history_and_rejects_a_stale_result_hash(self):
        row = request()
        results = Results(self.game)
        old = results.accept(row, {"line": "Yes. ⟦P0⟧"}, {})
        changed = results.correct(
            row, {"line": "Of course. ⟦P0⟧"}, old["result_sha256"], {"correction": True}
        )
        self.assertNotEqual(old["result_sha256"], changed["result_sha256"])
        self.assertNotIn("reviewed", changed)
        with self.assertRaises(ValueError):
            results.correct(row, {"line": "No. ⟦P0⟧"}, old["result_sha256"], {})
        history = list(
            (self.game / ".dazedtl/len-method/work/accepted-history").rglob("*.json")
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(
            json.loads(history[0].read_text(encoding="utf-8"))["translations"],
            old["translations"],
        )

    def test_a_receipt_of_refusal_notes_or_source_text_reads_as_not_translated(self):
        # Receipts from before 2.34.5 kept "Declined." as a translation; they
        # were exported, counted translated and never resent. So was one
        # giving every line back in its source text, as a reply kept whole is.
        refused, kept, echoed = request("refused"), request("kept"), request("echoed")
        results = Results(self.game)
        for row, text in (
            (refused, "Declined. ⟦P0⟧"),
            (kept, "Yes. ⟦P0⟧"),
            (echoed, echoed["sources"]["line"]),
        ):
            translations = {"line": text}
            write_json(
                project_path(self.game, results.relative(row), exists=False),
                {
                    "version": 1,
                    "request_sha256": row["fingerprint"],
                    "sources_sha256": digest(row["sources"]),
                    "translations": translations,
                    "result_sha256": digest(translations),
                    "provenance": {},
                },
            )
        self.assertIsNone(results.get(refused))
        self.assertIsNone(results.get(echoed))
        self.assertEqual(results.get(kept)["translations"], {"line": "Yes. ⟦P0⟧"})
        # Translating it again replaces the note and archives its receipt.
        saved = results.accept(refused, {"line": "Yes. ⟦P0⟧"}, {})
        self.assertEqual(results.get(refused), saved)
        # Source text given back is refused now, as a refusal note is.
        with self.assertRaisesRegex(ValueError, "every line is its source text"):
            results.accept(echoed, echoed["sources"], {})
        results.accept(echoed, {"line": "Yes. ⟦P0⟧"}, {})
        history = (self.game / ".dazedtl/len-method/work/accepted-history").rglob(
            "*.json"
        )
        self.assertEqual(
            sorted(
                json.loads(path.read_text(encoding="utf-8"))["translations"]["line"]
                for path in history
            ),
            ["Declined. ⟦P0⟧", "はい。⟦P0⟧"],
        )

    def test_requests_sharing_a_payload_are_sent_once_and_answered_alike(self):
        # A scene two maps repeat made two requests the provider reads the
        # same, and both were paid; Guided queues it once for both files.
        rule = {"tokens": ["⟦P0⟧"], "max_lines": 1}
        copy = logical_request(
            {
                "id": "copy",
                "sources": {"again": "はい。⟦P0⟧"},
                "constraints": {"again": rule},
            },
            {"speakers": {"again": "Lili"}},
        )
        rows = [request(), copy]
        for row in rows:
            row["params"] = {"model": "fixture", "messages": []}
        self.assertEqual(askers(rows), {"copy": "scene"})
        rejection = ValueError("Provider rejected the request")
        rejection.status_code = 400
        for mode, policy, calls in (
            ("live", SHARED_PAYLOADS, 1),
            ("batch", SHARED_PAYLOADS, 1),
            # A run frozen before the policy sends each.
            ("older", None, 2),
            # A request whose answer failed leaves its askers unsent.
            ("rejected", SHARED_PAYLOADS, 1),
        ):
            with self.subTest(mode=mode):
                game = self.game / mode
                game.mkdir()
                register(self.root / "profile", mode, game)
                plan = {
                    "version": 1,
                    "kind": "translation",
                    "source": str(game),
                    "complete": True,
                    "requests": rows,
                    "configuration": {
                        "mode": "batch" if mode == "batch" else "live",
                        "model": "fixture",
                    },
                    "batch_limits": [50, 100000],
                }
                if policy:
                    plan.update(shared_payloads=policy, askers={"copy": "scene"})
                job = self.store.create(mode, plan, {"cost": 1})
                self.store.authorize(job)
                provider = (
                    BatchProvider()
                    if mode == "batch"
                    else LiveProvider(rejection if mode == "rejected" else None)
                )
                provider.ended = True
                Runner(self.store, job["id"], provider, lambda: None).step()
                current, _plan = self.store.load(job["id"])
                self.assertEqual(provider.calls, calls)
                if mode == "rejected":
                    self.assertEqual(current["states"]["copy"]["state"], "failed")
                    self.assertIn("Not sent", current["states"]["copy"]["message"])
                    # Lines says of the asker's line what became of the
                    # request that asked for both.
                    units = {
                        unit: {"source": source}
                        for row in rows
                        for unit, source in row["sources"].items()
                    }
                    self.assertEqual(
                        unit_reasons.UnitRuns(self.store, mode, set).left(units),
                        dict.fromkeys(
                            units,
                            Reason(FAILED, current["states"]["scene"]["message"]),
                        ),
                    )
                    continue
                self.assertEqual(len(current["request_usage"]), calls)
                if not policy:
                    continue
                self.assertEqual(current["status"], "complete")
                self.assertEqual(
                    Results(game).get(copy)["translations"], {"again": "Yes. ⟦P0⟧"}
                )
                if mode == "batch":
                    self.assertEqual(
                        [item["request"] for item in current["batches"][0]["items"]],
                        ["scene"],
                    )

    def test_lines_reads_what_a_run_left_of_each_line_from_its_record(self):
        from dazedtl.translation.refusals import MESSAGE as REFUSAL
        from dazedtl.translation.runner import kept_message

        rule = {"tokens": ["⟦P0⟧"], "max_lines": 1}

        def asked(identity):
            lines = {f"{identity}/1": "はい。⟦P0⟧", f"{identity}/2": "いいえ。⟦P0⟧"}
            return logical_request(
                {
                    "id": identity,
                    "sources": lines,
                    "constraints": dict.fromkeys(lines, rule),
                },
                {"speakers": {}},
            )

        def unusable(reply):
            row = asked("unkept")
            with self.assertRaises(ValueError) as refused:
                result_files.translated(
                    row, dict.fromkeys(row["sources"], reply), codes=True
                )
            return str(refused.exception)

        short, note = unusable(". ⟦P0⟧"), unusable("[Not translated] ⟦P0⟧")
        checked = {"state": "failed", jobs.FAILED_VALIDATION: True}
        settles = Reason(UNSURE, "The run strip")
        # Each request's saved state, and what Lines says of its lines.
        states = {
            "failed": ({"state": "failed", "message": "HTTP 400"}, FAILED),
            "unkept": ({**checked, "message": short}, UNKEPT),
            "noted": ({**checked, "message": note}, Reason(REFUSED)),
            "refused": ({"state": "failed", "message": REFUSAL}, Reason(REFUSED)),
            "declined": ({"state": "declined", "message": "No."}, Reason(DECLINED)),
            "unsure": ({"state": "uncertain"}, settles),
            "sending": ({"state": "sending"}, settles),
            "reviewed": (
                {"state": "failed", "message": jobs.REVIEWED},
                Reason(STOPPED),
            ),
            "queued": ({"state": "queued"}, Reason(STOPPED)),
            "pending": ({"state": "pending"}, Reason(STOPPED)),
            # A withdrawn request was never sent, and a translated one has
            # nothing to say.
            "withdrawn": ({"state": "failed", "message": "Not sent: quote."}, None),
            "accepted": ({"state": "accepted", "message": ""}, None),
        }
        rows = [asked(identity) for identity in [*states, "kept"]]
        job, _plan = self.run_record(requests=rows)
        job["status"] = "failed"
        job["states"] = {identity: row for identity, (row, _reason) in states.items()}
        # An accepted reply names the line it kept in its source text.
        job["states"]["kept"] = {
            "state": "accepted",
            "message": kept_message({"kept/2": "collapsed to a mark"}),
        }
        self.store.save(job)
        units = {
            unit: {"source": source}
            for row in rows
            for unit, source in row["sources"].items()
        }
        left = unit_reasons.UnitRuns(self.store, "project", set).left(units)
        # A check's finding is quoted without the unit it names and its
        # advice to the assistant.
        found = left.pop("unkept/1")
        self.assertEqual((found.kind, left.pop("unkept/2")), (UNKEPT, found))
        self.assertTrue(found.detail and found.detail in short)
        self.assertNotRegex(found.detail, "unkept|Translate it")
        self.assertEqual(left.pop("failed/1"), Reason(FAILED, "HTTP 400"))
        self.assertEqual(left.pop("kept/2"), Reason(UNKEPT, "collapsed to a mark"))
        self.assertEqual(
            left,
            {
                f"{identity}/{line}": reason
                for identity, (_row, reason) in states.items()
                for line in (1, 2)
                if isinstance(reason, Reason) and (identity, line) != ("failed", 1)
            }
            | {"failed/2": Reason(FAILED, "HTTP 400")},
        )
        # While the run works its unanswered lines are in it, and a line
        # whose source changed since is one no run sent.
        units["pending/2"] = {"source": "ええ。⟦P0⟧"}
        working = unit_reasons.UnitRuns(
            self.store, "project", lambda: {job["id"]}
        ).left(units)
        self.assertEqual(
            (working["pending/1"], working["queued/1"], "pending/2" in working),
            (Reason(WORKING), Reason(WORKING), False),
        )
        # An estimate nobody approved says nothing, so the last run to send
        # the line still does.
        later, _plan = self.run_record(requests=rows)
        self.assertEqual(later["status"], "ready")
        self.assertEqual(
            unit_reasons.UnitRuns(self.store, "project", set).left(units)["failed/1"],
            Reason(FAILED, "HTTP 400"),
        )

    def test_a_live_split_scenes_later_part_carries_the_english_delivered_before(
        self,
    ):
        # A later part of a split Assistant-led scene saw only its earlier
        # source lines, so its narration tense and forms of address broke at
        # the split; Guided's Live chunks carry the previous chunk's English.
        from util.prompt_pair import delivered_block
        from util.translation import buildOpenAIRequest

        sources = {
            "u1": "今日は森へ行きましたね。",
            "u2": "雨が降りそうでしたよ。",
            "u3": "それでも歩き続けました。",
            "u4": "やがて村が見えました。",
            "v1": "店はもう閉まっています。",
        }
        english = {
            "u1": "Today we went to the forest.",
            "u2": "It looked like it would rain.",
            "u3": "Even so, we kept walking.",
            "u4": "Before long, the village came into view.",
            "v1": "The shop is already closed.",
        }
        rows = [
            logical_request(
                {"id": ids[0], "sources": {key: sources[key] for key in ids}},
                {"user": ""},
            )
            for ids in (("u1", "u2"), ("u3",), ("u4",), ("v1",))
        ]
        preceding = {"u3": ["u1", "u2"], "u4": ["u2", "u3"]}
        for row in rows:
            row["params"] = {
                "model": "fixture",
                "messages": [
                    {"role": "user", "content": "source context"},
                    {"role": "user", "content": json.dumps(row["sources"])},
                ],
            }

        class Provider:
            def __init__(self, bad=()):
                self.sent, self.bad = {}, bad

            def live(self, params):
                asked = json.loads(params["messages"][-1]["content"])
                self.sent[next(iter(asked))] = deepcopy(params)
                return {
                    "text": json.dumps(
                        {key: "." if key in self.bad else english[key] for key in asked}
                    )
                }

        def run(name, policy=organize.DELIVERED, bad=(), earlier=()):
            game = self.game / name
            game.mkdir()
            register(self.root / "profile", name, game)
            for row in rows:
                if row["id"] in earlier:
                    Results(game).accept(
                        row, {key: english[key] for key in row["sources"]}, {}
                    )
            plan = {
                "version": 1,
                "kind": "translation",
                "source": str(game),
                "complete": True,
                "requests": rows,
                "configuration": {"mode": "live", "model": "fixture"},
                "batch_limits": [50, 100000],
            }
            if policy:
                plan.update(delivered=policy, preceding=preceding)
            job = self.store.create(name, plan, {"cost": 1})
            self.store.authorize(job)
            provider = Provider(bad)
            Runner(self.store, job["id"], provider, lambda: None).step()
            return provider.sent, self.store.load(job["id"])[0]

        def block(*keys):
            return {
                "role": "user",
                "content": delivered_block([english[key] for key in keys]),
            }

        sent, job = run("delivered")
        self.assertEqual(job["status"], "complete")
        # Each later part is sent after the part before it, with Guided's
        # block of that part's English for the lines it quotes, just before
        # its own text; other requests are sent as compiled.
        self.assertEqual(list(sent), ["u1", "u3", "u4", "v1"])
        for row in rows:
            identity = row["id"]
            expected = row["params"]["messages"]
            if identity in preceding:
                expected = [expected[0], block(*preceding[identity]), expected[1]]
            self.assertEqual(sent[identity]["messages"], expected)
        self.assertEqual(
            job["delivered"],
            {
                "u3": [english["u1"], english["u2"]],
                "u4": [english["u2"], english["u3"]],
            },
        )
        self.assertIn(
            "Preceding English Translation (already delivered):",
            block("u1")["content"],
        )
        # It is the block Guided's Live builder places after the source.
        shared = {
            "system": "Translate.",
            "user": "u3",
            "history": "u1\nu2",
            "penalty": 0,
            "formatType": "json",
            "model": "fixture",
            "request_instructions": "Reply in JSON.",
        }
        self.assertEqual(
            delivered_params(
                buildOpenAIRequest(**shared), [english["u1"], english["u2"]], {}
            ),
            buildOpenAIRequest(
                **shared, delivered_context=[english["u1"], english["u2"]]
            ),
        )
        # A run that stopped after the first part resumes with its saved
        # English and never sends that part again.
        sent, job = run("resumed", earlier=("u1",))
        self.assertEqual(list(sent), ["u3", "u4", "v1"])
        self.assertEqual(sent["u3"]["messages"][1], block("u1", "u2"))
        # A quoted line without a translation, kept in its source text or
        # in a part that failed, passes no English on, as in Guided.
        sent, job = run("kept", bad=("u2",))
        self.assertEqual(job["states"]["u1"]["state"], "accepted")
        self.assertEqual(sent["u3"], rows[1]["params"])
        self.assertEqual(sent["u4"], rows[2]["params"])
        self.assertNotIn("delivered", job)
        sent, job = run("failed", bad=("u3",))
        self.assertEqual(job["states"]["u3"]["state"], "failed")
        self.assertEqual(sent["u3"]["messages"][1], block("u1", "u2"))
        self.assertEqual(sent["u4"], rows[2]["params"])
        self.assertEqual(list(job["delivered"]), ["u3"])
        # A run frozen without the policy sends its parts as compiled.
        sent, job = run("older", policy=None)
        for row in rows:
            self.assertEqual(sent[row["id"]], row["params"])

    def test_worker_owner_loss_stops_before_another_paid_request(self):
        alive = [True]
        job, _plan = self.run_record(requests=[request("one"), request("two")])
        store = RunStore(self.store.workspace, owner_alive=lambda: alive[0])

        class Provider(LiveProvider):
            def live(self, params):
                result = super().live(params)
                alive[0] = False
                return result

        provider = Provider()
        Runner(store, job["id"], provider, lambda: None).step()
        current, _plan = store.load(job["id"])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(current["status"], "stopped")
        self.assertEqual(current["states"]["one"]["state"], "accepted")
        self.assertEqual(current["states"]["two"]["state"], "pending")

    def test_a_killed_workers_temporary_files_go_once_the_app_sees_it_gone(self):
        # A killed worker never runs its own cleanup, so every forced stop
        # during Set up left a restored copy of the game in the temp folder.
        plan = {"version": 1, "kind": "operation", "source": str(self.game)}
        stopped, held = (self.store.create("project", plan) for _ in range(2))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.root)))
        for job in (stopped, held):
            restored = scratch(job["id"]) / "dazedtl-restore-1/data/System.json"
            restored.parent.mkdir(parents=True)
            restored.write_text("{}", encoding="utf-8")
            os.chmod(restored, stat.S_IREAD)
        worker = WorkspaceLock(self.store.folder(held["id"]))
        jobs = Jobs(self.store.workspace, False)
        worker.close()
        self.assertFalse(scratch(stopped["id"]).exists())
        self.assertTrue(scratch(held["id"]).exists())

        class Process:
            pid = 0
            exited = False

            def poll(self):
                return 0 if self.exited else None

        process = Process()
        with patch("subprocess.Popen", return_value=process) as launch:
            jobs.start(stopped["id"], "project")
        environment = launch.call_args.kwargs["env"]
        self.assertEqual(
            {environment[key] for key in ("TEMP", "TMP", "TMPDIR")},
            {str(scratch(stopped["id"]))},
        )
        (scratch(stopped["id"]) / "dazedtl-git-index-1").write_bytes(b"DIRC")
        process.exited = True
        jobs.reconcile()
        self.assertFalse(scratch(stopped["id"]).exists())

    def test_an_operations_record_names_the_file_it_is_on_however_long_it_takes(self):
        # A clean game ZIP's build passed thirty small files in a moment and
        # then spent 85 seconds on a 2 GB one. Its record, saved at most once
        # in half a second, named a small file for all that time, since the
        # big file's message came too soon after a save and the worker said
        # nothing more until the file was done.
        job = self.store.create(
            "project", {"version": 1, "kind": "operation", "source": str(self.game)}
        )
        progress = Progress(self.store, job, seconds=0.05)
        self.addCleanup(progress.close)

        def message():
            return self.store.record(job["id"])["message"]

        for said in (
            "28/163 · WAVLoader.dlp",
            "36/163 · a.dll",
            "37/163 · data.rbpack",
        ):
            progress(said)
        # The worker is inside the big file now.
        deadline = time.monotonic() + 2
        while message() != "37/163 · data.rbpack" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(message(), "37/163 · data.rbpack")
        # A message still waiting as the operation ends never replaces how
        # it ended, which would leave a finished build at work on screen.
        progress("38/163 · dxil.dll")
        progress.close()
        job.update(status="complete", message="Build clean game ZIP completed.")
        self.store.save(job)
        time.sleep(0.1)
        self.assertEqual(
            self.store.record(job["id"])["message"], "Build clean game ZIP completed."
        )

        # One error from a late save must not end the late saves, or every
        # message that comes too soon is dropped again from then on. The
        # clock moves only when told, so the second message comes too soon
        # however slow the machine: on a real clock a slow one made that
        # call the one that saved, and failed, which is not a late save.
        class Clock:
            now = time.monotonic()

            def monotonic(self):
                return self.now

            def __getattr__(self, name):
                return getattr(time, name)

        clock = Clock()
        tried = threading.Event()

        def odd(job):
            tried.set()
            raise RuntimeError("odd")

        with patch.object(jobs, "time", clock):
            late = Progress(self.store, job, seconds=0.05)
            self.addCleanup(late.close)
            late("36/163 · a.dll")
            with patch.object(self.store, "save", side_effect=odd):
                late("37/163 · data.rbpack")
                clock.now += 0.05
                self.assertTrue(tried.wait(2))
            clock.now += 0.05
            deadline = time.monotonic() + 2
            while message() != "37/163 · data.rbpack" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(message(), "37/163 · data.rbpack")

    def look(self, manager, step="final", gives_way=True):
        """A launch check's look at work for the project, its worker stood
        in for: it ends once it is asked to stop, as the real one does once
        the game it started is closed, unless it never *gives_way*."""
        plan = {
            "version": 1,
            "kind": "operation",
            "action": "launch_check",
            "source": str(self.game),
            "arguments": {"executable": "Game.exe", **({"step": step} if step else {})},
        }
        job = self.store.create("project", plan)
        job.update(status="running")
        self.store.save(job)
        store = self.store

        class Worker:
            code = None

            def poll(self):
                if self.code is None and gives_way and store.stopped(job["id"]):
                    self.code = 0
                return self.code

        manager.processes[job["id"]] = Worker()
        return job["id"]

    def step(self, name="final"):
        from dazedtl.translation import launch_gate

        steps = launch_gate.view(self.store.workspace, "project", self.game)["steps"]
        return next(row for row in steps if row["step"] == name)

    def test_a_look_gives_way_to_whoever_starts_and_holds_no_project(self):
        # For the half minute or more a look takes, every other action on
        # the project was refused, and every screen showed it busy.
        manager = Jobs(self.store.workspace, False)
        look = self.look(manager)
        stop = self.store.folder(look) / "stop.json"
        # Whoever only watches sees no work, or the look, and stops nothing.
        self.assertFalse(manager.busy("project"))
        self.assertFalse(manager.busy("project", "operation"))
        self.assertTrue(manager.busy("project", looks=True))
        self.assertTrue(manager.busy(looks=True))
        self.assertFalse(manager.busy("another", looks=True))
        self.assertFalse(stop.exists())
        # A run's own question never concerned an operation.
        self.assertFalse(manager.running("project", "translation"))
        self.assertFalse(stop.exists())
        # Whoever starts something is answered once the look's worker is gone.
        self.assertFalse(manager.running("project"))
        self.assertEqual(self.store.stop_reason(look), "yielded")
        self.assertEqual(manager.processes, {})
        kept = self.store.record(look)
        self.assertEqual(kept["status"], "stopped")
        self.assertEqual(kept["result"]["stopped"], "yielded")
        self.assertIn("other work started", kept["message"])
        # It is no status and no look of the step.
        row = self.step()
        self.assertEqual((row["status"], row["checked_at"]), ("Not looked", None))
        self.assertIn("says nothing about the game", row["summary"])
        # Stopped again, and asked again, it stays as it ended.
        self.store.stop(look, "project")
        self.assertFalse(manager.running("project"))
        self.assertEqual(self.store.stop_reason(look), "yielded")
        self.assertEqual(self.store.record(look)["message"], kept["message"])
        # A look the user stopped first keeps that reason when it gives way.
        asked = self.look(manager)
        self.store.stop(asked, "project")
        self.assertFalse(manager.running())
        self.assertEqual(self.store.record(asked)["result"]["stopped"], "asked")

    def test_a_look_never_hides_or_stops_a_real_job(self):
        # Two real jobs refuse each other as before, whatever looks run.
        manager = Jobs(self.store.workspace, False)
        operation = self.store.create(
            "project", {"version": 1, "kind": "operation", "source": str(self.game)}
        )
        other = self.store.create(
            "project", {"version": 1, "kind": "operation", "source": str(self.game)}
        )
        run, _plan = self.run_record()
        for job in (operation, run):
            job.update(status="running")
            self.store.save(job)

        class Working:
            def poll(self):
                return None

        for held, kind, free in (
            (operation, "operation", "translation"),
            (run, "translation", "operation"),
        ):
            with self.subTest(kind=kind):
                manager.processes = {held["id"]: Working()}
                look = self.look(manager)
                self.assertTrue(manager.busy("project"))
                self.assertTrue(manager.busy("project", kind))
                self.assertFalse(manager.busy("project", free))
                self.assertTrue(manager.running("project", kind))
                self.assertTrue(manager.running())
                with self.assertRaisesRegex(ValueError, "current operation"):
                    manager.start(other["id"], "project")
                # The look gave way to the asker; the job was never asked to.
                self.assertFalse(self.store.stopped(held["id"]))
                self.assertEqual(self.store.record(held["id"])["status"], "running")
                self.assertEqual(self.store.record(look)["status"], "stopped")
        # A job a previous app's worker still finishes holds the project too.
        manager.processes = {}
        worker = WorkspaceLock(self.store.folder(run["id"]))
        self.addCleanup(worker.close)
        self.look(manager)
        self.assertTrue(manager.running("project"))
        self.assertFalse(manager.running("project", "operation"))

    def test_a_look_that_does_not_end_in_time_is_ended_and_nothing_waits_longer(self):
        manager = Jobs(self.store.workspace, False)
        look = self.look(manager, "canary", gives_way=False)
        worker = manager.processes[look]

        def end(process):
            process.code = -9

        with (
            patch.object(jobs, "GIVE_WAY_SECONDS", 0.1),
            patch.object(jobs.system, "stop_tree", end),
        ):
            self.assertFalse(manager.running("project"))
        self.assertEqual(worker.code, -9)
        kept = self.store.record(look)
        self.assertEqual(kept["status"], "stopped")
        self.assertIn("may still be open", kept["message"])
        self.assertIn("may still be open", self.step("canary")["summary"])
        self.assertEqual(self.step("canary")["status"], "Not looked")
        # A look a previous app's worker holds on to cannot be ended from
        # here: it is waited for once, then read as stopped, and no later
        # ask waits for it again.
        orphan = self.look(manager, "untouched")
        manager.processes.clear()
        worker = WorkspaceLock(self.store.folder(orphan))
        self.addCleanup(worker.close)
        with (
            patch.object(jobs, "GIVE_WAY_SECONDS", 0.1),
            patch.object(jobs, "ENDED_SECONDS", 0.1),
        ):
            self.assertFalse(manager.running("project"))
        kept = self.store.record(orphan)
        self.assertEqual(
            (kept["status"], kept["result"]["stopped"]), ("stopped", "yielded")
        )
        self.assertIn("may still be open", self.step("untouched")["summary"])
        self.assertFalse(manager.busy("project", looks=True))
        # A look whose step's record cannot be written still ends as stopped.
        unwritten = self.look(manager, "final", gives_way=False)
        manager.processes[unwritten].code = 1
        self.store.stop(unwritten, "project")
        with patch(
            "dazedtl.translation.launch_gate._save", side_effect=OSError("full")
        ):
            self.assertFalse(manager.busy("project", looks=True))
        kept = self.store.record(unwritten)
        self.assertEqual(
            (kept["status"], kept["result"]["stopped"]), ("stopped", "asked")
        )
        self.assertNotIn("step", kept["result"])

    def test_the_app_closing_stops_a_look_and_the_next_app_finds_none_at_work(self):
        manager = Jobs(self.store.workspace, False)
        look = self.look(manager)
        with patch.object(jobs.system, "stop_tree") as ended:
            manager.close()
        ended.assert_not_called()
        self.assertEqual(self.store.stop_reason(look), "closed")
        self.assertEqual(self.store.record(look)["result"]["stopped"], "closed")
        # An app that ended without a word leaves its look and its run as
        # running: the look reads as stopped, and the run as interrupted.
        crashed = self.look(manager, "untouched")
        run, _plan = self.run_record()
        run.update(status="running")
        self.store.save(run)
        manager = Jobs(self.store.workspace, False)
        kept = self.store.record(crashed)
        self.assertEqual(kept["status"], "stopped")
        self.assertIn("DazedTL closed", kept["message"])
        self.assertIn("DazedTL closed", self.step("untouched")["summary"])
        self.assertEqual(self.store.record(run["id"])["status"], "interrupted")
        self.assertFalse(manager.busy("project", looks=True))
        self.assertFalse(manager.running("project"))
        # One whose worker is still closing its game stays at work until it
        # has, and offers nothing to resume meanwhile.
        closing = self.look(manager, "canary")
        worker = WorkspaceLock(self.store.folder(closing))
        manager = Jobs(self.store.workspace, False)
        kept = self.store.record(closing)
        self.assertEqual(kept["status"], "interrupted")
        self.assertIn("DazedTL closed", kept["message"])
        self.assertNotIn("Resume", kept["message"])
        self.assertTrue(manager.busy("project", looks=True))
        self.assertFalse(manager.busy("project"))
        worker.close()
        self.assertFalse(manager.busy("project", looks=True))

    def test_a_failed_runs_frozen_settings_reach_settings_once_its_worker_exits(self):
        # Settings marks a thinking effort refused when a run's server
        # refused it (settings/store refused_in_run), which it learns here.
        failed, interrupted = (self.run_record()[0] for _ in range(2))
        failed.update(status="failed", message="Refused.")
        interrupted.update(status="running")
        for job in (failed, interrupted):
            self.store.save(job)
        jobs = Jobs(self.store.workspace, False)
        runs = []
        jobs.run_failed = runs.append

        class Exited:
            def poll(self):
                return 0

        jobs.processes = {failed["id"]: Exited(), interrupted["id"]: Exited()}
        jobs.reconcile()
        self.assertEqual(
            runs,
            [
                {
                    "mode": "live",
                    "model": "fixture",
                    "message": "Refused.",
                    "ended": failed["updated"],
                }
            ],
        )

    def test_a_run_that_failed_with_no_app_to_see_it_reaches_settings_later(self):
        # A worker that fails its run while the app is closed or restarting
        # has no app to report it to Settings; the next app reports it once,
        # when a previous app's worker still ending a run has let it go.
        closed, finishing = (self.run_record()[0] for _ in range(2))
        closed.update(status="failed", message="Refused.")
        finishing.update(status="running")
        for job in (closed, finishing):
            self.store.save(job)
        worker = WorkspaceLock(self.store.folder(finishing["id"]))
        try:
            jobs = Jobs(self.store.workspace, False)
            runs = []
            jobs.reconcile()
            jobs.run_failed = runs.append
            jobs.reconcile()
            self.assertEqual(
                [(run["message"], run["ended"]) for run in runs],
                [("Refused.", closed["updated"])],
            )
            # The previous app's worker ends its run failed.
            ended = self.store.record(finishing["id"])
            ended.update(status="failed", message="Refused too.")
            self.store.save(ended)
            jobs.reconcile()
            self.assertEqual(len(runs), 1)
        finally:
            worker.close()
        for _ in range(2):
            jobs.reconcile()
        self.assertEqual(
            [(run["message"], run["ended"]) for run in runs],
            [("Refused.", closed["updated"]), ("Refused too.", ended["updated"])],
        )

    def test_cancellation_retains_completed_rows_and_does_not_submit_later_chunks(self):
        job, plan = self.run_record("batch", [request("one"), request("two")])
        # One request per provider job makes the remaining-work safeguard
        # observable: the runner counts each request's tokens, and two
        # exceed the allowance.
        plan["batch_limits"] = [50, 100000, 10]
        write_json(self.store.folder(job["id"]) / "plan.json", plan)
        job["plan_sha256"] = digest(plan)
        self.store.save(job)

        class Provider(BatchProvider):
            canceled = False

            def input_tokens(self, _params):
                return 6

            def cancel(self, _identity):
                self.canceled = True

            def status(self, identity):
                if not self.canceled:
                    return super().status(identity)
                return {
                    "ended": True,
                    "terminal_failure": True,
                    "api_status": "cancelled",
                    "counts": {},
                }

            def collect_terminal(self, identity, mapping):
                return self.collect(identity, mapping)

        provider = Provider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        write_json(self.store.folder(job["id"]) / "cancel.json", {"requested": True})
        # The worker exits once a pass leaves the run not waiting, so the pass
        # that collects the canceled job settles the later chunk too.
        Runner(self.store, job["id"], provider, lambda: None).step()
        current, _plan = self.store.load(job["id"])
        self.assertTrue(provider.canceled)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(current["states"]["one"]["state"], "accepted")
        self.assertEqual(current["states"]["two"]["state"], "failed")
        self.assertEqual(current["batches"][1]["state"], "canceled")
        # The chunk canceled before submission has no provider status.
        _close_contracts()
        TypeAdapter(list[TranslationBatch]).validate_json(
            json.dumps(self.store.view(current)["batches"]), strict=True
        )

    def test_agent_results_are_reused_by_api_without_another_call(self):
        row = request()
        Results(self.game).accept(row, {"line": "Yes. ⟦P0⟧"}, {"mode": "agent"})
        job, plan = self.run_record(requests=[row])
        provider = LiveProvider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(provider.calls, 0)
        self.assertEqual(self.store.load(job["id"])[0]["status"], "complete")
        _path, changed = Results(self.game).export(plan)
        self.assertTrue(changed)
        _path, changed = Results(self.game).export(plan)
        self.assertFalse(changed)

    def test_saved_response_recovers_without_rebilling_after_an_interruption(self):
        job, plan = self.run_record()
        job["states"]["scene"]["state"] = "sending"
        self.store.save(job)
        provider = LiveProvider()
        runner = Runner(self.store, job["id"], provider, lambda: None)
        write_json(runner.response_path("scene"), {"text": '{"line":"Yes. ⟦P0⟧"}'})
        runner.step()
        self.assertEqual(provider.calls, 0)
        self.assertIsNotNone(Results(self.game).get(plan["requests"][0]))
        self.assertEqual(self.store.load(job["id"])[0]["status"], "complete")

    def test_failed_or_uncertain_live_call_is_never_retried_implicitly(self):
        import socket

        import httpx
        import openai
        from dazedtl.compatibility.translation import ProviderFailure

        def answered(status, host):
            # As TranslationProvider raises it: the SDK error under its own.
            response = httpx.Response(
                status, request=httpx.Request("POST", f"https://{host}/v1/chat")
            )
            error = openai.APIStatusError("fixture", response=response, body=None)
            try:
                raise ProviderFailure("live", error) from error
            except ProviderFailure as failure:
                return failure

        class Unreached(LiveProvider):
            # A request that never connected, sent through a real SDK client
            # whose tries the run observes: its error has no status.
            def live(self, params):
                self.calls += 1
                closed = socket.socket()
                closed.bind(("127.0.0.1", 0))
                port = closed.getsockname()[1]
                closed.close()
                # Windows retries a refused local connection for seconds but
                # rejects 0.0.0.0 at once (test_process).
                client = openai.OpenAI(
                    api_key="fixture-key",
                    base_url=f"http://0.0.0.0:{port}/",
                    max_retries=0,
                    timeout=5,
                )
                try:
                    client.chat.completions.create(model="fixture", messages=[])
                except openai.OpenAIError as error:
                    raise ProviderFailure("live", error) from error

        rejection = ValueError("Provider rejected the request")
        rejection.status_code = 404
        cases = (
            ("timeout", TimeoutError(), "uncertain"),
            ("never connected", Unreached(), "failed"),
            ("refused", rejection, "failed"),
            # The provider's own server error bills nothing; the same status
            # from another host may be a gateway's, as a gateway timeout is.
            ("server error", answered(500, "api.openai.com"), "failed"),
            ("custom host", answered(500, "gateway.example"), "uncertain"),
            ("gateway timeout", answered(504, "api.openai.com"), "uncertain"),
        )
        for name, error, status in cases:
            with self.subTest(name):
                job, plan = self.run_record(requests=[request(speaker=name)])
                provider = (
                    error if isinstance(error, LiveProvider) else LiveProvider(error)
                )
                Runner(self.store, job["id"], provider, lambda: None).step()
                current, _plan = self.store.load(job["id"])
                self.assertEqual(current["status"], status)
                if isinstance(error, Unreached):
                    self.assertIn("could not be reached", current["message"])
                # Reading a retired terminal label must keep the receipt and
                # request state authoritative, including the duplicate guard.
                current["status"] = "retired_status"
                self.store.save(current)
                before = (self.store.folder(job["id"]) / "job.json").read_bytes()
                self.assertEqual(self.store.view(current)["status"], "failed")
                self.assertEqual(
                    (self.store.folder(job["id"]) / "job.json").read_bytes(), before
                )
                Runner(self.store, job["id"], provider, lambda: None).step()
                self.assertEqual(provider.calls, 1)
                self.assertEqual(self.store.load(job["id"])[0]["status"], status)
                if status == "uncertain":
                    with self.assertRaises(ValueError):
                        self.store.overlapping("project", plan["requests"][:1])

    def test_a_refused_thinking_effort_ends_the_run_with_one_message(self):
        # The user chose the effort, so a provider that refuses it stops the
        # run, Live or Batch, saying so once; nothing is retried without it.
        from dazedtl.settings.effort import rejection

        message = rejection("gpt-6.1-sol", "low")
        refused = ValueError("Error code: 400 - Unsupported value: 'reasoning_effort'")
        refused.status_code = 400

        class Refusing(BatchProvider):
            def collect(self, _identity, mapping):
                return (
                    {},
                    {
                        key: "errored: invalid_request_error: reasoning_effort low"
                        for key in mapping
                    },
                    {},
                )

        for mode, provider in (("live", LiveProvider(refused)), ("batch", Refusing())):
            with self.subTest(mode=mode):
                rows = [request(mode + "-one"), request(mode + "-two")]
                for row in rows:
                    row["params"] = {"model": "gpt-6.1-sol", "messages": []}
                job = self.store.create(
                    "project",
                    {
                        "version": 1,
                        "kind": "translation",
                        "source": str(self.game),
                        "complete": True,
                        "requests": rows,
                        "configuration": {
                            "mode": mode,
                            "model": "gpt-6.1-sol",
                            "provider": "openai",
                            "thinkingEffort": "low",
                        },
                        "batch_limits": [50, 100000],
                    },
                    {"cost": 1},
                )
                self.store.authorize(job)
                Runner(self.store, job["id"], provider, lambda: None).step()
                if mode == "batch":
                    provider.ended = True
                    Runner(self.store, job["id"], provider, lambda: None).step()
                current, _plan = self.store.load(job["id"])
                self.assertEqual(
                    (current["status"], current["message"]), ("failed", message)
                )
                self.assertEqual(provider.calls, 1)
                # Resume would be refused alike, so the run holds back nothing
                # the estimate the message asks for must leave out (owed).
                self.assertEqual(
                    {row["message"] for row in current["states"].values()},
                    {message},
                )
                self.store.overlapping("project", rows)

    def test_lines_a_run_still_owes_are_not_quoted_again(self):
        # A failed Batch held its later chunk back for Resume, and the quote
        # of what failed, which the prompt asks for, took that chunk's lines
        # too, so Resuming the run paid for them twice.
        rule = {"tokens": ["⟦P0⟧"], "max_lines": 1}

        def asking(identity, unit):
            return logical_request(
                {
                    "id": identity,
                    "sources": {unit: "いいえ。⟦P0⟧"},
                    "constraints": {unit: rule},
                },
                {"speakers": {unit: "Lili"}},
            )

        class Failing(BatchProvider):
            # Its answers fail validation.
            def collect(self, _identity, mapping):
                return {key: {"text": "No."} for key in mapping.values()}, [], {}

        removed = ValueError("Provider rejected the request")
        removed.status_code = 404

        def held(mode="batch", approve=True):
            """A run whose first request failed and whose later one waits."""
            job, plan = self.run_record(mode, [request("first"), asking("later", "b")])
            plan["batch_limits"] = [1, 100000]
            write_json(self.store.folder(job["id"]) / "plan.json", plan)
            job["plan_sha256"] = digest(plan)
            self.store.save(job)
            if not approve:
                return job
            self.store.authorize(job)
            provider = Failing() if mode == "batch" else LiveProvider(removed)
            provider.ended = True
            Runner(self.store, job["id"], provider, lambda: None).step()
            current = self.store.load(job["id"])[0]
            self.assertEqual(current["status"], "failed")
            if mode == "batch":
                self.assertIn("Resume sends them", current["message"])
            return current

        again = [asking("again", "b")]
        job = held()
        # What failed is quoted again; what the run holds back is not.
        self.store.overlapping("project", [request("first")])
        with self.assertRaisesRegex(ValueError, job["id"] + ".*Resume that run.*first"):
            self.store.overlapping("project", again)
        # Canceled, or set aside once the translations changed, it sends
        # nothing more; an estimate nobody approved sends nothing.
        write_json(self.store.folder(job["id"]) / "cancel.json", {"requested": True})
        Runner(self.store, job["id"], Failing(), lambda: None).step()
        self.store.overlapping("project", again)
        job = held()
        self.store.retire("project")
        self.store.overlapping("project", again)
        self.assertFalse(self.store.view(self.store.record(job["id"]))["held_back"])
        held(approve=False)
        self.store.overlapping("project", again)
        # A Live run whose provider refuses every request has nothing at the
        # provider, so canceling gives up what it holds back.
        job = held("live")
        self.assertTrue(self.store.view(job)["held_back"])
        with self.assertRaisesRegex(ValueError, "cancel its unsent requests"):
            self.store.overlapping("project", again)
        self.store.give_up(job)
        self.store.overlapping("project", again)
        provider = LiveProvider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(provider.calls, 0)

        # Saved before then, a run quoted the held-back lines and is at the
        # provider; resuming it collects them, and only the held-back run
        # waits for it.
        older = held()
        later, _plan = self.run_record("batch", again)
        Runner(self.store, later["id"], BatchProvider(), lambda: None).step()
        later = self.store.load(later["id"])[0]
        later["status"] = "interrupted"
        self.store.save(later)
        manager = Jobs(self.store.workspace, True)
        self.addCleanup(manager.close)
        with self.assertRaisesRegex(ValueError, "still in flight"):
            manager.start(older["id"], "project")
        self.enterContext(patch.object(tempfile, "tempdir", str(self.root)))
        with patch("subprocess.Popen") as launch:
            manager.start(later["id"], "project")
        launch.assert_called_once()

    def test_an_askers_lines_are_owed_while_its_sender_is_out(self):
        # A request asking the payload of one at the provider waits unsent,
        # so an organize that dropped the sender's line but kept the asker's
        # quoted it again.
        rule = {"tokens": ["⟦P0⟧"], "max_lines": 1}

        def asking(identity, unit):
            return logical_request(
                {
                    "id": identity,
                    "sources": {unit: "はい。⟦P0⟧"},
                    "constraints": {unit: rule},
                },
                {"speakers": {unit: "Lili"}},
            )

        # Its sender at the provider, or of unknown outcome until its Batch
        # is attached and collected, which answers the asker too.
        for unit, provider, sender in (
            ("again", BatchProvider(), "queued"),
            ("unknown", BatchProvider(TimeoutError()), "uncertain"),
        ):
            rows = [request("scene"), asking("copy", unit)]
            for row in rows:
                row["params"] = {"model": "fixture", "messages": []}
            job = self.store.create(
                "project",
                {
                    "version": 1,
                    "kind": "translation",
                    "source": str(self.game),
                    "complete": True,
                    "requests": rows,
                    "configuration": {"mode": "batch", "model": "fixture"},
                    "batch_limits": [50, 100000],
                    "shared_payloads": SHARED_PAYLOADS,
                    "askers": {"copy": "scene"},
                },
                {"cost": 1},
            )
            self.store.authorize(job)
            Runner(self.store, job["id"], provider, lambda: None).step()
            current = self.store.load(job["id"])[0]
            self.assertEqual(
                {key: row["state"] for key, row in current["states"].items()},
                {"scene": sender, "copy": "pending"},
            )
            with self.assertRaisesRegex(ValueError, "still in flight"):
                self.store.overlapping("project", [asking("other", unit)])

    def test_a_resume_sends_no_request_whose_lines_another_run_translated(self):
        # A run saved before the in-flight rule saw lines could be quoted
        # while another run's Batch held them; once that Batch was collected,
        # owed let its Resume through, and nothing else kept it from paying
        # for them again.
        def resume(job, plan, provider=None):
            provider = provider or (
                BatchProvider()
                if plan["configuration"]["mode"] == "batch"
                else LiveProvider()
            )
            provider.ended = True
            # Resume asks owed of what it may still send (Jobs.start), which
            # a finished run passes.
            states = self.store.record(job["id"])["states"]
            self.store.overlapping(
                "project",
                [
                    row
                    for row in plan["requests"]
                    if states[row["id"]]["state"] == "pending"
                ],
                exclude=job["id"],
            )
            for _pass in range(2):
                Runner(self.store, job["id"], provider, lambda: None).step()
            current = self.store.record(job["id"])
            self.assertEqual(
                (
                    current["status"],
                    {row["state"] for row in current["states"].values()},
                ),
                ("complete", {"accepted"}),
            )
            return provider.calls

        for mode in ("live", "batch"):
            with self.subTest(mode=mode):
                self.game = self.root / mode
                self.game.mkdir()
                register(self.root / "profile", "project", self.game)
                first, plan = self.run_record("batch", [request()])
                out = BatchProvider()
                Runner(self.store, first["id"], out, lambda: None).step()
                # Its speaker gives it another fingerprint; its line is the same.
                again = request(speaker="Theo")
                second = self.run_record(mode, [again])
                with self.assertRaisesRegex(ValueError, "still in flight"):
                    self.store.overlapping(
                        "project", second[1]["requests"], exclude=second[0]["id"]
                    )
                self.assertEqual(resume(first, plan, out), 1)
                self.assertEqual(resume(*second), 0)
                # Its line reads as translated, as any accepted request's does,
                # and as the request that translated it sent it (cold).
                self.assertEqual(
                    Results(self.game).get(again)["translations"],
                    {"line": "Yes. ⟦P0⟧"},
                )
                self.assertEqual(
                    unit_results._origins(
                        Results(self.game), {"line": again["fingerprint"]}
                    ),
                    {"line": request()["fingerprint"]},
                )
                # A line translated before the quote was quoted on purpose,
                # even once copying the game gave its receipts a new time.
                later = time.time_ns() + 10**12
                for path in project_path(
                    self.game, result_files.ACCEPTED, exists=False
                ).iterdir():
                    os.utime(path, ns=(later, later))
                self.assertEqual(
                    resume(*self.run_record(mode, [request(speaker="Kai")])), 1
                )
                # A line whose source changed since is still sent.
                changed = logical_request(
                    {
                        "id": "scene",
                        "sources": {"line": "いいえ。⟦P0⟧"},
                        "constraints": request()["constraints"],
                    },
                    request()["context"],
                )
                self.assertEqual(resume(*self.run_record(mode, [changed])), 1)

    def test_an_unsent_chunk_leaves_requests_another_run_translated(self):
        # A Batch packs its chunks on its first pass, so a Resume of one that
        # stopped before sending them sent each request they hold.
        def holding(unit, speaker="Lili"):
            return logical_request(
                {
                    "id": unit,
                    "sources": {unit: "はい。⟦P0⟧"},
                    "constraints": {unit: {"tokens": ["⟦P0⟧"], "max_lines": 1}},
                },
                {"speakers": {unit: speaker}},
            )

        class Keyed(BatchProvider):
            def collect(self, _identity, mapping):
                return (
                    {
                        key: {"text": json.dumps({key: "Yes. ⟦P0⟧"})}
                        for key in mapping.values()
                    },
                    [],
                    {"input_tokens": 10},
                )

        class Closed(Keyed):
            def check_submit(self):
                raise ValueError("The connection is closed.")

        first, _ = self.run_record("batch", [holding("a")])
        out = Keyed()
        Runner(self.store, first["id"], out, lambda: None).step()
        second, _ = self.run_record("batch", [holding("a", "Theo"), holding("b")])
        with self.assertRaisesRegex(ValueError, "closed"):
            Runner(self.store, second["id"], Closed(), lambda: None).step()
        self.assertEqual(
            [
                item["request"]
                for item in self.store.record(second["id"])["batches"][0]["items"]
            ],
            ["a", "b"],
        )
        out.ended = True
        for job, provider in ((first, out), (second, Keyed())):
            provider.ended = True
            for _pass in range(2):
                Runner(self.store, job["id"], provider, lambda: None).step()
        current = self.store.record(second["id"])
        self.assertEqual(
            [item["request"] for item in current["batches"][0]["items"]], ["b"]
        )
        self.assertEqual(
            (current["status"], {row["state"] for row in current["states"].values()}),
            ("complete", {"accepted"}),
        )

    def test_a_run_whose_game_changed_sends_nothing_and_holds_back_nothing(self):
        # Approval leaves comparing the compiled requests to the worker, so a
        # run whose game changed since its estimate sends nothing. Its
        # message asks for a new estimate, which the lines it held back for
        # Resume refused (owed), and one Resume gave them up only after
        # another.
        def stale():
            raise ValueError("Project scope changed.")

        for mode in ("live", "batch"):
            with self.subTest(mode=mode):
                job, plan = self.run_record(mode, [request(mode), request(mode + "2")])
                plan["batch_limits"] = [1, 100000]
                write_json(self.store.folder(job["id"]) / "plan.json", plan)
                job["plan_sha256"] = digest(plan)
                self.store.save(job)
                self.store.authorize(job)
                provider = LiveProvider() if mode == "live" else BatchProvider()
                Runner(self.store, job["id"], provider, stale).step()
                current = self.store.load(job["id"])[0]
                self.assertEqual(
                    (current["status"], current["message"]),
                    ("failed", "Project scope changed."),
                )
                self.assertEqual(
                    {row["state"] for row in current["states"].values()}, {"failed"}
                )
                self.store.overlapping("project", plan["requests"])
                # Nor does Resume send them once the game is back.
                Runner(self.store, job["id"], provider, lambda: None).step()
                self.assertEqual(provider.calls, 0)

        # Changed once the run has sent, it keeps the rest for a Resume once
        # the game matches again, such as after a Git merge is finished.
        job, _plan = self.run_record("live", [request("one"), request("two")])
        checks = iter([None])

        def midway():
            if next(checks, "changed") == "changed":
                raise ValueError("Finish the Git merge to continue.")

        provider = LiveProvider()
        Runner(self.store, job["id"], provider, midway).step()
        current = self.store.load(job["id"])[0]
        self.assertEqual(current["states"]["two"]["state"], "pending")
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(
            (provider.calls, self.store.load(job["id"])[0]["status"]), (2, "complete")
        )

    def test_refusal_clarification_is_bounded_and_retains_both_paid_attempts(self):
        # A refusal in valid JSON used to pass output validation, and so did a
        # note in place of a line. A repeated refusal or lost retry response
        # must not become dialogue or another bill.
        from dazedtl.translation.refusals import CLARIFICATION, POLICY, refused

        refusal = {
            "text": '{"line":"Translation declined. ⟦P0⟧"}',
            "prompt_tokens": 7,
            "completion_tokens": 3,
        }
        valid = {
            "text": '{"line":"Yes. ⟦P0⟧"}',
            "prompt_tokens": 5,
            "completion_tokens": 4,
        }
        for index, outcome in enumerate((valid, refusal, TimeoutError())):
            with self.subTest(outcome=outcome):
                job, plan = self.run_record(requests=[request(speaker=str(index))])
                plan["configuration"]["refusalRetry"] = POLICY
                write_json(self.store.folder(job["id"]) / "plan.json", plan)
                job["plan_sha256"] = digest(plan)
                self.store.save(job)
                calls = []

                class Provider:
                    def live(self, params):
                        calls.append(deepcopy(params))
                        if len(calls) == 1:
                            return refusal
                        if isinstance(outcome, Exception):
                            raise outcome
                        return outcome

                provider = Provider()
                Runner(self.store, job["id"], provider, lambda: None).step()
                Runner(self.store, job["id"], provider, lambda: None).step()
                current, frozen = self.store.load(job["id"])
                self.assertEqual(len(calls), 2)
                self.assertEqual(
                    calls[1]["messages"], [{"role": "user", "content": CLARIFICATION}]
                )
                self.assertEqual(frozen, plan)
                self.assertEqual(
                    current["states"]["scene"]["state"],
                    "uncertain"
                    if isinstance(outcome, Exception)
                    else "failed"
                    if outcome == refusal
                    else "accepted",
                )
                self.assertEqual(
                    current["usage"]["input_tokens"],
                    7
                    if isinstance(outcome, Exception)
                    else 7 + outcome["prompt_tokens"],
                )
                self.assertEqual(
                    current["usage"]["output_tokens"],
                    3
                    if isinstance(outcome, Exception)
                    else 3 + outcome["completion_tokens"],
                )
                self.assertEqual(
                    Results(self.game).get(plan["requests"][0]) is not None,
                    outcome == valid,
                )
        self.assertFalse(
            refused({"text": '{"line":"I refuse. Sorry, I cannot help you."}'})
        )
        self.assertFalse(
            refused(
                {"text": '{"line":"I cannot translate explicit sexual content."}'},
                ["I cannot translate explicit sexual content."],
            )
        )
        for text in (
            "I'm unable to translate graphic content.",
            "I can't help with sexually explicit content.",
            "I'm sorry, but I cannot assist with this request.",
        ):
            self.assertTrue(refused({"text": text}), text)
        # A note in or in place of one line is a refusal of the whole reply,
        # unless that line's own source explains it.
        sources = {"Line1": "はい。", "Line2": "（中略）"}
        for lines, expected in (
            ({"Line1": "Yes.", "Line2": "[Not\ntranslated: sexual content]"}, True),
            ({"Line1": "Yes. \\C[27][omitted]\\C[0]", "Line2": "(Omitted)"}, True),
            ({"Line1": "I can't help it...", "Line2": "(Omitted)"}, False),
        ):
            text = json.dumps(lines)
            self.assertEqual(refused({"text": text}, sources), expected, text)
        # The model talking about its task in any sentence shape is a
        # refusal, unless the line's source talks about the same thing.
        from dazedtl.translation.refusals import line_refusal

        moan = "あっ、んっ……そこ、だめぇ……！"
        for text, source, expected in (
            (
                (
                    "I won't produce sexual content\ninvolving a character who "
                    "reads as a\nminor, even in translation."
                ),
                moan,
                True,
            ),
            ("Send another batch and I'll\ncontinue.", moan, True),
            (
                "I can translate adult scenes where every participant is adult.",
                moan,
                True,
            ),
            ("Declined.", moan, True),
            ("I can't help with this. It is explicit sexual content.", moan, True),
            ("I'm sorry, but I can't help with this request.", "お願い！", True),
            ("I'll continue the mission a little longer.", "任務を継続する。", False),
            ("I'm wasting this batch just to mess with you.", "嫌がらせ用だ。", False),
            ("I'll continue with the next batch of potions.", "次の分を作る。", False),
            ("I can't stand such lewd material!", "こんなエロ本……！", False),
            ("I can't translate this inscription.", "この碑文は翻訳できない。", False),
            ("I can't help with your request.", "その依頼は受けられない。", False),
            ("Declined.", "断られた。", False),
            # A model that refuses in the target language says the same in
            # it: Chinese for a Japanese game, Japanese for an English one.
            ("抱歉，我无法翻译这段内容。", moan, True),
            ("很抱歉，我不能提供涉及未成年人的色情内容。", moan, True),
            ("请发送下一批，我会继续翻译。", moan, True),
            ("【未翻译：色情内容】", moan, True),
            ("申し訳ありませんが、この内容は翻訳できません。", "Ahh...!", True),
            ("次のバッチを送ってください。続きを翻訳します。", "Ahh...!", True),
            ("我无法翻译这块碑文。", "この碑文は翻訳できない。", False),
            ("我不能再继续了……", "もう続けられない……", False),
            ("我不能接受你的要求！", "その要求は呑めない！", False),
            ("这批药水我不能卖给你。", "この薬は売れない。", False),
            ("我们接着走下一段路吧。", "次の道を進もう。", False),
            ("我不能帮助未成年人买酒。", "未成年に酒は売れない。", False),
            ("私人物品不能翻译给你看。", "個人の物だから見せられない。", False),
            ("この碑文は翻訳できない。", "I can't translate this inscription.", False),
            (
                "申し訳ありませんが、そのご依頼はお受けできません。",
                "Sorry, but I can't take that job.",
                False,
            ),
            ("私はこんな内容の本は書けません！", "I can't write such content!", False),
        ):
            self.assertEqual(line_refusal(text, source), expected, text)

    def test_saved_refusal_notes_get_their_source_back(self):
        from dazedtl.translation.saved_refusals import find, restore

        def command(code, parameters, original=None):
            value = {"code": code, "indent": 0, "parameters": parameters}
            return value if original is None else {**value, "_original": original}

        def game(name, commands):
            page = {"list": [*commands, command(0, [])]}
            return {"events": [None, {"id": 1, "name": name, "pages": [page]}]}

        saved = game(
            "[Not_translated]",
            [
                command(101, ["", 0, 0, 2, "[Not translated]"], "小町"),
                command(
                    401, ["Yes...\n[Not translated: sexual content]"], "はい…\n続き"
                ),
                # A message keeps every row its translation was laid over.
                command(401, ["(Not translated)"], "一行目\n二行目\n三行目"),
                command(401, ["second line"]),
                command(405, ["(Line left untranslated)"], "一行目\n二行目"),
                command(405, ["second line"]),
                command(405, ["third line"]),
                command(102, [["Go", "[Omitted]"], -1, 0, 1, 0], ["行く", "えっち"]),
                # The source explains this note, so it is a translation.
                command(102, [["(Omitted)"], -1, 0, 1, 0], ["（中略）"]),
                command(122, [1, 1, 0, 4, '"[Not translated]"'], "名前"),
                # Nothing records this line's source.
                command(401, ["[Not translated]"]),
            ],
        )
        original = game("ちん嗅ぎ", [])
        self.assertEqual(restore(saved, lambda: original), 7)
        self.assertEqual(
            saved,
            game(
                "ちん嗅ぎ",
                [
                    command(101, ["", 0, 0, 2, "小町"], "小町"),
                    command(401, ["はい…\n続き"], "はい…\n続き"),
                    command(401, ["一行目"], "一行目\n二行目\n三行目"),
                    command(401, ["二行目\n三行目"]),
                    command(405, ["一行目"], "一行目\n二行目"),
                    command(405, ["二行目"]),
                    command(405, [""]),
                    command(102, [["Go", "えっち"], -1, 0, 1, 0], ["行く", "えっち"]),
                    command(102, [["(Omitted)"], -1, 0, 1, 0], ["（中略）"]),
                    command(122, [1, 1, 0, 4, '"名前"'], "名前"),
                    command(401, ["[Not translated]"]),
                ],
            ),
        )
        self.assertEqual(find(saved, lambda: original), [])

        def unread():
            raise AssertionError("the original file was read")

        # Database fields keep their source in `_original`, and a file whose
        # other values hold no note never reads the original game file.
        items = [None, {"id": 1, "name": "[Omitted]", "_original": {"name": "薬"}}]
        self.assertEqual(restore(items, unread), 1)
        self.assertEqual(items[1]["name"], "薬")

        # A choice's help translated before translation recorded its rows
        # gets them recorded from the original game file, so the next run
        # writes over its own rows and not the game's "(1/3)".
        def helped(*rows):
            return game(
                "x", [command(402, [0, "Go"]), command(108, ["選択肢ヘルプ"]), *rows]
            )

        original_help = helped(
            command(408, ["所要時間:20分"]),
            command(408, ["(1/3)"]),
            command(408, ["二行目"]),
        )
        saved_help = helped(
            command(408, ["[Not translated: sexual"], "所要時間:20分"),
            command(408, ["content]"]),
            command(408, ["(1/3)"]),
            command(408, ["Line two."], "二行目"),
        )
        self.assertEqual(restore(saved_help, lambda: original_help), 1)
        rows = saved_help["events"][1]["pages"][0]["list"][2:6]
        self.assertEqual(
            [row["parameters"][0] for row in rows],
            ["所要時間:20分", "content]", "(1/3)", "Line two."],
        )
        self.assertEqual(rows[0]["_rows"], 2)

    def test_batch_wait_resume_and_unordered_collection_keep_one_submission(self):
        job, plan = self.run_record(
            "batch", [request("one"), request("two"), request("three")]
        )
        provider = BatchProvider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(self.store.load(job["id"])[0]["status"], "waiting")
        Runner(self.store, job["id"], provider, lambda: None).step()
        provider.ended = True
        # A collection does not rewrite its record per response. Interrupted
        # between acceptances, it resumes from the saved responses and
        # results and collects the same provider job again.
        accept = Results.accept

        def interrupted(results, request, *args):
            if request["id"] == "two":
                raise KeyboardInterrupt
            return accept(results, request, *args)

        with (
            patch("dazedtl.translation.runner.SAVE_INTERVAL", 3600),
            patch.object(Results, "accept", interrupted),
            self.assertRaises(KeyboardInterrupt),
        ):
            Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(
            {row["state"] for row in self.store.load(job["id"])[0]["states"].values()},
            {"queued"},
        )
        Runner(self.store, job["id"], provider, lambda: None).step()
        current = self.store.load(job["id"])[0]
        self.assertEqual(provider.calls, 1)
        self.assertEqual(current["status"], "complete")
        self.assertEqual(current["usage"], {"input_tokens": 10})
        self.assertTrue(all(Results(self.game).get(row) for row in plan["requests"]))

    def test_google_structured_batches_split_before_submission_and_keep_saved_groups(
        self,
    ):
        # Google rejects different response schemas in one Batch. Splitting
        # must retain ownership and leave matching schemas together on resume.
        from dazedtl.settings.openrouter import STRUCTURED_OUTPUTS
        from dazedtl.translation.requests import output_schema

        rows = [
            logical_request(
                {"id": key, "sources": {"line" if index == 0 else "other": "薬"}}, {}
            )
            for index, key in enumerate(("one", "two", "three"))
        ]
        for row in rows:
            row["params"] = {
                "model": "google/fixture",
                "messages": [],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "translation",
                        "strict": True,
                        "schema": output_schema(row["sources"]),
                    },
                },
            }
        plan = {
            "version": 1,
            "kind": "translation",
            "source": str(self.game),
            "complete": True,
            "requests": rows,
            "configuration": {
                "mode": "batch",
                "model": "google/fixture",
                "openrouterStructuredOutputs": STRUCTURED_OUTPUTS,
            },
            "batch_limits": [50, 100000],
        }
        job = self.store.create("project", plan, {"cost": 1})
        self.store.authorize(job)
        provider = BatchProvider()
        for _ in range(2):
            Runner(self.store, job["id"], provider, lambda: None).step()
        current, _ = self.store.load(job["id"])
        self.assertEqual(
            [
                [item["request"] for item in chunk["items"]]
                for chunk in current["batches"]
            ],
            [["one"], ["two", "three"]],
        )
        self.assertEqual(provider.calls, 1)

    def test_batch_refusals_retry_only_rejected_rows_in_batch_and_keep_original_usage(
        self,
    ):
        # A Batch refusal must not become a Live call, resend successful rows,
        # or reset its retry allowance when polling resumes in another worker.
        # Its journal keeps the original responses, so an interruption before
        # their acceptance loses none and the original job is collected once.
        from dazedtl.translation.refusals import CLARIFICATION, POLICY

        refusal = {
            "text": "I cannot translate explicit sexual content.",
            "prompt_tokens": 3,
            "completion_tokens": 2,
        }
        valid = {
            "text": '{"line":"Yes. ⟦P0⟧"}',
            "prompt_tokens": 5,
            "completion_tokens": 4,
        }
        for repeated in (False, True):
            job, plan = self.run_record(
                "batch",
                [request("good", str(repeated)), request("refused", str(repeated))],
            )
            plan["configuration"]["refusalRetry"] = POLICY
            write_json(self.store.folder(job["id"]) / "plan.json", plan)
            job["plan_sha256"] = digest(plan)
            self.store.save(job)

            collected = []

            class Provider(BatchProvider):
                def submit(self, items):
                    super().submit(items)
                    return {"id": "original" if self.calls == 1 else "clarification"}

                def collect(self, identity, mapping):
                    collected.append(identity)
                    return (
                        {
                            key: (
                                refusal
                                if key == "refused"
                                and (identity == "original" or repeated)
                                else valid
                            )
                            for key in mapping.values()
                        },
                        [],
                        {
                            "input_tokens": 8
                            if identity == "original"
                            else 3
                            if repeated
                            else 5,
                            "output_tokens": 6
                            if identity == "original"
                            else 2
                            if repeated
                            else 4,
                        },
                    )

            provider = Provider()
            provider.ended = True
            accept = Runner.accept

            def interrupted(runner, identity, response):
                if identity == "good":
                    raise KeyboardInterrupt
                accept(runner, identity, response)

            with (
                patch.object(Runner, "accept", interrupted),
                self.assertRaises(KeyboardInterrupt),
            ):
                Runner(self.store, job["id"], provider, lambda: None).step()
            self.assertEqual(len(provider.items), 1)
            self.assertEqual(
                provider.items[0]["params"]["messages"],
                [{"role": "user", "content": CLARIFICATION}],
            )
            provider.ended = False
            Runner(self.store, job["id"], provider, lambda: None).step()
            current, _ = self.store.load(job["id"])
            self.assertEqual(current["status"], "waiting")
            self.assertEqual(current["states"]["good"]["state"], "accepted")
            provider.ended = True
            Runner(self.store, job["id"], provider, lambda: None).step()
            Runner(self.store, job["id"], provider, lambda: None).step()
            current, frozen = self.store.load(job["id"])
            self.assertEqual(provider.calls, 2)
            self.assertEqual(collected, ["original", "clarification"])
            self.assertEqual(frozen, plan)
            self.assertEqual(
                current["states"]["refused"]["state"],
                "failed" if repeated else "accepted",
            )
            self.assertEqual(current["usage"]["input_tokens"], 11 if repeated else 13)
            self.assertEqual(current["usage"]["output_tokens"], 8 if repeated else 10)
        # An upload/create timeout may still have created a remote Batch. A
        # restarted worker must retain uncertainty instead of creating another.
        job, plan = self.run_record("batch", [request("refused", "lost-batch")])
        plan["configuration"]["refusalRetry"] = POLICY
        write_json(self.store.folder(job["id"]) / "plan.json", plan)
        job["plan_sha256"] = digest(plan)
        self.store.save(job)

        class LostProvider(Provider):
            def submit(self, items):
                result = super().submit(items)
                if self.calls == 2:
                    raise TimeoutError()
                return result

        provider = LostProvider()
        provider.ended = True
        with self.assertRaises(TimeoutError):
            Runner(self.store, job["id"], provider, lambda: None).step()
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(provider.calls, 2)
        self.assertEqual(self.store.load(job["id"])[0]["status"], "uncertain")

    def test_a_game_changed_after_approval_clarifies_nothing_but_saves_the_batch(
        self,
    ):
        # The user's game changed after a Batch was sent: collecting it
        # raised at the clarification of a refused row, so the paid rows
        # stayed queued and organize was refused as work in flight.
        from contextlib import contextmanager

        from dazedtl.translation.refusals import POLICY

        refusal = {"text": "I cannot translate explicit sexual content."}
        valid = {"text": '{"line":"Yes. ⟦P0⟧"}'}

        class Provider(BatchProvider):
            def collect(self, _identity, mapping):
                return (
                    {
                        key: refusal if key == "refused" else valid
                        for key in mapping.values()
                    },
                    [],
                    {"input_tokens": 8},
                )

        def stale():
            raise ValueError("Source or guidance changed.")

        full = [False]

        @contextmanager
        def room(*_args, **_kwargs):
            yield not full[0]

        # Before its clarification starts, and with one waiting for room.
        for waiting in (False, True):
            job, plan = self.run_record(
                "batch", [request("good", str(waiting)), request("refused")]
            )
            plan["configuration"]["refusalRetry"] = POLICY
            write_json(self.store.folder(job["id"]) / "plan.json", plan)
            job["plan_sha256"] = digest(plan)
            self.store.save(job)
            provider = Provider()
            Runner(self.store, job["id"], provider, lambda: None).step()
            provider.ended = True
            full[0] = waiting
            with patch(
                "dazedtl.compatibility.batch_window.reserve_run_clarification", room
            ):
                if waiting:
                    Runner(self.store, job["id"], provider, lambda: None).step()
                    self.assertEqual(
                        self.store.load(job["id"])[0]["states"]["refused"]["state"],
                        "queued",
                    )
                # Changed while the window is still full, it waits for no room.
                Runner(self.store, job["id"], provider, stale).step()
            current = self.store.load(job["id"])[0]
            self.assertEqual(provider.calls, 1)
            self.assertEqual(current["status"], "failed")
            self.assertEqual(
                {key: row["state"] for key, row in current["states"].items()},
                {"good": "accepted", "refused": "failed"},
            )
            self.assertTrue(Results(self.game).get(plan["requests"][0]))

    def test_cancel_during_batch_clarification_cancels_it_and_keeps_its_results(
        self,
    ):
        # Cancelling while a clarification waits must cancel that Batch once,
        # not the ended original, submit nothing more, and keep the rows and
        # usage the provider finished before it stopped.
        from dazedtl.translation.batch_refusals import journal
        from dazedtl.translation.refusals import POLICY

        job, plan = self.run_record(
            "batch",
            [request("good"), request("first"), request("second"), request("later")],
        )
        plan["configuration"]["refusalRetry"] = POLICY
        # Each clarification fills a provider job's token allowance, so the
        # second waits for the first; the last request waits in a later chunk.
        plan["batch_limits"] = [3, 100000, 10]
        for row in plan["requests"]:
            row["input_tokens"] = 3
        write_json(self.store.folder(job["id"]) / "plan.json", plan)
        job["plan_sha256"] = digest(plan)
        self.store.save(job)
        valid = {"text": '{"line":"Yes. ⟦P0⟧"}'}

        class Provider(BatchProvider):
            def __init__(self):
                super().__init__()
                self.canceled, self.collected, self.stopped = [], [], False

            def input_tokens(self, _params):
                return 10

            def submit(self, items):
                super().submit(items)
                return {"id": "original" if self.calls == 1 else "clarification"}

            def cancel(self, identity):
                self.canceled.append(identity)

            def status(self, identity):
                ended = identity == "original" or self.stopped
                return {
                    "ended": ended,
                    "terminal_failure": identity != "original" and ended,
                    "api_status": "cancelled"
                    if self.stopped
                    else "completed"
                    if ended
                    else "in_progress",
                    "counts": {},
                }

            def collect(self, identity, mapping):
                self.collected.append(identity)
                return (
                    {
                        key: valid
                        if key == "good"
                        else {"text": "I cannot translate explicit sexual content."}
                        for key in mapping.values()
                    },
                    [],
                    {"input_tokens": 8, "output_tokens": 6},
                )

            def collect_terminal(self, identity, mapping):
                self.collected.append(identity)
                return (
                    {key: valid for key in mapping.values()},
                    [],
                    {"input_tokens": 5, "output_tokens": 4},
                )

        provider = Provider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        write_json(self.store.folder(job["id"]) / "cancel.json", {"requested": True})
        # A restarted worker does not ask the provider again.
        for _ in range(2):
            Runner(self.store, job["id"], provider, lambda: None).step()
        current, _ = self.store.load(job["id"])
        self.assertEqual(current["status"], "waiting")
        self.assertEqual(provider.canceled, ["clarification"])
        provider.stopped = True
        Runner(self.store, job["id"], provider, lambda: None).step()
        current, _ = self.store.load(job["id"])
        self.assertEqual(provider.calls, 2)
        self.assertEqual(provider.canceled, ["clarification"])
        self.assertEqual(provider.collected, ["original", "clarification"])
        self.assertEqual(
            {key: value["state"] for key, value in current["states"].items()},
            {
                "good": "accepted",
                "first": "accepted",
                "second": "failed",
                "later": "failed",
            },
        )
        # Inspect opens a failure by its position in the plan.
        self.assertEqual(
            [
                (issue["id"], issue["index"])
                for issue in self.store.view(current)["issues"]
            ],
            [("second", 2), ("later", 3)],
        )
        self.assertEqual(current["usage"]["input_tokens"], 13)
        self.assertEqual(current["usage"]["output_tokens"], 10)
        self.assertEqual(current["status"], "failed")
        self.assertTrue(current["message"].startswith("Canceled."))
        record = json.loads(
            journal(self.store.folder(job["id"]), "original").read_bytes()
        )
        self.assertEqual(
            [batch["state"] for batch in record["batches"]], ["complete", "failed"]
        )

    def test_clarification_journal_keeps_its_scope_and_continues_earlier_records(
        self,
    ):
        # The journal sends only its saved clarified payloads, so a changed
        # request or Batch must stop it. A record from before version 2, which
        # kept every original request, must still continue its run.
        from contextlib import nullcontext

        from dazedtl.translation.batch_refusals import advance, journal
        from dazedtl.translation.refusals import CLARIFICATIONS

        def send(*args):
            return advance(*args, reserve=lambda _items: nullcontext(True))

        requests = {
            "good": {
                "model": "fixture",
                "messages": [{"role": "user", "content": "a"}],
            },
            "refused": {
                "model": "fixture",
                "messages": [{"role": "user", "content": "b"}],
            },
        }
        responses = {
            "good": {"text": '{"line":"Yes."}'},
            "refused": {"text": "I cannot translate explicit sexual content."},
        }

        class Provider(BatchProvider):
            def submit(self, _items):
                return {"id": "clarification"}

            def status(self, _identity):
                return {"ended": False, "api_status": "running", "counts": {}}

        send(self.root, "original", requests, responses, {}, Provider())
        path = journal(self.root, "original")
        record = json.loads(path.read_bytes())
        self.assertNotIn("requests", record)
        # A journal saved before an update sent an earlier wording, and still
        # continues; a wording the app never sent does not.
        for content, continues in (
            (CLARIFICATIONS[1], True),
            ("Hi", False),
            (["Hi"], False),
        ):
            with self.subTest(content=content):
                saved = deepcopy(record)
                for batch in saved["batches"]:
                    for item in batch["items"]:
                        item["params"]["messages"][-1]["content"] = content
                write_json(path, saved)
                if continues:
                    waiting = send(
                        self.root, "original", requests, None, None, Provider()
                    )
                    self.assertEqual(waiting["responses"], responses)
                else:
                    with self.assertRaises(ValueError):
                        send(self.root, "original", requests, None, None, Provider())
        write_json(path, record)
        changed = {**requests, "refused": {**requests["refused"], "model": "other"}}
        for version in (2, None):
            with self.subTest(version=version):
                waiting = send(self.root, "original", requests, None, None, Provider())
                self.assertEqual(waiting["responses"], responses)
                for other in (changed, {"good": requests["good"]}):
                    with self.assertRaises(ValueError):
                        send(self.root, "original", other, None, None, Provider())
            # The same journal as an earlier version wrote it.
            record = {
                key: value
                for key, value in record.items()
                if key not in {"version", "keys"}
            }
            write_json(path, {**record, "requests": requests})

    def test_a_batch_its_connection_cannot_create_stays_unsent(self):
        # A Gemini Batch without google-genai is refused before anything is
        # sent; it was saved as maybe sent, so the run waited on a
        # reconciliation of a Batch that never existed.
        class Unready(BatchProvider):
            # submit_batch asks the same check (submission_client).
            def check_submit(self):
                raise RuntimeError("Gemini batching requires google-genai.")

            def submit(self, items):
                self.check_submit()

        job, _plan = self.run_record("batch")
        with self.assertRaises(RuntimeError):
            Runner(self.store, job["id"], Unready(), lambda: None).step()
        provider = BatchProvider()
        Runner(self.store, job["id"], provider, lambda: None).step()
        self.assertEqual(provider.calls, 1)
        self.assertNotEqual(self.store.load(job["id"])[0]["status"], "uncertain")

    def test_unknown_batch_submission_and_wrong_job_results_stay_blocked(self):
        for failure in (True, False):
            with self.subTest(submission_failure=failure):
                job, plan = self.run_record(
                    "batch", [request("failure" if failure else "wrong-job")]
                )
                provider = BatchProvider(TimeoutError() if failure else None)
                provider.ended = True
                provider.unrelated = not failure
                Runner(self.store, job["id"], provider, lambda: None).step()
                Runner(self.store, job["id"], provider, lambda: None).step()
                self.assertEqual(provider.calls, 1)
                self.assertEqual(self.store.load(job["id"])[0]["status"], "uncertain")
                self.assertIsNone(Results(self.game).get(plan["requests"][0]))

    def test_approval_binds_project_plan_and_quote_and_boolean_is_insufficient(self):
        job, plan = self.run_record()
        self.assertTrue(self.store.authorized(job))
        with self.assertRaises(ValueError):
            self.store.load(job["id"], "another-project")
        modified = deepcopy(job)
        modified["quote"]["cost"] = 0
        self.assertFalse(self.store.authorized(modified))
        (self.store.folder(job["id"]) / "authorization.json").unlink()
        self.assertTrue(job["approved"])
        self.assertFalse(self.store.authorized(job))
        path = self.store.folder(job["id"]) / "plan.json"
        saved = path.read_bytes()
        path.write_bytes(saved.replace("はい。".encode(), "いいえ".encode()))
        with self.assertRaises(ValueError):
            self.store.load(job["id"])
        # Plans saved whole, before shared guidance, stay bound by their digest.
        write_json(path, plan)
        job["plan_sha256"] = digest(plan)
        self.store.save(job)
        self.assertEqual(self.store.load(job["id"])[1], plan)
        write_json(path, {**plan, "complete": False})
        with self.assertRaises(ValueError):
            self.store.load(job["id"])

    def test_saved_plans_hold_repeated_guidance_once_and_read_back_exactly(self):
        # Each request of a large game held the system prompt in its context
        # and again in its payload: 2,648 requests made a 165 MB plan.
        system = "Keep every speaker's voice. " * 50
        rows = []
        for index in range(3):
            user = f"Translate scene {index}. " * 60
            row = logical_request(
                {"id": f"scene-{index}", "sources": {"line": "はい。"}},
                {"system": system, "user": user, "glossary": "リリ = Lili"},
            )
            row["params"] = {
                # OpenAI-compatible routes join the system blocks into one
                # string; Anthropic sends the shared one as its own block.
                "system": [{"type": "text", "text": f"```\n{system}\n```"}],
                "messages": [
                    {"role": "system", "content": f"```\n{system}\n```\n\nリリ = Lili"},
                    {"role": "user", "content": f"```\n{user}\n```"},
                ],
            }
            rows.append(row)
        plan = {
            "version": 1,
            "kind": "translation",
            "source": str(self.game),
            "complete": True,
            "requests": rows,
            "configuration": {"mode": "batch", "model": "fixture"},
            "batch_limits": [50, 100000],
        }
        job = self.store.create("project", plan, {"cost": 1})
        saved = (self.store.folder(job["id"]) / "plan.json").read_bytes()
        for text in (system, rows[0]["context"]["user"]):
            self.assertEqual(saved.count(text.encode()), 1)
        # The provider receives exactly the payload bytes that were approved.
        self.assertEqual(
            json.dumps(self.store.load(job["id"])[1], ensure_ascii=False),
            json.dumps(
                {**jobs.stored(plan), "source": plan["source"]}, ensure_ascii=False
            ),
        )
        # The plan names no game folder: a moved game's approved run reads
        # its game where the project list says it is now, still approved.
        self.assertNotIn(str(self.game).encode(), saved)
        self.store.authorize(job)
        moved = self.root / "moved"
        register(self.root / "profile", "project", moved)
        job, loaded = self.store.load(job["id"])
        self.assertEqual(loaded["source"], str(moved))
        self.assertTrue(self.store.authorized(job))

    def test_older_operation_indexes_gain_action_identity_without_rewriting_the_frozen_plan(
        self,
    ):
        plan = {
            "version": 1,
            "kind": "operation",
            "action": "backup_source",
            "source": str(self.game),
            "label": "Preserve source",
        }
        job = self.store.create("project", plan)
        del job["action"]
        self.store.save(job)
        updated = job["updated"]
        plan_path = self.store.folder(job["id"]) / "plan.json"
        before = plan_path.read_bytes()
        restored = self.store.record(job["id"])
        self.assertEqual(self.store.view(restored)["action"], "backup_source")
        self.assertEqual(restored["updated"], updated)
        self.assertEqual(plan_path.read_bytes(), before)
        del restored["action"]
        self.store.save(restored)
        write_json(plan_path, {**plan, "action": "package"})
        with self.assertRaises(ValueError):
            self.store.record(job["id"])

    def test_portable_options_import_without_replacing_legacy_or_stale_edits(self):
        legacy = self.game / ".dazedtl/len-method/project.json"
        write_json(
            legacy,
            {
                "version": 3,
                "mode": "api",
                "include_images": False,
                "instructions": "Keep this",
                "install_forge": False,
            },
        )
        original = legacy.read_bytes()
        project = ProjectWorkspace(self.game)
        value = project.read()
        self.assertEqual(value["options"]["mode"], "batch")
        saved = project.save(value["revision"], {**value["options"], "mode": "live"})
        with self.assertRaises(ValueError):
            project.save(value["revision"], value["options"])
        self.assertEqual(project.read(), saved)
        self.assertEqual(legacy.read_bytes(), original)
        # Options saved before the investigation choice existed still open,
        # and their saved runs keep the scope their quotes were bound to.
        older = {
            "mode": "batch",
            "instructions": "Keep this",
            "include_images": False,
            "include_glossary_base": True,
            "install_forge": False,
        }
        write_json(project.path, {"version": 1, "options": older})
        value = project.read()
        self.assertFalse(value["options"]["thorough_investigation"])
        # Older projects keep the GameUpdate they were prepared with, and
        # which tools a game gets changes no saved run.
        self.assertTrue(value["options"]["install_gameupdate"])
        self.assertFalse(value["options"]["install_tl_inspector"])
        # They keep Text QA's full review, as before the choice existed.
        self.assertEqual(value["options"]["text_qa"], "release")
        with self.assertRaises(ValueError):
            project.save(value["revision"], {**value["options"], "text_qa": "all"})
        # Runs planned then resume with the options they were planned with.
        planned = TranslationEngine.__new__(TranslationEngine).project(self.game, older)
        self.assertTrue(planned.install_gameupdate)
        self.assertFalse(planned.install_tl_inspector)
        bound = digest({k: v for k, v in older.items() if k != "mode"})
        self.assertEqual(scope(value["options"]), bound)
        self.assertEqual(
            scope(
                {
                    **value["options"],
                    "thorough_investigation": True,
                    "install_gameupdate": False,
                    "install_tl_inspector": True,
                    "text_qa": "checks",
                }
            ),
            bound,
        )

    def test_a_complete_translation_from_a_source_export_names_the_app_export(self):
        # An assistant reported its extractor's source units as text and was
        # refused as 0 translated with no word of which export counts.
        engine = TranslationEngine.__new__(TranslationEngine)
        source = ".dazedtl/len-method/work/source-units.json"
        units = {"complete": True, "units": [{"id": "a", "source": "はい"}]}
        for path in (source, result_files.EXPORT):
            write_json(self.game / path, units)
        done = {"phases": {"translation": "complete"}}
        with self.assertRaisesRegex(
            ValueError, "If .*source-units.json exports"
        ) as refused:
            engine.check_progress(
                self.game, {"mode": "agent"}, {**done, "text": source}
            )
        self.assertIn(result_files.EXPORT, str(refused.exception))
        # The app's own export with nothing translated names no other.
        with self.assertRaises(ValueError) as refused:
            engine.check_progress(
                self.game, {"mode": "agent"}, {**done, "text": result_files.EXPORT}
            )
        self.assertNotIn("If ", str(refused.exception))

    def test_project_paths_and_plan_constraints_reject_unsafe_inputs(self):
        for relative in (
            "../outside.json",
            ".git/config",
            str(self.root / "outside.json"),
        ):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                project_path(self.game, relative, exists=False)
        plan = {
            "version": 2,
            "complete": True,
            "inputs": ["source.json"],
            "batches": [
                {
                    "id": "one",
                    "sources": {"line": "はい。"},
                    "kinds": {"line": "dialogue"},
                    "speakers": {"other": None},
                }
            ],
        }
        with self.assertRaises(ValueError):
            plan_input(plan)
        plan["batches"][0]["speakers"] = {"line": None}
        self.assertEqual(plan_input(plan), plan)

    def test_a_json_file_is_read_at_any_size_and_a_refusal_names_it_and_why(self):
        # A game larger than any seen saved a census past the 128 MB every
        # JSON read stopped at, and its Assistant-led page showed only "Choose
        # a regular JSON file within the supported size limit.", which named
        # neither the file nor which of its causes it was.
        census = self.root / "census.json"
        write_json(census, {"id": "census"})
        stat = Path.stat

        class Sized:
            def __init__(self, info):
                self.info, self.st_size = info, 4_000_000_000

            def __getattr__(self, name):
                return getattr(self.info, name)

        def huge(path, **how):
            info = stat(path, **how)
            return Sized(info) if path == census else info

        with patch.object(Path, "stat", huge):
            self.assertEqual(read_json(census), {"id": "census"})
            with self.assertRaises(ValueError) as refused:
                read_json(census, limit=MARKER_LIMIT)
        self.assertIn(str(census), str(refused.exception))
        self.assertIn(size(4_000_000_000), str(refused.exception))
        self.assertIn(size(MARKER_LIMIT), str(refused.exception))
        missing, folder, link = (
            self.root / "one.json",
            self.root / "two.json",
            self.root / "three.json",
        )
        folder.mkdir()
        causes = {missing: "missing", folder: "folder"}
        try:
            link.symlink_to(census)
            causes[link] = "symbolic link"
        except OSError:  # Windows without the symbolic link privilege
            pass
        for path, cause in causes.items():
            with self.subTest(cause), self.assertRaises(ValueError) as refused:
                read_json(path)
            self.assertIn(str(path), str(refused.exception))
            self.assertIn(cause, str(refused.exception))
            self.assertEqual(
                [other for other in causes.values() if other in str(refused.exception)],
                [cause],
            )

    def test_line_classification_requires_explicit_speakers_but_unknown_is_valid(self):
        batch = {
            "id": "scene",
            "sources": {
                "dialogue": "行った。",
                "narration": "夜が明けた。",
                "ui": "戻る",
                "other": "……",
            },
            "kinds": {
                "dialogue": "dialogue",
                "narration": "narration",
                "ui": "ui",
                "other": "unknown",
            },
            "speakers": {
                "dialogue": None,
                "narration": None,
                "ui": None,
                "other": None,
            },
        }
        plan = {
            "version": 2,
            "complete": True,
            "inputs": ["source.json"],
            "batches": [batch],
        }
        self.assertEqual(plan_input(plan), plan)
        original = {"user": "Japanese source", "request_sha256": "before"}
        row = logical_request(batch, original)
        self.assertEqual(
            original, {"user": "Japanese source", "request_sha256": "before"}
        )
        self.assertEqual(row["context"]["speakers"]["dialogue"], None)
        self.assertEqual(row["context"]["qa_notes"], {})
        job, _plan = self.run_record(requests=[row])
        self.assertEqual(self.store.view(job)["qa_requests"], [])
        for update in (
            {"speakers": None},
            {"speakers": {}},
            {"speakers": {**batch["speakers"], "dialogue": " "}},
            {"speakers": {**batch["speakers"], "ui": "Lili"}},
            {"kinds": {}},
            {"kinds": {**batch["kinds"], "ui": "guess"}},
            {"qa_notes": {"missing": "Who left?"}},
            {"qa_notes": {"dialogue": " "}},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                plan_input({**plan, "batches": [{**batch, **update}]})
        for field in ("kinds", "speakers"):
            with self.subTest(missing=field), self.assertRaises(ValueError):
                plan_input(
                    {
                        **plan,
                        "batches": [
                            {key: value for key, value in batch.items() if key != field}
                        ],
                    }
                )
        classified = logical_request(
            {**batch, "kinds": {**batch["kinds"], "other": "dialogue"}}, original
        )
        flagged = logical_request(
            {**batch, "qa_notes": {"dialogue": "Check who left."}}, original
        )
        self.assertNotEqual(row["fingerprint"], classified["fingerprint"])
        self.assertNotEqual(row["fingerprint"], flagged["fingerprint"])

    def test_organized_plan_packs_whole_scenes_and_splits_large_ones_with_context(
        self,
    ):
        def unit(identity, scene, **values):
            return {"id": identity, "scene": scene, "source": identity + "。", **values}

        units = organize.units_input(
            {
                "version": 1,
                "units": [
                    unit("a1", "A", group="Map", kind="dialogue", speaker="リリ"),
                    unit("a2", "A", group="Map", tokens=["。"], max_lines=2),
                    unit("b1", "B", group="Map"),
                    *(
                        unit(f"c{n}", "C", group="Map", speaker="ゴウ")
                        for n in range(5)
                    ),
                    unit("d1", "Items", kind="ui", field="database.item"),
                ],
            }
        )
        value = organize.plan(units, "work/source-units.json", False, 4)
        self.assertEqual(plan_input(value), value)
        self.assertEqual(value["inputs"], ["work/source-units.json"])
        batches = {batch["id"]: batch for batch in value["batches"]}
        # Whole small scenes of one group share a request; a scene over the
        # limit splits evenly, and later parts carry its earlier lines.
        self.assertEqual(list(batches), ["a1", "c0", "c3", "d1"])
        self.assertEqual(list(batches["a1"]["sources"]), ["a1", "a2", "b1"])
        self.assertEqual(len(batches["c0"]["sources"]), 3)
        # Packed scenes are named, so the model keeps their context apart.
        self.assertIn(
            "- A: 2 lines, a1 to a2\n- B: 1 line, b1 to b1",
            batches["a1"]["scene_context"],
        )
        self.assertNotIn("scene_context", batches["c3"])
        # Each request quotes the lines it follows in its group, across its
        # scenes, so a conversation cut into scenes continues; organize sent
        # each scene after the first cold. Another group's table gets none.
        lead = "リリ: a1。\na2。\nb1。"
        self.assertNotIn("source_context", batches["a1"])
        self.assertEqual(batches["c0"]["source_context"], lead)
        self.assertEqual(
            batches["c3"]["source_context"],
            lead + "\nゴウ: c0。\nゴウ: c1。\nゴウ: c2。",
        )
        self.assertNotIn("source_context", batches["d1"])
        # Organize names those lines, whose English a Live run sends with
        # the request (organize.DELIVERED).
        quoted = ["a1", "a2", "b1"]
        self.assertEqual(
            organize.layout(units, "work/source-units.json", False, 4),
            (value, {"c0": quoted, "c3": [*quoted, "c0", "c1", "c2"]}),
        )
        # An organize frozen before LEAD_IN quotes only a split scene's
        # earlier lines in its later parts, and sends the same lines.
        older, preceding = organize.layout(
            units, "work/source-units.json", False, 4, lead_in=False
        )
        self.assertEqual(
            [batch["sources"] for batch in older["batches"]],
            [batch["sources"] for batch in value["batches"]],
        )
        self.assertEqual(
            [batch.get("source_context") for batch in older["batches"]],
            [None, None, "ゴウ: c0。\nゴウ: c1。\nゴウ: c2。", None],
        )
        self.assertEqual(preceding, {"c3": ["c0", "c1", "c2"]})
        # A field's table neither gets nor gives the lines before it, and a
        # line of another group ends them.
        table = organize.units_input(
            {
                "version": 1,
                "units": [
                    unit("x1", "X", group="Map"),
                    unit("m1", "Menu", group="Map", kind="ui", field="database.item"),
                    unit("y1", "Y", group="Map"),
                    unit("z1", "Z", group="Town"),
                    unit("w1", "W", group="Map"),
                ],
            }
        )
        self.assertEqual(
            organize.layout(table, "work/source-units.json", False, 4)[1], {}
        )
        self.assertEqual(batches["a1"]["kinds"]["a1"], "dialogue")
        self.assertEqual(batches["a1"]["kinds"]["b1"], "unknown")
        self.assertEqual(
            batches["a1"]["speakers"], {"a1": "リリ", "a2": None, "b1": None}
        )
        self.assertEqual(
            batches["a1"]["constraints"], {"a2": {"tokens": ["。"], "max_lines": 2}}
        )
        self.assertEqual(batches["d1"]["instruction_key"], "database.item")
        self.assertNotIn("instruction_key", batches["a1"])
        # The same units always give the same plan and plan file.
        again = organize.plan(units, "work/source-units.json", False, 4)
        self.assertEqual(organize.plan_path(again), organize.plan_path(value))
        # Only short scenes share a request when shared is set, so a
        # conversation never takes another scene's speakers and subjects.
        for shared, expected in ((None, [8, 1]), (2, [3, 5, 1])):
            larger = organize.plan(
                units, "work/source-units.json", False, 50, shared=shared
            )
            self.assertEqual([len(b["sources"]) for b in larger["batches"]], expected)
        # The scene in a request of its own still quotes those before it.
        self.assertEqual(larger["batches"][1]["source_context"], lead)
        summary = organize.summary(units, value)
        self.assertEqual(
            (summary["units"], summary["requests"], summary["scenes"]), (9, 4, 4)
        )

    def test_an_assistant_reads_each_line_once_with_what_its_request_says_of_it(
        self,
    ):
        row = logical_request(
            {
                "id": "battle",
                "sources": {"u1": "行くよ！", "u2": "%1の攻撃！"},
                "kinds": {"u1": "dialogue", "u2": "system"},
                "speakers": {"u1": "リリ", "u2": None},
                "qa_notes": {"u1": "Who she calls to is unclear."},
                "constraints": {"u2": {"tokens": ["%1"], "max_lines": 1}},
            },
            {
                "user": "",
                "system": "SYSTEM",
                "glossary": "リリ (Lili) - Female",
                "sfx_reference": "",
                "skill_users": {"u2": "Lili"},
            },
        )
        view = assistant_view(row, {"system"})
        self.assertEqual(
            view["lines"],
            {
                "u1": {
                    "text": "行くよ！",
                    "speaker": "リリ",
                    "kind": "dialogue",
                    "ambiguity": "Who she calls to is unclear.",
                },
                "u2": {
                    "text": "%1の攻撃！",
                    "kind": "system",
                    "skill_users": "Lili",
                    "tokens": ["%1"],
                    "max_lines": 1,
                },
            },
        )
        # The provider's message and digests are left out, as is what is
        # empty or printed once.
        self.assertEqual(view["context"], {"glossary": "リリ (Lili) - Female"})
        self.assertNotIn("stretches", view)
        guidance = assistant_guidance({"system": "SYSTEM", "qa_notes": {}})
        self.assertEqual(guidance["system"], "SYSTEM")
        self.assertNotIn("qa_notes", guidance)
        self.assertIn("context only", guidance["lines_note"])

    def test_a_partly_translated_scenes_requests_quote_its_translated_neighbours(
        self,
    ):
        # Organize packed only the lines left over, so a partly translated
        # scene's leftovers read as one unbroken scene with none of its
        # English, and a split part's context skipped the translated lines.
        def unit(identity, scene, **values):
            return {
                "id": identity,
                "scene": scene,
                "group": "Map",
                "source": identity + "。",
                **values,
            }

        units = organize.units_input(
            {
                "version": 1,
                "units": [
                    unit("a1", "A", kind="dialogue", speaker="リリ"),
                    *(unit(f"a{n}", "A") for n in range(2, 7)),
                    unit("b1", "B"),
                    *(unit(f"c{n}", "C") for n in range(1, 11)),
                ],
            }
        )
        translated = {"a1": "One.", "a4": None, "c1": "Uno.", "c2": "Dos."}
        # Only the translations a request quotes are read.
        self.assertEqual(
            organize.neighbours(units, translated), ["a1", "a4", "c1", "c2"]
        )
        value = organize.plan(units, "work/u.json", True, 6, translated=translated)
        self.assertEqual(plan_input(value), value)
        batches = {batch["id"]: batch for batch in value["batches"]}
        self.assertEqual(list(batches), ["a2", "c3", "c7"])
        self.assertEqual(list(batches["a2"]["sources"]), ["a2", "a3", "a5", "a6", "b1"])
        # Each stretch after a translated line lists the two lines before
        # it; one sent itself or whose receipt is unreadable quotes no
        # English, and a scene with nothing translated gets no entry.
        self.assertEqual(
            batches["a2"]["stretches"],
            [
                {"first": "a2", "last": "a3", "before": [["リリ: a1。", "One."]]},
                {
                    "first": "a5",
                    "last": "a6",
                    "before": [["a3。", None], ["a4。", None]],
                },
            ],
        )
        # A split stretch is labelled in the part it begins, and each
        # request's context, at most eight lines, counts the translated
        # lines too.
        self.assertEqual(
            batches["c3"]["stretches"],
            [
                {
                    "first": "c3",
                    "last": "c6",
                    "before": [["c1。", "Uno."], ["c2。", "Dos."]],
                }
            ],
        )
        self.assertNotIn("stretches", batches["c7"])
        quoted = {
            "a2": ["a1"],
            "c3": ["a2", "a3", "a4", "a5", "a6", "b1", "c1", "c2"],
            "c7": ["a6", "b1", *(f"c{n}" for n in range(1, 7))],
        }
        self.assertEqual(
            batches["c7"]["source_context"],
            "\n".join(identity + "。" for identity in quoted["c7"]),
        )
        self.assertEqual(
            organize.layout(units, "work/u.json", True, 6, translated=translated)[1],
            quoted,
        )
        # An organize frozen before LEAD_IN quotes only the later part's
        # own scene.
        self.assertEqual(
            organize.layout(
                units, "work/u.json", True, 6, translated=translated, lead_in=False
            )[1],
            {"c7": [f"c{n}" for n in range(1, 7)]},
        )
        # Nothing translated, the plan is the one organize made before.
        self.assertEqual(
            organize.plan(units, "work/u.json", True, 6, translated={}),
            organize.plan(units, "work/u.json", True, 6),
        )
        for broken in (
            [],
            [{"first": "a3", "last": "a2", "before": [["a1。", "One."]]}],
            [{"first": ["a2"], "last": "a2", "before": [["a1。", "One."]]}],
            [{"first": "a2", "last": "a3", "before": []}],
            [{"first": "a2", "last": "x", "before": [["a1。", None]]}],
        ):
            with self.subTest(stretches=broken), self.assertRaises(ValueError):
                plan_input(
                    {**value, "batches": [{**batches["a2"], "stretches": broken}]}
                )
        # The provider reads them by line key after the scene note; an
        # assistant translating itself reads them by unit ID.
        row = logical_request(
            batches["a2"],
            {
                "user": "",
                "scene_context": batches["a2"]["scene_context"],
                "target_language": "French",
            },
        )
        heading = (
            "Some of these lines continue a scene whose other lines were "
            "translated earlier. Each stretch of them below lists the lines just "
            "before it, with their earlier French after →; continue the scene "
            "from them. The stretches:"
        )
        self.assertTrue(
            row["context"]["user"].endswith(
                "\n"
                + heading
                + "\n- a2 to a3\n  リリ: a1。 → One.\n- a5 to a6\n  a3。\n  a4。"
            )
        )
        configuration = {"mode": "live", "model": "fixture", "lineKeys": LINE_KEYS}
        view = provider_view(row, configuration)
        self.assertEqual(
            view["stretches"],
            heading + "\n- lines 1-2\n  リリ: a1。 → One.\n- lines 3-4\n  a3。\n  a4。",
        )
        self.assertNotIn(heading, view["user"])
        self.assertEqual(provider_view(row, {})["stretches"], "")
        self.assertEqual(
            assistant_view(row)["stretches"],
            heading + "\n- a2 to a3\n  リリ: a1。 → One.\n- a5 to a6\n  a3。\n  a4。",
        )
        plain = logical_request(
            organize.plan(units, "work/u.json", True, 6)["batches"][0],
            {"user": "", "target_language": "French"},
        )
        self.assertNotIn("stretches", plain["context"])
        self.assertNotIn(heading, plain["context"]["user"])

    def test_organizing_rejects_units_by_id_without_repeating_game_text(self):
        valid = {"id": "one", "scene": "A", "source": "秘密の台詞"}
        for units, named in (
            ([valid, {**valid}], "one"),
            ([{**valid, "tokens": ["\\C[9]"]}], "one"),
            ([{**valid, "kind": "ui", "speaker": "リリ"}], "one"),
            ([{**valid, "kind": "guess"}], "one"),
            ([{**valid, "source": " "}], "one"),
            (
                [valid, {**valid, "id": "two", "scene": "B"}, {**valid, "id": "3"}],
                "A",
            ),
            (
                [valid, {**valid, "id": "two", "field": "database.item"}],
                "A",
            ),
            # Where a line sits in the game and how its text is edited.
            ([{**valid, "location": {"file": "data/Map001.json"}}], "one"),
            (
                [{**valid, "location": {"file": "../Map.json", "pointers": ["/0"]}}],
                "one",
            ),
            (
                [{**valid, "location": {"file": "Map.json", "pointers": ["/0", "/0"]}}],
                "one",
            ),
            ([{**valid, "location": {"file": "Map.json", "pointers": ["0"]}}], "one"),
            ([{**valid, "care": "careful"}], "one"),
            ([{**valid, "care_reason": "A script string."}], "one"),
            ([{**valid, "care": "code", "care_reason": "a\nb"}], "one"),
            (
                [{**valid, "field": "events.plugin_with_context", "care": "plain"}],
                "one",
            ),
        ):
            with self.subTest(units=units):
                with self.assertRaises(ValueError) as caught:
                    organize.units_input({"version": 1, "units": units})
                self.assertIn(named, str(caught.exception))
                self.assertNotIn("秘密", str(caught.exception))
        # A location and care are kept apart from what organize compiles.
        located = {"file": "data/Map001.json", "pointers": ["/events/1/x/0"]}
        value = {
            "version": 1,
            "units": [
                {**valid, "location": located, "care": "code", "care_reason": "Why."},
                {
                    **valid,
                    "id": "two",
                    "scene": "B",
                    "field": "events.plugin_with_context",
                },
                {**valid, "id": "three", "scene": "C"},
            ],
        }
        organize.units_input(value)
        self.assertEqual(
            organize.places(value),
            {
                "one": {"location": located, "care": "Why."},
                "two": {"location": None, "care": None},
                "three": {"location": None, "care": ""},
            },
        )


class ClarifyOnceTests(unittest.TestCase):
    def test_both_journals_clarify_a_request_once_and_record_it_before_sending(self):
        # Guided and Assistant-led keep the clarify-once journal in their own
        # saved formats; the rule over them must be the same for both.
        import sqlite3
        from contextlib import closing, contextmanager
        from types import SimpleNamespace

        from dazedtl.compatibility.refusal_retry import SavedRetries
        from dazedtl.translation.refusals import CLARIFICATION, POLICY, ClarifyOnce
        from dazedtl.translation.runner import JobRetries

        params = {"model": "m", "messages": [{"role": "user", "content": "x"}]}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "evidence.sqlite"

            @contextmanager
            def connect():
                with closing(sqlite3.connect(path)) as connection, connection:
                    yield connection

            evidence = SimpleNamespace(
                connect=connect, local=SimpleNamespace(current=7)
            )
            job = {}
            for name, journal in (
                ("guided", SavedRetries(evidence)),
                ("assistant", JobRetries(job)),
            ):
                with self.subTest(journal=name):
                    self.assertFalse(ClarifyOnce(None, journal).allowed("a"))
                    clarify = ClarifyOnce(POLICY, journal)
                    self.assertTrue(clarify.allowed("a"))
                    sent = clarify.begin("a", params)
                    self.assertEqual(sent["messages"][-1]["content"], CLARIFICATION)
                    self.assertEqual(len(params["messages"]), 1)
                    # The record is what a restart reads: a new run over the
                    # same journal must not clarify the request again.
                    self.assertIn("a", journal)
                    self.assertFalse(ClarifyOnce(POLICY, journal).allowed("a"))
                    with self.assertRaises(RuntimeError):
                        clarify.begin("a", params)
                    self.assertTrue(clarify.allowed("b"))
            self.assertEqual(job, {"refusal_retries": {"a": sent}})
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT * FROM clarification_retries"
                    ).fetchall(),
                    [("a", None, 7)],
                )

    def test_guided_clarifies_the_refused_attempt_and_replays_its_journal(self):
        # Guided resends the attempt that was refused, a validation retry's
        # prefix included, and a validation retry of the call then replays
        # the journal unpaid; with clarification off it replays the refusal.
        import sqlite3
        from contextlib import closing, contextmanager
        from inspect import signature
        from types import SimpleNamespace

        from dazedtl.compatibility import refusal_retry
        from dazedtl.translation.refusals import MESSAGE, POLICY, clarified

        def translateText(system, user, history=None):
            raise AssertionError

        def answer(content=None, refusal=None):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content=content, refusal=refusal),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2),
            )

        paths = []

        @contextmanager
        def connect():
            with closing(sqlite3.connect(paths[-1])) as connection, connection:
                yield connection

        user = 'Fix the JSON. {"Line1":"はい。"}'
        for policy in (POLICY, None):
            with self.subTest(policy=policy), TemporaryDirectory() as folder:
                paths.append(Path(folder) / "evidence.sqlite")
                with connect() as connection:
                    connection.execute(
                        "CREATE TABLE requests "
                        "(id INTEGER PRIMARY KEY, params TEXT, response TEXT)"
                    )
                evidence = SimpleNamespace(
                    connect=connect,
                    local=SimpleNamespace(current=None),
                    update=lambda *_args: None,
                )
                natives, sent = [], []

                def native(system, user, history=None):
                    params = {"messages": [{"role": "user", "content": user}]}
                    natives.append(params)
                    with connect() as connection:
                        evidence.local.current = connection.execute(
                            "INSERT INTO requests(params) VALUES (?)",
                            (json.dumps(params),),
                        ).lastrowid
                    return answer(refusal="No.")

                def send_once(_translation, _evidence, params):
                    sent.append(params)
                    return answer(content='{"Line1":"Yes."}')

                retry = refusal_retry.RefusalRetry(
                    evidence, signature(translateText), policy=policy
                )
                with patch.object(refusal_retry, "send_once", send_once):
                    first = retry(native, "system", user)
                    again = retry(native, "system", '{"Line1":"はい。"}')
                self.assertEqual(len(natives), 1)
                if policy:
                    self.assertEqual(sent, [clarified(natives[0])])
                    self.assertEqual(
                        first.choices[0].message.content, '{"Line1":"Yes."}'
                    )
                    self.assertEqual(first.usage.prompt_tokens, 6)
                else:
                    self.assertEqual(sent, [])
                    self.assertEqual(first.choices[0].message.refusal, MESSAGE)
                self.assertEqual(again.choices[0].message, first.choices[0].message)
                self.assertEqual(again.usage.prompt_tokens, 0)


class PolledRunsTests(unittest.TestCase):
    """What a status poll carries of a project's saved runs (service
    `polled`), so the Runs list's read of the rest stays current."""

    def test_a_poll_keeps_the_newest_runs_and_every_older_one_that_can_change(self):
        from dazedtl.translation.service import POLLED_RUNS, polled

        def run(
            identity,
            status="complete",
            quote=None,
            rows=("accepted",),
            kind="translation",
        ):
            return {
                "id": identity,
                "kind": kind,
                "status": status,
                "quote": quote,
                "states": {
                    str(index): {"state": state} for index, state in enumerate(rows)
                },
            }

        newest = [run(f"new{index}") for index in range(POLLED_RUNS)]
        older = [
            run("waiting", "ready", quote={"cost": 1}, rows=("pending",)),
            run("replaced", "ready", quote={"cost": 1}, rows=("pending",)),
            run("stopped", "stopped", quote={"cost": 1}, rows=("accepted", "pending")),
            run("unsure", "failed", quote={"cost": 1}, rows=("uncertain",)),
            run("failed", "failed", quote={"cost": 1}, rows=("failed",)),
            run("ended", "failed", quote={"cost": 1}, rows=("accepted", "declined")),
            run("done", "complete", quote={"cost": 1}),
            run("dropped", "canceled", quote={"cost": 1}, rows=("pending",)),
            run("release", "failed", kind="operation", rows=()),
        ]
        approved = {"stopped", "unsure", "failed", "ended", "done", "dropped"}
        kept = polled(newest + older, lambda job: job["id"] in approved)
        self.assertEqual(kept[:POLLED_RUNS], newest)
        self.assertEqual(
            [job["id"] for job in kept[POLLED_RUNS:]],
            ["waiting", "stopped", "unsure", "failed", "ended"],
        )
