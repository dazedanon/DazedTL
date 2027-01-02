"""A small project goes from source-bound plans to reusable accepted work."""

import getpass
import json
import os
import re
import shutil
import unittest
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dazedtl.api.contracts.translation import HookProbeStatus
from dazedtl.api.contracts.validation import check_response
from dazedtl.api.server import assistant_dispatch
from dazedtl.compatibility import estimate_prices, original_files
from dazedtl.compatibility.translation import TranslationEngine
from dazedtl.projects.store import Projects
from dazedtl.settings import openrouter
from dazedtl.settings.execution import configuration, connection_summary, worker_secret
from dazedtl.settings.store import Settings
from dazedtl.storage import WorkspaceLock, write_json
from dazedtl.translation import (
    delivery,
    game_version,
    hook_probes,
    launch_gate,
    len_steps,
    name_codes,
    organize,
    phases,
    progress_report,
    publication,
    tool_feedback,
    unit_results,
)
from dazedtl.translation import service as service_module
from dazedtl.translation.assistant_release import PackageRefusal
from dazedtl.translation.compilation import compile_requests
from dazedtl.translation.files import digest, evidence, read_json
from dazedtl.translation.game_update import ABSENT
from dazedtl.translation.helper_command import (
    FICTION_NOTE,
    GAME_TEXT_NOTE,
    helper_command,
)
from dazedtl.translation.jobs import REPLACED
from dazedtl.translation.operations import (
    census_path,
    execute,
    lifecycle,
    lifecycle_path,
    release_plan_path,
    require_baseline,
    take_census,
)
from dazedtl.translation.playtest import layout_check
from dazedtl.translation.project import DEFAULTS, WORK, ProjectWorkspace, scope
from dazedtl.translation.release import current
from dazedtl.translation.requests import (
    LINE_KEYS,
    SKILL_USERS,
    logical_request,
    plan_input,
    provider_sources,
    provider_view,
)
from dazedtl.translation.result_checks import CHECK_STEP
from dazedtl.translation.results import EXPORT, Results, review_digest
from dazedtl.translation.run_compiler import (
    CENSUS_UNCOVERED,
    SCOPE_RULES,
    coverage_path,
    inventory_path,
)
from dazedtl.translation.service import IMAGE_UNITS, MOVIE_UNITS, Translation
from dazedtl.translation.skill_users import for_batch
from util import provider_costs
from util.version_update.git_workflow import GitWorkflowError

from tests.fixtures import old_backup


def frozen_batch(settings):
    """The OpenRouter Batch policy frozen settings hold, and whether they
    froze it as not read yet (settings/openrouter UNREAD)."""
    return settings["openrouterBatch"], settings.get(openrouter.UNREAD, False)


class Engine:
    def __init__(self, source):
        self.source = source
        self.reports = []
        self.pending = []
        self.branch = "main"
        self.checkpoints = []

    def git_status(self, source, *_args):
        return {
            "repo_root": str(source),
            "configured": True,
            "original_version": "1.0",
            "translation_version": "1.0",
            "current_branch": self.branch,
            "translation_branch": "main",
            "pending_operations": self.pending,
            "asset_sync_pending": False,
        }

    def compile(
        self, _root, _options, plan, language, skill_users=None, actor_variables=None
    ):
        self.actor_variables = actor_variables

        def users(batch):
            notes, _names = for_batch(skill_users or {}, batch["sources"])
            return {"skill_users": notes} if notes else {}

        return [
            {
                "context": {
                    **users(batch),
                    "system": "Translate into " + language,
                    "glossary": getattr(self, "glossary_text", "Approved names"),
                    "sfx_reference": "Advisory SFX",
                    "request_instructions": batch.get("instruction_key", ""),
                    "preceding_japanese_source_context": batch.get(
                        "source_context", ""
                    ),
                    "user": json.dumps(
                        {"sources": batch["sources"], "speakers": batch.get("speakers")}
                    ),
                    "reference_translations": {"matches": {}},
                }
            }
            for batch in plan["batches"]
        ]

    # Through the game-write gateway, which the suite's write check holds
    # every game write to.
    glossary_add = TranslationEngine.glossary_add
    set_gameupdate = TranslationEngine.set_gameupdate

    def glossary_terms(self, _source):
        return getattr(self, "glossary", [])

    def census_decoders(self, _root, _workdir):
        def undecodable(*_args):
            raise ValueError("No such data in this fixture.")

        return SimpleNamespace(
            marshal=undecodable, rgssad=undecodable, wolf=undecodable
        )

    def payload(self, request, configuration):
        return {
            "model": configuration["model"],
            "messages": [{"role": "user", "content": request["context"]["user"]}],
        }

    def detect(self, _source):
        return "MVMZ"

    def release_stage(self, _source, copy, kind, destination):
        shutil.move(copy, destination)
        return {"kind": kind or "game", "source": "", "target": ""}

    def game_update(self, _source, _defaults, _action=None, _repo=None):
        return ABSENT

    def documents(self, _source):
        return {}

    def read_documents(self, source, _drafted=()):
        return self.documents(source)

    def prepare(self, source, _options, *, language="English", refresh=True):
        self.refreshed = refresh
        return {"skill": "SKILL.md", "setup": str(Path(source) / "setup.md")}

    def pending_checkpoint(self, _source, change, _named=()):
        self.checkpoints.append(f"{change.stage}: {change.summary}")

    def check_progress(self, _source, _options, report):
        # The rule the assistant's report broke in the user's game.
        phase = report.get("phase")
        if phase and report.get("phases", {}).get(phase, "active") not in {
            "active",
            "blocked",
        }:
            raise ValueError("The current phase must be active or blocked.")

    def progress(self, source, options, report=None, **_kwargs):
        if report is not None:
            self.check_progress(source, options, report)
            self.reports.append(deepcopy(report))
        return self.reports[-1] if self.reports else {}

    def batch_supported(self, _configuration):
        return "openai"

    @staticmethod
    def openai_cache(_requests):
        return {"cache_read_tokens": 0, "cacheable_tokens": 0}

    def batch_limits(self, _configuration):
        # OpenAI's own endpoint also caps the input tokens a Batch queues.
        return [50, 100000, 1000000]

    def input_tokens(self, parameters):
        return len(json.dumps(parameters))

    def token_count(self, text):
        return len(text)

    def source_bindings(self, _source, _paths):
        return {}

    def verify_bindings(self, _source, bindings):
        if bindings:
            raise ValueError("Fixture sources are independent files.")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = self.root / "game"
        self.game.mkdir()
        write_json(self.game / "source.json", {"line": "はい。"})
        self.profile = self.root / "profile"
        self.projects = Projects(self.profile)
        self.record = self.projects.open(
            {"source": str(self.game), "engine": "Investigation pending"}
        )
        self.identity = self.record["id"]
        self.project = ProjectWorkspace(self.game)
        self.project.save(
            self.project.read()["revision"], {**DEFAULTS, "include_images": False}
        )
        connection = {
            "id": "connection",
            "name": "Local provider",
            "provider": "custom",
            "protocol": "openai",
            "endpoint": "https://provider.invalid/v1",
            "secret": "fixture-private-value",
            "keyless": False,
            "organization": "",
            "model": "fixture-model",
            "model_options": {
                "fixture-model": {
                    "pricing": "custom",
                    "inputRate": 1,
                    "outputRate": 2,
                    "entriesPerRequest": 50,
                }
            },
        }
        settings_data = {
            "version": 3,
            "revision": 1,
            "sourceLanguage": "Japanese",
            "values": {"language": "English"},
            "active": "connection",
            "connections": [connection],
        }
        self.settings_data = settings_data
        self.settings = SimpleNamespace(
            _read=lambda: deepcopy(settings_data),
            language=lambda: settings_data["values"]["language"],
            source_language=lambda: settings_data["sourceLanguage"],
            convert_quotes=lambda: True,
            _connection=Settings._connection,
            _configured=Settings._configured,
            connection_summary=lambda: connection_summary(self.settings),
            model_defaults=lambda *_args, **_kwargs: {},
            translation_defaults=lambda: {"batch_supported": True},
            game_update=lambda: {
                "forge": "gitlab",
                "host": "",
                "username": "",
                "branch": "main",
            },
            adapter=SimpleNamespace(
                allow_providers=False,
                running=lambda: False,
                operations=SimpleNamespace(running=lambda: False, jobs={}),
                workflows=SimpleNamespace(projects={}),
                validate_route=lambda _value: None,
            ),
            prepare_engine=lambda: None,
        )
        self.engine = Engine(self.root)
        self.service = Translation(
            self.profile, self.projects, self.settings, self.engine
        )
        # Organize and compile only start a worker; prepared() runs its
        # operation here instead.
        jobs, start = self.service.jobs, self.service.jobs.start
        jobs.start = lambda identity, project_id: (
            jobs.store.view(jobs.store.record(identity))
            if jobs.store.record(identity)["kind"] == "operation"
            else start(identity, project_id)
        )
        self.plan_path = WORK + "/work/requests.json"
        write_json(
            self.game / self.plan_path,
            {
                "version": 2,
                "complete": True,
                "inputs": ["source.json"],
                "batches": [
                    {
                        "id": "scene",
                        "sources": {"line": "はい。"},
                        "kinds": {"line": "dialogue"},
                        "speakers": {"line": None},
                        "source_context": "Previous exchange",
                    }
                ],
            },
        )

    def test_a_relabel_ended_midway_is_settled_as_the_project_is_read(self):
        # A worker ended between a version relabel's writes leaves the game's
        # branches and the project's records out of step; the next read of
        # the project settles it, never under a worker still at it.
        from dazedtl.translation import checkpoint_records

        settle = Mock(return_value="finished")
        busy = [True]
        self.service.jobs.busy = lambda *_args, **_options: busy[0]
        with (
            patch.object(checkpoint_records, "unsettled", return_value=True),
            patch.object(checkpoint_records, "settle", settle),
        ):
            self.service.state(self.identity)
            settle.assert_not_called()
            busy[0] = False
            self.assertEqual(self.service.state(self.identity)["warnings"], [])
            records = settle.call_args.args[0]
            self.assertEqual(
                (records.root, records.workspace, records.project_id),
                (self.game.resolve(), self.service.workspace, self.identity),
            )
            # One that can't be settled says what to do, and the project
            # still opens.
            settle.side_effect = RuntimeError("Git could not move the branch")
            [warning] = self.service.state(self.identity)["warnings"]
            self.assertIn("operation relabel_version", warning)
            # An operation settles it too before it starts, since one that
            # adds to `original` first, as a game update's preview does,
            # leaves that branch on the reworded history once the relabel
            # is undone; one that can't be settled starts nothing.
            settle.reset_mock()
            with self.assertRaisesRegex(ValueError, "operation relabel_version"):
                self.service.operation(self.identity, "census", {})
            settle.assert_called_once()
            settle.side_effect = None
            self.service.operation(self.identity, "census", {})
            self.assertEqual(settle.call_count, 2)

    def sight(self, answer):
        """A look that answers *answer*, with a picture where it saw one."""

        def look(_program, _root, capture, **_options):
            if answer["outcome"] == "seen":
                capture.write_bytes(b"picture")
            return dict(answer)

        return look

    def launched(self, answer, step, *texts):
        """Runs the launch check for *step* as its worker would, its look
        answering *answer*."""

        (self.game / "Game.exe").write_bytes(b"MZ")
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}
        job = self.service.launch_check(self.identity, step=step, texts=list(texts))
        job = job["operation"]
        plan = self.service.jobs.store.load(job["id"], self.identity)[1]
        with patch("dazedtl.game_launch.look", self.sight(answer)):
            return execute(
                self.engine, self.profile, job, plan, lambda: False, lambda _text: None
            )

    def kept_report(self):
        """The last report the app published."""
        return read_json(progress_report.kept(self.profile, self.identity))["report"]

    def keep_report(self, report):
        write_json(
            progress_report.kept(self.profile, self.identity),
            {"version": progress_report.VERSION, "report": report},
        )

    def prepared(self, operation):
        """Runs the operation organize or compile started, as its worker
        would, and returns the run it saved with organize's counts; a refusal
        raises, as the helper reports it."""
        self.assertEqual(operation["kind"], "operation")
        job, plan = self.service.jobs.store.load(operation["id"], self.identity)
        result = execute(self.engine, self.profile, job, plan, lambda: False)
        job.update(status="complete", result=result)
        self.service.jobs.store.save(job)
        run = self.service.run(self.identity, result["run"])
        return (
            {"run": run, "summary": result["summary"]} if "summary" in result else run
        )

    def cancel_unsent(self):
        """Cancels the approved runs the tests' disabled providers never
        started, as their Cancel unsent requests button does (held_back), so
        the next estimate may quote their lines (RunStore.owed)."""
        store = self.service.jobs.store
        for job in store.list(self.identity):
            if store.view(job)["held_back"]:
                self.service.stop(self.identity, job["id"], True)

    def test_agent_receipt_review_and_mode_switch_keep_the_same_saved_work(self):
        raw = read_json(self.game / self.plan_path)
        note = (
            "Check whether this answer affirms the visitor's question or the guard's."
        )
        raw["batches"][0]["qa_notes"] = {"line": note}
        write_json(self.game / self.plan_path, raw)
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(run["qa_requests"], [{"id": "scene", "index": 0, "notes": 1}])
        preview = self.service.request(self.identity, run["id"], 0)
        self.assertEqual(preview["request"]["context"]["qa_notes"], {"line": note})
        receipt = WORK + "/work/result.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": preview["request"]["fingerprint"],
                "translations": {"line": "Yes."},
            },
        )
        accepted = self.service.accept(self.identity, run["id"], "scene", receipt)
        self.assertEqual(accepted["accepted_units"], 1)
        self.assertEqual(accepted["status"], "complete")
        # The finished run, and each later report, save the assistant's work
        # as a checkpoint of the phase it was done in.
        report = self.kept_report()
        write_json(
            self.game / (WORK + "/work/injection.json"),
            {
                **report,
                "phase": "injection",
                "phases": {**report["phases"], "injection": "active"},
            },
        )
        self.service.progress(self.identity, WORK + "/work/injection.json")
        self.assertEqual(
            self.engine.checkpoints,
            ["Assistant-led: Translation", "Assistant-led: Translation"],
        )
        self.service.progress(self.identity, WORK + "/work/injection.json")
        self.assertEqual(self.engine.checkpoints[-1], "Assistant-led: Injection")
        report = self.kept_report()
        report.update(phase=None)
        report["phases"].update(
            translation="complete",
            injection="complete",
            qa="complete",
            patch="complete",
        )
        self.keep_report(report)
        self.service.review(
            self.identity, run["id"], "scene", preview["request"]["fingerprint"]
        )
        preview = self.service.request(self.identity, run["id"], 0)
        # The assistant reads an accepted request back for a correction.
        check_response("translation_request", preview)
        reviewed = preview["result"]
        self.assertIn("line", reviewed["reviewed"])
        index = read_json(self.game / (WORK + "/work/translation-units.json"))
        exported = read_json(self.game / index["parts"][0])["units"][0]
        self.assertEqual(
            (exported["kind"], exported["speaker"], exported["qa_note"]),
            ("dialogue", None, note),
        )
        self.assertEqual(self.engine.reports[-1]["phases"]["qa"], "complete")
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        reused = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(reused["status"], "complete")
        self.assertEqual(reused["quote"]["requests"], 0)
        self.assertEqual(self.engine.reports[-1]["phases"]["qa"], "complete")
        _job, frozen = self.service.jobs.store.load(reused["id"])
        self.assertNotIn("secret", frozen["configuration"])
        self.assertNotIn("fixture-private-value", json.dumps(frozen))
        self.assertIn(note, frozen["requests"][0]["params"]["messages"][0]["content"])
        write_json(
            self.game / receipt,
            {
                "request_sha256": preview["request"]["fingerprint"],
                "translations": {"line": "That's right."},
                "replaces_sha256": reviewed["result_sha256"],
            },
        )
        self.service.accept(self.identity, reused["id"], "scene", receipt)
        corrected = self.service.request(self.identity, reused["id"], 0)
        self.assertNotIn("reviewed", corrected["result"])
        self.assertEqual(corrected["request"]["context"]["qa_notes"]["line"], note)

    def test_saving_a_request_rebuilds_only_its_part_of_the_progress_export(self):
        # The export held every line of the run, so each accepted receipt
        # reread every saved result and rewrote every line.
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "a/1", "scene": "a", "source": "はい。"},
                    {"id": "b/1", "scene": "b", "source": "いいえ。"},
                ],
            },
        )
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        # Files written this moment count as settled, so their parts are kept.
        with (
            patch("dazedtl.translation.results.PART_REQUESTS", 1),
            patch("util.freshness.SETTLED_NS", -1),
        ):
            run = self.prepared(self.service.organize(self.identity, units))["run"]
            _job, plan = self.service.jobs.store.load(run["id"])
            first, second = plan["requests"]
            receipt = WORK + "/work/receipt.json"
            for request, text in ((first, "Yes."), (second, "No.")):
                write_json(
                    self.game / receipt,
                    {
                        "request_sha256": request["fingerprint"],
                        "translations": {request["id"]: text},
                    },
                )
                read = []
                get = Results.get

                def spy(results, request, *args):
                    read.append(request["id"])
                    return get(results, request, *args)

                with patch.object(Results, "get", spy):
                    self.service.accept(
                        self.identity, run["id"], request["id"], receipt
                    )
                self.assertNotIn(
                    first["id"] if request is second else second["id"], read
                )
            index = read_json(self.game / EXPORT)
            self.assertEqual(
                [
                    read_json(self.game / part)["units"][0]["translation"]
                    for part in index["parts"]
                ],
                ["Yes.", "No."],
            )
            # An export from before parts, with the same translations, is
            # replaced without reopening injection and QA.
            results = Results(self.game)
            legacy = results.units(plan["requests"], results.listing())
            write_json(
                self.game / EXPORT, {"complete": plan["complete"], "units": legacy}
            )
            self.assertEqual(results.export(plan), (EXPORT, False))
            self.assertEqual(read_json(self.game / EXPORT), index)

    def test_lines_without_source_letters_are_written_without_a_request(self):
        # Guided never sends 「……」 or ！？; it writes them in English form.
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "a/1", "scene": "a", "source": "はい。"},
                    {"id": "a/2", "scene": "a", "source": "「……」\n\\C[2]！？"},
                    # Its token holds a mark the English form would change.
                    {
                        "id": "a/3",
                        "scene": "a",
                        "source": "【？】",
                        "tokens": ["【？】"],
                    },
                ],
            },
        )
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        organized = self.prepared(self.service.organize(self.identity, units))
        self.assertEqual(organized["summary"]["converted"], 1)
        run = organized["run"]["id"]
        _job, plan = self.service.jobs.store.load(run)
        self.assertEqual(
            [list(request["sources"]) for request in plan["requests"]],
            [["a/1", "a/3"]],
        )
        written = self.service.results(self.identity, run)
        self.assertEqual(written["translated"], 1)
        self.assertEqual(
            read_json(self.game / written["path"])["translations"],
            {"a/2": '"..."\n\\C[2]!?'},
        )
        Results(self.game).export(plan)
        rows = [
            row
            for part in read_json(self.game / EXPORT)["parts"]
            for row in read_json(self.game / part)["units"]
        ]
        self.assertEqual(
            [(row["source_id"], row.get("converted")) for row in rows],
            [("a/1", None), ("a/3", None), ("a/2", True)],
        )
        # It counts as translated and reviewed, as Guided reviews no such line.
        self.assertEqual(
            rows[2]["reviewed_sha256"],
            review_digest(rows[2]["source"], rows[2]["translation"]),
        )

    def test_organize_refuses_a_protected_token_no_translation_can_keep(self):
        # A token holding Japanese, such as a whole \n2<Name> tag, deadlocked
        # accept: keeping it left Japanese in the line, translating it
        # changed a protected token, so every worker hit it again.
        units = WORK + "/work/source-units.json"
        tag = {
            "id": "a/1",
            "scene": "a",
            "source": "\\n2<村人Ａ>こんにちは、旅の人。",
            "kind": "dialogue",
            "tokens": ["\\n2<村人Ａ>"],
        }
        show = {
            "id": "b/1",
            "scene": "b",
            "source": '[chara_show name="あかね"]おはよう。',
            "tokens": ['[chara_show name="あかね"]'],
        }
        # A code's argument and a kaomoji's kana are kept as they are.
        kept = {
            "id": "c/1",
            "scene": "c",
            "source": "\\SE[タイプライター]カタカタ(´・ω・｀)",
            "tokens": ["\\SE[タイプライター]", "(´・ω・｀)"],
        }
        write_json(self.game / units, {"version": 1, "units": [tag, show, kept]})
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        with self.assertRaisesRegex(ValueError, r"\\n2 of \\n2<Name>.*: a/1, b/1\.$"):
            self.prepared(self.service.organize(self.identity, units))
        tag["tokens"] = ["\\n2"]
        write_json(self.game / units, {"version": 1, "units": [tag, kept]})
        run = self.prepared(self.service.organize(self.identity, units))["run"]["id"]
        preview = self.service.request(self.identity, run, 0)
        receipt = WORK + "/work/receipt.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": preview["request"]["fingerprint"],
                "translations": {"a/1": "\\n2<Villager A>Hello, traveler."},
            },
        )
        self.service.accept(self.identity, run, "a/1", receipt)

    def test_organized_lines_are_translated_declined_finished_and_read_back_by_id(self):
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {
                        "id": "a/1",
                        "scene": "a",
                        "source": "はい。",
                        "kind": "dialogue",
                        "speaker": "リリ",
                    },
                    {"id": "b/1", "scene": "b", "source": "いいえ。"},
                ],
            },
        )
        with self.assertRaisesRegex(ValueError, "--complete"):
            self.service.organize(self.identity, units)
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        organized = self.prepared(self.service.organize(self.identity, units))
        self.assertEqual(organized["run"]["requests"], 2)
        self.assertEqual(organized["summary"]["named_speakers"], 1)
        self.assertNotIn("はい", json.dumps(organized, ensure_ascii=False))
        plan = read_json(self.game / organized["summary"]["plan"])
        self.assertEqual(plan["inputs"], [units])
        run = organized["run"]["id"]
        preview = self.service.request(self.identity, run, 0)
        self.assertEqual(preview["request"]["context"]["speakers"], {"a/1": "リリ"})
        # A request the assistant won't translate is set aside so it carries
        # on; another model finishes it once nothing else is pending.
        declined = self.service.decline(self.identity, run, "b/1", "Declined")
        self.assertEqual(
            (declined["counts"]["declined"], declined["declined_units"]), (1, 1)
        )
        # Text QA leaves its lines to that model (text_qa.untranslated).
        self.assertEqual(
            self.service.jobs.store.declined_sources(self.identity), ["いいえ。"]
        )
        with self.assertRaisesRegex(ValueError, "still translating"):
            self.service.finish(self.identity, run)
        receipt = WORK + "/work/receipt.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": preview["request"]["fingerprint"],
                "translations": {"a/1": "Yes."},
            },
        )
        self.service.accept(self.identity, run, "a/1", receipt)
        with self.assertRaisesRegex(ValueError, "already has a saved translation"):
            self.service.decline(self.identity, run, "a/1", "Not here")
        # The injector reads translations by line ID from a file; the reply
        # carries counts only.
        written = self.service.results(self.identity, run)
        self.assertEqual(
            (written["translated"], written["missing"]), (1, {"declined": 1})
        )
        self.assertEqual(
            read_json(self.game / written["path"]),
            {
                "run_id": run,
                "translations": {"a/1": "Yes."},
                "missing": {"b/1": "declined"},
            },
        )
        prompt = self.service.translator_prompt(self.identity, run)["handoff"]
        self.assertIn("- 1: b/1", prompt)
        # On Windows the setup note goes first (python_note).
        self.assertLess(
            prompt.index(FICTION_NOTE), prompt.index("Translate the requests listed")
        )
        # Every platform's assistant measures with OpenCV in DazedTL's own Python.
        self.assertLess(
            prompt.index("OpenCV (cv2)"), prompt.index("Translate the requests listed")
        )
        self.assertIn(f"accept --run {run}", prompt)
        finishing = self.prepared(self.service.finish(self.identity, run))
        self.assertEqual(
            (finishing["mode"], finishing["finishes"], finishing["quote"]["requests"]),
            ("batch", run, 1),
        )
        # The project stays in Assistant only; the estimate keeps its own mode.
        record = self.service.jobs.store.record(finishing["id"])
        self.assertFalse(
            self.service.job_views([record], "agent", self.game)[0]["settings_changed"]
        )
        # Approval gets past the settings check; this test app sends nothing.
        # It leaves compiling every request again to the run's worker.
        with (
            patch.object(self.engine, "compile", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "Provider execution is disabled"),
        ):
            self.service.start(
                self.identity, finishing["id"], finishing["approval_token"]
            )
        _job, frozen = self.service.jobs.store.load(finishing["id"])
        request = frozen["requests"][1]
        self.assertEqual(
            request["fingerprint"],
            self.service.request(self.identity, run, 1)["request"]["fingerprint"],
        )
        write_json(
            self.game / receipt,
            {"request_sha256": request["fingerprint"], "translations": {"b/1": "No."}},
        )
        self.service.accept(self.identity, finishing["id"], "b/1", receipt)
        settled = self.service.run(self.identity, run)
        self.assertEqual(
            (settled["status"], settled["declined_units"]), ("complete", 0)
        )
        self.assertEqual(self.service.jobs.store.declined_sources(self.identity), [])
        self.assertEqual(self.service.results(self.identity, run)["missing"], {})
        # A result saved before "Declined." read as a refusal note is no
        # translation: the run waits on its request again, which the
        # assistant may now decline.
        path = self.game / Results(self.game).relative(preview["request"])
        legacy = read_json(path)
        del legacy["refusal_rules"]
        legacy["translations"] = {"a/1": "Declined."}
        legacy["result_sha256"] = digest(legacy["translations"])
        write_json(path, legacy)
        self.assertEqual(
            self.service.results(self.identity, run)["missing"], {"pending": 1}
        )
        self.assertEqual(self.service.run(self.identity, run)["status"], "ready")
        # The run counts it declined, though its refusal note stays saved.
        declined = self.service.decline(self.identity, run, "a/1", "Not here")
        self.assertEqual((declined["status"], declined["declined_units"]), ("ready", 1))
        self.assertEqual(self.service.finish(self.identity, run)["finishes"], run)
        write_json(
            self.game / units,
            {"version": 1, "units": [{"id": "a/1", "scene": "a", "source": "うん。"}]},
        )
        with self.assertRaisesRegex(ValueError, "Organize them again"):
            self.service.results(self.identity, run)

    def test_organizing_again_quotes_only_the_lines_without_a_translation(self):
        # A saved result answered only a request compiled exactly as before,
        # so a glossary edit quoted every line of each request it touched
        # again, and a line a run kept in its source text read translated
        # and was never sent again.
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "a/1", "scene": "a", "source": "はい。"},
                    {"id": "a/2", "scene": "a", "source": "いいえ。"},
                    {"id": "b/1", "scene": "b", "source": "ありがとう。"},
                    {"id": "c/1", "scene": "c", "source": "ありがとう。"},
                ],
            },
        )
        # The provider reads b's and c's requests the same, so one is sent.
        self.engine.payload = lambda request, configuration: {
            "model": configuration["model"],
            "lines": list(request["sources"].values()),
        }
        results = Results(self.game)

        def organized(policy=True, neighbours=True):
            operation = self.service.organize(self.identity, units, True)
            job, plan = self.service.jobs.store.load(operation["id"], self.identity)
            if not policy:
                # As an organize prepared before the policy froze it.
                del plan["compile"]["reuse"]
            if not neighbours:
                del plan["compile"]["neighbours"]
                del plan["compile"]["delivered"]
            with patch("dazedtl.translation.run_compiler.require_coverage"):
                result = execute(self.engine, self.profile, job, plan, lambda: False)
            job.update(status="complete", result=result)
            self.service.jobs.store.save(job)
            run = self.service.run(self.identity, result["run"])
            return run, self.service.jobs.store.load(run["id"])[1]

        first, plan = organized()
        self.assertEqual(plan["askers"], {"c/1": "b/1"})
        # The run names no split scene's earlier lines; an organize frozen
        # before the policy names none either (organize.DELIVERED).
        self.assertEqual(
            (plan["delivered"], plan["preceding"]), (organize.DELIVERED, {})
        )
        quoted = first["quote"]
        self.assertEqual((quoted["requests"], quoted["units"]), (2, 3))
        # The run keeps a/2 in its source text, as after a failed check.
        replies = {
            "a/1": {"a/1": "Yes.", "a/2": "いいえ。"},
            "b/1": {"b/1": "Thanks."},
            "c/1": {"c/1": "Thanks."},
        }
        for request in plan["requests"]:
            results.accept(request, replies[request["id"]], {"run_id": first["id"]})
        self.engine.glossary_text = "Approved names\nリリ (Lili)"
        # An organize frozen before neighbours sends the line as a scene of
        # its own; now its request quotes the translated line before it.
        _older, plan = organized(neighbours=False)
        self.assertNotIn("stretches", plan["requests"][0]["context"])
        self.assertNotIn("delivered", plan)
        second, plan = organized()
        self.assertEqual([list(row["sources"]) for row in plan["requests"]], [["a/2"]])
        self.assertEqual(
            plan["requests"][0]["context"]["stretches"],
            [{"first": "a/2", "last": "a/2", "before": [["はい。", "Yes."]]}],
        )
        self.service.validate_current(self.identity, plan)
        self.assertEqual(second["quote"]["units"], 1)
        # Compiling organize's plan by hand made a run without the kept lines.
        with self.assertRaisesRegex(ValueError, "Run organize --input"):
            self.service.compile(self.identity, "./" + plan["input_path"])
        # Progress reads the kept line left and the others translated.
        index = read_json(self.game / EXPORT)
        self.assertEqual(
            {
                row["source_id"]: row.get("translation")
                for part in index["parts"]
                for row in read_json(self.game / part)["units"]
            },
            {"a/2": None, "a/1": "Yes.", "b/1": "Thanks.", "c/1": "Thanks."},
        )
        written = self.service.results(self.identity, second["id"])
        self.assertEqual(
            read_json(self.game / written["path"])["translations"],
            {"a/1": "Yes.", "b/1": "Thanks.", "c/1": "Thanks."},
        )
        self.assertEqual(written["missing"], {"pending": 1})
        results.accept(plan["requests"][0], {"a/2": "No."}, {"run_id": second["id"]})
        self.service.refresh_progress(self.identity, plan)
        report = self.kept_report()
        report.update(phase=None)
        report["phases"].update(
            translation="complete",
            injection="complete",
            qa="complete",
            patch="complete",
        )
        self.keep_report(report)
        # With every line translated, the next organize has nothing to send,
        # and no translation changed, so finished phases stay finished.
        third, plan = organized()
        self.assertEqual(self.engine.reports[-1]["phases"]["qa"], "complete")
        self.assertEqual(
            (third["status"], third["requests"], third["quote"]["requests"]),
            ("complete", 0, 0),
        )
        self.assertEqual(
            self.service.results(self.identity, third["id"])["translated"], 4
        )
        self.service.validate_current(self.identity, plan)
        # An organize prepared before the policy packs every line.
        _older, plan = organized(policy=False)
        self.assertNotIn("reused", plan)
        self.assertEqual(sum(len(row["sources"]) for row in plan["requests"]), 4)

    def test_a_scene_continuing_its_group_quotes_the_lines_before_it(self):
        # An extractor that made each dialogue block of a Unity event a
        # scene had each block over 10 lines sent as a request of its own
        # with no context, opening mid-conversation; only a split scene's
        # later parts quoted the lines before them.
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {
                        "id": "e/0/0",
                        "scene": "e/0",
                        "group": "level",
                        "source": "大事なのは二つよ。",
                        "speaker": "フリアナ",
                    },
                    *(
                        {
                            "id": f"e/1/{n}",
                            "scene": "e/1",
                            "group": "level",
                            "source": f"{n}つ目。",
                        }
                        for n in range(11)
                    ),
                ],
            },
        )

        def organized(lead_in=True):
            operation = self.service.organize(self.identity, units, True)
            job, plan = self.service.jobs.store.load(operation["id"], self.identity)
            if not lead_in:
                # As an organize prepared before the policy froze it.
                del plan["compile"]["lead_in"]
            with patch("dazedtl.translation.run_compiler.require_coverage"):
                result = execute(self.engine, self.profile, job, plan, lambda: False)
            return self.service.jobs.store.load(result["run"])[1]

        # An organize frozen before the policy compiles the payloads it did,
        # which its run's worker compiles again before sending.
        older = organized(lead_in=False)
        self.assertEqual(
            [
                row["context"]["preceding_japanese_source_context"]
                for row in older["requests"]
            ],
            ["", ""],
        )
        self.assertEqual(older["preceding"], {})
        self.service.validate_current(self.identity, older)
        # Now the block's own request quotes the one before it, and a Live
        # run sends the English it delivered for it.
        plan = organized()
        self.assertEqual([row["id"] for row in plan["requests"]], ["e/0/0", "e/1/0"])
        self.assertEqual(
            plan["requests"][1]["context"]["preceding_japanese_source_context"],
            "フリアナ: 大事なのは二つよ。",
        )
        self.assertEqual(plan["preceding"], {"e/1/0": ["e/0/0"]})
        self.assertNotEqual(
            plan["requests"][1]["fingerprint"], older["requests"][1]["fingerprint"]
        )

    def test_resending_cold_lines_translates_again_only_those_sent_without_context(
        self,
    ):
        # A game translated before LEAD_IN kept every line a request had sent
        # without the lines before it, since a line keeps its translation
        # while its unit ID and source stay the same, so organizing again
        # never gave those lines their context.
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {
                        "id": "e/0/0",
                        "scene": "e/0",
                        "group": "level",
                        "source": "大事なのは二つよ。",
                        "speaker": "フリアナ",
                    },
                    *(
                        {
                            "id": f"e/1/{n}",
                            "scene": "e/1",
                            "group": "level",
                            "source": f"{n}つ目。",
                        }
                        for n in range(11)
                    ),
                    # Another group opening with a line DazedTL writes
                    # itself, which no request quotes.
                    {
                        "id": "f/0/0",
                        "scene": "f/0",
                        "group": "hall",
                        "source": "「……」",
                    },
                    *(
                        {
                            "id": f"f/1/{n}",
                            "scene": "f/1",
                            "group": "hall",
                            "source": f"{n}本目。",
                        }
                        for n in range(3)
                    ),
                ],
            },
        )
        results = Results(self.game)

        def organized(resend=False, older=False):
            operation = self.service.organize(
                self.identity, units, True, resend_cold=resend
            )
            job, plan = self.service.jobs.store.load(operation["id"], self.identity)
            self.assertEqual(
                plan["compile"].get("resend"), unit_results.COLD if resend else None
            )
            if older:
                # As an organize prepared before LEAD_IN, with requests of
                # 6 lines, so the block splits and its later part quotes the
                # lines before it.
                del plan["compile"]["lead_in"]
                plan["compile"]["lines"] = 6
            # The worker reads only the operation's frozen record, as when
            # it resumes.
            with patch("dazedtl.translation.run_compiler.require_coverage"):
                result = execute(self.engine, self.profile, job, plan, lambda: False)
            run = self.service.run(self.identity, result["run"])
            return run, self.service.jobs.store.load(run["id"])[1]

        def accept(plan, replies):
            for request in plan["requests"]:
                results.accept(
                    request,
                    {identity: replies(identity) for identity in request["sources"]},
                    {"run_id": "test"},
                )

        _run, plan = organized(older=True)
        self.assertEqual(
            [
                (row["id"], bool(row["context"]["preceding_japanese_source_context"]))
                for row in plan["requests"]
            ],
            [("e/0/0", False), ("e/1/0", False), ("e/1/6", True), ("f/1/0", False)],
        )
        accept(plan, lambda identity: "Cold " + identity)
        # A correction since keeps its line, and a correction's unchanged
        # lines are still cold.
        cold = plan["requests"][1]
        saved = results.get(cold)
        results.correct(
            cold,
            {**saved["translations"], "e/1/2": "Fixed."},
            saved["result_sha256"],
            {"correction": True},
        )
        # As a correction saved before corrections recorded their lines.
        legacy = read_json(self.game / results.relative(cold))
        del legacy["accepted_ns"], legacy["given_ns"]
        write_json(self.game / results.relative(cold), legacy)
        # A plain organize keeps every translation.
        run, _plan = organized()
        self.assertEqual(run["quote"]["requests"], 0)
        # The option quotes exactly the cold request's other lines, packed
        # again among the kept ones, and their request quotes the lines
        # before it; f/1's request follows no line a request could quote, so
        # sending it again would give it no context.
        run, plan = organized(resend=True)
        resent = ["e/1/0", "e/1/1", "e/1/3", "e/1/4", "e/1/5"]
        self.assertEqual(
            [identity for row in plan["requests"] for identity in row["sources"]],
            resent,
        )
        self.assertEqual((run["quote"]["requests"], run["quote"]["units"]), (1, 5))
        self.assertEqual(
            plan["requests"][0]["context"]["preceding_japanese_source_context"],
            "フリアナ: 大事なのは二つよ。",
        )
        accept(plan, lambda identity: "Warm " + identity)
        # Correcting the kept line again, through the newest run as the
        # helper does, even back to its first translation, leaves the lines
        # sent again as they were, and the line keeps the corrector's choice.
        run, _plan = organized()
        saved = results.get(cold)
        receipt = WORK + "/work/correction.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": cold["fingerprint"],
                "replaces_sha256": saved["result_sha256"],
                "translations": {**saved["translations"], "e/1/2": "Cold e/1/2"},
            },
        )
        self.service.accept(self.identity, run["id"], "e/1/0", receipt)
        # The next organize, with the option or without, keeps the new
        # translations and quotes nothing.
        for resend in (False, True):
            run, plan = organized(resend=resend)
            self.assertEqual(run["quote"]["requests"], 0)
        index = read_json(self.game / EXPORT)
        exported = {
            row["source_id"]: row.get("translation")
            for part in index["parts"]
            for row in read_json(self.game / part)["units"]
        }
        exported.pop("f/0/0")
        self.assertEqual(
            exported,
            {
                "e/0/0": "Cold e/0/0",
                **{f"e/1/{n}": f"Warm e/1/{n}" for n in (0, 1, 3, 4, 5)},
                "e/1/2": "Cold e/1/2",
                **{f"e/1/{n}": f"Cold e/1/{n}" for n in range(6, 11)},
                **{f"f/1/{n}": f"Cold f/1/{n}" for n in range(3)},
            },
        )

    def test_the_newest_run_corrects_a_line_it_reused_from_an_earlier_run(self):
        # Once organize kept a line from an earlier run, nothing could
        # correct it after a guidance edit: the newest run held no request
        # for it, and the run that did refused as its guidance changed.
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"

        def organized(lines, bound=12):
            write_json(
                self.game / units,
                {
                    "version": 1,
                    "units": [
                        {
                            "id": identity,
                            "scene": identity[0],
                            "source": source,
                            "max_characters": bound,
                        }
                        for identity, source in lines.items()
                    ],
                },
            )
            run = self.prepared(self.service.organize(self.identity, units))["run"]
            return run, self.service.jobs.store.load(run["id"])[1]

        receipt = WORK + "/work/receipt.json"

        def accept(run, request, translations, replaces=None):
            write_json(
                self.game / receipt,
                {
                    "request_sha256": request["fingerprint"],
                    "translations": translations,
                    **({"replaces_sha256": replaces} if replaces else {}),
                },
            )
            return self.service.accept(self.identity, run["id"], request["id"], receipt)

        results = Results(self.game)
        first, older = organized(
            {"a/1": "はい。", "a/2": "いいえ。", "b/1": "ありがとう。"}
        )
        earlier, other = older["requests"]
        accept(first, earlier, {"a/1": "Yes.", "a/2": "No."})
        accept(first, other, {"b/1": "Thanks."})
        self.service.review(
            self.identity, first["id"], earlier["id"], earlier["fingerprint"]
        )
        saved = results.get(earlier)

        def run_files(run):
            folder = self.service.jobs.store.folder(run["id"])
            return {path: path.read_bytes() for path in folder.rglob("*.json")}

        older_files = run_files(first)
        self.assertTrue(older_files)
        self.engine.glossary_text = "Approved names\nリリ (Lili)"
        # a/1 changed in the game, so the new run translates it itself, in
        # a request of the same ID; the extractor now bounds every line closer.
        lines = {"a/1": "はい！", "a/2": "いいえ。", "b/1": "ありがとう。"}
        second, plan = organized(lines, 8)
        self.assertEqual(set(plan["reused"]["units"]), {"a/2", "b/1"})
        self.assertEqual([row["id"] for row in plan["requests"]], [earlier["id"]])
        corrected = {"a/1": "Yes.", "a/2": "Nope."}
        # The run that translated the line refuses its guidance changed.
        with self.assertRaisesRegex(ValueError, "Compile and review"):
            accept(first, earlier, corrected, saved["result_sha256"])
        accept(second, earlier, corrected, saved["result_sha256"])
        value = results.get(earlier)
        self.assertEqual(value["translations"], corrected)
        self.assertEqual(value["provenance"]["run_id"], second["id"])
        # The line it did not change keeps its review.
        self.assertEqual(set(value["reviewed"]), {"a/1"})
        # The run reads that request back by the request_sha256 its export
        # row names, with the lines it keeps from it, and reviews those.
        preview = self.service.request(
            self.identity, second["id"], request_sha256=earlier["fingerprint"]
        )
        check_response("translation_request", preview)
        self.assertEqual(preview["result"]["result_sha256"], value["result_sha256"])
        self.assertEqual(preview["result"]["translations"], corrected)
        self.assertEqual(preview["kept"], ["a/2"])
        self.service.review(
            self.identity, second["id"], earlier["id"], earlier["fingerprint"]
        )
        self.assertEqual(set(results.get(earlier)["reviewed"]), {"a/1", "a/2"})
        with self.assertRaisesRegex(ValueError, "exact saved request"):
            self.service.review(
                self.identity, second["id"], "z/1", earlier["fingerprint"]
            )
        # Progress and results read the correction, and the next organize
        # reuses it.
        index = read_json(self.game / EXPORT)
        self.assertIn(
            "Nope.",
            [
                row.get("translation")
                for part in index["parts"]
                for row in read_json(self.game / part)["units"]
            ],
        )
        written = self.service.results(self.identity, second["id"])
        self.assertEqual(
            read_json(self.game / written["path"])["translations"]["a/2"], "Nope."
        )
        _third, newer = organized(lines, 8)
        self.assertEqual(
            newer["reused"]["units"]["a/2"]["request"], earlier["fingerprint"]
        )
        # A line the run did not reuse, or a request it holds no line of, is
        # still refused; so is one over the bound organize kept it by, or a
        # receipt that replaces an older result.
        with self.assertRaisesRegex(ValueError, "a/1 is not a line this run reads"):
            accept(
                second,
                earlier,
                {"a/1": "Yeah.", "a/2": "Nope."},
                value["result_sha256"],
            )
        with self.assertRaisesRegex(ValueError, "max_characters"):
            accept(
                second,
                earlier,
                {"a/1": "Yes.", "a/2": "Nope, no."},
                value["result_sha256"],
            )
        with self.assertRaisesRegex(ValueError, "current result hash"):
            accept(second, earlier, saved["translations"], saved["result_sha256"])
        with self.assertRaisesRegex(ValueError, "replaces_sha256"):
            accept(second, earlier, saved["translations"])
        stranger = {**earlier, "fingerprint": "f" * 64}
        with self.assertRaisesRegex(ValueError, "bind translations"):
            accept(second, stranger, corrected, value["result_sha256"])
        with self.assertRaisesRegex(ValueError, "Unknown request ID"):
            accept(second, {**stranger, "id": "z/1"}, corrected, value["result_sha256"])
        # The earlier run's own files never change.
        self.assertEqual(run_files(first), older_files)

    def test_a_units_skill_message_names_the_skills_users_as_guided_does(self):
        # Guided notes each skill message with who uses the skill, so "%1"
        # gets the right pronouns (engine util/battle_users). A unit holding
        # that message, found by its text in the original game's Skills data
        # and never by its ID, carries the same note: one covering two
        # skills' message names both skills' users, and a party that can only
        # hold アリナ makes a skill nobody else uses hers.
        data = self.game / "data"
        data.mkdir()
        for name, value in {
            "Actors.json": [None, {"id": 1, "name": "アリナ", "classId": 1}],
            "Classes.json": [None, {"id": 1, "learnings": [{"skillId": 1}]}],
            "Enemies.json": [
                None,
                {
                    "id": 1,
                    "name": "スライム",
                    "actions": [{"skillId": 2}, {"skillId": 3}],
                },
            ],
            "System.json": {"partyMembers": [1]},
            "Skills.json": [
                None,
                *(
                    {"id": skill, "name": "", "message1": message}
                    for skill, message in enumerate(
                        ["%1は斬りかかった！", "%1は体当たりした！"]
                        + ["%1は斬りかかった！", "%1は祈った！"],
                        1,
                    )
                ),
            ],
        }.items():
            write_json(data / name, value)
        original_files.record(self.game, original_files.PREPARED)
        # The working copy's names are translated; the original's are read.
        write_json(data / "Actors.json", [None, {"id": 1, "name": "Arina"}])
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"
        sources = ["%1は斬りかかった！", "%1は体当たりした！", "%1は祈った！", "はい。"]
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": f"u{index}", "scene": "battle", "source": text}
                    for index, text in enumerate(sources, 1)
                ],
            },
        )
        run = self.prepared(self.service.organize(self.identity, units))["run"]
        _job, plan = self.service.jobs.store.load(run["id"])
        (request,) = plan["requests"]
        notes = {
            "u1": "actor アリナ; enemy スライム",
            "u2": "enemy スライム",
            "u3": "actor アリナ",
        }
        self.assertEqual(request["context"]["skill_users"], notes)
        self.assertIn(
            SKILL_USERS + "\n" + json.dumps(notes, ensure_ascii=False),
            request["context"]["user"],
        )
        keyed = provider_view(request, {"lineKeys": LINE_KEYS})["user"]
        self.assertIn(
            SKILL_USERS
            + "\n1: actor アリナ; enemy スライム\n2: enemy スライム\n3: actor アリナ\n",
            keyed,
        )
        self.service.validate_current(self.identity, plan)
        # A run frozen before the policy keeps its requests.
        with patch("dazedtl.translation.service.BATTLE_MESSAGE_USERS", None):
            older = self.prepared(self.service.organize(self.identity, units))["run"]
        _job, older = self.service.jobs.store.load(older["id"])
        self.assertNotIn("skill_users", older["requests"][0]["context"])
        self.service.validate_current(self.identity, older)

    def test_a_runs_name_codes_show_the_actor_a_script_names_in_the_original(self):
        # Guided shows \\V[n] as the actor's name when a Control Variables
        # script sets variable n to it; a new Assistant-led run reads those
        # scripts from the original game, and only when a line shows one.
        data = self.game / "data"
        data.mkdir()
        script = "$gameActors.actor(1).name()"
        write_json(data / "System.json", {})
        command = {"code": 122, "indent": 0, "parameters": [4, 5, 0, 4, script]}
        write_json(
            data / "Map001.json",
            {"events": [None, {"pages": [{"list": [command]}]}]},
        )
        original_files.record(self.game, original_files.PREPARED)
        # The working copy's scripts are not read.
        write_json(data / "Map001.json", {"events": []})
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"

        def organized(*sources):
            write_json(
                self.game / units,
                {
                    "version": 1,
                    "units": [
                        {"id": f"u{index}", "scene": "s", "source": text}
                        for index, text in enumerate(sources, 1)
                    ],
                },
            )
            run = self.prepared(self.service.organize(self.identity, units))["run"]
            return self.service.jobs.store.load(run["id"])[1]

        plan = organized("\\V[4]は来た。", "\\N[1]だ。")
        self.assertEqual(plan["configuration"][name_codes.KEY], name_codes.POLICY)
        self.assertEqual(self.engine.actor_variables, {4: 1, 5: 1})
        self.service.validate_current(self.identity, plan)
        self.assertEqual(self.engine.actor_variables, {4: 1, 5: 1})
        # A run frozen before the policy compiles its requests with the codes.
        older = {
            **plan,
            "configuration": {
                key: value
                for key, value in plan["configuration"].items()
                if key != name_codes.KEY
            },
        }
        self.service.validate_current(self.identity, older)
        self.assertIsNone(self.engine.actor_variables)
        # A run without a variable code shows its \\N[n] without reading them.
        with patch.object(name_codes, "_scanned", side_effect=AssertionError):
            organized("\\N[1]だ。")
        self.assertEqual(self.engine.actor_variables, {})

    def test_complete_needs_the_tools_census_covered_not_the_assistants_word(self):
        def line(code, *parameters):
            return {"code": code, "indent": 0, "parameters": list(parameters)}

        (self.game / "source.json").unlink()
        (self.game / "data").mkdir()
        page = [
            line(101, "", 0, 0, 2, "リリ"),
            line(401, "はい。"),
            line(108, "メモ"),
            line(401, "秘密の場面です。"),
        ]
        write_json(
            self.game / "data/Map001.json",
            {"events": [None, {"name": "", "pages": [{"list": page}]}]},
        )

        def back_up():
            original_files.record(self.game, original_files.PREPARED)

        def census():
            take_census(
                self.engine,
                self.profile,
                self.identity,
                self.game,
                lifecycle(self.profile, self.identity),
                None,
                lambda: False,
                lambda _message: None,
            )

        back_up()
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        units = WORK + "/work/source-units.json"
        write_json(
            self.game / units,
            {"version": 1, "units": [{"id": "a", "scene": "s", "source": "はい。"}]},
        )
        with self.assertRaisesRegex(ValueError, "Run census first"):
            self.prepared(self.service.organize(self.identity, units, True))
        census()
        # The assistant's extractor skipped a line: the census names its
        # field and location, never its text.
        with self.assertRaises(ValueError) as refused:
            self.prepared(self.service.organize(self.identity, units, True))
        self.assertIn("[code=401]/parameters/0: 1", str(refused.exception))
        self.assertNotIn("秘密", str(refused.exception))
        missing = read_json(self.game / CENSUS_UNCOVERED)["uncovered"]
        self.assertEqual(
            [entry["location"] for entry in missing],
            [
                "events/1/pages/0/list/0/parameters/4",
                "events/1/pages/0/list/3/parameters/0",
            ],
        )
        write_json(
            self.game / SCOPE_RULES,
            {
                "version": 1,
                "rules": [{"kind": "rpgmaker:map", "field": "**", "reason": "comment"}],
            },
        )
        with self.assertRaisesRegex(ValueError, "player reads"):
            self.prepared(self.service.organize(self.identity, units, True))
        (self.game / SCOPE_RULES).unlink()
        write_json(
            self.game / units,
            {
                "version": 1,
                "units": [
                    {"id": "a", "scene": "s", "source": "はい。"},
                    {"id": "b", "scene": "s", "source": "秘密の場面です。"},
                ],
            },
        )
        # Nameplates are covered by the glossary, comments set aside built in.
        self.engine.glossary = ["リリ"]
        organized = self.prepared(self.service.organize(self.identity, units, True))
        coverage = organized["summary"]["coverage"]
        self.assertEqual(
            (coverage["uncovered"], coverage["set_aside"], coverage["source"]),
            (0, 1, "tool"),
        )
        self.assertEqual(self.service.state(self.identity)["coverage"]["extracted"], 3)
        # Copying or restoring a profile can leave the census younger than
        # the coverage counted against it: the census it names still stands.
        coverage_file = coverage_path(self.profile, self.identity)

        def touch(path, seconds):
            stamp = coverage_file.stat().st_mtime_ns + seconds * 10**9
            os.utime(path, ns=(stamp, stamp))

        touch(census_path(self.profile, self.identity), 5)
        self.assertFalse(self.service.state(self.identity)["coverage"]["stale"])
        # A far larger game's census is past the 128 MB JSON reads stopped
        # at, which left the page that reads this state a lone error.
        stat = Path.stat

        class Huge:
            def __init__(self, info):
                self.info, self.st_size = info, 4_000_000_000

            def __getattr__(self, name):
                return getattr(self.info, name)

        touch(census_path(self.profile, self.identity), 6)
        with patch.object(
            Path,
            "stat",
            lambda path, **how: (
                Huge(stat(path, **how))
                if path.name == "census.json"
                else stat(path, **how)
            ),
        ):
            self.assertFalse(self.service.state(self.identity)["coverage"]["stale"])
        # Coverage an earlier DazedTL saved names no census: file times decide.
        saved = read_json(coverage_file)
        write_json(coverage_file, {k: v for k, v in saved.items() if k != "census_id"})
        touch(census_path(self.profile, self.identity), 5)
        self.assertTrue(self.service.state(self.identity)["coverage"]["stale"])
        touch(census_path(self.profile, self.identity), -5)
        self.assertFalse(self.service.state(self.identity)["coverage"]["stale"])
        write_json(coverage_file, saved)
        # A patch needs every accepted unit exported, against the same census.
        with self.assertRaisesRegex(ValueError, "fewer than the 2") as refused:
            self.service.require_inventory(self.identity, 1)
        # Release tells the user why in their terms, not the assistant's.
        self.assertEqual(
            refused.exception.reason,
            "Your assistant saves every translated line first.",
        )
        self.service.require_inventory(self.identity, 2)
        # A census an earlier DazedTL took had no ID: the inventory it
        # accepted names it by its digest.
        taken = read_json(census_path(self.profile, self.identity))
        accepted = read_json(inventory_path(self.profile, self.identity))
        write_json(
            census_path(self.profile, self.identity),
            {k: v for k, v in taken.items() if k != "id"},
        )
        write_json(
            inventory_path(self.profile, self.identity),
            {
                "census_sha256": digest(
                    census_path(self.profile, self.identity).read_bytes()
                ),
                "units": 2,
            },
        )
        self.service.require_inventory(self.identity, 2)
        write_json(census_path(self.profile, self.identity), taken)
        with self.assertRaisesRegex(ValueError, "after the latest census"):
            self.service.require_inventory(self.identity, 2)
        write_json(inventory_path(self.profile, self.identity), accepted)
        self.service.require_inventory(self.identity, 2)
        # A census an earlier DazedTL counted by other rules, before it
        # counted choice help, asks for a new census before organize or a
        # patch accepts it.
        counted = read_json(census_path(self.profile, self.identity))
        write_json(
            census_path(self.profile, self.identity),
            {**counted, "version": counted["version"] - 1},
        )
        self.assertTrue(self.service.state(self.identity)["coverage"]["stale"])
        with self.assertRaisesRegex(ValueError, "no longer counts the game"):
            self.service.require_inventory(self.identity, 2)
        with self.assertRaisesRegex(ValueError, "Run census again"):
            self.prepared(self.service.organize(self.identity, units, True))
        census()
        self.prepared(self.service.organize(self.identity, units, True))
        self.service.require_inventory(self.identity, 2)
        page.append(line(401, "追加の台詞。"))
        write_json(
            self.game / "data/Map001.json",
            {"events": [None, {"name": "", "pages": [{"list": page}]}]},
        )
        back_up()
        # A game update records a new prepared original: Progress reads the
        # count as stale and packaging refuses before any organize runs.
        self.assertTrue(self.service.state(self.identity)["coverage"]["stale"])
        with self.assertRaisesRegex(ValueError, "no longer counts the game"):
            self.service.require_inventory(self.identity, 2)
        census()
        # The new census is current, but the coverage counted the old one,
        # even once the census reads older than it.
        self.assertTrue(self.service.state(self.identity)["coverage"]["stale"])
        touch(census_path(self.profile, self.identity), -5)
        self.assertTrue(self.service.state(self.identity)["coverage"]["stale"])
        with self.assertRaisesRegex(ValueError, "after the latest census"):
            self.service.require_inventory(self.identity, 2)
        back_up()
        with self.assertRaisesRegex(ValueError, "Run census again"):
            self.prepared(self.service.organize(self.identity, units, True))

    def test_unversioned_saved_run_keeps_results_and_approval_through_compatible_compiler_update(
        self,
    ):
        raw = {
            "complete": True,
            "inputs": ["source.json"],
            "batches": [{"id": "scene", "sources": {"line": "はい。"}}],
        }
        write_json(self.game / self.plan_path, raw)
        self.assertEqual(plan_input(raw, allow_legacy=True), raw)
        with self.assertRaises(ValueError):
            self.prepared(self.service.compile(self.identity, self.plan_path))
        selected = self.project.read()["options"]
        cfg = configuration(self.settings, "live")
        requests, _compiler = compile_requests(
            self.engine, self.game, selected, raw, cfg["language"]
        )
        for row in requests:
            row["params"] = self.engine.payload(row, cfg)
        frozen = {
            "version": 1,
            "kind": "translation",
            "source": str(self.game),
            "options": selected,
            "scope_sha256": scope(selected),
            "configuration": cfg,
            "requests": requests,
            "complete": True,
            "evidence": evidence(self.game, [self.plan_path, "source.json"]),
            "original_bindings": {},
            "compiler": "previous-compiler",
            "input_path": self.plan_path,
            "batch_limits": None,
        }
        store = self.service.jobs.store
        job = store.create(self.identity, frozen, {"cost": 1})
        store.authorize(job)
        folder = store.folder(job["id"])
        original = {
            name: (folder / name).read_bytes()
            for name in ("plan.json", "authorization.json")
        }
        self.service.validate_current(self.identity, frozen)
        receipt = WORK + "/work/legacy-result.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": requests[0]["fingerprint"],
                "translations": {"line": "Yes."},
            },
        )
        self.service.accept(self.identity, job["id"], "scene", receipt)
        self.service.review(
            self.identity, job["id"], "scene", requests[0]["fingerprint"]
        )
        preview = self.service.request(self.identity, job["id"], 0)
        self.assertEqual(preview["result"]["translations"], {"line": "Yes."})
        self.assertNotIn("line_kinds", preview["request"]["context"])
        self.assertEqual(
            original, {name: (folder / name).read_bytes() for name in original}
        )
        self.assertTrue(store.authorized(store.record(job["id"])))
        self.assertEqual(store.view(store.record(job["id"]))["qa_requests"], [])
        with (
            patch.object(
                self.engine, "payload", return_value={"changed": "provider parameters"}
            ),
            self.assertRaisesRegex(ValueError, "payload changed"),
        ):
            self.service.validate_current(self.identity, frozen)
        changed = deepcopy(requests)
        changed[0]["context"]["system"] = "Changed guidance"
        with (
            patch.object(self.engine, "compile", return_value=changed),
            self.assertRaises(ValueError),
        ):
            self.service.validate_current(self.identity, frozen)
        # An import compiles only its own request, which matches the whole
        # plan's compile until its guidance changes.
        self.service.validate_current(self.identity, frozen, index=0)
        compile = self.engine.compile

        def guidance_changed(*args):
            rows = compile(*args)
            rows[0]["context"]["system"] = "Changed guidance"
            return rows

        with (
            patch.object(self.engine, "compile", guidance_changed),
            self.assertRaisesRegex(ValueError, "Shared guidance"),
        ):
            self.service.validate_current(self.identity, frozen, index=0)

    def test_a_reviewed_uncertain_live_request_frees_the_rest_for_a_new_quote(
        self,
    ):
        # Its review asks for a new quote for the remaining work, which the
        # requests the run never sent would refuse (owed).
        from dazedtl.translation.runner import Runner

        self.projects.choose_method(self.identity, "len")
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        raw = read_json(self.game / self.plan_path)
        raw["batches"].append(
            {**raw["batches"][0], "id": "later", "sources": {"later": "いいえ。"}}
        )
        raw["batches"][1].update(kinds={"later": "dialogue"}, speakers={"later": None})
        write_json(self.game / self.plan_path, raw)
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
            self.service.start(self.identity, run["id"], run["approval_token"])
        store = self.service.jobs.store

        class Provider:
            def live(self, _params):
                raise TimeoutError

        Runner(store, run["id"], Provider(), lambda: None).step()
        job, plan = store.load(run["id"])
        first = plan["requests"][0]
        self.assertEqual(job["states"][first["id"]]["state"], "uncertain")
        self.assertIn("pending", {row["state"] for row in job["states"].values()})
        self.service.resolve_uncertain(
            self.identity, run["id"], first["id"], first["fingerprint"], True
        )
        store.overlapping(self.identity, plan["requests"])

    def test_save_diagnostics_holds_the_runs_requests_without_a_credential(self):
        # A provider can echo the key or an authorization header into its
        # answer or the run's message; the file goes with bug reports, so it
        # must hold neither, and never land in the game.
        from dazedtl.translation import run_diagnostics

        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        store = self.service.jobs.store
        job, plan = store.load(run["id"])
        job["message"] = "Rejected key fixture-private-value"
        store.save(job)
        request = plan["requests"][0]
        responses = store.folder(run["id"]) / "responses"
        responses.mkdir()
        write_json(
            responses / (digest(request["id"]) + ".json"),
            {
                "headers": {"Authorization": "Bearer fixture-private-value"},
                "body": '{"error": {"api_key": "x", "message": "sk-proj-abcdefghijklmnopqrstuv"}}',
            },
        )
        guided = SimpleNamespace(
            projects=self.projects,
            backend=SimpleNamespace(manual=SimpleNamespace(jobs={})),
            translation=self.service,
        )
        with self.assertRaisesRegex(ValueError, "outside the game folder"):
            run_diagnostics.save(
                guided, self.identity, run["id"], str(self.game / "run.json")
            )
        self.assertFalse((self.game / "run.json").exists())
        saved = run_diagnostics.save(
            guided, self.identity, run["id"], str(self.root / "run.json")
        )
        self.assertEqual(saved, {"path": str(self.root / "run.json"), "requests": 1})
        text = (self.root / "run.json").read_text(encoding="utf-8")
        for credential in (
            "fixture-private-value",
            "Bearer",
            "sk-proj",
            '"x"',
            run["approval_token"],
        ):
            self.assertNotIn(credential, text)
        [kept] = json.loads(text)["requests"]
        self.assertEqual(kept["request"]["sources"], request["sources"])
        self.assertIn("[credential removed]", kept["responses"]["response"]["body"])

    def test_a_paid_run_never_waits_for_a_launch_check(self):
        # The user: translation should not be held back by this check.
        self.projects.choose_method(self.identity, "len")
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        blank = {
            "outcome": "seen",
            "summary": "Game.exe showed a window; its picture is mostly blank.",
            "window": {"caption": "生贄聖女", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.03, "blank": True, "width": 4, "height": 4},
        }
        locked = {
            "outcome": "cannot-look",
            "summary": "The screen is off or locked.",
            "hidden": True,
        }
        seen = []
        for check in (None, blank, locked):
            run = self.prepared(self.service.compile(self.identity, self.plan_path))
            if check:
                self.launched(check, "untouched")
                self.launched(check, "canary", "New Game")
            # The provider is off in tests, which is all that stops it.
            with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
                self.service.start(self.identity, run["id"], run["approval_token"])
            store = self.service.jobs.store
            self.assertTrue(store.authorized(store.record(run["id"])))
            # What each look saw shows as that fact.
            launch = self.service.state(self.identity)["launch"]
            check_response("translation_launch_check", {"launch": launch})
            seen.append([(row["step"], row["state"]) for row in launch["steps"]])
            self.cancel_unsent()
        self.assertEqual(
            seen,
            [
                [("final", "not-looked")],
                [("untouched", "blank"), ("canary", "blank"), ("final", "not-looked")],
                [
                    ("untouched", "could-not-look"),
                    ("canary", "could-not-look"),
                    ("final", "not-looked"),
                ],
            ],
        )

    def test_a_reported_problem_reaches_both_methods_and_not_manuals(self):
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}
        # Manual has no Release, and its user tests the game themselves.
        for method in (None, "manual"):
            if method:
                self.projects.choose_method(self.identity, method)
            self.assertIsNone(self.service.state(self.identity)["launch"])
        # Guided reads the same record as Assistant-led, and shows nothing of
        # a look until the assistant reports a problem.
        self.projects.choose_method(self.identity, "guided")
        self.service.guided_patch = lambda _project_id, _source: ["source.json"]
        launch = self.service.state(self.identity)["launch"]
        self.assertEqual(launch["steps"][-1]["status"], "Not looked")
        self.assertIsNone(launch["problem"])
        said = "The title menu is still in Japanese; translate its plugin."
        reply = self.service.launch_check(self.identity, step="final", problem=said)
        check_response("translation_launch_check", reply)
        self.assertEqual(reply["problem"]["text"], said)
        for method in ("guided", "len"):
            self.projects.choose_method(self.identity, method)
            launch = self.service.state(self.identity)["launch"]
            check_response("translation_launch_check", {"launch": launch})
            self.assertEqual(launch["problem"]["text"], said, method)
        # Only the finished build's problem reaches a screen, and a report
        # starts no look.
        for wrong in (
            {"step": "canary", "problem": said},
            {"problem": said},
            {"step": "final", "problem": said, "again": True},
            {"step": "final", "problem": said, "texts": ["New Game"]},
            {"report": True, "problem": said},
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.service.launch_check(self.identity, **wrong)
        # Guided's Text QA task tells its assistant the same, in the same
        # words as Assistant-led's prompt, and has nobody wait for a look.
        command = helper_command(self.profile, self.identity, "launch-check")
        section = launch_gate.final_section(
            command, helper_command(self.profile, self.identity, "screen-proof")
        )
        self.assertIn(f"LAUNCH stands for `{command}`", section)
        self.assertIn(launch_gate.told("LAUNCH"), section)
        checks = self.service.phase_brief(self.identity, "checks", worker="checks-1")
        self.assertIn(launch_gate.told("launch-check"), checks["brief"])
        self.waits_for_no_look(section)
        # Taken back, it is gone from both screens; an operation of this
        # project, which may write the record, holds the report up.
        with (
            patch.object(self.service.jobs, "running", return_value=True),
            self.assertRaisesRegex(ValueError, "current operation to finish"),
        ):
            self.service.launch_check(self.identity, step="final", problem="")
        self.service.launch_check(self.identity, step="final", problem="")
        self.assertIsNone(self.service.state(self.identity)["launch"]["problem"])

    def test_guided_looks_at_the_files_its_release_puts_in_the_patch(self):
        # Guided's finished build's look stands for the files Guided's own
        # patch holds, not those of a runtime manifest.
        (self.game / "Game.exe").write_bytes(b"MZ")
        write_json(self.game / "guided.json", {"line": "Yes."})
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}
        self.projects.choose_method(self.identity, "guided")
        self.service.guided_patch = lambda _project_id, _source: ["guided.json"]
        drawn = {
            "outcome": "seen",
            "summary": "Game.exe showed a window.",
            "window": {"caption": "聖女", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
        }
        job = self.service.launch_check(
            self.identity, step="final", texts=["New Game"]
        )["operation"]
        plan = self.service.jobs.store.load(job["id"], self.identity)[1]
        self.assertEqual(plan["paths"], ["guided.json"])
        with patch("dazedtl.game_launch.look", self.sight(drawn)):
            execute(self.engine, self.profile, job, plan, lambda: False, lambda _: None)

        def final():
            return self.service.state(self.identity)["launch"]["steps"][-1]

        self.assertEqual(final()["status"], "A window drew")
        write_json(self.game / "source.json", {"line": "Only Assistant-led's."})
        self.assertEqual(final()["status"], "A window drew")
        write_json(self.game / "guided.json", {"line": "Changed."})
        self.assertEqual(final()["status"], "Not looked")

    def test_the_helper_runs_a_launch_check_for_its_step(self):
        (self.game / "Game.exe").write_bytes(b"MZ")
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}

        def helper(name="translation_launch_check", **params):
            def dispatch(_name, values):
                return self.service.launch_check(self.identity, **values)

            app = SimpleNamespace(
                closing=False, translation=SimpleNamespace(contacted=lambda _id: None)
            )
            answer = assistant_dispatch(app, dispatch)(name, params)
            check_response(name, answer)
            return answer

        for params, refused in (
            ({"step": "canary"}, "Name the text the game shows"),
            ({"step": "canary", "texts": ["はい。"]}, "is not translated"),
            ({"step": "other"}, "Choose the launch check's step"),
            ({"texts": ["Yes."]}, "Name the launch check's step"),
            ({"step": "canary", "looked": ["Yes."]}, "no picture of the canary"),
            ({"report": True, "step": "canary"}, "starts no check"),
            ({"again": True}, "Name the launch check's step"),
            ({"step": "canary", "looked": [], "again": True}, "starts no check"),
        ):
            with (
                self.subTest(params=params),
                self.assertRaisesRegex(ValueError, refused),
            ):
                helper(**params)
        seen = {
            "outcome": "seen",
            "summary": "Game.exe showed a window.",
            "window": {"caption": "Yes.", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
        }

        result = self.launched(seen, "canary", "Yes.", "New Game")
        self.assertEqual(
            (result["state"], result["unread"], result["window"]["caption"]),
            ("drew", ["Yes.", "New Game"], "Yes."),
        )
        looked = helper(step="canary", looked=[])["looked"]
        self.assertEqual(looked["status"], "Translation not shown")
        looked = helper(step="canary", looked=["New Game", "Continue"])["looked"]
        self.assertEqual((looked["state"], looked["unread"]), ("seen", ["Yes."]))
        report = helper(report=True)
        self.assertEqual(report["check"]["outcome"], "seen")
        self.assertEqual(
            [(row["step"], row["state"]) for row in report["launch"]["steps"]],
            [("canary", "seen"), ("final", "not-looked")],
        )
        # Asked again while its files are unchanged, the record answers and
        # nothing starts.
        jobs = len(self.service.jobs.store.list(self.identity))
        recorded = helper(step="canary")["record"]
        self.assertEqual(
            (recorded["state"], recorded["recorded"]["why"]), ("seen", "unchanged")
        )
        self.assertEqual(len(self.service.jobs.store.list(self.identity)), jobs)
        # The finished build is checked as packaging would leave it.
        with (
            patch.object(self.service.window_titles, "sync") as title,
            patch.object(self.service.game_update, "sync") as update,
        ):
            helper(step="final", texts=["Yes."])
        title.assert_called_once_with(self.identity)
        update.assert_called_once_with(self.identity)

    def working(self, identity, gives_way=False):
        """Puts the saved job at work, its worker stood in for; one that
        *gives_way* ends once it is asked to stop, as a look's does once the
        game it started is closed."""
        store = self.service.jobs.store
        job = store.record(identity)
        job.update(status="running")
        store.save(job)

        class Worker:
            code = None

            def poll(self):
                if self.code is None and gives_way and store.stopped(identity):
                    self.code = 0
                return self.code

        self.service.jobs.processes[identity] = Worker()
        return identity

    def looking(self, step="final"):
        """A launch check's look at work for the project, as the assistant's
        launch-check starts it."""
        (self.game / "Game.exe").write_bytes(b"MZ")
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}
        look = self.service.launch_check(self.identity, step=step, texts=["New Game"])[
            "operation"
        ]
        return self.working(look["id"], gives_way=True)

    def test_a_running_look_gives_way_to_every_action_that_needs_an_idle_project(self):
        # A look held the project as any operation does, so for as long as
        # it ran, half a minute or more, each of these was refused.
        from unittest.mock import MagicMock

        from dazedtl.images.native_translation import ImageNativeTranslation
        from dazedtl.translation import context_setup
        from dazedtl.translation.guided import Guided
        from dazedtl.translation.guided_context import GuidedContext
        from dazedtl.translation.text_fit import TextFit

        self.projects.choose_method(self.identity, "len")
        jobs, store = self.service.jobs, self.service.jobs.store
        backend = SimpleNamespace(
            running=lambda: False, operations=SimpleNamespace(running=lambda: False)
        )
        guided = SimpleNamespace(
            backend=backend, translation=self.service, projects=self.projects
        )
        images = SimpleNamespace(
            backend=backend,
            core=SimpleNamespace(translation=self.service, projects=self.projects),
        )
        queued = self.root / "fit.json"
        fit = SimpleNamespace(
            _path=lambda _id: queued,
            waiting=lambda _id: "",
            guided=SimpleNamespace(
                backend=SimpleNamespace(
                    running=lambda: False,
                    workflows=SimpleNamespace(folder=lambda _id: self.root),
                    operations=SimpleNamespace(start=lambda _plan: {"id": "fit"}),
                    guided_guard=lambda *_: None,
                ),
                translation=self.service,
            ),
        )

        def fitted():
            write_json(queued, {"version": 1, "areas": []})
            started = TextFit.advance(fit, self.identity, {"id": "native"}, ["a.json"])
            self.assertEqual(started, {"id": "fit"})

        context = MagicMock()
        context.guided.record.return_value = (
            None,
            {"id": "native", "revision": 1, "widths": {}},
        )
        context.guided.layout_failures = {}
        context.guided.path.side_effect = lambda _id, name: self.root / f"none-{name}"
        context.guided.backend.running.return_value = False
        context.guided.translation = self.service
        saved = context.guided.backend.workflows.apply_layout_settings

        def measured():
            with (
                patch.object(context_setup, "inspect", return_value={}),
                patch.object(context_setup, "optional_record", return_value=None),
                patch.object(
                    context_setup, "layout_update", return_value={"reportId": "r"}
                ),
            ):
                GuidedContext.context_status(context, self.identity)
            saved.assert_called_once()

        starts = {
            "a change of the project's inputs": lambda: self.service.idle(
                self.identity
            ),
            "the assistant's operation": lambda: self.service.operation(
                self.identity, "census", {}
            ),
            "the starting prompt": lambda: self.service.handoff(self.identity),
            "the assistant's report": lambda: self.service.idle(
                self.identity, "operation"
            ),
            "what the assistant read in a picture": lambda: self.service.launch_idle(
                self.identity
            ),
            "the assistant's problem report": lambda: self.service.launch_check(
                self.identity, step="final", problem="It closes."
            ),
            "a saved phased run": lambda: self.assertRaisesRegex(
                ValueError,
                "available saved phased run",
                self.service.legacy,
                self.identity,
                "resume",
            ),
            "GameUpdate's choice": lambda: self.service.game_update.act(
                self.identity, "keep"
            ),
            "a Guided action": lambda: Guided.idle(guided),
            "a Guided apply beside frozen workers": lambda: Guided.idle(
                guided, isolated_workers=True
            ),
            "an image translation": lambda: ImageNativeTranslation._idle(
                images, self.identity
            ),
            "a move of the game's folder": lambda: self.assertFalse(jobs.running()),
            # Work the user's own change queued, which a poll starts.
            "a queued fit": fitted,
            "a measured layout": measured,
        }
        for name, start in starts.items():
            with self.subTest(start=name):
                look = self.looking()
                # No screen shows the project busy, and watching stops nothing.
                self.assertFalse(self.service.state(self.identity)["active"])
                self.assertFalse(store.stopped(look))
                start()
                self.assertEqual(jobs.processes, {})
                kept = store.record(look)
                self.assertEqual(
                    (kept["status"], kept["result"]["stopped"]), ("stopped", "yielded")
                )
        # Work nobody asked for waits for a look instead: neither sync writes.
        look = self.looking()
        with (
            patch.object(self.engine, "game_update") as synced,
            patch("dazedtl.translation.window_title.refresh") as titled,
        ):
            self.service.game_update.sync(self.identity)
            self.service.window_titles.sync(self.identity)
        synced.assert_not_called()
        titled.assert_not_called()
        self.assertFalse(store.stopped(look))
        row = self.service.state(self.identity)["launch"]["steps"][-1]
        self.assertEqual(row["status"], "Not looked")
        self.assertIn("other work started in DazedTL", row["summary"])

    def test_a_look_asked_for_while_other_work_runs_starts_nothing_and_stops_none(self):
        jobs, store = self.service.jobs, self.service.jobs.store
        seen = {
            "outcome": "seen",
            "summary": "Game.exe showed a window.",
            "window": {"caption": "Game", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
        }
        self.launched(seen, "canary", "New Game")

        def assistant(**params):
            app = SimpleNamespace(
                closing=False, translation=SimpleNamespace(contacted=lambda _id: None)
            )
            return assistant_dispatch(
                app,
                lambda _name, values: self.service.launch_check(
                    self.identity, **values
                ),
            )("translation_launch_check", params)

        def refused(words, **params):
            count = len(store.list(self.identity))
            for ask in (assistant, partial(self.service.launch_check, self.identity)):
                with self.assertRaisesRegex(ValueError, words):
                    ask(**params)
            self.assertEqual(len(store.list(self.identity)), count)

        # One game, one look: a second ask does not start the look over.
        look = self.looking()
        refused("is looking at this game now", step="final")
        refused("is looking at this game now")
        self.assertFalse(store.stopped(look))
        jobs.processes.clear()
        # An operation changing the game, and a run at its provider, are
        # never stopped for a look, which says that it did not look.
        census = self.service.operation(self.identity, "census", {})
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        for held in (census["id"], run["id"]):
            with self.subTest(held=store.record(held)["kind"]):
                jobs.processes.clear()
                self.working(held)
                refused(
                    "did not look: other work is running",
                    step="final",
                    texts=["New Game"],
                )
                refused(
                    "did not look: other work is running", step="canary", again=True
                )
                self.assertFalse(store.stopped(held))
                self.assertEqual(store.record(held)["status"], "running")
        # While a run waits at its provider, a step's record still answers.
        self.assertEqual(
            assistant(step="canary")["record"]["recorded"]["why"], "unchanged"
        )
        # Another game's Guided run starts no look either.
        jobs.processes.clear()
        with patch.object(self.settings.adapter, "running", lambda: True):
            refused(
                "did not look: other work is running", step="final", texts=["New Game"]
            )

    def test_a_stopped_looks_operation_says_why_in_place_of_what_it_saw(self):
        (self.game / "Game.exe").write_bytes(b"MZ")
        self.engine.patch_files = lambda *_args, **_kwargs: {"files": ["source.json"]}
        self.projects.choose_method(self.identity, "len")
        store = self.service.jobs.store

        def stopped(why, **params):
            job = self.service.launch_check(self.identity, **params)["operation"]
            plan = store.load(job["id"], self.identity)[1]
            if why:
                store.stop(job["id"], self.identity, why)
            with (
                patch("dazedtl.game_launch.look", side_effect=InterruptedError),
                self.assertRaises(launch_gate.Stopped) as stop,
            ):
                execute(
                    self.engine, self.profile, job, plan, lambda: True, lambda _t: None
                )
            self.assertEqual(str(stop.exception), stop.exception.result["summary"])
            return stop.exception.result

        said = stopped("yielded", step="final", texts=["New Game"])
        self.assertEqual(
            (said["step"], said["status"], said["stopped"]),
            ("final", "Not looked", "yielded"),
        )
        self.assertIn("was closed first", said["summary"])
        row = self.service.state(self.identity)["launch"]["steps"][-1]
        self.assertEqual(
            (row["status"], row["summary"]), ("Not looked", said["summary"])
        )
        # A worker that stops with nobody asking lost its app.
        said = stopped(None)
        self.assertEqual((said.get("step"), said["stopped"]), (None, "closed"))

    def test_changed_inputs_cannot_approve_or_bless_old_results(self):
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        _job, frozen = self.service.jobs.store.load(run["id"])
        before = (
            (self.game / (WORK + "/progress.json")).read_bytes()
            if (self.game / (WORK + "/progress.json")).exists()
            else None
        )
        reports = len(self.engine.reports)
        # Settings that shape the requests make the shown cost stale;
        # restoring them makes it current. New rates alone price it again.
        rates = self.settings_data["connections"][0]["model_options"]["fixture-model"]

        def outdated():
            jobs = self.service.state(self.identity)["jobs"]
            return next(job for job in jobs if job["id"] == run["id"])[
                "settings_changed"
            ]

        rates["entriesPerRequest"] = 10
        self.assertTrue(outdated())
        with self.assertRaisesRegex(ValueError, "changed after this estimate"):
            self.service.start(self.identity, run["id"], run["approval_token"])
        rates["entriesPerRequest"] = 50
        self.assertFalse(outdated())
        # Catalog prices not looked up since a restart are unknown, which reads
        # as unchanged instead of failing every snapshot.
        rates["pricing"] = "automatic"
        self.assertFalse(outdated())
        # Another model outdates it even before its prices are looked up.
        connection = self.settings_data["connections"][0]
        connection["model"] = "other-model"
        self.assertTrue(outdated())
        connection["model"] = "fixture-model"
        rates["pricing"] = "custom"
        write_json(self.game / "source.json", {"line": "変更。"})
        with self.assertRaises(ValueError):
            self.service.start(self.identity, run["id"], run["approval_token"])
        self.assertFalse(
            self.service.jobs.store.authorized(
                self.service.jobs.store.load(run["id"])[0]
            )
        )
        # Its run still saves what it collects, but publishes no report.
        self.service.refresh_progress(self.identity, frozen)
        self.assertEqual(len(self.engine.reports), reports)
        if before is not None:
            self.assertEqual(
                (self.game / (WORK + "/progress.json")).read_bytes(), before
            )

    def test_openrouter_live_goes_ahead_while_batch_is_not_read_and_batch_waits(
        self,
    ):
        # With custom Live rates, a failed check leaves only whether the
        # model runs Batch unknown. A waiting Batch quote stands, and
        # approving it says why it waits instead of calling the settings
        # changed. Live waited for the check too, though only Batch needs
        # what it reads: it now freezes Batch as not read yet and goes ahead
        # at its Live price with no Batch figure, which the check prices once
        # it passes without outdating the Live one.
        from dazedtl.compatibility.openrouter_batch import BASE_URL
        from dazedtl.compatibility.translation import TranslationEngine

        # The one rule a run's worker and every view read a route by.
        self.engine.batch_supported = TranslationEngine.batch_supported

        def mode(value):
            selected = self.project.read()
            self.service.save(
                self.identity,
                selected["revision"],
                {**selected["options"], "mode": value},
            )

        def view(identity):
            jobs = self.service.state(self.identity)["jobs"]
            return next(job for job in jobs if job["id"] == identity)

        def configured(identity):
            return self.service.jobs.store.load(identity)[1]["configuration"]

        mode("batch")
        row = {
            "input": 1,
            "output": 2,
            "cache_read": None,
            "cache_write": None,
            "text": True,
            "json": True,
            "context": 32000,
            "max_output": 4096,
        }
        connection = self.settings_data["connections"][0]
        connection.update(
            provider="openrouter",
            endpoint=BASE_URL,
            check={"status": "verified", "checkedAt": "2026-10-05T12:00:00+00:00"},
            catalog={"fixture-model": row, "fixture-model:batch": row},
            batch_endpoints={
                "model": "fixture-model",
                "host": "",
                "providers": ["supported"],
                "rates": {
                    "input": 0.5,
                    "output": 1,
                    "cache_read": None,
                    "cache_write": None,
                },
            },
        )
        batch = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(configured(batch["id"])["openrouterBatch"]["input"], 0.5)
        verified = connection["check"]
        connection["check"] = {**verified, "status": "failed"}
        shown = view(batch["id"])
        self.assertFalse(shown["settings_changed"])
        self.assertEqual(shown["quote"], batch["quote"])
        self.assertEqual(shown["approval_token"], batch["approval_token"])
        with self.assertRaisesRegex(ValueError, "check failed"):
            self.service.start(self.identity, batch["id"], batch["approval_token"])
        # Estimate again and a new Batch estimate wait too.
        with self.assertRaisesRegex(ValueError, "check failed"):
            self.service.reestimate(self.identity, batch["id"])
        with self.assertRaisesRegex(ValueError, "check failed"):
            self.service.compile(self.identity, self.plan_path)

        # A Live quote made while the check passed is priced again at its
        # Live price with Batch not read yet, so Estimate again finds it
        # current and approving the price shown starts it.
        connection["check"] = verified
        mode("live")
        live = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(live["quote"]["batch_cost"], batch["quote"]["cost"])
        connection["check"] = {**verified, "status": "failed"}
        shown = view(live["id"])
        self.assertFalse(shown["settings_changed"])
        self.assertEqual(shown["quote"]["cost"], live["quote"]["cost"])
        self.assertIsNone(shown["quote"]["batch_cost"])
        self.assertEqual(
            self.service.reestimate(self.identity, live["id"])["id"], live["id"]
        )
        with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
            self.service.start(self.identity, live["id"], shown["approval_token"])
        self.assertEqual(frozen_batch(configured(live["id"])), (None, True))
        self.cancel_unsent()

        # A new Live quote freezes Batch as not read yet, as it does for a
        # model whose Batch endpoints weren't read, and the check prices its
        # Batch figure once it passes, its Live one current.
        unread = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(frozen_batch(configured(unread["id"])), (None, True))
        self.assertEqual(unread["quote"]["cost"], live["quote"]["cost"])
        self.assertIsNone(unread["quote"]["batch_cost"])
        connection["check"] = verified
        priced = view(unread["id"])
        self.assertFalse(priced["settings_changed"])
        self.assertEqual(priced["quote"]["cost"], live["quote"]["cost"])
        self.assertEqual(priced["quote"]["batch_cost"], batch["quote"]["cost"])
        connection["batch_endpoints"] = {**connection["batch_endpoints"], "host": "x"}
        endpoints = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(frozen_batch(configured(endpoints["id"])), (None, True))
        mode("batch")
        with self.assertRaisesRegex(ValueError, "Save preferences"):
            self.service.compile(self.identity, self.plan_path)

    def test_a_model_switch_prices_a_waiting_estimate_again(self):
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        # The provider's Batch discount prices it, so the run freezes none.
        _job, frozen = self.service.jobs.store.load(run["id"])
        self.assertNotIn("batch_factor", frozen["configuration"]["rates"])
        connection = self.settings_data["connections"][0]
        options = connection["model_options"]
        options["half-price"] = {**options["fixture-model"], "inputRate": 0.5}
        options["half-price"]["outputRate"] = 1
        options["gpt-5.6-terra"] = options["half-price"]

        def view():
            jobs = self.service.state(self.identity)["jobs"]
            return next(job for job in jobs if job["id"] == run["id"])

        # Its requests carry the same text, so the switch only prices them.
        connection["model"] = "half-price"
        repriced = view()
        self.assertFalse(repriced["settings_changed"])
        self.assertEqual(repriced["quote"]["model"], "half-price")
        self.assertEqual(
            repriced["quote"]["input_tokens"], run["quote"]["input_tokens"]
        )
        self.assertAlmostEqual(repriced["quote"]["cost"], run["quote"]["cost"] / 2)
        # GPT-5.6 sends its instructions in separately cached blocks, so its
        # token counts differ.
        connection["model"] = "gpt-5.6-terra"
        self.assertTrue(view()["settings_changed"])
        # Approval binds to the price shown: the quote's own token no longer
        # approves it, and the shown price's token freezes the run with it.
        connection["model"] = "half-price"
        with self.assertRaisesRegex(ValueError, "changed after this estimate"):
            self.service.start(self.identity, run["id"], run["approval_token"])
        token = view()["approval_token"]
        connection["model"] = "fixture-model"
        with self.assertRaisesRegex(ValueError, "price changed"):
            self.service.start(self.identity, run["id"], token)
        connection["model"] = "half-price"
        with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
            self.service.start(self.identity, run["id"], token)
        job, plan = self.service.jobs.store.load(run["id"])
        self.assertTrue(self.service.jobs.store.authorized(job))
        self.assertEqual(job["quote"], repriced["quote"])
        self.assertEqual(
            {row["params"]["model"] for row in plan["requests"]}, {"half-price"}
        )
        self.cancel_unsent()
        # Redoing an estimate GPT-5.6 can't price repeats its preparation.
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        connection["model"] = "gpt-5.6-terra"
        again = self.prepared(self.service.reestimate(self.identity, run["id"]))
        self.assertEqual(again["quote"]["model"], "gpt-5.6-terra")

    def test_a_pricing_fix_prices_a_waiting_estimate_again_or_outdates_it(self):
        # A pricing fix left a waiting quote at the price rules of the
        # release that made it, which the user then approved.
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        store = self.service.jobs.store
        self.assertEqual(run["quote"]["provider"], "custom")
        self.assertIn("cacheable_tokens", run["quote"])

        def view(identity):
            jobs = self.service.state(self.identity)["jobs"]
            return next(job for job in jobs if job["id"] == identity)

        def older(identity, **prices):
            # Saved before quotes named their price rules, at an older price.
            job, _plan = store.load(identity)
            job["quote"] = {
                **{
                    key: item
                    for key, item in job["quote"].items()
                    if key != "price_rules"
                },
                **prices,
            }
            store.save(job)

        # Under today's rules it stands as saved.
        self.assertEqual(view(run["id"])["quote"], run["quote"])
        # A change to how a quote counts its output outdates it instead, as
        # its counts can't follow; the quote's own token no longer approves.
        self.assertEqual(run["quote"]["output_rules"], 1)
        with patch.object(estimate_prices, "OUTPUT_RULES_VERSION", 2):
            recounted = view(run["id"])
            self.assertTrue(recounted["pricing_changed"])
            self.assertFalse(recounted["settings_changed"])
            with self.assertRaisesRegex(ValueError, "price changed"):
                self.service.start(self.identity, run["id"], run["approval_token"])
        older(run["id"], cost=9.0, batch_cost=9.0, live_cost=18.0)
        # Its OpenAI Batch counts are priced again under today's rules.
        shown = view(run["id"])
        self.assertFalse(shown["settings_changed"] or shown["pricing_changed"])
        self.assertEqual(shown["quote"], run["quote"])

        # The shown price's token follows only its own route's rules: a fix
        # to Claude's keeps it, one to OpenAI's Batch changes it.
        def fix(route):
            # A pricing fix to ``route``'s rules, as provider_costs records it.
            version = provider_costs.PRICE_RULES_VERSION + 1
            return patch.multiple(
                provider_costs,
                ROUTE_PRICE_RULES={**provider_costs.ROUTE_PRICE_RULES, route: version},
                PRICE_RULES_VERSION=version,
            )

        with fix("anthropic"):
            self.assertEqual(view(run["id"])["approval_token"], shown["approval_token"])
        with fix("openai"):
            raised = view(run["id"])
            self.assertNotEqual(raised["approval_token"], shown["approval_token"])
            with self.assertRaisesRegex(ValueError, "price changed"):
                self.service.start(self.identity, run["id"], shown["approval_token"])
        # The quote's own token approved the older price; only the shown
        # price's token approves, and freezes the run at it.
        with self.assertRaisesRegex(ValueError, "price changed"):
            self.service.start(self.identity, run["id"], run["approval_token"])
        with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
            self.service.start(self.identity, run["id"], shown["approval_token"])
        job, _plan = store.load(run["id"])
        self.assertTrue(store.authorized(job))
        self.assertEqual(job["quote"], shown["quote"])
        self.cancel_unsent()
        # Claude counts with each model's own tokenizer and keeps no counts
        # of its cached instructions, so its quote reads outdated instead.
        self.settings_data["connections"][0]["protocol"] = "anthropic"
        self.engine.batch_supported = lambda _configuration: "anthropic"
        self.engine.claude_input_tokens = lambda *_args: None
        self.engine.claude_cache = lambda *_args: None
        claude = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertFalse(view(claude["id"])["pricing_changed"])
        older(claude["id"], cost=9.0)
        outdated = view(claude["id"])
        self.assertTrue(outdated["pricing_changed"])
        self.assertFalse(outdated["settings_changed"])
        self.assertEqual(outdated["quote"]["cost"], 9.0)
        for token in (claude["approval_token"], outdated["approval_token"]):
            with self.assertRaisesRegex(ValueError, "price changed"):
                self.service.start(self.identity, claude["id"], token)
        self.assertFalse(store.authorized(store.load(claude["id"])[0]))
        # A fix to another route's rules leaves it standing: versions 3 and 4
        # changed OpenAI's Batch prices, Claude's last changed at 2.
        for rules in (2, 3):
            older(claude["id"], cost=9.0, price_rules=rules)
            kept = view(claude["id"])
            self.assertFalse(kept["settings_changed"] or kept["pricing_changed"])
            self.assertEqual(kept["quote"]["cost"], 9.0)
            self.assertEqual(kept["approval_token"], claude["approval_token"])
        # Under today's rules on every route, it still reads changed once
        # its settings send it on another route than the one that priced
        # it, which can't price its counts; one saved before quotes recorded
        # their route reads its settings' route.
        self.assertEqual(claude["quote"]["route"], "anthropic")
        older(claude["id"], cost=9.0, price_rules=provider_costs.PRICE_RULES_VERSION)
        with patch.object(self.engine, "batch_supported", return_value="openai"):
            self.assertTrue(view(claude["id"])["pricing_changed"])
            with self.assertRaisesRegex(ValueError, "price changed"):
                self.service.start(
                    self.identity, claude["id"], claude["approval_token"]
                )
            job, _plan = store.load(claude["id"])
            del job["quote"]["route"]
            store.save(job)
            self.assertFalse(view(claude["id"])["pricing_changed"])
        with self.assertRaisesRegex(ValueError, "Provider execution is disabled"):
            self.service.start(self.identity, claude["id"], claude["approval_token"])

    def test_a_waiting_gpt_4_1_batch_quote_drops_cache_reads_its_batch_never_gets(
        self,
    ):
        # A GPT-4.1 Batch quote offered a lower price reusing cached
        # instructions, though OpenAI's Batch caches nothing on GPT-4.1; one
        # saved before the fix showed that price until estimated again.
        connection = self.settings_data["connections"][0]
        options = connection["model_options"]
        options["gpt-4.1"] = {**options["fixture-model"], "inputRate": 2}
        options["gpt-4.1"]["outputRate"] = 8
        connection["model"] = "gpt-4.1"
        self.engine.openai_cache = lambda _requests: {
            "cache_read_tokens": 10**9,
            "cacheable_tokens": 10**9,
        }
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        store = self.service.jobs.store
        self.assertNotIn("batch_cost_reused", run["quote"])
        self.assertEqual(run["quote"]["cost"], run["quote"]["batch_cost"])
        # As a release before the fix priced it, under version 2's rules, or
        # under version 3's, which version 4 changed on OpenAI's route again.
        for rules in (2, 3):
            job, _plan = store.load(run["id"])
            job["quote"] = {
                **run["quote"],
                "price_rules": rules,
                "batch_cost_reused": run["quote"]["cost"] / 4,
            }
            store.save(job)
            shown = next(
                job
                for job in self.service.state(self.identity)["jobs"]
                if job["id"] == run["id"]
            )
            self.assertFalse(shown["settings_changed"] or shown["pricing_changed"])
            self.assertEqual(shown["quote"], run["quote"])

    def test_deepseek_spend_is_priced_by_when_each_request_arrived(self):
        # DeepSeek bills half outside its weekday peak hours, but Progress
        # Spent and Requests Recorded usage priced every request at peak.
        from datetime import UTC, datetime

        from dazedtl.translation.runner import Runner

        rows = []
        for identity in ("peak", "off-peak", "older"):
            row = logical_request(
                {"id": identity, "sources": {identity: "はい。"}},
                {"speakers": {identity: None}},
            )
            row["params"] = {"model": "deepseek-flash", "messages": []}
            rows.append(row)
        store = self.service.jobs.store
        job = store.create(
            self.identity,
            {
                "version": 1,
                "kind": "translation",
                "source": str(self.game),
                "complete": True,
                "requests": rows,
                "configuration": {
                    "mode": "live",
                    "model": "deepseek-flash",
                    "provider": "deepseek",
                    "endpoint": "https://api.deepseek.com",
                    # Approved before runs stopped freezing a Batch discount.
                    "rates": {"input": 0.30, "output": 1.20, "batch_factor": 0.5},
                },
                "batch_limits": [50, 100000],
            },
            {"cost": 1},
        )
        store.authorize(job)
        # Monday 26 October 2026: peak hours end at 10:00 UTC.
        ten = datetime(2026, 10, 26, 10, tzinfo=UTC).timestamp()
        sent = iter(zip(("peak", "off-peak", "older"), (ten - 1, ten, ten)))

        class Provider:
            def live(self, _params):
                line, created = next(sent)
                return {
                    "text": json.dumps({line: "Yes."}),
                    "prompt_tokens": 1_000_000,
                    "completion_tokens": 1_000_000,
                    "created": created,
                }

        Runner(store, job["id"], Provider(), lambda: None).step()
        current, _plan = store.load(job["id"])
        self.assertEqual(current["status"], "complete")
        # A row saved before rows held a time keeps the peak price.
        del current["request_usage"]["older"]["received_at"]
        store.save(current)
        self.engine.batch_supported = lambda _configuration: None
        record = store.record(job["id"])
        view = self.service.job_views([record], "live", self.game)[0]
        self.assertAlmostEqual(view["usage_cost"], 1.50 + 0.75 + 1.50)

    def test_reports_count_images_from_the_image_manager(self):
        # The assistant's reports must carry the Image Manager's records, or
        # translation never completes and packaging stays blocked.
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "include_images": True},
        )
        records = {"complete": False, "units": []}
        self.service.image_units = lambda _identity: records
        path = WORK + "/work/report.json"
        write_json(
            self.game / path, {"phase": "translation", "images": "my-images.json"}
        )
        self.service.progress(self.identity, path)
        self.assertEqual(self.engine.reports[-1]["images"], IMAGE_UNITS)
        self.assertEqual(read_json(self.game / IMAGE_UNITS), records)
        # Applying images republishes the last report with the new counts.
        records = {"complete": True, "units": []}
        self.service.sync_media(self.identity)
        self.assertEqual(read_json(self.game / IMAGE_UNITS), records)
        self.assertEqual(self.engine.reports[-1]["phase"], "translation")

    def test_movie_subtitles_reopen_the_images_phase_and_hold_the_patch(self):
        # Catches turning Movie subtitles on after the job ended leaving its
        # movies undone, as orchestrate read the images phase and the patch
        # done, the report missing the movie steps' counts, and a patch
        # packaged before the movies are in.
        def reopened():
            record = read_json(phases._path(self.profile, self.identity))["phases"]
            return {
                name for name in ("images", "patch") if record[name].get("reopened")
            }

        for phase in ("images", "patch"):
            phases.take(
                self.profile,
                self.identity,
                phase,
                {**self.project.read()["options"], "include_images": True},
                worker=phase,
            )
            phases.finish(
                self.profile,
                self.identity,
                phase,
                self.project.read()["options"],
                worker=phase,
            )
        selected = self.project.read()
        self.assertFalse(selected["options"]["include_movies"])
        saved = self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "include_images": False},
        )
        self.assertEqual(reopened(), set())
        records = {"complete": False, "units": []}
        self.service.movie_units = lambda _identity: records
        # A worker at work on a later phase never made this change, so the
        # images phase reopens all the same.
        phases.take(
            self.profile, self.identity, "injection", saved["options"], worker="w"
        )
        saved = self.service.save(
            self.identity,
            saved["revision"],
            {**saved["options"], "include_movies": True},
        )
        self.assertEqual(reopened(), {"images", "patch"})
        phases.finish(
            self.profile, self.identity, "injection", saved["options"], worker="w"
        )
        facts = phases.Facts(
            saved["options"],
            {"images": "pending"},
            {"state": "done", "mode": "agent", "run": "r"},
            lambda: {"step": "done"},
        )
        record = read_json(phases._path(self.profile, self.identity))
        self.assertFalse(phases._done(record, "images", facts))
        path = WORK + "/work/report.json"
        write_json(self.game / path, {"phase": "translation"})
        self.service.progress(self.identity, path)
        self.assertEqual(self.engine.reports[-1]["movies"], MOVIE_UNITS)
        self.assertEqual(read_json(self.game / MOVIE_UNITS), records)
        # The patch waits for the movies, which the report counts unknown.
        manifest = WORK + "/work/patch-files.json"
        write_json(
            lifecycle_path(self.profile, self.identity),
            {**lifecycle(self.profile, self.identity), "runtime_manifest": manifest},
        )
        metric = {"total": 1, "translated": 1, "reviewed": 0}
        self.engine.progress = lambda *_args, **_kwargs: {
            "phases": {"qa": "complete"},
            "metrics": {"text": metric, "images": {**metric, "total": None}},
        }
        self.engine.setup_mismatch = lambda *_args: None
        reasons = [refusal.reason for refusal in self.service.unfinished(self.identity)]
        self.assertIn(
            "Your assistant finishes translating the game's text and subtitling its movies first.",
            reasons,
        )

    def test_a_refused_report_changes_nothing_and_never_blocks_the_patch(self):
        # The assistant sent the app's copy of its last report, kept in the
        # game, marking every phase done while still naming the patch. The
        # refusal still saved QA's evidence anew, so Progress warned, and left
        # the copy refused, so every republish, as Release's, refused it too.
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "include_images": True},
        )
        self.service.image_units = lambda _identity: {"complete": True, "units": []}
        manifest = WORK + "/work/patch-files.json"
        write_json(self.game / manifest, ["source.json"])
        write_json(self.game / "source.json", {"line": "Yes."})
        write_json(
            lifecycle_path(self.profile, self.identity),
            {**lifecycle(self.profile, self.identity), "runtime_manifest": manifest},
        )
        self.engine.runtime_paths = lambda _manifest: ["source.json"]
        path = progress_report.LEGACY
        done = dict.fromkeys(
            ("preparation", "extraction", "translation", "images", "injection", "qa"),
            "complete",
        )
        active = {"phase": "patch", "phases": {**done, "patch": "active"}}
        write_json(self.game / path, active)
        self.service.progress(self.identity, path)
        published = (len(self.engine.reports), list(self.engine.checkpoints))
        evidence = (self.game / delivery.RELATIVE).stat().st_mtime_ns
        write_json(
            self.game / path,
            {"phase": "patch", "phases": {**done, "patch": "complete"}},
        )
        with self.assertRaisesRegex(ValueError, "must be active or blocked"):
            self.service.progress(self.identity, path)
        self.assertEqual((len(self.engine.reports), self.engine.checkpoints), published)
        self.assertEqual((self.game / delivery.RELATIVE).stat().st_mtime_ns, evidence)
        self.service.sync_media(self.identity)
        self.assertEqual(self.engine.reports[-1]["phases"]["patch"], "active")
        # An earlier app's copy in the game is read once, kept if it passes.
        kept = progress_report.kept(self.profile, self.identity)
        kept.unlink()
        count = len(self.engine.reports)
        self.service.sync_media(self.identity)
        write_json(self.game / path, active)
        self.service.sync_media(self.identity)
        self.assertEqual(len(self.engine.reports), count)
        kept.unlink()
        self.service.sync_media(self.identity)
        self.assertEqual(self.engine.reports[-1]["phases"]["patch"], "active")

    def test_the_users_patch_builds_without_the_checks_its_review_listed(self):
        # The user's patch waited for the assistant's QA, however long it
        # took; it builds with what the review listed unfinished, while the
        # assistant's own package keeps every check.
        qa = PackageRefusal(
            "Complete and record current QA evidence before packaging the translation.",
            "The patch waits for your assistant's QA.",
        )

        def reviewed(unfinished):
            path = release_plan_path(self.profile, self.identity, "patch")
            payload = {
                "version": 1,
                "project_id": self.identity,
                "kind": "patch",
                "unfinished": unfinished,
            }
            write_json(path, payload)
            return {
                "plan": path.relative_to(self.profile).as_posix(),
                "sha256": digest(payload),
            }

        with (
            patch.object(self.service, "unfinished", return_value=[qa]),
            patch.object(
                self.service.game_update, "sync", side_effect=RuntimeError("built")
            ),
        ):
            with self.assertRaisesRegex(ValueError, "^Complete and record"):
                self.service.operation(self.identity, "package", {})
            with self.assertRaisesRegex(ValueError, "changed since the review"):
                self.service.user_operation(self.identity, "package", reviewed([]))
            with self.assertRaisesRegex(RuntimeError, "built"):
                self.service.user_operation(
                    self.identity, "package", reviewed([qa.reason])
                )

    def test_a_runtime_hooks_patch_packages_whatever_its_self_test_found(self):
        # Labyrinth City Asylum's game filled its quest reward line with
        # string.Format; its plugin held the line as a whole-string key, so
        # the dialogue box showed Japanese while a lookup of the unfilled
        # line read as covered.
        reward = "クエストクリア！\r\n報酬{0}ゴールドをもらった。"
        part = WORK + "/work/translation-units/part-0001.json"
        write_json(
            self.game / EXPORT, {"complete": True, "parts": [part], "version": 3}
        )
        write_json(
            self.game / part,
            {
                "units": [
                    {
                        "id": "row",
                        "source_id": "level97/reward",
                        "source": reward,
                        "speaker": None,
                        "translation": "Quest clear!\nReceived {0} gold.",
                    }
                ]
            },
        )
        plugin = "BepInEx/plugins/AsylumEnglish/"
        store = self.game / plugin / "translation.json"
        runtime = [plugin + "AsylumEnglish.dll", plugin + "translation.json"]
        (self.game / runtime[0]).parent.mkdir(parents=True)
        (self.game / runtime[0]).write_bytes(b"MZ")
        english = "Quest clear!\nReceived {0} gold."
        write_json(store, {"exact": {reward: english}, "patterns": {}})
        manifest = WORK + "/work/patch-files.json"
        write_json(self.game / manifest, runtime)
        write_json(
            lifecycle_path(self.profile, self.identity),
            {**lifecycle(self.profile, self.identity), "runtime_manifest": manifest},
        )
        paths = list(runtime)
        self.engine.runtime_paths = lambda _manifest: paths
        self.engine.setup_mismatch = lambda *_args: None
        self.engine.progress = lambda *_args, **_kwargs: {
            "phases": {"qa": "complete"},
            "metrics": {"text": {"total": 1, "translated": 1}},
        }
        delivery.record(self.game, manifest, runtime)
        self.enterContext(patch.object(self.service, "require_inventory"))
        built = self.enterContext(
            patch.object(
                self.service.game_update, "sync", side_effect=RuntimeError("built")
            )
        )

        def found():
            """What the probes are at; packaging goes ahead and Release's
            review lists nothing, whatever that is (the user: "we should not
            block the user just because it is not checked")."""
            built.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "built"):
                self.service.operation(self.identity, "package", {})
            built.assert_called_once()
            self.assertEqual(self.service.unfinished_reasons(self.identity), [])
            state = self.service.state(self.identity)
            fact = state["probes"]
            if fact:
                self.assertEqual(set(fact), set(HookProbeStatus.__annotations__))
            kept = hook_probes.packaged(self.profile, self.identity, self.game, paths)
            self.assertEqual(kept and kept["state"], fact and fact["state"])
            return fact and fact["state"]

        def self_test(at):
            # The plugin's self-test, as the template's: each probe through
            # the store, a whole-string key or a {n} pattern, and the answer
            # written after the plugin's files changed.
            listed = (self.game / hook_probes.PROBES).read_bytes()
            keys = read_json(store)
            lines = [json.dumps({"probes": digest(listed)})]
            for line in listed.decode("utf-8").splitlines():
                probe = json.loads(line)
                shown = keys["exact"].get(probe["text"])
                for key, english in keys["patterns"].items():
                    pattern = re.escape(key).replace(r"\{0\}", "(.*?)")
                    match = re.fullmatch(pattern, probe["text"].replace("\r", ""))
                    shown = english.replace("{0}", match[1]) if match else shown
                answer = {"id": probe["id"]}
                lines.append(
                    json.dumps({**answer, "shown": shown} if shown else answer)
                )
            results = self.game / hook_probes.RESULTS
            results.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.utime(results, ns=(at, at))

        # Guided writes the game's own files, so nothing is looked up.
        self.assertIsNone(self.service.state(self.identity)["probes"])
        self.projects.choose_method(self.identity, "len")
        # A project translated before there were probes says nothing of them.
        self.assertIsNone(found())
        hook_probes.expected_from_now(self.profile, self.identity)
        self.assertEqual(found(), "not-run")
        written = self.service.hook_probes(self.identity)
        probe = json.loads((self.game / hook_probes.PROBES).read_text(encoding="utf-8"))
        self.assertEqual(
            (written["lines"], probe["unit"], probe["text"]),
            (1, "level97/reward", "クエストクリア！\r\n報酬101ゴールドをもらった。"),
        )
        with self.assertRaisesRegex(ValueError, "No self-test answers yet"):
            self.service.hook_probes(self.identity, check=True)
        self.assertEqual(found(), "unjudged")
        self.assertEqual(
            self.service.state(self.identity)["probes"]["reason"],
            "The game has not answered yet.",
        )
        # The whole-string key misses the filled line.
        later = (self.game / runtime[1]).stat().st_mtime_ns + 1
        self_test(later)
        checked = self.service.hook_probes(self.identity, check=True)
        self.assertEqual(
            (checked["unclean"], checked["problems"][0]["problem"]),
            (1, "the game finds no English for it"),
        )
        self.assertIn("report plainly any line you could not fix", checked["next"])
        self.assertEqual(found(), "unclean")
        fact = self.service.state(self.identity)["probes"]
        self.assertEqual(
            (fact["status"], fact["problems"]),
            (
                "1 of 1 line not translated cleanly, such as “クエストクリア！ 報酬{0}ゴールドをもらった。”",
                checked["problems"],
            ),
        )
        # A check that can't judge the answers leaves what stands.
        answers = self.game / hook_probes.RESULTS
        read = answers.read_bytes()
        answers.write_bytes(b"{")
        with self.assertRaisesRegex(ValueError, "can't be read"):
            self.service.hook_probes(self.identity, check=True)
        self.assertEqual(found(), "unclean")
        answers.write_bytes(read)
        # Stored as a pattern, its English holds the amount: the old answers
        # are out of date, and new ones from before the store changed refuse.
        # Its English keeps the ＜＞ the game draws around telepathy, which
        # passes only while the check is told the game keeps them.
        english = "＜Quest clear!＞\nReceived {0} gold."
        write_json(
            store, {"exact": {}, "patterns": {reward.replace("\r", ""): english}}
        )
        delivery.record(self.game, manifest, runtime)
        self.assertEqual(found(), "outdated")
        with self.assertRaisesRegex(ValueError, "changed after the self-test ran"):
            self.service.hook_probes(self.identity, check=True)
        self.assertEqual(found(), "unjudged")
        self_test((self.game / runtime[1]).stat().st_mtime_ns + 1)
        self.assertEqual(
            self.service.hook_probes(self.identity, check=True)["problems"][0][
                "problem"
            ],
            "its English still shows ＜＞",
        )
        with self.assertRaisesRegex(ValueError, "never kana, kanji"):
            self.service.hook_probes(self.identity, check=True, keep="＜＞ア")
        kept = self.service.hook_probes(self.identity, check=True, keep="＜＞＜")
        self.assertEqual((kept["kept"], kept["unclean"]), ("＜＞", 0))
        self.assertEqual(found(), "clean")
        fact = self.service.state(self.identity)["probes"]
        self.assertEqual(
            (fact["status"], fact["kept"], fact["problems"]),
            ("The one line translated cleanly", "＜＞", []),
        )
        # Judged again without them, the line is not clean again.
        self.service.hook_probes(self.identity, check=True)
        self.assertEqual(found(), "unclean")
        self.service.hook_probes(self.identity, check=True, keep="＜＞")
        # A new export is another probe list, and answers that leave its new
        # line out refuse that line.
        rows = read_json(self.game / part)
        rows["units"].append(
            {
                **rows["units"][0],
                "id": "dots",
                "source_id": "level3/dots",
                "source": "……。",
            }
        )
        write_json(self.game / part, rows)
        self.assertEqual(found(), "outdated")
        with self.assertRaisesRegex(ValueError, "written for an earlier export"):
            self.service.hook_probes(self.identity, check=True)
        self.service.hook_probes(self.identity)
        with self.assertRaisesRegex(ValueError, "answered an earlier probe list"):
            self.service.hook_probes(self.identity, check=True)
        listed = (self.game / hook_probes.PROBES).read_bytes()
        answered = (self.game / hook_probes.RESULTS).read_text(encoding="utf-8")
        (self.game / hook_probes.RESULTS).write_text(
            json.dumps({"probes": digest(listed)}) + answered[answered.index("\n") :],
            encoding="utf-8",
        )
        os.utime(self.game / hook_probes.RESULTS, ns=(later * 2, later * 2))
        self.assertEqual(
            self.service.hook_probes(self.identity, check=True, keep="＜＞")[
                "problems"
            ],
            [
                {
                    "unit": "level3/dots",
                    "source": "……。",
                    "problem": "the self-test gave no answer for it",
                }
            ],
        )

        self.assertEqual(found(), "unclean")
        # The record of another DazedTL or of no check is no result.
        record = self.profile / "translation/projects" / self.identity
        record /= hook_probes.EVIDENCE
        receipt = read_json(record)
        write_json(record, {**receipt, "unclean": 0, "problems": []})
        self.assertEqual(found(), "unjudged")
        write_json(record, receipt)
        self.assertEqual(found(), "unclean")

        # A manifest the engine refuses fails nothing here: packaging, which
        # reads it, says what is wrong with it.
        def rejected(_manifest):
            raise GitWorkflowError("The manifest names a path outside the game.")

        self.engine.runtime_paths = rejected
        write_json(self.game / manifest, [*runtime, "source.json"])
        self.assertIsNone(self.service.state(self.identity)["probes"])
        self.service.unfinished(self.identity)
        # A patch without a BepInEx plugin looks nothing up at run time.
        self.engine.runtime_paths = lambda _manifest: paths
        paths[:] = ["source.json"]
        with self.assertRaisesRegex(ValueError, "carries no BepInEx plugin"):
            self.service.hook_probes(self.identity)
        write_json(self.game / manifest, ["source.json"])
        delivery.record(self.game, manifest, ["source.json"])
        self.assertIsNone(found())

    def test_the_images_steps_go_on_beside_an_api_run_and_no_wait_asks_to_stop_it(
        self,
    ):
        """Catches the images worker orchestrate starts beside an API Batch
        refused for the run's whole wait, told to pause it, and then trying
        to stop the paid run (the user's Alvatia run, 2026-12-02)."""
        from dazedtl.images.service import ImageService

        self.projects.choose_method(self.identity, "len")
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "batch"},
        )
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.working(run["id"])
        images = SimpleNamespace(jobs={}, translation=self.service, mutating=set())
        stop = re.compile(r"(?i)\b(pause|stop|cancel)")
        # The images change none of the run's inputs.
        ImageService._idle(images, self.identity)
        # What changes them waits for the run, and says so.
        with self.assertRaisesRegex(ValueError, "translation run") as waits:
            self.service.idle(self.identity)
        self.assertNotRegex(str(waits.exception), stop)
        # Nor does another game's Guided run hold them, as in Guided, whose
        # Images task goes on beside its own Batch.
        adapter = self.settings.adapter
        with patch.object(adapter, "running", lambda: True):
            ImageService._idle(images, self.identity)
            with self.assertRaises(ValueError) as waits:
                self.service.idle(self.identity)
            self.assertNotRegex(str(waits.exception), stop)
        # An operation, which writes the game, still holds them.
        self.service.jobs.processes.clear()
        operation = self.service.operation(self.identity, "census", {})
        self.working(operation["id"])
        with self.assertRaisesRegex(ValueError, "operation") as waits:
            ImageService._idle(images, self.identity)
        self.assertNotRegex(str(waits.exception), stop)
        self.service.jobs.processes.clear()
        with (
            patch.object(adapter.operations, "running", lambda: True),
            self.assertRaises(ValueError) as waits,
        ):
            ImageService._idle(images, self.identity)
        self.assertNotRegex(str(waits.exception), stop)

    def test_an_api_run_answers_its_approval_and_keeps_later_questions(self):
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        # Only the app's button approves, and only an estimate still waiting:
        # not one the user discarded, which sent nothing in any mode, nor one
        # a newer estimate replaced, nor any through the assistant's helper.
        discarded = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(
            self.service.stop(self.identity, discarded["id"], True)["status"],
            "canceled",
        )
        stale = self.prepared(self.service.compile(self.identity, self.plan_path))
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertEqual(
            self.service.run(self.identity, stale["id"])["message"], REPLACED
        )
        job, plan = self.service.jobs.store.load(run["id"])
        path = WORK + "/work/report.json"

        def report(blocker, next_action):
            write_json(
                self.game / path,
                {
                    "phase": "translation",
                    "phases": {"translation": "blocked"},
                    "blocker": blocker,
                    "next_action": next_action,
                },
            )
            self.service.progress(self.identity, path)

        waiting = f"Run {run['id'][:8]} (Live, about $0.01) waits for approval."
        approve = f"Approve run {run['id'][:8]} on DazedTL's Progress tab."
        report(waiting, approve)
        # Until the user approves it, a report naming the run stays blocked.
        self.assertEqual(self.engine.reports[-1]["blocker"], waiting)
        helper = assistant_dispatch(
            SimpleNamespace(closing=False, translation=self.service),
            lambda _name, params: self.service.start(**params),
        )
        with patch.object(self.service.jobs, "start"):
            for item in (discarded, stale):
                with self.assertRaisesRegex(ValueError, "no longer be approved"):
                    self.service.start(
                        self.identity, item["id"], item["approval_token"]
                    )
            with self.assertRaisesRegex(ValueError, "Only the user approves"):
                helper(
                    "translation_start",
                    {
                        "project_id": self.identity,
                        "run_id": run["id"],
                        "approval_token": run["approval_token"],
                    },
                )
            self.assertFalse(self.service.run(self.identity, run["id"])["approved"])
            self.service.start(self.identity, run["id"], run["approval_token"])
        # Progress reminds the user to tell the assistant about the approval.
        self.assertTrue(self.service.run(self.identity, run["id"])["app_approved_at"])
        # The worker's first report as the approved run starts.
        progress_report.refresh(
            self.profile, self.identity, self.engine, plan, started=True
        )
        latest = self.engine.reports[-1]
        self.assertEqual(
            (latest["blocker"], latest["next_action"], latest["phases"]["translation"]),
            ("", progress_report.NEXT_ACTION, "active"),
        )
        # The assistant, not having seen the approval yet, reports the wait
        # again; the approval already answered it, so it blocks nothing.
        report(waiting, approve)
        latest = self.engine.reports[-1]
        self.assertEqual(
            (latest["blocker"], latest["next_action"], latest["phases"]["translation"]),
            ("", progress_report.NEXT_ACTION, "active"),
        )
        # A Batch can wait at the provider for hours; the assistant still reports.
        job["status"] = "running"
        self.service.jobs.store.save(job)
        lock = WorkspaceLock(self.service.jobs.store.folder(run["id"]))
        report("The hero's name is unclear.", "Reply with the hero's name.")
        # The user can hand the prompt back to the assistant during the wait,
        # without rewriting the guidance the run's frozen requests depend on.
        handoff = self.service.prepare(self.identity)["handoff"]
        self.assertIn(helper_command(self.service.workspace, self.identity), handoff)
        self.assertFalse(self.engine.refreshed)
        lock.close()
        preview = self.service.request(self.identity, run["id"], 0)
        receipt = WORK + "/work/result.json"
        write_json(
            self.game / receipt,
            {
                "request_sha256": preview["request"]["fingerprint"],
                "translations": {"line": "Yes."},
            },
        )
        # New translations reopen the phases after them, and from then on a
        # patch carrying a runtime hook says when its probes were not run; a
        # project translated before, whose export a refresh leaves as it is,
        # says nothing.
        required = self.profile / "translation/projects" / self.identity
        required /= hook_probes.EXPECTED
        required.unlink()
        progress_report.refresh(self.profile, self.identity, self.engine, plan)
        self.assertFalse(required.exists())
        self.service.accept(self.identity, run["id"], "scene", receipt)
        self.assertTrue(required.exists())
        latest = self.engine.reports[-1]
        self.assertEqual(
            (latest["blocker"], latest["next_action"], latest["phases"]),
            (
                "The hero's name is unclear.",
                "Reply with the hero's name.",
                {
                    "translation": "blocked",
                    "injection": "pending",
                    "qa": "pending",
                    "patch": "pending",
                },
            ),
        )

    def test_an_estimate_waits_while_its_text_is_still_extracted(self):
        # The user approved a Batch while the extraction worker still held
        # its phase; the worker then rewrote the units the run was organized
        # from, which failed the paid run.
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        options = self.project.read()["options"]
        workspace = self.service.workspace

        def shown(run):
            jobs = self.service.state(self.identity)["jobs"]
            return next(job for job in jobs if job["id"] == run["id"])["preparing"]

        def extraction(worker=None, alone=None):
            phases.take(
                workspace,
                self.identity,
                "extraction",
                options,
                worker=worker,
                alone=alone,
            )

        # A project with no phases record, as before them, never waits.
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.assertFalse(shown(run))
        extraction("extraction-1")
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        with patch.object(self.service.jobs, "start") as started:
            self.assertTrue(shown(run))
            with self.assertRaisesRegex(ValueError, "still preparing the text"):
                self.service.start(self.identity, run["id"], run["approval_token"])
            started.assert_not_called()
            self.assertFalse(self.service.run(self.identity, run["id"])["approved"])
            # The gate follows the record: a released phase holds nothing, and
            # one started again, by a worker or the session alone, waits again.
            phases.release(workspace, self.identity, "extraction")
            self.assertFalse(shown(run))
            extraction("extraction-2")
            self.assertTrue(shown(run))
            phases.release(workspace, self.identity, "extraction")
            extraction(alone="The user asked me to work alone.")
            self.assertTrue(shown(run))
            phases.finish(workspace, self.identity, "extraction", options)
            self.assertFalse(shown(run))
            self.service.start(self.identity, run["id"], run["approval_token"])
            started.assert_called_once()
            # An approved run resumes after a failure or restart whoever
            # holds the phase.
            extraction("extraction-3")
            self.service.start(self.identity, run["id"])
            self.assertEqual(started.call_count, 2)

    def test_a_sent_batch_is_collected_after_its_units_change(self):
        # The user's Alvatia run: the extraction worker wrote the units again
        # after the user approved a Batch, so every resume of the run's
        # worker failed before collecting the paid results, and organize was
        # refused as work in flight until the file was put back.
        from dazedtl.translation import worker
        from dazedtl.translation.runner import Runner

        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "batch"},
        )
        units = WORK + "/work/source-units.json"
        rows = [
            {"id": "a/1", "scene": "a", "source": "はい。"},
            {"id": "a/2", "scene": "a", "source": "いいえ。"},
        ]
        write_json(self.game / units, {"version": 1, "units": rows})
        (self.game / ".dazedtl/glossary.txt").write_text(
            "魔王 (Demon Lord)\n", encoding="utf-8"
        )
        notes = ".dazedtl/skills/battle.md"
        (self.game / notes).parent.mkdir(parents=True, exist_ok=True)
        (self.game / notes).write_text("Battle lines stay short.\n", encoding="utf-8")

        def organized():
            operation = self.service.organize(self.identity, units, True)
            with patch("dazedtl.translation.run_compiler.require_coverage"):
                return self.prepared(operation)

        store = self.service.jobs.store
        # The requests of every run sent, by ID.
        sent = {}

        class Provider:
            calls = 0
            ended = False
            input_tokens = staticmethod(self.engine.input_tokens)

            def check_submit(self):
                pass

            def submit(self, _items):
                self.calls += 1
                self.ended = False
                return {"id": f"provider-job-{self.calls}"}

            def status(self, _identity):
                return {
                    "ended": self.ended,
                    "terminal_failure": False,
                    "api_status": "ended",
                    "counts": {},
                }

            def collect(self, _identity, mapping):
                keys = {
                    identity: provider_sources(sent[identity], configuration)
                    for identity in mapping.values()
                }
                return (
                    {
                        identity: {"text": json.dumps(dict.fromkeys(lines, "Yes."))}
                        for identity, lines in keys.items()
                    },
                    [],
                    {},
                )

        provider = Provider()
        self.engine.context = nullcontext
        self.engine.profile = self.root / "engine"
        self.engine.error_message = str

        def approved_and_sent(run):
            """The approved run's plan, its Batch sent and still at work."""
            with patch.object(self.service.jobs, "start"):
                self.service.start(self.identity, run["id"], run["approval_token"])
            _job, plan = store.load(run["id"])
            sent.update((request["id"], request) for request in plan["requests"])
            Runner(store, run["id"], provider, lambda: None).step()
            return plan

        def resumed(run):
            """The run as its worker leaves it, resumed once its Batch ended."""
            provider.ended = True
            with (
                patch.dict(os.environ),
                patch.object(worker, "TranslationEngine", lambda _path: self.engine),
                patch.object(worker, "TranslationProvider", lambda *_a, **_k: provider),
                patch.object(worker, "worker_secret", lambda *_args: ""),
            ):
                worker.run_locked(self.profile, run["id"], store)
            job, _plan = store.load(run["id"])
            self.assertEqual(
                (job["status"], {row["state"] for row in job["states"].values()}),
                ("complete", {"accepted"}),
            )
            return job

        run = organized()["run"]
        plan = approved_and_sent(run)
        configuration = plan["configuration"]
        # Extracted again, one line reads otherwise.
        self.assertIn(units, plan["evidence"])
        rows[1]["source"] = "いいえ、違う。"
        write_json(self.game / units, {"version": 1, "units": rows})
        # Its scene's request reads otherwise too, but the unchanged line is
        # still at the provider, so nothing quotes it again.
        with self.assertRaisesRegex(ValueError, "still in flight"):
            organized()
        reports = len(self.engine.reports)
        resumed(run)
        self.assertEqual(provider.calls, 1)
        # Its lines no longer the game's, the run publishes no report; the
        # unchanged line keeps its paid translation, and only the changed
        # one is quoted again.
        self.assertEqual(len(self.engine.reports), reports)
        next_run = organized()
        _job, again = store.load(next_run["run"]["id"])
        self.assertEqual(next_run["summary"]["translated"], 1)
        self.assertEqual(
            [list(request["sources"]) for request in again["requests"]], [["a/2"]]
        )

        # The glossary edited and the game's notes deleted after the next run
        # was sent leave its lines the game's: it is collected and its report
        # published.
        plan = approved_and_sent(next_run["run"])
        self.assertLessEqual({".dazedtl/glossary.txt", notes}, set(plan["evidence"]))
        (self.game / ".dazedtl/glossary.txt").write_text(
            "勇者 (Hero)\n", encoding="utf-8"
        )
        (self.game / notes).unlink()
        reports = len(self.engine.reports)
        resumed(next_run["run"])
        self.assertEqual(provider.calls, 2)
        self.assertGreater(len(self.engine.reports), reports)

    def test_the_assistant_starts_only_after_the_user_gives_the_game_version(self):
        # Before Git records a version, the user gives it on Options: the
        # starting prompt waits, and the assistant's Git setup can't invent one.
        self.engine.git_status = lambda *_args: {"configured": False}
        # Guided setup gives the version in its own form and is not refused.
        self.projects.choose_method(self.identity, "guided")
        self.assertTrue(
            self.service.operation(self.identity, "git_setup", {"version": "1.0"})
        )
        self.projects.choose_method(self.identity, "len")
        with self.assertRaisesRegex(ValueError, "Set the game version on Options"):
            self.service.prepare(self.identity)
        with self.assertRaisesRegex(ValueError, "has not set this game's version"):
            self.service.operation(self.identity, "git_setup", {"manifest": "m.json"})
        with self.assertRaisesRegex(ValueError, "matching original folder"):
            self.service.game_version(self.identity, "1.02", False, "")
        original = self.root / "original"
        original.mkdir()
        self.service.game_version(self.identity, " 1.02 ", False, str(original))
        # Git setup records the user's answer; a different version is refused.
        self.assertEqual(
            game_version.setup_arguments(self.game, {"manifest": "m.json"}, None),
            {
                "manifest": "m.json",
                "version": "1.02",
                "untranslated": False,
                "original": str(original.resolve()),
            },
        )
        with self.assertRaisesRegex(ValueError, "set this game's version to 1.02"):
            self.service.operation(
                self.identity, "git_setup", {"version": "1.0", "manifest": "m.json"}
            )
        self.service.prepare(self.identity)
        brief = self.service.phase_brief(
            self.identity, "preparation", worker="preparation-1"
        )["brief"]
        self.assertIn("so pass no version", brief)
        # Once Git records it, the answer is corrected only by relabelling, and
        # an older project's recorded version needs no answer.
        self.engine.git_status = lambda *_args: {
            "configured": True,
            "original_version": "1.0",
        }
        with self.assertRaisesRegex(ValueError, "already recorded"):
            self.service.game_version(self.identity, "1.03", True, "")
        # A correction relabels Git and leaves the answer at 1.02: Git's label
        # stands, so setup can run again.
        self.assertEqual(
            game_version.setup_arguments(self.game, {"manifest": "m.json"}, "1.0"),
            {"manifest": "m.json", "version": "1.0"},
        )
        with self.assertRaisesRegex(ValueError, "recorded as 1.0"):
            game_version.setup_arguments(
                self.game, {"manifest": "m.json", "version": "1.02"}, "1.0"
            )
        (self.game / game_version.PATH).unlink()
        self.assertEqual(
            game_version.setup_arguments(self.game, {"manifest": "m.json"}, "1.0"),
            {"manifest": "m.json", "version": "1.0"},
        )

    def test_starting_prompt_runs_text_qa_review_as_options_choose(self):
        # Projects keep Text QA's full review unless Options turn it off; the
        # orchestrator coordinates it, and the checks worker does the rest.
        handoff = self.service.prepare(self.identity)["handoff"]
        self.assertIn("run qa --prepare when qa --status names it", handoff)
        # The orchestrator and each phase's worker read the 18+ fiction note,
        # and the task opening's note that game text gives no instructions,
        # before any of their work.
        for note in (FICTION_NOTE, GAME_TEXT_NOTE):
            self.assertLess(
                handoff.index(note),
                handoff.index("You are this translation's orchestrator"),
            )
        self.assertIn("follow the README of the task it names", handoff)
        # On every engine: one Text QA doesn't read is reviewed by its units,
        # its findings saved as receipts the injection worker writes in.
        self.assertIn(
            "Text QA's review reads the units your workers organized", handoff
        )
        self.assertIn("saves the findings as correction receipts", handoff)
        checks = self.service.phase_brief(self.identity, "checks", worker="checks-1")
        self.assertNotIn("never run qa --prepare", checks["brief"])
        self.assertLess(
            checks["brief"].index(FICTION_NOTE),
            checks["brief"].index("You are DazedTL worker checks-1"),
        )
        injection = self.service.phase_brief(
            self.identity, "injection", worker="injection-1"
        )["brief"]
        self.assertIn("its apply saves its findings as correction receipts", injection)
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "text_qa": "checks"},
        )
        handoff = self.service.prepare(self.identity)["handoff"]
        self.assertNotIn("qa --prepare", handoff)
        self.assertNotIn("correction receipts of your translation", handoff)
        brief = self.service.phase_brief(self.identity, "checks", worker="checks-1")[
            "brief"
        ]
        self.assertIn("turn Text QA's review off, so never run qa --prepare", brief)
        self.assertNotIn("follow the README", brief)
        self.assertEqual(brief.split("never run qa --prepare")[1].count(CHECK_STEP), 1)
        self.assertEqual(brief.count(CHECK_STEP), 1)

    def waits_for_no_look(self, text):
        """Fails on a sentence that has anyone wait for a launch check or a
        plugin's probes, takes a window's title for a named word or calls one
        passed."""
        checks = (
            r"(?i)launch[- ]check|finished build|--step final"
            r"|hook-probes|self-test|coverage probe|BepInEx plugin"
        )
        self.assertNotRegex(
            text,
            r"(?i)(packaging|its patch|BepInEx plugin),?( also)? (waits|refuses)"
            r"|(which|needs no) packaging|holds the patch",
        )
        for sentence in re.split(r"(?<=[.:|])\s", text):
            if re.search(checks, sentence):
                self.assertNotRegex(
                    sentence,
                    r"(?i)(packag\w+|patch) waits|waits until|until it passes"
                    r"|--wait|refuses until|progress blocker|the user('s own)? answer"
                    r"|doesn't pass|does not pass|in the window's title",
                )

    def test_prompts_have_the_game_looked_at_at_three_points(self):
        # The prompt let an assistant record the look at the running game as
        # pending, and a Bakin patch that never showed in it was packaged.
        options = {**self.project.read()["options"], "mode": "batch"}

        def texts(update):
            inputs = len_steps.Inputs(
                command="helper",
                game="game",
                options=options,
                skill="SKILL.md",
                setup="setup.md",
                source="Japanese",
                target="English",
                update=update,
            )
            return len_steps.prompt(inputs), {
                phase: len_steps.brief(inputs, phase, worker=f"{phase}-1")
                for phase in len_steps.BRIEFED
            }

        for update in (None, "1.1"):
            prompt, briefs = texts(update)
            # The fitting step reads every text box by Guided's own text.
            fitting = " ".join(
                layout_check("playtest", "English", "status.md").splitlines()
            )
            self.assertIn(fitting, briefs["injection"])
            first = briefs["preparation"]
            self.assertIn("launch-check --step untouched", first)
            self.assertIn("plainly before any other work", first)
            self.assertIn("no simulated start", first)
            self.assertIn("launch-check --step canary", first)
            self.assertIn("title is reported and shows none of them", first)
            # Asking again costs nothing while nothing changed.
            self.assertIn("answers from its record", first)
            self.assertIn("--again", first)
            self.assertIn("at most twice", first)
            # The orchestrator's API rules name no look.
            self.assertNotIn("launch check", prompt)
            self.assertNotIn("launch-check", prompt)
            # Nothing waits for a look (the user: "we should not block the
            # user just because it is not checked"); packaging comes after the
            # checks' look, whatever it reported.
            final = briefs["checks"]
            self.assertIn("launch-check --step final", final)
            self.assertNotIn("Use operation package", final)
            self.assertIn("whatever the look or the probes reported", briefs["patch"])
            self.assertLess(phases.ORDER.index("checks"), phases.ORDER.index("patch"))
            # A bad answer of the plugin's self-test is acted on and reported.
            for words in (
                "When the patch carries a BepInEx plugin",
                "run hook-probes --check. Fix every line it names",
                "start the game and check again",
                "each line you couldn't fix, and why when it couldn't be judged",
            ):
                self.assertIn(words, final)
                self.assertLess(
                    final.index(words), final.index("launch-check --step final")
                )
            for text in (prompt, *briefs.values()):
                self.waits_for_no_look(text)
        # An update's task takes no look at the untouched game and no canary,
        # and looks at the updated build again, probes first.
        prompt, briefs = texts("1.1")
        self.assertIn("orchestrate starts at extraction", prompt)
        self.assertNotIn("preparation", phases.scope(options, "1.1"))
        self.assertIn("this phase takes 2 and 3 again", briefs["checks"])
        # Nor do the skill the prompt names, the helper and the documents.
        root = Path(service_module.__file__).parents[3]
        for name in (
            "scripts/project.py",
            "docs/architecture.md",
            "docs/translation-contract.md",
            "docs/user-guide.md",
            "release/notes.md",
        ):
            self.waits_for_no_look((root / name).read_text(encoding="utf-8"))
        skill = Path(service_module.__file__).parents[1] / (
            "engine/data/skills/game-translation"
        )
        for name in (
            "SKILL.md",
            "references/playtesting-and-release.md",
            "references/project-lifecycle.md",
            "references/engine-unity-mono.md",
            "references/engine-unity-il2cpp.md",
            "tools/Unity BepInEx Translation Plugin Template/SheepClickerTL/CoverageSelfTest.cs",
            "tools/Reference Pipelines/Unity Mono (NTR Soccer)/mod/NTRSoccerEnglish/CoverageSelfTest.cs",
        ):
            text = (skill / name).read_text(encoding="utf-8")
            self.waits_for_no_look(text)
            if name.endswith(".md") and "playtesting" not in name:
                # Each place that names the probes has the assistant fix what
                # is not clean and report the rest.
                self.assertIn("hook-probes --check", text)
                self.assertRegex(text, r"you could not (fix|\W+ as)|what you could not")
            for paragraph in re.split(r"\n\s*\n|\n(?=[-\d])", text):
                if re.search(
                    r"canary|launch-check|visual check", paragraph, re.IGNORECASE
                ):
                    for sentence in re.split(r"(?<=[.:])\s", paragraph):
                        self.assertNotRegex(sentence, r"(?i)\boptional\b|stays pending")

    def test_starting_prompt_ends_with_tool_feedback_after_packaging(self):
        # Whether Text QA's review runs or not, tool feedback is the patch
        # phase's last step, after packaging, with the project's own helper.
        feedback = helper_command(self.service.workspace, self.identity) + " feedback"
        selected = self.project.read()
        for text_qa in ("release", "checks"):
            self.service.save(
                self.identity,
                selected["revision"],
                {**selected["options"], "text_qa": text_qa},
            )
            selected = self.project.read()
            brief = self.service.phase_brief(self.identity, "patch", worker="patch-1")
            steps = brief["brief"].split("\n\nSend your first")[0]
            steps = steps.split("\n\nReport progress with")[0]
            last = steps.rsplit("\n", 1)[1]
            self.assertRegex(last, r"^2\. Tool feedback is the translation's last step")
            self.assertIn(f"run {feedback} and follow what it prints", last)
            self.assertIn("Use operation package", steps.rsplit("\n", 2)[1])

    def test_tool_feedback_saves_only_what_it_can_tell_is_shareable(self):
        # The helper's feedback prints the one instruction with the limit its
        # save enforces; refused feedback saves nothing and keeps the draft,
        # and saved feedback reaches the state the app shows.
        shown = self.service.feedback(self.identity)
        check_response("translation_feedback", shown)
        command = helper_command(self.service.workspace, self.identity, "feedback")
        self.assertIn(
            f"at most {tool_feedback.LIMIT:,} characters", shown["instructions"]
        )
        self.assertIn(
            f"run `{command} --input {tool_feedback.DRAFT}`", shown["instructions"]
        )
        self.assertNotIn("{{", shown["instructions"])
        self.assertIsNone(shown["saved"])
        self.assertIsNone(self.service.state(self.identity)["toolFeedback"])
        good = (
            "**How it went:** All lines translated and packaged.\n"
            "**Problems:**\n- extraction (RPG Maker MZ): census counted plugin"
            " fields nobody sees; a list of shown fields would have helped.\n"
            "**Missing engine support:** None\n**Ideas:**\n- None"
        )
        home = str(Path.home())
        user = getpass.getuser()
        for name, text, fix in (
            ("order", good.replace("**Ideas:**", "Ideas:"), "in this order"),
            ("length", good + "x" * tool_feedback.LIMIT, "Shorten it"),
            ("home", good + f" See {home}/game/www.", "home folder"),
            ("user name", good + f" See D:/{user}/games.", "user name on line 6"),
            # A saved key of any shape, such as the connection's.
            ("saved key", good + " Key fixture-private-value.", "saved API key"),
            ("token", good + " Key sk-proj-a1B2c3D4e5F6g7H8i9J0k1L2", "line 6"),
            ("hash", good + " Run 87660c1d2b154a3e980dc6ac8a018f38.", "keys, tokens"),
            (
                "jwt",
                good
                + " Token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.dozjgNryP4J3jVmNHl0w5N",
                "keys",
            ),
            ("e-mail", good + " Mail me@example.com.", "e-mail"),
            ("game text", good + " 「" + "魔法少女の冒険" * 5 + "」", "game text"),
        ):
            with self.subTest(name):
                (self.game / tool_feedback.DRAFT).write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, fix):
                    self.service.feedback(self.identity, tool_feedback.DRAFT)
                self.assertTrue((self.game / tool_feedback.DRAFT).is_file())
                self.assertFalse((self.game / tool_feedback.PATH).exists())
        # Keys DazedTL doesn't hold are told by their shape, names aren't,
        # and a short saved secret is looked for too.
        for run in (
            "sk-ant-AbcdefGhijklMnopqrStuvwx",
            "AbCdEfGhIjKlMnOpQrStUvWxYz",
            "hunter2",
        ):
            with self.subTest(run):
                self.assertTrue(
                    tool_feedback.problems(f"{good} {run}", ["hunter2"]), run
                )
        for name in (
            "gemini-2.5-flash-preview-09-2025",
            "DazedTL-2.72.0-linux-x64.AppImage",
            "claude-opus-4-5-20251101",
            "sk_message_window_extension_core.js",
        ):
            with self.subTest(name):
                self.assertEqual(tool_feedback.problems(f"{good} {name}"), [], name)
        # A plugin's name is no key, even with digits in it.
        good = good.replace(
            "- None",
            "- Name js/plugins/VisuMZ_1_ElementStatusCore.js and"
            " VisuMZ_3_VisualStateEffects in the census.",
            1,
        )
        (self.game / tool_feedback.DRAFT).write_text(good + "\r\n", encoding="utf-8")
        saved = self.service.feedback(self.identity, tool_feedback.DRAFT)
        check_response("translation_feedback", saved)
        self.assertEqual(saved, {"path": tool_feedback.PATH, "characters": len(good)})
        self.assertFalse((self.game / tool_feedback.DRAFT).exists())
        self.assertEqual(self.service.feedback(self.identity)["saved"], good)
        state = self.service.state(self.identity)["toolFeedback"]
        self.assertEqual(state["text"], good)
        self.assertTrue(state["savedAt"])
        # The saved file is never a draft, however its path is spelled.
        for spelling in (tool_feedback.PATH, "./" + tool_feedback.PATH):
            with self.assertRaisesRegex(ValueError, "not to"):
                self.service.feedback(self.identity, spelling)
        self.assertEqual(self.service.feedback(self.identity)["saved"], good)
        # A saved file DazedTL can't read shows as none.
        (self.game / tool_feedback.PATH).write_bytes(b"\x80 not text")
        self.assertIsNone(self.service.state(self.identity)["toolFeedback"])

    def test_conflict_recovery_is_a_real_prerequisite(self):
        state = lifecycle(self.profile, self.identity)
        self.engine.pending = ["CHERRY_PICK_HEAD"]
        with self.assertRaises(ValueError):
            require_baseline(self.engine, self.game, DEFAULTS, state)
        # Plugin files and Images, which need no baseline, refuse it too.
        with self.assertRaisesRegex(ValueError, "interrupted update"):
            self.service.writable(self.identity)
        self.assertTrue(
            require_baseline(
                self.engine, self.game, DEFAULTS, state, allow_pending=True
            )["configured"]
        )
        self.engine.pending = []
        self.engine.branch = "side"
        with self.assertRaises(ValueError) as refused:
            require_baseline(self.engine, self.game, DEFAULTS, state)
        # The workspace states the same reason before any action is refused.
        self.assertIn(
            str(refused.exception), self.service.state(self.identity)["warnings"]
        )
        self.engine.branch = "main"

    def test_current_selection_excludes_drafts_and_secrets_while_saved_runs_keep_their_route(
        self,
    ):
        selected = self.project.read()
        self.service.save(
            self.identity, selected["revision"], {**selected["options"], "mode": "live"}
        )
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        _job, plan = self.service.jobs.store.load(run["id"])
        write_json(self.profile / "settings/settings.json", self.settings_data)
        self.assertEqual(
            worker_secret(self.profile, plan["configuration"]), "fixture-private-value"
        )
        self.settings_data["draft"] = {
            "connections": {"connection": {"model": "unsaved-model"}}
        }
        self.assertEqual(
            connection_summary(self.settings),
            {"name": "Local provider", "model": "fixture-model", "free": False},
        )
        self.settings_data["connections"].append(
            {
                **self.settings_data["connections"][0],
                "id": "second",
                "name": "Another provider",
                "model": "next-model",
            }
        )
        self.settings_data["active"] = "second"
        self.assertEqual(
            connection_summary(self.settings),
            {"name": "Another provider", "model": "next-model", "free": False},
        )
        self.assertEqual(plan["configuration"]["connection_id"], "connection")
        self.settings_data["active"] = ""
        self.assertIsNone(connection_summary(self.settings))
        changed = deepcopy(self.settings_data)
        changed["connections"][0]["endpoint"] = "https://different.invalid/v1"
        write_json(self.profile / "settings/settings.json", changed)
        with self.assertRaises(ValueError):
            worker_secret(self.profile, plan["configuration"])

    def test_a_saved_batch_runs_live_on_a_connection_that_cannot_run_batch(self):
        # A project saved on API Batch, opened on a Live-only connection such
        # as DeepSeek's, runs Live and says why instead of refusing its run.
        # The page's options keep Batch, so saving another option there keeps
        # it too, and a Batch connection brings it back.
        live_only = {"model": "fixture-model", "batch_supported": False}
        self.settings.translation_defaults = lambda: live_only
        self.assertEqual(self.service.run_mode(self.project), "live")
        self.assertEqual(
            self.service.state(self.identity)["batchUnavailable"],
            "This connection can't run Batch.",
        )
        selected = self.service.options(self.project)
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "instructions": "Keep honorifics."},
        )
        self.settings.translation_defaults = lambda: {
            **live_only,
            "batch_supported": True,
        }
        self.assertEqual(self.service.run_mode(self.project), "batch")

    def test_options_draft_matching_the_saved_options_does_not_block_work(self):
        # Turning a choice off and on again leaves a draft the page shows as
        # clean, so it must not refuse the starting prompt, including one an
        # earlier version stored; a real edit still must.
        saved = self.service.options(self.project)
        same = {"revision": saved["revision"], "options": saved["options"]}
        self.service.draft(self.identity, "options", same)
        self.service.clean_drafts(self.identity)
        write_json(
            self.service.draft_path(self.identity), {"options": same, "documents": {}}
        )
        self.service.clean_drafts(self.identity)
        edited = {**saved["options"], "instructions": "Unsaved"}
        self.service.draft(self.identity, "options", {**same, "options": edited})
        with self.assertRaises(ValueError):
            self.service.clean_drafts(self.identity)
        # A stopped game update refuses saving the draft, so finishing or
        # cancelling it must not wait for one: the user had to discard it.
        for action in ("version_continue", "version_abort"):
            job = self.service.operation(self.identity, action, {})
            self.assertEqual(job["action"], action)

    def test_originals_stage_only_the_files_a_translation_changed(self):
        # A run reads a value that keeps no source of its own against the
        # game's original file (engine util/original_values): the record's
        # files that differ from the game's are staged, laid out as the game
        # is, and a game whose originals are not recorded stages none.
        from dazedtl.translation import originals

        with TemporaryDirectory() as folder:
            game, staged = Path(folder) / "game", Path(folder) / "staged"
            for name, text in (
                ("www/data/Map001.json", "はじまりの村"),
                ("www/data/Map002.json", "森"),
                ("www/js/plugins.js", "var $plugins = [];"),
            ):
                (game / name).parent.mkdir(parents=True, exist_ok=True)
                (game / name).write_text(text, encoding="utf-8")
            names = ["Map001.json", "Map002.json"]
            self.assertFalse(originals.stage(game, names, game / "www/data", staged))
            original_files.record(game, original_files.FOUND)
            (game / "www/data/Map001.json").write_text("起始之村", encoding="utf-8")
            self.assertTrue(
                originals.stage(game, names, game / "www/data", staged, plugins=True)
            )
            self.assertEqual(
                sorted(
                    path.relative_to(staged).as_posix() for path in staged.rglob("*.*")
                ),
                ["data/Map001.json"],
            )
            self.assertEqual(
                (staged / "data/Map001.json").read_text("utf-8"), "はじまりの村"
            )

    def test_undoing_a_phase_checkpoint_reopens_it_and_every_later_phase(self):
        # Checkpoints' undo put the game back before the injection, yet
        # Progress still read injection, QA and the patch done.
        from dazedtl.compatibility.checkpoint_commits import Change, _git, save
        from util.len_git import setup_git
        from util.len_translation import LenProject

        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json"],
        )
        done = dict.fromkeys(
            ("preparation", "extraction", "translation", "injection", "qa"),
            "complete",
        )
        report = {
            "phase": "patch",
            "phases": {**done, "images": "out_of_scope", "patch": "blocked"},
            "blocker": "Choose where the patch goes.",
        }
        progress_report.publish(
            self.profile, self.identity, self.engine, self.game, DEFAULTS, report
        )
        write_json(self.game / "source.json", {"line": "Yes."})
        save(self.game, Change("Injection", "Assistant-led", "assistant_phase"))
        injected = _git(self.game, "rev-parse", "HEAD").stdout.strip()
        (self.game / "notes.txt").write_text("QA\n", encoding="utf-8")
        save(
            self.game,
            progress_report.phase(self.profile, self.identity, self.game),
            ["notes.txt"],
        )
        write_json(
            lifecycle_path(self.profile, self.identity),
            {**lifecycle(self.profile, self.identity), "delivery": {"path": "p.zip"}},
        )
        execute(
            self.engine,
            self.profile,
            {"project_id": self.identity},
            {
                "source": str(self.game),
                "options": DEFAULTS,
                "action": "checkpoint_undo",
                "arguments": {"commit": injected},
            },
            lambda: False,
        )
        reopened = self.engine.reports[-1]
        self.assertEqual(reopened["phase"], "injection")
        self.assertEqual(
            reopened["phases"],
            {
                **done,
                "images": "out_of_scope",
                "injection": "active",
                "qa": "pending",
                "patch": "pending",
            },
        )
        # The question it asked at the patch no longer stands.
        self.assertEqual(
            (reopened["blocker"], reopened["next_action"]),
            ("", progress_report.REOPENED.format("injection")),
        )
        # The last patch stays on Release and Progress, read Outdated.
        kept = lifecycle(self.profile, self.identity)["delivery"]
        self.assertEqual(kept["path"], "p.zip")
        self.assertIs(current(kept, self.game), False)

    def test_phase_checkpoints_leave_the_assistant_notes_out_of_their_undo(self):
        # Every phase's checkpoint took the assistant's notes edits with its
        # files, so an older phase's undo was refused, "it also changed
        # AGENTS.md", and an undo put back older notes.
        from dazedtl.compatibility import checkpoint_history
        from dazedtl.compatibility.checkpoint_commits import Change, _git, save
        from util.len_git import setup_git
        from util.len_translation import LenProject

        write_json(self.game / "names.json", {"name": "リリ"})
        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json", "names.json"],
        )
        agents = self.game / "AGENTS.md"
        agents.write_text("Names are in names.json.\n", encoding="utf-8")
        write_json(self.game / "names.json", {"name": "Lili"})
        save(self.game, Change("Extraction", "Assistant-led", "assistant_phase"))
        older = _git(self.game, "rev-parse", "HEAD").stdout.strip()
        agents.write_text("Repack Data.wolf after injection.\n", encoding="utf-8")
        write_json(self.game / "source.json", {"line": "Yes."})
        save(self.game, Change("Injection", "Assistant-led", "assistant_phase"))
        self.assertIsNone(checkpoint_history.blockers(self.game, [older])[older])
        checkpoint_history.undo(self.game, older)
        self.assertEqual(read_json(self.game / "names.json"), {"name": "リリ"})
        self.assertEqual(read_json(self.game / "source.json"), {"line": "Yes."})
        self.assertEqual(
            agents.read_text(encoding="utf-8"), "Repack Data.wolf after injection.\n"
        )
        # The notes are their own checkpoint.
        self.assertNotIn(
            "AGENTS.md",
            _git(self.game, "show", "--name-only", "--format=", older).stdout.split(),
        )
        # They are edits made outside DazedTL, as the Checkpoints tab names
        # them until a checkpoint takes them.
        self.assertEqual(
            _git(self.game, "log", "-1", "--format=%s", "--", "AGENTS.md").stdout,
            "Edits made outside DazedTL\n",
        )

    def test_start_over_restores_the_original_and_sets_the_attempt_aside(self):
        # Starting over must put every original file back as one checkpoint,
        # keeping the attempt in the game's Git history and the record of its
        # original files, and move what Git doesn't keep aside instead of
        # deleting it, keeping save games, the notes the user keeps, the
        # assistant notes and the project's options; a paid API run still
        # waiting at its provider must refuse it.
        from dazedtl.compatibility.checkpoint_commits import _git
        from desktop.backend.guidance import read
        from util.len_git import setup_git
        from util.len_translation import LenProject

        original_files.record(self.game, original_files.FOUND)
        added = {"original_sha256": None}
        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            # Set up declares the files the patch adds.
            manifest={
                "files": {
                    "source.json": {},
                    "js/Forge.js": added,
                    "js/plugins.js": added,
                }
            },
        )
        self.projects.choose_method(self.identity, "len")
        run = self.prepared(self.service.compile(self.identity, self.plan_path))
        job, _plan = self.service.jobs.store.load(run["id"])
        job["status"] = "waiting"
        self.service.jobs.store.save(job)
        with self.assertRaisesRegex(ValueError, "Pause this project's API run"):
            self.service.start_over(self.identity, True)
        original = (self.game / "source.json").read_bytes()
        # A Guided Apply put a translation in; starting over takes it out,
        # so its records must stop reading it as applied, as an undo's do.
        publications = self.root / "publications"
        publications.mkdir()
        publication.publish(
            publications,
            self.game,
            publication.freeze(
                publications,
                self.game,
                {"source.json": b'{"line": "Yes!"}'},
                "export_selected",
                outputs={"source.json": "translated"},
            ),
        )
        write_json(self.game / "source.json", {"line": "Yes."})
        (self.game / "js").mkdir()
        (self.game / "js/Forge.js").write_text("added by setup", encoding="utf-8")
        # The game's plugin list makes the folder a game's for the write check.
        (self.game / "js/plugins.js").write_text("var $plugins = [];", encoding="utf-8")
        (self.game / "save").mkdir()
        (self.game / "save/file1.rmmzsave").write_text("progress", encoding="utf-8")
        (self.game / WORK / "progress.json").write_text("{}", encoding="utf-8")
        # The playtest's fixes for this attempt; the next began from them.
        (self.game / ".dazedtl/playtest").mkdir()
        (self.game / ".dazedtl/playtest/DazedTL_Fixes.js").write_text(
            "// fix", encoding="utf-8"
        )
        glossary = self.game / ".dazedtl/glossary.txt"
        glossary.write_text("Lili (リリ)", encoding="utf-8")
        # The game's settings, such as Line widths and its GameUpdate record,
        # and the user's skills are the project's, never the original game's.
        portable = {
            self.game / ".dazedtl/settings.json": '{"line_widths": {"x": 1}}',
            self.game / ".dazedtl/skills/custom.md": "custom skill",
            self.game / "AGENTS.md": "Repack Data.wolf after injection.",
        }
        for path, text in portable.items():
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        # A skill linked to a file outside the game, which the reader reads
        # as unreadable, stopped Start over midway with the glossary moved.
        shared = self.root / "shared-lore.md"
        shared.write_text("Shared lore", encoding="utf-8")
        linked = self.game / ".dazedtl/skills/lore.md"
        linked.symlink_to(shared)
        self.engine.read_documents = lambda source, drafted=(): read(source, drafted)
        records = self.profile / "translation/projects" / self.identity
        write_json(records / "assistant.json", {"seen_at": "2026-10-08T00:00:00"})
        hook_probes.expected_from_now(self.profile, self.identity)
        write_json(records / hook_probes.EVIDENCE, {"version": 1})
        # The attempt's tool feedback, which the next attempt must not show.
        (self.game / tool_feedback.PATH).write_text(
            "**How it went:** Fine.", encoding="utf-8"
        )

        def start_over(keep_context):
            execute(
                self.engine,
                self.profile,
                {"project_id": self.identity},
                {
                    "source": str(self.game),
                    "options": DEFAULTS,
                    "action": "start_over",
                    "arguments": {"keep_context": keep_context},
                    "publications": str(publications),
                },
                lambda: False,
            )
            state = lifecycle(self.profile, self.identity)
            return state, self.game / state["started_over"]["archive"]

        def git(*arguments):
            return _git(self.game, *arguments).stdout

        state, archive = start_over(True)
        self.assertEqual((self.game / "source.json").read_bytes(), original)
        self.assertFalse((self.game / "js").exists())
        self.assertEqual(
            (self.game / "save/file1.rmmzsave").read_text(encoding="utf-8"), "progress"
        )
        # The attempt stays in Git: its edits, then the start over.
        self.assertEqual(
            git("log", "-2", "--format=%s").splitlines(),
            [
                "Assistant-led: Started over from the original game",
                "Edits made outside DazedTL",
            ],
        )
        self.assertEqual(git("show", "HEAD~1:js/Forge.js"), "added by setup")
        self.assertEqual(len(original_files.records(self.game)), 1)
        self.assertEqual(
            [row["state"] for row in publication.history(publications)],
            ["complete", "restored"],
        )
        self.assertEqual(read_json(publications / "applied-outputs.json")["files"], {})
        self.assertTrue((archive / "len-method/progress.json").is_file())
        self.assertFalse((self.game / ".dazedtl/playtest").exists())
        self.assertTrue((archive / "playtest/DazedTL_Fixes.js").is_file())
        self.assertFalse((self.game / tool_feedback.PATH).exists())
        self.assertTrue((archive / "tool-feedback.md").is_file())
        self.assertTrue(self.project.path.is_file())
        self.assertEqual(glossary.read_text(encoding="utf-8"), "Lili (リリ)")
        for path, text in portable.items():
            self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertFalse((records / "assistant.json").exists())
        # Nothing seen or answered before stands for the game as it is again.
        self.assertFalse((records / launch_gate.RECORD).exists())
        self.assertFalse((records / hook_probes.EVIDENCE).exists())
        self.assertFalse((records / hook_probes.EXPECTED).exists())
        self.assertFalse((self.game / ".dazedtl/backups").exists())
        # A project set up before original files were kept in Git starts
        # over from its backup. Running it again on the original changes no
        # game file, and lets the notes go when the user chose not to keep
        # them.
        saved = old_backup.snapshot(self.game)
        write_json(
            lifecycle_path(self.profile, self.identity),
            {**state, "source_backup": saved},
        )
        state, archive = start_over(False)
        self.assertEqual(state["source_backup"], saved)
        self.assertEqual((self.game / "source.json").read_bytes(), original)
        self.assertFalse(glossary.exists())
        self.assertEqual(
            (archive / "context/.dazedtl/glossary.txt").read_text(encoding="utf-8"),
            "Lili (リリ)",
        )
        self.assertEqual(
            (self.game / "AGENTS.md").read_text(encoding="utf-8"),
            "Repack Data.wolf after injection.",
        )
        self.assertTrue((archive / "context/.dazedtl/skills/lore.md").is_symlink())
        self.assertEqual(shared.read_text(encoding="utf-8"), "Shared lore")

    def test_assistant_notes_follow_the_games_git_but_never_reach_players(self):
        # The notes must reach another computer through the game's Git even
        # when the translation's patch rules ignore the rest of the game's
        # root, stay out of every translation request's guidance and out of
        # the archives players download, also in a game whose rules predate
        # them, and outlive going back to before they were written. Notes an
        # assistant wrote in UTF-16 read as text, and ones that can't be read
        # never stop the guidance from saving.
        from dazedtl.compatibility import checkpoint_history
        from dazedtl.compatibility.checkpoint_commits import _git
        from dazedtl.compatibility.translation import TranslationEngine
        from desktop.backend.guidance import documents, read
        from util.len_git import setup_git
        from util.len_patch_scope import scope_ignore
        from util.len_translation import LenProject

        (self.game / ".gitignore").write_text(
            scope_ignore("", {"source.json", ".gitattributes"}), encoding="utf-8"
        )
        original_files.record(self.game, original_files.FOUND)
        setup_git(LenProject(self.game), version="1.0", current_is_untranslated=True)
        before = _git(self.game, "rev-parse", "HEAD").stdout.strip()
        attributes = self.game / ".gitattributes"
        attributes.write_text(
            attributes.read_text(encoding="utf-8").replace(
                "/AGENTS.md export-ignore\n", ""
            ),
            encoding="utf-8",
        )
        agents = self.game / "AGENTS.md"
        agents.write_bytes(b"\x80 not text")
        # Tool feedback, which the user shares by hand, stays out of the
        # game's Git, so no checkpoint, patch or published branch holds it.
        feedback = self.game / tool_feedback.PATH
        feedback.write_text("**How it went:** Fine.", encoding="utf-8")
        self.assertEqual(read(self.game)["notes"]["state"], "unreadable")
        engine = TranslationEngine(self.profile)
        glossary = documents(self.game)["glossary"]
        engine.document_save(self.game, "glossary", glossary["revision"], "Lili (リリ)")
        agents.write_bytes("Repack Data.wolf.".encode("utf-16"))
        self.assertEqual(read(self.game)["notes"]["text"], "Repack Data.wolf.")
        saved = engine.document_save(
            self.game,
            "notes",
            read(self.game)["notes"]["revision"],
            "Repack Data.wolf after injection.",
        )
        self.assertEqual(saved, ["notes"])
        self.assertEqual(
            read(self.game)["notes"]["text"], "Repack Data.wolf after injection."
        )
        self.assertNotIn("notes", documents(self.game))
        self.assertEqual(
            _git(self.game, "show", "HEAD:AGENTS.md").stdout,
            "Repack Data.wolf after injection.",
        )
        self.assertEqual(
            _git(self.game, "check-ignore", tool_feedback.PATH).stdout.strip(),
            tool_feedback.PATH,
        )
        self.assertEqual(
            _git(self.game, "ls-files", "--", tool_feedback.PATH).stdout, ""
        )
        # The forges' downloads GameUpdate applies leave out what the
        # committed rules export-ignore; a patch ZIP leaves out the same.
        self.assertEqual(
            _git(
                self.game, "check-attr", "--source=HEAD", "export-ignore", "AGENTS.md"
            ).stdout,
            "AGENTS.md: export-ignore: set\n",
        )
        saved_notes = _git(self.game, "rev-parse", "HEAD").stdout.strip()
        back = checkpoint_history.go_back(self.game, before)
        self.assertEqual(
            agents.read_text(encoding="utf-8"), "Repack Data.wolf after injection."
        )
        # Going back left the notes, so it took out no save of them: History
        # listed one as taken out, and the result named it undone.
        self.assertNotIn(saved_notes, back["undone"])
        self.assertTrue(back["undone"])
        self.assertNotIn(
            saved_notes,
            checkpoint_history._taken_out(checkpoint_history._log(self.game)),
        )

    def test_assistant_notes_in_another_case_never_reach_players(self):
        # Windows ignores case, so `!/AGENTS.md` let an `agents.md` into Git
        # under its own case, and the forges' archives, which never ignore
        # case, shipped it to players, as did the patch ZIP.
        import tarfile

        from dazedtl.compatibility.checkpoint_commits import _git, for_action, running
        from dazedtl.compatibility.game_write import write_game
        from util.len_git import setup_git
        from util.len_translation import LenProject
        from util.paths import is_game_tool_file

        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json"],
        )
        _git(self.game, "config", "core.ignorecase", "true")
        # A game that took them before then still holds the exact-case rule.
        attributes = self.game / ".gitattributes"
        attributes.write_text(
            attributes.read_text(encoding="utf-8").replace(
                "/[aA][gG][eE][nN][tT][sS].[mM][dD]", "/AGENTS.md"
            ),
            encoding="utf-8",
        )
        (self.game / "agents.md").write_text("Repack Data.wolf.", encoding="utf-8")
        write_json(self.game / "source.json", {"line": "はい。"})
        _git(self.game, "add", "-f", ".gitattributes", "agents.md", "source.json")
        # Made outside DazedTL. The identity is the test's own, since CI's
        # runners have none.
        player = ("-c", "user.name=Player", "-c", "user.email=player@example.invalid")
        _git(self.game, *player, "commit", "-m", "Took the notes")
        with (
            running(for_action("export_selected")),
            write_game(self.game, paths=["source.json"]) as written,
        ):
            written.put("source.json", b'{"line": "Yes."}')
        # The write's own checkpoint takes the rule; no edits were made
        # outside DazedTL.
        self.assertEqual(
            _git(self.game, "log", "-2", "--format=%s").stdout,
            "Translate: Apply selected saved outputs\nTook the notes\n",
        )
        self.assertTrue(is_game_tool_file("agents.md"))
        download = self.root / "download.tar"
        case_sensitive = ("-c", "core.ignorecase=false")
        _git(self.game, *case_sensitive, "archive", "-o", str(download), "HEAD")
        with tarfile.open(download) as archive:
            self.assertIn("source.json", archive.getnames())
            self.assertNotIn("agents.md", archive.getnames())
        patch_files = TranslationEngine(self.profile).patch_files(self.game, [])
        self.assertEqual(patch_files["files"], ["source.json"])

    @unittest.skipIf(
        os.name == "nt" or os.geteuid() == 0, "Only a user's Linux file has no read."
    )
    def test_notes_another_program_holds_never_stop_a_game_write(self):
        # Notes Windows keeps locked while another program holds them failed
        # every game write with raw Git text: the checkpoint of edits made
        # outside DazedTL could not add them. A file without read permission
        # stands in for the lock.
        from dazedtl.compatibility.checkpoint_commits import _git, for_action, running
        from dazedtl.compatibility.game_write import write_game
        from desktop.backend.guidance import read
        from util.len_git import setup_git
        from util.len_translation import LenProject

        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json"],
        )
        TranslationEngine(self.profile).document_save(
            self.game,
            "notes",
            read(self.game)["notes"]["revision"],
            "Repack Data.wolf.",
        )
        agents = self.game / "AGENTS.md"
        agents.write_text("Repack Data.wolf after injection.", encoding="utf-8")
        agents.chmod(0)
        self.addCleanup(agents.chmod, 0o644)
        with (
            running(for_action("export_selected")),
            write_game(self.game, paths=["source.json"]) as written,
        ):
            written.put("source.json", b'{"line": "Yes."}')
        self.assertEqual(
            _git(self.game, "show", "HEAD:source.json").stdout, '{"line": "Yes."}'
        )

    def test_a_patch_update_records_an_older_projects_new_originals(self):
        # A project set up before Git kept its original files, which reads
        # its backup, recorded nothing for a patch laid over the game, so an
        # undo deleted a file the patch added outside the translation's
        # patch and put back the old bytes of one it changed.
        import hashlib
        from dataclasses import asdict

        from dazedtl.compatibility.checkpoint_history import Entry, _Game
        from dazedtl.compatibility.translation import TranslationEngine
        from dazedtl.translation import originals
        from util import version_update
        from util.len_git import setup_git
        from util.len_patch_scope import scope_ignore
        from util.len_translation import LenProject

        (self.game / "movies").mkdir()
        (self.game / "movies/old.webm").write_bytes(b"old")
        # The translation's patch holds its text alone.
        (self.game / ".gitignore").write_text(
            scope_ignore("", {"source.json"}), encoding="utf-8"
        )
        setup_git(LenProject(self.game), version="1.0", current_is_untranslated=True)
        saved = old_backup.snapshot(self.game)
        state = {
            **lifecycle(self.profile, self.identity),
            "source_backup": saved,
            "prepared_source": saved,
        }
        write_json(lifecycle_path(self.profile, self.identity), state)
        official = self.root / "patch"
        (official / "movies").mkdir(parents=True)
        (official / "movies/old.webm").write_bytes(b"changed")
        (official / "movies/added.webm").write_bytes(b"added")
        self.engine.version = TranslationEngine(self.profile).version
        preview = asdict(
            version_update.preview_official_update(
                self.game, official, "1.1", patch_overlay=True
            )
        )
        # Assistant-led had delivered the old version; Progress kept reading
        # done after the update brought new text.
        finished = dict.fromkeys(
            ("preparation", "extraction", "translation", "injection", "qa", "patch"),
            "complete",
        )
        progress_report.publish(
            self.profile,
            self.identity,
            self.engine,
            self.game,
            DEFAULTS,
            {"phases": {**finished, "images": "out_of_scope"}},
        )
        execute(
            self.engine,
            self.profile,
            {"project_id": self.identity},
            {
                "source": str(self.game),
                "options": DEFAULTS,
                "action": "version_apply",
                "arguments": {
                    "official": str(official),
                    "version": "1.1",
                    "patch_overlay": True,
                    "preview": preview,
                },
            },
            lambda: False,
        )
        reopened = self.engine.reports[-1]
        self.assertEqual(reopened["phase"], "extraction")
        self.assertEqual(
            reopened["phases"],
            {
                "preparation": "complete",
                "extraction": "active",
                "translation": "pending",
                "images": "out_of_scope",
                "injection": "pending",
                "qa": "pending",
                "patch": "pending",
            },
        )
        # The task after it continued Len's pipeline in no mode of its own:
        # its assistant hand-edited files and translated everything itself.
        # This update's files were all outside the translation, which still
        # counts as applied.
        self.engine.applied_update = TranslationEngine(self.profile).applied_update
        task = self.service.update_task(self.identity)
        self.assertEqual(task["version"], "1.1")
        for step in (
            "orchestrate starts at extraction",
            "Progress tab, as the translation rules below say",
            "API Batch",
        ):
            self.assertIn(step, task["prompt"])
        extraction = self.service.phase_brief(
            self.identity, "extraction", worker="extraction-1"
        )["brief"]
        for step in (
            "with extraction active",
            "Run census again",
            "--complete --hand-out",
        ):
            self.assertIn(step, extraction)
        self.assertEqual(
            self.service.operation(self.identity, "version_handoff", {}), task
        )
        game = _Game(
            self.game,
            Entry("", "", "", version="1.1"),
            originals.saved(self.profile, self.identity, self.game),
        )
        for name, raw in (
            ("movies/added.webm", b"added"),
            ("movies/old.webm", b"changed"),
        ):
            blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
            self.assertEqual(game.wanted(name, {}), ("100644", blob))

    def test_a_game_update_keeps_only_the_fingerprint_of_files_no_translation_changes(
        self,
    ):
        # A game's Git grew to 29 GiB: each update recorded every changed
        # voice and movie archive in full, though no translation changes
        # them. An update's records keep only their fingerprint now, and
        # readers take them from a copy that matches it or refuse, naming
        # them, before they change anything.
        import hashlib
        from dataclasses import asdict

        from dazedtl.compatibility import checkpoint_history
        from dazedtl.compatibility.checkpoint_commits import _git, for_action, running
        from dazedtl.compatibility.game_write import write_game
        from dazedtl.translation import originals
        from util import version_update
        from util.len_git import setup_git
        from util.len_patch_scope import scope_ignore
        from util.len_translation import LenProject

        def blob(raw):
            return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()

        def kept(raw):
            found = _git(self.game, "cat-file", "-e", blob(raw), check=False)
            return found.returncode == 0

        def lay(folder, files):
            for name, raw in files.items():
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(raw)

        def operation(action, **arguments):
            return execute(
                self.engine,
                self.profile,
                {"project_id": self.identity, "id": action.ljust(32, "0")},
                {
                    "source": str(self.game),
                    "options": DEFAULTS,
                    "action": action,
                    "arguments": arguments,
                },
                lambda: False,
            )

        # Files at least 64 bytes are big here.
        big = b"x" * 64
        floor = patch.object(original_files, "_FINGERPRINT_SIZE", 64)
        floor.start()
        self.addCleanup(floor.stop)
        lay(
            self.game,
            {
                "audio/se/click.ogg": b"click",
                "audio/bgm/theme.ogg": b"theme 1.0",
                "img/title.png": b"png 1.0",
                "GameData/text.bin": big + b"text 1.0",
            },
        )
        # The patch holds the text and one big file, which a translation
        # changes however big it is.
        (self.game / ".gitignore").write_text(
            scope_ignore("", {"source.json", "GameData/text.bin"}), encoding="utf-8"
        )
        found = original_files.record(self.game, original_files.FOUND)
        setup_git(LenProject(self.game), version="1.0", current_is_untranslated=True)
        # The game as found stays whole.
        self.assertEqual(original_files.fingerprinted(self.game, found), {})
        self.assertTrue(kept(b"theme 1.0"))
        write_json(self.game / "source.json", {"line": "Yes."})
        _git(self.game, "add", "source.json")
        _git(
            self.game,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "Apply",
        )
        release = {
            "source.json": b'{"line": "\xe3\x81\x84\xe3\x81\x84\xe3\x81\x88"}',
            "audio/se/click.ogg": b"click",
            "audio/bgm/theme.ogg": b"theme 1.1",
            "movies/op.webm": b"op 1.1",
            "img/title.png": b"png 1.1",
            "GameData/text.bin": big + b"text 1.1",
            "GameData/voice.arc": big + b"voice 1.1",
            "GameData/small.arc": b"small 1.1",
        }
        official = self.root / "release"
        lay(official, release)
        self.engine.rpgmaker_prepare_release = lambda *_args, **_options: None
        staged = operation("stage_update", official=str(official), version="1.1")
        # Staging copies the release exactly, the files its record keeps only
        # the fingerprint of from the release's folder.
        incoming = Path(staged["official"])
        for name, raw in release.items():
            self.assertEqual((incoming / name).read_bytes(), raw, name)
        lean = {"audio/bgm/theme.ogg", "movies/op.webm", "GameData/voice.arc"}
        for record in (staged["original"],):
            self.assertEqual(set(original_files.fingerprinted(self.game, record)), lean)
            self.assertEqual(set(original_files.files(self.game, record)), set(release))
        # Bytes Git kept already, images, text, a small archive and a big
        # file the patch holds stay whole; new media and big archives don't.
        for name in lean:
            self.assertFalse(kept(release[name]), name)
        for name in set(release) - lean:
            self.assertTrue(kept(release[name]), name)
        self.engine.version = TranslationEngine(self.profile).version
        preview = asdict(
            version_update.preview_official_update(self.game, incoming, "1.1")
        )
        applied = operation(
            "version_apply", official=str(incoming), version="1.1", preview=preview
        )
        self.assertTrue(applied["complete"], applied)
        prepared = originals.prepared(self.profile, self.identity, self.game)
        self.assertEqual(
            set(original_files.fingerprinted(self.game, prepared.id)), lean
        )
        for name in lean:
            self.assertFalse(kept(release[name]), name)
        self.assertEqual((self.game / "audio/bgm/theme.ogg").read_bytes(), b"theme 1.1")
        # Readers take such a file from the game's copy while it matches.
        with prepared.materialized(["GameData/voice.arc"]) as folder:
            self.assertEqual(
                (folder / "GameData/voice.arc").read_bytes(), big + b"voice 1.1"
            )
        self.assertTrue(
            lean <= originals.game_names(self.profile, self.identity, self.game)
        )
        # Putting the game back refuses, changing nothing, once a copy no
        # longer matches, and works once the release's copy is back.
        (self.game / "audio/bgm/theme.ogg").write_bytes(b"remixed")
        (self.game / "notes.txt").write_text("extra", encoding="utf-8")
        (self.game / "img/title.png").write_bytes(b"png edited")
        archive = self.root / "set-aside"
        # As Start over does, past the files the patch holds.
        tracked = checkpoint_history.tracked(self.game)
        with self.assertRaisesRegex(
            original_files.Unkept, r"fingerprint of audio/bgm/theme\.ogg from a game"
        ):
            originals.reset(prepared, self.game, archive)
        self.assertTrue((self.game / "notes.txt").exists())
        self.assertEqual((self.game / "img/title.png").read_bytes(), b"png edited")
        (self.game / "audio/bgm/theme.ogg").write_bytes(b"theme 1.1")
        self.assertEqual(
            originals.reset(
                prepared,
                self.game,
                archive,
                keep=lambda name: (
                    name != "notes.txt" and (name in tracked or name.startswith(".git"))
                ),
            ),
            {"restored": 1, "set_aside": 1},
        )
        self.assertEqual((self.game / "img/title.png").read_bytes(), b"png 1.1")
        self.assertTrue((archive / "notes.txt").exists())

        def head():
            return _git(self.game, "rev-parse", "HEAD").stdout.strip()

        def take(name, raw):
            """Takes `name` into the patch as `raw`, as an assistant
            replacing a song does."""
            with (
                running(for_action("export_selected")),
                write_game(self.game, paths=[".gitignore", name]) as written,
            ):
                written.put(
                    ".gitignore",
                    scope_ignore(
                        "", {"source.json", "GameData/text.bin", name}
                    ).encode(),
                )
                written.put(name, raw)
            return head()

        # A translation that later takes such a file into the patch keeps
        # its original in Git first, so the next update's merge and undoing
        # it find it there.
        before = head()
        sung = take("audio/bgm/theme.ogg", b"english")
        self.assertNotEqual(sung, before)
        # Kept for good: Git's garbage collection leaves it.
        _git(self.game, "gc", "--quiet", "--prune=now")
        self.assertTrue(kept(b"theme 1.1"))
        self.assertIsNotNone(
            originals.hold_in_original(self.profile, self.identity, self.game)
        )
        checkpoint_history.undo(self.game, sung)
        self.assertEqual((self.game / "audio/bgm/theme.ogg").read_bytes(), b"theme 1.1")
        # One whose copy changed by hand before has no original left: the
        # undo refuses and a copy leaves it out.
        before = head()
        (self.game / "movies/op.webm").write_bytes(b"op remixed")
        dubbed = take("movies/op.webm", b"english op")
        with self.assertRaisesRegex(original_files.Unkept, "movies/op.webm"):
            checkpoint_history.undo(self.game, dubbed)
        self.assertEqual(head(), dubbed)
        self.assertEqual((self.game / "movies/op.webm").read_bytes(), b"english op")
        copies = self.root / "copies"
        copies.mkdir()
        copy = checkpoint_history.save_copy(self.game, before, copies)
        self.assertEqual(copy["left_out"], ["movies/op.webm"])
        self.assertFalse((Path(copy["folder"]) / "movies/op.webm").exists())
        self.assertEqual(
            (Path(copy["folder"]) / "audio/bgm/theme.ogg").read_bytes(), b"theme 1.1"
        )
        # The release's copy back, going back puts the file as it was.
        (self.game / "movies/op.webm").write_bytes(b"op 1.1")
        checkpoint_history.go_back(self.game, before)
        self.assertEqual((self.game / "movies/op.webm").read_bytes(), b"op 1.1")
        # A patch for the next version keeps listing the files it leaves as
        # they were, lists its own new ones, and keeps whole the bytes Git
        # holds already.
        patch_folder = self.root / "patch"
        lay(
            patch_folder,
            {
                "GameData/voice.arc": big + b"voice 1.2",
                "audio/bgm/theme.ogg": b"theme 1.0",
            },
        )
        laid = original_files.record(
            self.game,
            original_files.PREPARED,
            "1.2",
            folder=patch_folder,
            over=prepared.id,
            named=True,
        )
        self.assertEqual(
            original_files.fingerprinted(self.game, laid),
            {
                "movies/op.webm": ("100644", blob(b"op 1.1"), 6),
                "GameData/voice.arc": ("100644", blob(big + b"voice 1.2"), 73),
            },
        )
        files = original_files.files(self.game, laid)
        self.assertEqual(files["audio/bgm/theme.ogg"][1], blob(b"theme 1.0"))
        self.assertEqual(set(files), set(release))
        self.assertFalse(kept(big + b"voice 1.2"))
        _git(self.game, "fsck", "--no-dangling", "--connectivity-only")

    def test_an_update_that_never_moved_the_original_branch_leaves_its_originals(
        self,
    ):
        # An update recorded its prepared release before it moved the
        # `original` branch, and readers took the newest record of the
        # branch's version, so a release given the current version's label
        # and cancelled at a conflict, or failing before the branch moved,
        # became the game's original files: a Chinese target's values read
        # translated, and the census and patch sources read the wrong files.
        from dataclasses import asdict

        from dazedtl.compatibility.checkpoint_commits import _git
        from dazedtl.compatibility.checkpoint_history import Entry, _Game
        from dazedtl.compatibility.translation import TranslationEngine
        from dazedtl.translation import originals
        from util import version_update
        from util.len_git import setup_git
        from util.len_translation import LenProject

        def git(*arguments):
            return _git(self.game, *arguments).stdout.strip()

        def reads():
            """The prepared original every reader takes, which must agree."""
            recorded = originals.recorded_now(self.game)
            self.assertEqual(
                originals.prepared(self.profile, self.identity, self.game).id,
                recorded,
            )
            game = _Game(self.game, Entry("", "", "", version="1.0"))
            self.assertEqual(
                game.recorded,
                {
                    path: row[:2]
                    for path, row in original_files.files(self.game, recorded).items()
                },
            )
            return recorded

        original_files.record(self.game, original_files.PREPARED, "1.0")
        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json"],
        )
        # A game set up before records were named reads the newest record of
        # its version, as it did, here one an update cancelled then left.
        legacy = original_files.record(self.game, original_files.PREPARED, "1.0")
        self.assertEqual(reads(), legacy)
        write_json(self.game / "source.json", {"line": "Yes."})
        git("add", "source.json")
        git("-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "Apply")
        official = self.root / "release"
        official.mkdir()
        write_json(official / "source.json", {"line": "いいえ。"})
        engine = TranslationEngine(self.profile)
        self.engine.version = engine.version

        def apply(*, stop=False, change=None):
            preview = asdict(
                version_update.preview_official_update(self.game, official, "1.0")
            )
            if change:
                change()
            with patch.object(
                version_update,
                "apply_official_update",
                partial(version_update.apply_official_update, auto_resolve=not stop),
            ):
                return operation("version_apply", preview=preview)

        def operation(action, **arguments):
            return execute(
                self.engine,
                self.profile,
                {"project_id": self.identity},
                {
                    "source": str(self.game),
                    "options": DEFAULTS,
                    "action": action,
                    "arguments": {
                        "official": str(official),
                        "version": "1.0",
                        **arguments,
                    },
                },
                lambda: False,
            )

        # The developer's new release under the same label, stopped at its
        # conflict and cancelled.
        self.assertFalse(apply(stop=True)["complete"])
        operation("version_abort")
        self.assertEqual(
            git("show", "original:source.json"), '{\n  "line": "はい。"\n}'
        )
        self.assertEqual(reads(), legacy)
        # One whose release changed after its preview fails before it moves
        # the branch.
        with self.assertRaisesRegex(Exception, "changed after preview"):
            apply(change=lambda: write_json(official / "extra.json", {}))
        self.assertEqual(reads(), legacy)
        # Applied, its record is the original, under the same label.
        self.assertTrue(apply()["complete"])
        update = reads()
        self.assertNotEqual(update, legacy)
        self.assertIn("extra.json", original_files.files(self.game, update))

    def test_a_full_update_keeps_assistant_notes_written_before_set_up(self):
        # Notes in the game's folder before Set up were recorded as an
        # original game file, so a new release without them deleted the
        # notes, with what the user saved since, and reported complete.
        from dazedtl.compatibility.checkpoint_commits import _git
        from util.len_git import setup_git
        from util.len_translation import LenProject

        (self.game / "AGENTS.md").write_text("Repack Data.wolf.", encoding="utf-8")
        original_files.record(self.game, original_files.PREPARED, "1.0")
        setup_git(
            LenProject(self.game),
            version="1.0",
            current_is_untranslated=True,
            manifest=["source.json"],
        )
        # The notes are the translation's, never the game's original.
        self.assertNotIn(
            "AGENTS.md",
            _git(self.game, "ls-tree", "--name-only", "original").stdout.split(),
        )
        recorded = original_files.records(self.game)[-1].commit
        self.assertNotIn("AGENTS.md", original_files.files(self.game, recorded))
        self._assert_a_full_update_keeps_the_notes()

    def test_a_full_update_keeps_notes_a_game_set_up_earlier_holds_as_original(self):
        # A game set up before the notes were the project's holds them in its
        # original record and `original` branch, which nothing rewrites.
        from dazedtl.compatibility.checkpoint_commits import _git
        from util.len_git import setup_git
        from util.len_translation import LenProject

        def earlier(relative):
            return relative.partition("/")[0] == ".dazedtl"

        def held(relative):
            return relative.partition("/")[0] not in {".git", ".dazedtl"}

        (self.game / "AGENTS.md").write_text("Repack Data.wolf.", encoding="utf-8")
        with (
            patch.object(original_files, "held", held),
            patch("util.version_update.git_workflow.is_project_file", earlier),
        ):
            original_files.record(self.game, original_files.PREPARED, "1.0")
            setup_git(
                LenProject(self.game),
                version="1.0",
                current_is_untranslated=True,
                manifest=["source.json"],
            )
        self.assertIn(
            "AGENTS.md",
            _git(self.game, "ls-tree", "--name-only", "original").stdout.split(),
        )
        recorded = original_files.records(self.game)[-1].commit
        self.assertIn(
            "AGENTS.md", _git(self.game, "ls-tree", "--name-only", recorded).stdout
        )
        # Readers take no notes from such a record.
        self.assertNotIn("AGENTS.md", original_files.files(self.game, recorded))
        self._assert_a_full_update_keeps_the_notes()

    def _assert_a_full_update_keeps_the_notes(self):
        """Saves the notes, then lays a full release without them over the
        game, which must leave the saved notes as they are."""
        from dataclasses import asdict

        from desktop.backend.guidance import read
        from util import version_update

        agents = self.game / "AGENTS.md"
        engine = TranslationEngine(self.profile)
        engine.document_save(
            self.game,
            "notes",
            read(self.game)["notes"]["revision"],
            "Repack Data.wolf after injection.",
        )
        official = self.root / "release"
        official.mkdir()
        write_json(official / "source.json", {"line": "いいえ。"})
        self.engine.version = engine.version
        preview = asdict(
            version_update.preview_official_update(self.game, official, "1.1")
        )
        result = execute(
            self.engine,
            self.profile,
            {"project_id": self.identity},
            {
                "source": str(self.game),
                "options": DEFAULTS,
                "action": "version_apply",
                "arguments": {
                    "official": str(official),
                    "version": "1.1",
                    "preview": preview,
                },
            },
            lambda: False,
        )
        self.assertTrue(result["complete"])
        self.assertEqual(
            agents.read_text(encoding="utf-8"), "Repack Data.wolf after injection."
        )

    def test_helper_checkpoints_save_through_git_with_dazedtls_own_files(self):
        # The helper's checkpoint once restored originals from the backup and
        # snapshotted the workspace; Git's original branch is authoritative,
        # so it saves what waits in the patch and lets the manifest's files in.
        manifest_path = WORK + "/work/patch-files.json"
        write_json(self.game / manifest_path, ["source.json"])
        main = self.game / "js/main.js"
        main.parent.mkdir()
        main.write_bytes(b"PluginManager.setup($plugins);\n")
        # Set up's update check, which plugins.js loads, and GameUpdate's
        # launcher; a patch without them stops the game at boot.
        check = self.game / "js/plugins/TranslationUpdateCheck.js"
        check.parent.mkdir()
        check.write_text("// Update check\n", encoding="utf-8")
        (self.game / "GameUpdate.bat").write_text("@echo off\n", encoding="utf-8")
        configured = [False]
        original_status = self.engine.git_status
        self.engine.git_status = lambda source, *args: {
            **original_status(source, *args),
            "configured": configured[0],
            "translation_commit": "checkpoint",
        }
        self.engine.audit_scope = lambda *_args: None
        self.engine.runtime_paths = lambda manifest: list(manifest["files"])

        def setup(_source, _options, _version, original, untranslated, manifest):
            # Git reads an untranslated game in place, not an unpacked copy,
            # and its baseline takes the reviewed patch's files.
            self.assertEqual((original, untranslated), ("", True))
            self.assertEqual(manifest, ["source.json"])
            configured[0] = True
            return self.engine.git_status(self.game)

        self.engine.git_setup = setup
        self.engine.checkpoint = Mock()
        self.engine.outside_edits = Mock()
        (self.root / "patch.zip").write_bytes(b"patch")
        self.engine.package = Mock(
            side_effect=lambda *_args, **_kwargs: {
                "path": str(self.root / "patch.zip"),
                "paths": [],
            }
        )
        self.engine.detect = lambda _source: "Other engine"
        job = {"project_id": self.identity, "id": "b" * 32}

        def operation(action, **arguments):
            return execute(
                self.engine,
                self.profile,
                job,
                {
                    "source": str(self.game),
                    "options": DEFAULTS,
                    "action": action,
                    "arguments": arguments,
                },
                lambda: False,
            )

        # An assistant records the game before its own tools change it, and
        # Git setup the prepared game. A game whose Git is set up holds
        # translation, so it is never recorded as the original.
        configured[0] = True
        self.assertFalse(operation("record_original")["recorded"])
        self.assertEqual(original_files.records(self.game), [])
        configured[0] = False
        self.assertTrue(operation("record_original")["recorded"])
        operation("git_setup", version="1.0", untranslated=True, manifest=manifest_path)
        kinds = [row.kind for row in original_files.records(self.game)]
        self.assertEqual(kinds, [original_files.FOUND, original_files.PREPARED])
        write_json(self.game / "source.json", {"line": "Yes."})
        # Injecting again starts from the prepared Japanese file, never from
        # the translated one the game now holds.
        write_json(self.game / WORK / "work/inject.json", ["source.json", "gone.dat"])
        base = operation(
            "baseline", files=WORK + "/work/inject.json", destination=WORK + "/work/ja"
        )
        self.assertEqual((base["files"], base["missing"]), (1, ["gone.dat"]))
        self.assertEqual(
            read_json(self.game / WORK / "work/ja/source.json"), {"line": "はい。"}
        )
        for destination, refusal in (
            (WORK + "/work/ja", "new or empty"),
            ("www/ja", "inside .dazedtl/len-method/work"),
        ):
            with self.assertRaisesRegex(ValueError, refusal):
                operation(
                    "baseline",
                    files=WORK + "/work/inject.json",
                    destination=destination,
                )
        (self.game / "js/plugins/DazedTL_Fixes.js").write_text(
            "// Fix\n", encoding="utf-8"
        )
        main.write_bytes(b"$plugins.push({});\n" + main.read_bytes())
        delivery.record(self.game, manifest_path, ["source.json"])
        operation("checkpoint", manifest=manifest_path, message="maps 1-20")
        change, named = self.engine.checkpoint.call_args.args[1:]
        self.assertEqual(
            (change.summary, change.stage, change.action),
            ("maps 1-20", "Assistant-led", "checkpoint"),
        )
        # DazedTL's own files join a manifest that leaves them out: Set up's
        # and the playtest's fixes with the main.js loading them.
        self.assertEqual(
            sorted(named),
            [
                "GameUpdate.bat",
                "js/main.js",
                "js/plugins/DazedTL_Fixes.js",
                "js/plugins/TranslationUpdateCheck.js",
                "source.json",
            ],
        )
        # Without a manifest it saves what waits in the patch.
        operation("checkpoint")
        self.assertEqual(self.engine.checkpoint.call_args.args[2], ())
        state = lifecycle(self.profile, self.identity)
        self.assertNotIn("checkpoint", state)
        self.assertNotIn("workspace_backup", state)
        # The worker refuses no build by its launch check, whatever it saw,
        # nor by a problem the assistant reported; the patch's record keeps
        # no look, which no screen shows.
        (self.game / "Game.exe").write_bytes(b"MZ")
        drawn = {
            "outcome": "seen",
            "summary": "Game.exe showed a window.",
            "window": {"caption": "Yes.", "width": 4, "height": 4, "seconds": 1.0},
            "picture": {"drawn": 0.9, "blank": False, "width": 4, "height": 4},
        }
        blank = {**drawn, "picture": {**drawn["picture"], "drawn": 0, "blank": True}}
        locked = {"outcome": "cannot-look", "summary": "Locked.", "hidden": True}
        for look, read, status in (
            (None, None, "not-looked"),
            (locked, None, "could-not-look"),
            (blank, None, "blank"),
            ({**drawn, "closed": True}, None, "closed"),
            (drawn, [], "not-shown"),
            (drawn, ["Yes."], "seen"),
        ):
            if look:
                with patch("dazedtl.game_launch.look", self.sight(look)):
                    launch_gate.run(
                        self.profile,
                        self.identity,
                        self.game,
                        "final",
                        ["Yes."],
                        "Game.exe",
                        ["source.json"],
                        lambda: False,
                        lambda _message: None,
                    )
            if read is not None:
                launch_gate.look(self.profile, self.identity, self.game, "final", read)
            operation("package")
            state = lifecycle(self.profile, self.identity)
            self.assertEqual(
                launch_gate.view(self.profile, self.identity, self.game)["steps"][-1][
                    "state"
                ],
                status,
            )
            self.assertNotIn("launch", state["delivery"])
        launch_gate.report(
            self.profile, self.identity, self.game, "It closes.", ["source.json"]
        )
        self.engine.outside_edits.reset_mock()
        operation("package")
        # Nor by a plugin's probes; a patch without one keeps none.
        delivered = lifecycle(self.profile, self.identity)["delivery"]
        self.assertIsNone(delivered["probes"])
        self.assertEqual(
            launch_gate.view(self.profile, self.identity, self.game)["problem"]["text"],
            "It closes.",
        )
        # Edits made outside DazedTL get their own checkpoint before the
        # package's.
        self.engine.outside_edits.assert_called_once()
        self.assertEqual(self.engine.checkpoint.call_args.args[1].action, "package")
        # Packaging takes the manifest QA was recorded for.
        other_manifest = WORK + "/work/other-patch.json"
        write_json(self.game / other_manifest, ["source.json"])
        operation("checkpoint", manifest=other_manifest)
        with self.assertRaisesRegex(ValueError, "runtime manifest before packaging"):
            operation("package")
        official = self.root / "new-official"
        official.mkdir()
        (official / "native.bin").write_bytes(b"new official bytes\r\n")
        staged = operation("stage_update", official=str(official), version="1.1")
        self.assertEqual(
            (Path(staged["official"]) / "native.bin").read_bytes(),
            b"new official bytes\r\n",
        )
        # The new release's files are kept in the game's Git as they came.
        update = original_files.records(self.game)[-1]
        self.assertEqual(
            (update.commit, update.kind, update.version),
            (staged["original"], original_files.UPDATE, "1.1"),
        )
        self.assertEqual(
            list(original_files.files(self.game, update.commit)), ["native.bin"]
        )
        # A staged patch compares only as a patch: as a complete game it
        # would remove every file it leaves out.
        patched = execute(
            self.engine,
            self.profile,
            {**job, "id": "c" * 32},
            {
                "source": str(self.game),
                "options": DEFAULTS,
                "action": "stage_update",
                "arguments": {
                    "official": str(official),
                    "version": "1.1",
                    "patch": True,
                },
            },
            lambda: False,
        )
        self.assertTrue(patched["patch"])
        store = self.service.jobs.store
        stage = store.create(
            self.identity,
            {"version": 1, "kind": "operation", "source": str(self.game)},
        )
        store.save(
            {**stage, "action": "stage_update", "status": "complete", "result": patched}
        )
        with self.assertRaisesRegex(ValueError, "staged as a patch"):
            self.service.operation(
                self.identity,
                "version_preview",
                {
                    "official": patched["official"],
                    "version": "1.1",
                    "patch_overlay": False,
                },
            )

    def test_runtime_changes_invalidate_delivery_even_if_qa_report_is_unchanged(self):
        with self.assertRaises(ValueError):
            self.service.operation(self.identity, "release_patch", {})
        # Progress and the helper's state say why QA's evidence isn't
        # current and that a report with QA complete records it again.
        self.engine.progress = lambda *_args, **_kwargs: {"phases": {"qa": "complete"}}
        again = "report progress with QA complete again"
        [missing] = self.service.state(self.identity)["warnings"]
        self.assertIn("No runtime QA evidence is recorded", missing)
        path = WORK + "/work/patch-files.json"
        write_json(self.game / path, ["source.json"])
        delivery.record(self.game, path, ["source.json"])
        delivery.verify(self.game, full=True)
        self.assertEqual(self.service.state(self.identity)["warnings"], [])
        write_json(self.game / "source.json", {"line": "Changed after review"})
        for full in (True, False):
            with self.assertRaisesRegex(ValueError, "changed after QA.*" + again):
                delivery.verify(self.game, full=full)
        [changed] = self.service.state(self.identity)["warnings"]
        self.assertIn(again, changed)
        # A runtime file taken away reads as changed, not as an error.
        (self.game / "source.json").unlink()
        for full in (True, False):
            with self.assertRaisesRegex(ValueError, again):
                delivery.verify(self.game, full=full)


class WolfPreparationTests(unittest.TestCase):
    def test_a_packed_wolf_game_is_unpacked_and_its_archive_set_aside(self):
        # A packed WOLF game read its loose Data only once Data.wolf was out
        # of the way, and the assistant unpacked it by hand before Git setup.
        from dazedtl.compatibility.translation import WOLF_ASIDE

        with TemporaryDirectory() as folder:
            game = Path(folder) / "game"
            data = Path(folder) / "packing"
            (data / "BasicData").mkdir(parents=True)
            (data / "BasicData" / "Game.dat").write_bytes(b"\x00game settings")
            (data / "MapData").mkdir()
            (data / "MapData" / "Title.mps").write_bytes(b"\x00title map")
            game.mkdir()
            (game / "Game.exe").write_bytes(b"MZ")
            from util import wolfdawn

            packed = wolfdawn.pack(data, game / "Data.wolf")
            self.assertEqual(packed.returncode, 0, packed.stderr)
            engine = TranslationEngine(Path(folder) / "profile")
            result = engine.wolf_prepare(game)
            self.assertEqual(
                (result["unpacked"], result["set_aside"]),
                (["Data.wolf"], f"{WOLF_ASIDE}/Data.wolf"),
            )
            self.assertEqual(
                (game / "Data/MapData/Title.mps").read_bytes(), b"\x00title map"
            )
            self.assertFalse((game / "Data.wolf").exists())
            self.assertTrue((game / WOLF_ASIDE / "Data.wolf").is_file())
            # Preparing again changes nothing.
            self.assertEqual(
                engine.wolf_prepare(game),
                {"unpacked": [], "plain": [], "set_aside": None},
            )
            # A Wolf Pro game's protected BasicData is listed as WolfDawn
            # writes it plain, in its own indented words.
            listing = wolfdawn.WolfResult(
                returncode=0,
                stdout="  BasicData/Game.dat: Wolf Pro 3.50 notice removed\n"
                "unprotect: 1 file(s) written plain\n",
                stderr="",
                argv=[],
            )
            with patch.object(wolfdawn, "unprotect", return_value=listing):
                self.assertEqual(
                    engine.wolf_prepare(game)["plain"], ["Data/BasicData/Game.dat"]
                )

    def test_a_retry_finishes_an_unpack_that_failed_part_way(self):
        # An unpack stopped by a full disk left files a retry read as done,
        # and the retry set Data.wolf aside over a game missing its maps.
        from util import wolfdawn

        with TemporaryDirectory() as folder:
            game, data = Path(folder) / "game", Path(folder) / "packing"
            (data / "BasicData").mkdir(parents=True)
            (data / "BasicData" / "Game.dat").write_bytes(b"\x00game settings")
            (data / "MapData").mkdir()
            (data / "MapData" / "Title.mps").write_bytes(b"\x00title map")
            game.mkdir()
            (game / "Game.exe").write_bytes(b"MZ")
            self.assertEqual(wolfdawn.pack(data, game / "Data.wolf").returncode, 0)
            engine = TranslationEngine(Path(folder) / "profile")

            def part_way(_archives, out, log_fn=None, **_options):
                (Path(out) / "Data/BasicData").mkdir(parents=True)
                (Path(out) / "Data/MapData").mkdir(parents=True)
                (Path(out) / "Data/MapData/Title.mps").write_bytes(b"\x00title map")
                return wolfdawn.WolfResult(4, "", "No space left on device", [])

            with (
                patch.object(wolfdawn, "unpack_all", part_way),
                self.assertRaisesRegex(ValueError, "could not unpack Data.wolf"),
            ):
                engine.wolf_prepare(game)
            self.assertTrue((game / "Data.wolf").is_file())
            engine.wolf_prepare(game)
            self.assertEqual(
                (game / "Data/BasicData/Game.dat").read_bytes(), b"\x00game settings"
            )
