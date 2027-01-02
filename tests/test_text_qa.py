"""Text QA's helper steps apply findings only through the app's publication."""

import hashlib
import json
import re
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from dazedtl.api.contracts.guided import TextQaCheck, TextQaStatus
from dazedtl.api.contracts.validation import _close_contracts
from dazedtl.translation import census, progress_report, qa_size
from dazedtl.translation.guided_context import GuidedContext
from dazedtl.translation.helper_command import helper_command
from dazedtl.translation.operations import census_path
from dazedtl.translation.project import WORK
from dazedtl.translation.result_checks import CHECK_FILE, CHECK_STEP, CHECK_VERSION
from dazedtl.translation.run_compiler import SCOPE_RULES
from dazedtl.translation.text_qa import (
    OUTSIDE_STEP,
    REVIEW_OFF,
    UNTRANSLATED_FILE,
    UNTRANSLATED_STEP,
    TextQA,
)
from pydantic import TypeAdapter
from util import rpgmaker_qa
from util.rpgmaker_qa_preflight import preflight


def fake_guided(folder, qa, method="guided"):
    calls = []
    jobs = {}

    def execute(_project_id, token):
        calls.append(("execute", token))
        jobs[token + "-job"] = {"status": "complete", "message": ""}
        return {"id": token + "-job"}

    def busy():
        # Guided refuses a game action while another runs (guided.idle).
        if guided.backend.operations.active:
            raise ValueError(
                "Finish or stop the current run before starting another action."
            )

    guided = SimpleNamespace(
        projects=SimpleNamespace(get=lambda _id: {"backend_id": "native"}),
        record=lambda _id: (
            {},
            {"id": "native", "source": str(folder), "data": str(Path(folder) / "data")},
        ),
        saved_form=lambda _id: {"text": {"focus": "release"}},
        qa_focus=lambda _id: "release",
        backend=SimpleNamespace(
            guided_text_state=lambda _native, _focus: {"qa": qa},
            operations=SimpleNamespace(jobs=jobs, active=""),
            workflows=SimpleNamespace(folder=lambda _id: Path(folder)),
        ),
        preview=lambda _id, action, _files, options: (
            busy() or calls.append(("preview", action, options)) or {"token": action}
        ),
        execute=execute,
        # The project's records, where no game file is.
        path=lambda _id, name: Path(folder) / ".dazedtl/records" / f"{name}.json",
        translation=SimpleNamespace(
            project=lambda _id: (
                {"method": method},
                SimpleNamespace(root=Path(folder), read=lambda: {"options": {}}),
            ),
            run=lambda _id, job: {"status": jobs[job]["status"], "message": ""},
            workspace=Path(folder) / "workspace",
            jobs=SimpleNamespace(
                store=SimpleNamespace(declined_sources=lambda _id: [])
            ),
        ),
    )
    return guided, calls


class TextQATests(unittest.TestCase):
    def test_the_copied_task_ends_the_guided_translation_with_tool_feedback(self):
        # Text QA, with MV/MZ's final check, is a Guided translation's last
        # assistant task, so it ends by asking for tool feedback.
        with (
            TemporaryDirectory() as folder,
            mock.patch(
                "dazedtl.compatibility.text.qa_handoff", return_value="QA's handoff\n"
            ),
        ):
            task = Path(folder) / "qa-task"
            guided, _calls = fake_guided(folder, {"task": str(task), "current": True})
            command = helper_command(guided.translation.workspace, "p", "feedback")
            launch = helper_command(guided.translation.workspace, "p", "launch-check")
            for engine in ("MVMZ", "ACE"):
                text = GuidedContext(guided).qa_task(
                    "p", {"id": "native", "engine": engine}
                )["text"]
                closing = text.split("\n## Tool feedback\n")
                self.assertEqual(len(closing), 2, engine)
                self.assertIn(f"run `{command}` and follow what it prints", closing[1])
                self.assertEqual("## Playtest" in closing[0], engine == "MVMZ")
                # On every engine it ends with a look at the finished build,
                # in Assistant-led's words, as MV/MZ's final check's last step
                # (the user, 2026-11-30: "Yes, on every engine"), and tells
                # the assistant how a problem it could not fix reaches the
                # user.
                self.assertRegex(
                    closing[0], f"LAUNCH (stands )?for `{re.escape(launch)}`"
                )
                self.assertIn(
                    "look at the finished build: LAUNCH --step final", closing[0]
                )
                self.assertIn('LAUNCH --step final --problem "<sentence>"', closing[0])

    def test_status_after_apply_names_images_drawing_a_corrected_line(self):
        # Corrections to lines an image also drew gave the assistant no hint
        # that the image needed rendering again.
        with TemporaryDirectory() as folder:
            qa = {
                "task": str(Path(folder) / "task"),
                "current": True,
                "applied": True,
                "message": "",
                "findings": [
                    {
                        "id": "QA-0001",
                        "source": "レッスン①の時間",
                        "correction": "Lesson① hour",
                        "state": "applied",
                    },
                    # A header fix changes no text an image draws.
                    {
                        "id": "QA-0002",
                        "kind": "source",
                        "source": "いらっしゃい",
                        "correction": "Owner · owner 0",
                        "state": "applied",
                    },
                    {
                        "id": "QA-0003",
                        "source": "a\nb",
                        "correction": "A\nB",
                        "lines": [
                            {"source": "a", "current": "", "correction": "A"},
                            {"source": "b", "current": "", "correction": "B"},
                        ],
                        "state": "applied",
                    },
                    {"id": "QA-0004", "source": "未", "correction": "Not yet"},
                ],
                "questions": [
                    {"id": "Q", "source": "問", "proposal": "Asked", "state": "applied"}
                ],
                "status": {"stage": "complete"},
            }
            guided, _calls = fake_guided(folder, qa)
            service = TextQA(guided)  # type: ignore[arg-type]
            asked = []
            service.pictures = lambda _id, lines: (
                asked.append(lines) or ["img/Title.png"]
            )
            state = service.run("project", "status")
            self.assertEqual(state["pictures"], ["img/Title.png"])
            self.assertTrue(state["next"].startswith("pictures lists"), state["next"])
            self.assertEqual(
                asked,
                [
                    [
                        ("レッスン①の時間", "Lesson① hour"),
                        ("a", "A"),
                        ("b", "B"),
                        ("問", "Asked"),
                    ]
                ],
            )

    def test_apply_publishes_every_finding_as_one_batch(self):
        # The assistant once applied corrections with engine commands that
        # wrote the game directly, so History could not restore them.
        with TemporaryDirectory() as folder:
            task = Path(folder) / "task"
            task.mkdir()
            (task / "task.json").write_text(
                json.dumps({"schema": rpgmaker_qa.TASK_SCHEMA}), encoding="utf-8"
            )
            (task / "checkpoint.json").write_text(
                json.dumps({"schema": rpgmaker_qa.CHECKPOINT_SCHEMA}), encoding="utf-8"
            )
            qa = {
                "task": str(task),
                "current": True,
                "applied": False,
                "message": "",
                "findings": [{"id": "QA-0001"}, {"id": "QA-0002"}],
                "questions": [{"id": "Map001.json#/1", "proposal": "Better."}],
                "status": {"stage": "complete"},
            }
            guided, calls = fake_guided(folder, qa)
            service = TextQA(guided)  # type: ignore[arg-type]
            # An open question waits for the user's answer, given in the app.
            with self.assertRaisesRegex(ValueError, "user's choice"):
                service.run("project", "apply")
            service.run("project", "choose", question="Map001.json#/1", choice="use")
            # The task keeps the answer, where its ledger reads it.
            self.assertEqual(rpgmaker_qa.answers(task), {"Map001.json#/1": "use"})
            qa["questions"][0]["choice"] = "use"
            applied = service.run("project", "apply")
            # The job reports its end before its worker exits; the next step
            # waits for the worker, so the apply still reads as running.
            guided.backend.operations.active = applied["operation"]["id"]
            self.assertEqual(
                service.run("project", "status")["operation"]["status"], "running"
            )
            # The assistant's apply while the user's from the app still runs
            # joins it, and its caller waits for that one's result.
            joined = service.run("project", "apply")
            self.assertEqual(joined["operation"]["id"], applied["operation"]["id"])
            self.assertEqual(joined["operation"]["status"], "running")
            guided.backend.operations.active = ""
            # The apply is its own checkpoint; an assistant started before
            # then still saves one, which changes nothing.
            state = service.run("project", "checkpoint")
            self.assertEqual(
                calls,
                [
                    (
                        "preview",
                        "qa_apply",
                        {
                            "focus": "release",
                            "task": str(task),
                            "findings": ["QA-0001", "QA-0002"],
                            "proposals": ["Map001.json#/1"],
                        },
                    ),
                    ("execute", "qa_apply"),
                ],
            )
            self.assertEqual(state["operation"]["kind"], "apply")
            # Applied findings are not applied twice.
            qa["applied"] = True
            for row in qa["findings"] + qa["questions"]:
                row["state"] = "applied"
            with self.assertRaisesRegex(ValueError, "already applied"):
                service.run("project", "apply")
            # A follow-up round after the apply applies only its own finding;
            # the task read as applied, so it never applied.
            qa["applied"] = False
            qa["findings"].append({"id": "QA-0003"})
            service.run("project", "apply")
            self.assertEqual(calls[-2][2]["findings"], ["QA-0003"])
            self.assertEqual(calls[-2][2]["proposals"], [])
            qa["applied"] = True
            qa["findings"][-1]["state"] = "applied"
            # Undo's reply meets the helper contract; one that did not made
            # the page report a finished undo as failed before its checkpoint.
            undone = service.run("project", "undo", findings=["QA-0001"])
            _close_contracts()
            TypeAdapter(TextQaStatus).validate_json(json.dumps(undone), strict=True)
            self.assertEqual(undone["operation"]["kind"], "undo")
            # Apply again runs an apply batch of its own.
            again = service.run("project", "reapply", findings=["QA-0001"])
            TypeAdapter(TextQaStatus).validate_json(json.dumps(again), strict=True)
            self.assertEqual(
                calls[-2],
                (
                    "preview",
                    "qa_apply",
                    {
                        "focus": "release",
                        "task": str(task),
                        "findings": ["QA-0001"],
                        "proposals": [],
                    },
                ),
            )
            # A task the app can't read sent the assistant to prepare again,
            # which returned it, apply said to finish review and undo failed
            # without a reason; each names the task and its error instead.
            qa.clear()
            qa.update(
                current=False,
                applied=False,
                message="DazedTL isn't allowed to read this QA task's files.",
                findings=[],
                questions=[],
                status={},
                unreadable={"path": str(task), "error": "PermissionError: denied"},
            )
            step = service.run("project", "status")["next"]
            self.assertIn(f"{task}: PermissionError: denied", step)
            for step_name in ("apply", "undo"):
                with self.assertRaises(ValueError) as refused:
                    service.run("project", step_name, findings=["QA-0001"])
                self.assertEqual(str(refused.exception), step)

    def test_start_over_waits_for_running_steps_and_clears_the_playtest_if_asked(
        self,
    ):
        # A task stuck in review offered only Copy QA task, and preparing
        # again resumed it; starting over must not race a running step.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            qa = {
                "current": False,
                "applied": False,
                "status": {},
                "findings": [],
                "questions": [],
                "message": "No QA task prepared for this focus.",
            }
            guided, _calls = fake_guided(folder, qa)
            operations = guided.backend.operations
            operations.lock = threading.Lock()
            operations.running = lambda: bool(operations.active)
            service = TextQA(guided)  # type: ignore[arg-type]
            pointer = root / "text-qa-release.json"
            playtest = root / "playtest.json"
            stops = root / "playtest-stops.json"

            def prepared(key):
                task = root / "text-qa/project/release" / key
                task.mkdir(parents=True)
                pointer.write_text(json.dumps({"task": str(task)}), encoding="utf-8")
                for path in (playtest, stops, root / "playtest/report/report.json"):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("{}", encoding="utf-8")
                return task

            task = prepared("a" * 16)
            operations.jobs["play"] = {"label": "Play the game"}
            operations.active = "play"
            with self.assertRaisesRegex(ValueError, "Wait for Play the game"):
                service.start_over("project", True)
            self.assertTrue(pointer.exists() and task.is_dir() and playtest.exists())
            operations.active = ""
            state = service.start_over("project")
            self.assertFalse(pointer.exists() or task.exists())
            self.assertTrue(task.with_name(task.name + "-discarded").is_dir())
            self.assertEqual(state["next"], "Run qa --prepare.")
            # The playtest's results stay unless the user clears them; its
            # saved stops stay either way.
            self.assertTrue(playtest.exists())
            prepared("b" * 16)
            service.start_over("project", True)
            self.assertFalse(playtest.exists() or (root / "playtest").exists())
            self.assertTrue(stops.exists())
            with self.assertRaisesRegex(ValueError, "No QA task"):
                service.start_over("project")

    def test_assistant_led_start_over_reopens_the_assistants_qa(self):
        # After a start over, Progress kept the assistant's report of QA as
        # done, and a resumed assistant could go on to Patch unreviewed.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            qa = {
                "current": False,
                "applied": False,
                "status": {},
                "findings": [],
                "questions": [],
                "message": "No QA task prepared for this focus.",
            }
            guided, _calls = fake_guided(folder, qa, method="len")
            published = []
            guided.translation.engine = SimpleNamespace(
                progress=lambda _source, _options, report: published.append(report)
            )
            guided.backend.operations.lock = threading.Lock()
            guided.backend.operations.running = lambda: False
            task = root / "text-qa/project/release" / ("a" * 16)
            task.mkdir(parents=True)
            (root / "text-qa-release.json").write_text(
                json.dumps({"task": str(task)}), encoding="utf-8"
            )
            phases = ("translation", "injection", "qa", "patch")
            kept = progress_report.kept(guided.translation.workspace, "project")
            kept.parent.mkdir(parents=True)
            kept.write_text(
                json.dumps(
                    {
                        "version": progress_report.VERSION,
                        "report": {
                            "phase": "patch",
                            "phases": dict.fromkeys(phases, "complete"),
                        },
                    }
                ),
                encoding="utf-8",
            )
            TextQA(guided).start_over("project")  # type: ignore[arg-type]
            report = json.loads(kept.read_text(encoding="utf-8"))["report"]
            self.assertEqual(published, [report])
            self.assertEqual(report["phase"], "qa")
            self.assertEqual(
                report["next_action"],
                "Check the game's files again, then continue from QA.",
            )
            self.assertEqual(
                report["phases"],
                {
                    "translation": "complete",
                    "injection": "complete",
                    "qa": "active",
                    "patch": "pending",
                },
            )

    def test_a_failed_capture_is_a_named_skip_not_a_recapture_loop(self):
        # A capture of the game's screens that failed read as one whose
        # plugins changed, so every qa --prepare during review said to run
        # qa --prepare again, and an orchestrator never got to review
        # (assistant-released, 2026-12-02).
        with TemporaryDirectory() as folder:
            task = Path(folder) / "task"
            (task / "interface" / "round-1").mkdir(parents=True)
            error = "The game folder has no RPG Maker engine scripts to play."
            qa = {
                "task": str(task),
                "current": True,
                "applied": False,
                "message": "",
                "findings": [],
                "questions": [],
                "status": {
                    "stage": "screen",
                    "interface": {"captured": 0, "error": error},
                },
            }
            guided, _calls = fake_guided(folder, qa, method="len")
            service = TextQA(guided)  # type: ignore[arg-type]
            review = (
                "Not captured: the game's screens. "
                + error
                + " QA reviews the text without them. Review with the task "
                "README's commands until status reports complete."
            )
            # The game has no plugins: the empty digest, which a capture
            # records as it fails, as one before did not.
            for tried in (None, hashlib.sha256().hexdigest()):
                (task / "interface" / "capture.json").write_text(
                    json.dumps(
                        {
                            "round": 1,
                            "folder": "round-1",
                            "summary": {"captured": 0, "error": error},
                            "plugins_sha256": tried,
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(service.run("project", "status")["next"], review)
                self.assertEqual(service.review_step("project")["step"], "review")
            # Once a fix changes the plugins, preparing again tries again.
            (Path(folder) / "js").mkdir()
            (Path(folder) / "js/plugins.js").write_text("", encoding="utf-8")
            self.assertIn("plugins changed", service.run("project", "status")["next"])

    def test_assistant_led_status_lists_labels_qa_cannot_correct(self):
        # Once the Text QA page stopped listing them, nothing told an
        # Assistant-led assistant about plugin labels the capture found
        # squeezed, and no task of its own shortens them.
        with TemporaryDirectory() as folder:
            task = Path(folder) / "task"
            screens = task / "interface" / "round-1"
            screens.mkdir(parents=True)
            # A capture of the game as it is, which has no plugins.
            capture = {
                "round": 1,
                "folder": "round-1",
                "summary": {},
                "plugins_sha256": hashlib.sha256().hexdigest(),
            }
            (task / "interface" / "capture.json").write_text(
                json.dumps(capture), encoding="utf-8"
            )
            (screens / "screens.json").write_text(
                json.dumps(
                    {
                        "screens": [
                            {
                                "title": "Menu",
                                "file": "menu.png",
                                "labels": [
                                    {"text": "Adventure Records", "squeezed": 0.8},
                                    {"text": "Items"},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (task / "inventory.json").write_text(
                json.dumps({"records": [], "clusters": []}), encoding="utf-8"
            )
            qa = {
                "task": str(task),
                "current": True,
                "applied": False,
                "message": "",
                "findings": [],
                "questions": [],
                "status": {"stage": "screen"},
            }
            guided, _calls = fake_guided(folder, qa, method="len")
            state = TextQA(guided).run("project", "status")  # type: ignore[arg-type]
            _close_contracts()
            TypeAdapter(TextQaStatus).validate_json(json.dumps(state), strict=True)
            self.assertEqual(
                state["labels"],
                [
                    {
                        "text": "Adventure Records",
                        "title": "Menu",
                        "capture": str(screens / "menu.png"),
                        "squeezed": 0.8,
                    }
                ],
            )
            self.assertIn("Before qa --apply", state["next"])
            self.assertNotIn("captures them again", state["next"])
            # The assistant's own fixes change the game's plugins during
            # review, which leaves the text QA reviews current: preparing
            # again captures the screens again and keeps the review.
            (Path(folder) / "js").mkdir()
            (Path(folder) / "js" / "plugins.js").write_text("[]", encoding="utf-8")
            state = TextQA(guided).run("project", "status")  # type: ignore[arg-type]
            self.assertIn("run qa --prepare, which captures them again", state["next"])
            # A capture taken again after the corrections change the game's
            # text needs a fresh task, so applied QA lists none; Guided's
            # Plugin files shortens them itself.
            qa["applied"] = True
            self.assertNotIn("labels", TextQA(guided).run("project", "status"))  # type: ignore[arg-type]
            qa["applied"] = False
            guided, _calls = fake_guided(folder, qa)
            state = TextQA(guided).run("project", "status")  # type: ignore[arg-type]
            self.assertNotIn("labels", state)
            self.assertNotIn("Before qa --apply", state["next"])

    def test_assistant_led_status_sends_never_translated_text_to_extraction(self):
        # QA's report of Japanese no line covered only asked the assistant to
        # name it, so text its own extractor or injector missed shipped while
        # coverage read complete.
        with TemporaryDirectory() as folder:
            game = Path(folder) / "game"
            (game / "data").mkdir(parents=True)
            (game / "js").mkdir()

            def message(*lines):
                return [{"code": 401, "parameters": [line]} for line in lines]

            def write_game(hello, welcome):
                (game / "data/Map001.json").write_text(
                    json.dumps(
                        {
                            "displayName": "",
                            "events": [
                                None,
                                {
                                    "name": "EV001",
                                    "pages": [
                                        {
                                            "list": [
                                                *message(hello),
                                                *message("さようなら"),
                                                {"code": 0, "parameters": []},
                                            ]
                                        }
                                    ],
                                },
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                plugins = [
                    {"name": "TitleMessage", "parameters": {"text": welcome}},
                    # A face file, which the census sets aside itself.
                    {"name": "Faces", "parameters": {"faceName": "主人公"}},
                    # A note the assistant's scope rule sets aside.
                    {"name": "Debug", "parameters": {"memo": "テスト用"}},
                ]
                (game / "js/plugins.js").write_text(
                    "var $plugins =\n"
                    + json.dumps(
                        [{**plugin, "status": True} for plugin in plugins],
                        ensure_ascii=False,
                    )
                    + ";\n",
                    encoding="utf-8",
                )

            write_game("こんにちは", "ようこそ")
            files = {
                name: (game / name).read_bytes()
                for name in ("data/Map001.json", "js/plugins.js")
            }
            workspace = Path(folder) / "workspace"
            counted = census_path(workspace, "project")
            counted.parent.mkdir(parents=True)
            counted.write_text(
                json.dumps(
                    census.scan(sorted(files), files.__getitem__, None),
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            rules = game / SCOPE_RULES
            rules.parent.mkdir(parents=True)
            rules.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "rules": [
                            {
                                "kind": "rpgmaker:plugins",
                                "field": "Debug/*",
                                "reason": "not_displayed",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            task = Path(folder) / "task"
            task.mkdir()
            (task / "task.json").write_text(
                json.dumps({"schema": rpgmaker_qa.TASK_SCHEMA}), encoding="utf-8"
            )

            def prepare():
                (task / "preflight.json").write_text(
                    json.dumps(preflight(game / "data", {"records": []})),
                    encoding="utf-8",
                )

            prepare()
            qa = {
                "task": str(task),
                "current": True,
                "applied": False,
                "message": "",
                "findings": [],
                "questions": [],
                "status": {"stage": "screen"},
            }
            guided, _calls = fake_guided(game, qa, method="len")
            guided.translation.workspace = workspace
            # The assistant declined the line it would not translate.
            guided.translation.jobs.store.declined_sources = lambda _id: ["さようなら"]
            service = TextQA(guided)  # type: ignore[arg-type]
            state = service.run("project", "status")
            _close_contracts()
            TypeAdapter(TextQaStatus).validate_json(json.dumps(state), strict=True)
            self.assertEqual(state["untranslated"], 2)
            self.assertTrue(state["next"].startswith(UNTRANSLATED_STEP))
            listed = json.loads((game / UNTRANSLATED_FILE).read_text(encoding="utf-8"))
            self.assertEqual(
                [(row["file"], row["pointer"]) for row in listed["texts"]],
                [
                    ("data/Map001.json", "/events/1/pages/0/list/0/parameters/0"),
                    ("js/plugins.js", "/TitleMessage/text"),
                ],
            )
            # Once both are translated and QA reads the game again, the step
            # ends: what the census sets aside and the declined line stay
            # reported only.
            write_game("Hello", "Welcome")
            prepare()
            state = service.run("project", "status")
            self.assertNotIn("untranslated", state)
            self.assertNotIn(UNTRANSLATED_STEP, state["next"])
            self.assertFalse((game / UNTRANSLATED_FILE).exists())
            self.assertEqual(
                sum(
                    source["count"]
                    for source in json.loads(
                        (task / "preflight.json").read_text(encoding="utf-8")
                    )["sources"]
                ),
                3,
            )
            # Guided's user translates the report's text through Event text
            # or Plugin files.
            write_game("こんにちは", "ようこそ")
            prepare()
            guided.translation.project = lambda _id: ({"method": "guided"}, game)
            self.assertNotIn("untranslated", TextQA(guided).run("project", "status"))  # type: ignore[arg-type]

    def test_check_lists_text_only_hits_on_engines_text_qa_cannot_read(self):
        # Text QA refuses engines other than RPG Maker, so a WOLF or
        # TyranoScript game's glossary misses and changed numbers reached
        # its patch without any tool check.
        with TemporaryDirectory() as folder:
            game = Path(folder)
            (game / "tyrano").mkdir()
            glossary = game / ".dazedtl/glossary.txt"
            glossary.parent.mkdir()
            glossary.write_text(
                "エルフの森 (Elven Woods)\nミナ (Mina) - Female\n", encoding="utf-8"
            )

            def row(unit, source, translation=None):
                value = {"batch": "scene-1", "source_id": unit, "source": source}
                if translation is not None:
                    value.update(
                        translation=translation,
                        translated_from_sha256=hashlib.sha256(
                            source.encode("utf-8")
                        ).hexdigest(),
                        request_sha256="a" * 64,
                    )
                return value

            def export(*rows):
                part = WORK + "/work/translation-units/part-0001.json"
                (game / part).parent.mkdir(parents=True, exist_ok=True)
                (game / part).write_text(
                    json.dumps({"units": list(rows)}, ensure_ascii=False),
                    encoding="utf-8",
                )
                (game / WORK / "work/translation-units.json").write_text(
                    json.dumps({"complete": True, "parts": [part], "version": 3}),
                    encoding="utf-8",
                )

            welcome = row(
                "first/1", "エルフの森へようこそ。", "Welcome to the Elf Forest."
            )
            price = row("first/2", "宿代は100ゴールドだよ。", "The inn costs 10 gold.")
            label = row("first/3", "【噂Lv】3", "[Rumor Lv.]3")
            export(
                welcome,
                price,
                label,
                row("first/4", "はい。", "Yes."),
                row("first/5", "いいえ。"),
                # A pronoun against the glossary's gender, and a censor mask
                # spelled out.
                row("first/6", "ミナは剣を抜いた。", "Mina drew his sword."),
                row("first/7", "ま〇こ", "pussy"),
                # Ordinary English: growth past 3x, a count as a word, and a
                # number spelled out (912, 201 false hits on Alegria).
                row(
                    "first/8",
                    "全体に大ダメージを与える。",
                    "Deals heavy damage to every enemy on the entire field.",
                ),
                row("first/9", "1度だけだよ。", "Only once."),
                row("first/10", "25人もいる。", "There are twenty-five of them."),
            )
            guided, _calls = fake_guided(game, {}, method="len")
            guided.translation.settings = SimpleNamespace(
                language=lambda: "English", source_language=lambda: "Japanese"
            )
            service = TextQA(guided)  # type: ignore[arg-type]
            state = service.check("project")
            _close_contracts()
            TypeAdapter(TextQaCheck).validate_json(json.dumps(state), strict=True)
            # Text QA's review reads these units and judges each pronoun
            # slip, so qa --check leaves them to it: on Alegria 1,282 slips
            # reached the assistant as hits, all about people the glossary
            # does not name.
            reviewed = {
                "censor-mask-mismatch": 1,
                "glossary": 1,
                "lint:level-tag-spacing": 1,
                "visible-number-mismatch": 1,
            }
            self.assertEqual(
                (state["lines"], state["open"], state["rules"]), (9, 4, reviewed)
            )
            guided.qa_focus = lambda _id: None
            state = service.check("project")
            self.assertEqual(
                (state["open"], state["rules"]),
                (5, {**reviewed, "gender-pronoun": 1}),
            )
            self.assertEqual(state["next"], CHECK_STEP)
            report = json.loads((game / CHECK_FILE).read_text(encoding="utf-8"))
            self.assertEqual(report["basis"]["version"], CHECK_VERSION)
            found = {hit["rule"]: hit for hit in report["hits"]}
            self.assertEqual(
                found["glossary"]["terms"], [["エルフの森", "Elven Woods"]]
            )
            self.assertEqual(
                found["lint:level-tag-spacing"]["proposed"], "[Rumor Lv.] 3"
            )
            self.assertEqual(
                found["gender-pronoun"]["pronouns"], [["Mina", "Female", "his"]]
            )
            self.assertEqual(
                found["visible-number-mismatch"]["units"],
                [{"unit": "first/2", "batch": "scene-1", "request_sha256": "a" * 64}],
            )
            # The assistant answers a line it finds right, and the answer
            # stays while the line does.
            answers = {found["lint:level-tag-spacing"]["id"]: "The game writes it so."}
            self.assertEqual(service.check("project", answers)["open"], 4)
            self.assertEqual(service.check("project")["answered"], 1)
            with self.assertRaisesRegex(ValueError, "No current hit"):
                service.check("project", {"0" * 16: "Right."})
            # Its corrections leave no hit open.
            export(
                {**welcome, "translation": "Welcome to the Elven Woods."},
                {**price, "translation": "The inn costs 100 gold."},
                label,
            )
            state = service.check("project")
            self.assertEqual((state["hits"], state["open"]), (1, 0))
            # Text QA reads RPG Maker games itself.
            guided.qa_focus = lambda _id: "release"
            (game / "tyrano").rmdir()
            (game / "data").mkdir()
            (game / "data/System.json").write_text("{}", encoding="utf-8")
            (game / "js").mkdir()
            (game / "js/plugins.js").write_text("var $plugins = [];", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "qa --prepare"):
                service.check("project")
            # With the review off in Options, these checks are all that run
            # there: the helper prepares no review and says so.
            guided.qa_focus = lambda _id: None
            self.assertEqual(service.check("project")["hits"], 1)
            for step in ("prepare", "apply", "choose"):
                with self.subTest(step=step), self.assertRaises(ValueError) as off:
                    service.run("project", step)
                self.assertEqual(str(off.exception), REVIEW_OFF)
            guided.backend.guided_text_state = lambda _native, _focus: {
                "qa": {
                    "current": False,
                    "applied": False,
                    "status": {},
                    "findings": [],
                    "questions": [],
                    "message": "",
                }
            }
            state = service.run("project", "status")
            TypeAdapter(TextQaStatus).validate_json(json.dumps(state), strict=True)
            self.assertEqual((state["focus"], state["next"]), ("checks", REVIEW_OFF))

    def test_status_names_translated_units_its_review_leaves_out(self):
        # Text QA's review of an RPG Maker game reads its data files alone,
        # so dialogue a plugin read from a CSV of its own, 87% of a user's
        # game, was never reviewed while qa --status read complete, applied
        # and current, and qa --check refused (Alvatia, 2026-12-02).
        from util.rpgmaker_qa_manifest import build_manifest

        with TemporaryDirectory() as folder:
            game = Path(folder) / "game"
            (game / "data").mkdir(parents=True)
            (game / "js").mkdir()

            def files(hello, price):
                line = {"code": 401, "parameters": [hello]}
                if hello != "こんにちは":
                    line["_original"] = "こんにちは"
                (game / "data/Map001.json").write_text(
                    json.dumps(
                        {"events": [None, {"pages": [{"list": [line]}]}]},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (game / "js/plugins.js").write_text(
                    "var $plugins =\n"
                    + json.dumps(
                        [
                            {
                                "name": "Shop",
                                "status": True,
                                "parameters": {"text": price},
                            }
                        ],
                        ensure_ascii=False,
                    )
                    + ";\n",
                    encoding="utf-8",
                )
                return {
                    name: (game / name).read_bytes()
                    for name in ("data/Map001.json", "js/plugins.js")
                }

            original = files("こんにちは", "宿代は100ゴールドだよ。")
            workspace = Path(folder) / "workspace"
            counted = census_path(workspace, "project")
            counted.parent.mkdir(parents=True)
            counted.write_text(
                json.dumps(
                    census.scan(sorted(original), original.__getitem__, None),
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            # Both translated and written, the price by the assistant's own
            # injector, outside the data files Text QA reads.
            files("Hello.", "The inn costs 10 gold.")
            (game / "data/System.json").write_text("{}", encoding="utf-8")
            # The review's task, which the game's workspace names.
            task = game / "text-qa/project/task"
            task.mkdir(parents=True)
            (task / "inventory.json").write_text(
                json.dumps(build_manifest(game / "data", "release")),
                encoding="utf-8",
            )
            (game / "text-qa-release.json").write_text(
                json.dumps({"task": str(task)}), encoding="utf-8"
            )

            def export(price):
                rows = [
                    ("Map001/1", "こんにちは", "Hello."),
                    ("js/plugins.js#/Shop/text", "宿代は100ゴールドだよ。", price),
                ]
                part = WORK + "/work/translation-units/part-0001.json"
                (game / part).parent.mkdir(parents=True, exist_ok=True)
                (game / part).write_text(
                    json.dumps(
                        {
                            "units": [
                                {
                                    "batch": "scene-1",
                                    "source_id": unit,
                                    "source": source,
                                    "translation": english,
                                    "request_sha256": "a" * 64,
                                }
                                for unit, source, english in rows
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (game / WORK / "work/translation-units.json").write_text(
                    json.dumps({"complete": True, "parts": [part], "version": 3}),
                    encoding="utf-8",
                )

            export("The inn costs 10 gold.")
            qa = {
                "task": str(task),
                "current": True,
                "applied": True,
                "message": "",
                "findings": [],
                "questions": [],
                "status": {"stage": "complete"},
            }
            guided, _calls = fake_guided(game, qa, method="len")
            guided.translation.workspace = workspace
            guided.translation.settings = SimpleNamespace(
                language=lambda: "English", source_language=lambda: "Japanese"
            )
            service = TextQA(guided)  # type: ignore[arg-type]
            state = service.run("project", "status")
            _close_contracts()
            TypeAdapter(TextQaStatus).validate_json(json.dumps(state), strict=True)
            outside = {"units": 1, "files": [{"file": "js/plugins.js", "units": 1}]}
            self.assertEqual((state["outside"], state["next"]), (outside, OUTSIDE_STEP))
            self.assertIn("leaves out 1 unit your run", service.unfinished("project"))
            # The Text QA tab reads it without reading the game's text.
            self.assertEqual(service.outside_saved("project"), outside)
            # qa --check checks that unit alone, and its hit waits.
            checked = service.check("project")
            self.assertEqual((checked["lines"], checked["open"]), (1, 1))
            state = service.run("project", "status")
            self.assertEqual(
                (state["outside"]["open"], state["next"]), (1, OUTSIDE_STEP)
            )
            # Once the assistant corrects it, QA is done.
            export("The inn costs 100 gold.")
            self.assertEqual(service.check("project")["open"], 0)
            state = service.run("project", "status")
            self.assertEqual(
                (state["outside"]["open"], state["next"]),
                (0, "Findings are applied; report the qa phase complete."),
            )
            self.assertEqual(service.unfinished("project"), "")
            self.assertEqual(service.outside_saved("project"), {**outside, "open": 0})

    def test_assistant_led_qa_is_unfinished_while_its_task_is_stale_or_in_review(
        self,
    ):
        # A line translated again after Text QA's apply replaced its
        # correction, and qa --status still said to report the qa phase
        # complete, which the report then took (assistant-released,
        # 2026-12-02); so did a report while the review was still running.
        with TemporaryDirectory() as folder:
            qa = {
                "task": str(Path(folder) / "task"),
                "current": False,
                "applied": True,
                "message": "The game text changed since this QA task was prepared.",
                "findings": [{"id": "QA-0001", "state": "applied"}],
                "questions": [],
                "status": {"stage": "complete"},
            }
            guided, _calls = fake_guided(folder, qa, method="len")
            service = TextQA(guided)  # type: ignore[arg-type]
            stale = qa["message"] + " Run qa --prepare."
            self.assertEqual(service.run("project", "status")["next"], stale)
            self.assertEqual(
                service.unfinished("project"),
                "Text QA's review isn't finished, so the qa phase isn't complete: "
                + stale,
            )
            # The orchestrator prepares the review again.
            self.assertEqual(service.review_step("project")["step"], "prepare")
            # A review still running holds the report too.
            qa.update(current=True, applied=False, status={"stage": "deep"})
            self.assertIn("Review with the task README", service.unfinished("project"))
            # A current, applied task is finished.
            qa.update(applied=True, status={"stage": "complete"})
            self.assertEqual(service.unfinished("project"), "")
            # With the review on and no task ever prepared, qa --status says
            # to prepare one, and the report waits for it (2026-12-02), even
            # before a QA step opened the game's workspace, which the report
            # leaves unopened; with the review off, it goes through.
            none = {
                "current": False,
                "applied": False,
                "message": "No QA task prepared for this focus.",
                "findings": [],
                "questions": [],
                "status": {},
            }
            guided, _calls = fake_guided(folder, none, method="len")
            service = TextQA(guided)  # type: ignore[arg-type]
            missing = (
                "Text QA's review isn't finished, so the qa phase isn't complete: "
                "Run qa --prepare."
            )
            self.assertEqual(
                service.run("project", "status")["next"], "Run qa --prepare."
            )
            self.assertEqual(service.unfinished("project"), missing)
            for game in ("data", "js"):
                (Path(folder) / game).mkdir()
            (Path(folder) / "data/System.json").write_text("{}", encoding="utf-8")
            (Path(folder) / "js/plugins.js").write_text("", encoding="utf-8")
            guided.projects = SimpleNamespace(get=lambda _id: {"source": folder})
            guided.open = mock.Mock(side_effect=AssertionError("opened"))
            self.assertEqual(service.unfinished("project"), missing)
            guided.qa_focus = lambda _id: None
            self.assertEqual(service.unfinished("project"), "")
            guided.projects = SimpleNamespace(get=lambda _id: {"backend_id": "native"})
            self.assertEqual(service.unfinished("project"), "")
            # Guided's applied task stands through later edits.
            guided, _calls = fake_guided(folder, {**qa, "current": False}, "guided")
            self.assertEqual(
                TextQA(guided).run("project", "status")["next"],  # type: ignore[arg-type]
                "Findings are applied; report the qa phase complete.",
            )

    def test_size_counts_what_each_focus_reviews_from_either_source(self):
        # Neither method said how much of the game a review reads before it
        # started, though a full review of a big game takes much of an
        # assistant plan's usage.
        def say(original, text):
            return {
                "code": 401,
                "indent": 0,
                "parameters": [text],
                "_original": original,
            }

        def page(*commands):
            return {"list": [*commands, {"code": 0, "indent": 0, "parameters": []}]}

        def entry(file, location, kind, code=None):
            field = (
                f"events/*/pages/*/list/*[code={code}]/parameters/0"
                if code
                else "*/name"
            )
            return {"file": file, "location": location, "kind": kind, "field": field}

        dialogue = {"lines": 3, "scenes": 2}
        expected = {
            "release": {"lines": 4, "scenes": 2},
            "database": {"lines": 1, "scenes": 0},
            "dialogue": dialogue,
            "risky-codes": {"lines": 0, "scenes": 0},
        }
        with TemporaryDirectory() as folder:
            data = Path(folder) / "data"
            data.mkdir()
            self.assertEqual(qa_size.of_game(data)["focuses"], None)
            (data / "Map001.json").write_text(
                json.dumps(
                    {
                        "events": [
                            None,
                            {
                                "id": 1,
                                "pages": [
                                    page(say("はい", "Yes."), say("いいえ", "No.")),
                                    page(say("またね", "Bye.")),
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (data / "Actors.json").write_text(
                json.dumps(
                    [None, {"id": 1, "name": "Hero", "_original": {"name": "勇者"}}]
                ),
                encoding="utf-8",
            )
            # Guided counts the game's translated text as Text QA reads it.
            self.assertEqual(
                qa_size.of_game(data), {"counting": False, "focuses": expected}
            )
            # Assistant-led counts its census of the original game the same
            # way, VX Ace's data and all, but not the plugins QA can't read.
            map_line = "events/1/pages/{}/list/{}/parameters/0"
            rows = [
                entry("data/Map001.json", map_line.format(0, 0), "rpgmaker:map", 401),
                entry("data/Map001.json", map_line.format(0, 1), "rpgmaker:map", 401),
                entry("Data/Map002.rvdata2", map_line.format(0, 0), "rgss:map", 401),
                entry("data/Actors.json", "1/name", "rpgmaker:database:Actors"),
                entry("js/plugins/Menu.js", "3:4", "js:plugin"),
                entry("Data/Scripts.rvdata2", "0:1", "rgss:scripts"),
            ]
            path = Path(folder) / "census.json"
            path.write_text(json.dumps({"entries": rows}), encoding="utf-8")
            self.assertEqual(qa_size.of_census(path)["focuses"], expected)
            self.assertEqual(
                qa_size.of_census(Path(folder) / "none.json"),
                {"counting": False, "focuses": None},
            )
            # A big game is counted off the request, which reads as counting
            # until it ends.
            path.write_text(json.dumps({"entries": rows[:1]}), encoding="utf-8")
            with mock.patch.object(qa_size, "INLINE_BYTES", 0):
                self.assertEqual(qa_size.of_census(path)["counting"], True)
                for _ in range(500):
                    size = qa_size.of_census(path)
                    if not size["counting"]:
                        break
                    threading.Event().wait(0.01)
            self.assertEqual(size["focuses"]["dialogue"], {"lines": 1, "scenes": 1})

    def test_apply_leaves_out_every_finding_that_writes_a_hand_edited_line(self):
        # Findings that agree on a place share one operation, the first's
        # (correction_map): an apply that left only that one out, for the
        # user's edit of a header's name, would make the second's operation
        # and write over the edit.
        import shutil
        from types import ModuleType
        from unittest.mock import patch

        from dazedtl.compatibility import text
        from dazedtl.translation import hand_edits, publication
        from util.qa import schema
        from util.rpgmaker_qa_manifest import build_manifest

        from tests.engine import replaced_modules

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "game"
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", game)
            folder = root / "workspace"
            task = folder / "task"
            inventory = build_manifest(game / "data", "release")
            held = ["", 0, 0, 2, "村長"]
            twins = [
                {
                    "id": identity,
                    "kind": "show-text",
                    "file": "Map001.json",
                    "pointer": "/events/1/pages/0/list/0/parameters",
                    "current_parameters": held,
                    "parameters": [*held[:4], "Chief"],
                    "nameplate_identity": "",
                }
                for identity in ("QA-0001", "QA-0002")
            ]
            for name, value in (
                ("inventory.json", inventory),
                (
                    "task.json",
                    {
                        "schema": schema.TASK_SCHEMA,
                        "rules_version": schema.QA_RULES_VERSION,
                        "manifest_sha256": inventory["content_sha256"],
                        "focus": "release",
                        "game_root": str(game),
                        "data_root": str(game / "data"),
                    },
                ),
                (
                    "checkpoint.json",
                    {"schema": schema.CHECKPOINT_SCHEMA, "stage": "complete"},
                ),
                ("findings.json", {"findings": twins}),
            ):
                path = task / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value, ensure_ascii=False), "utf-8")
            plan = {
                "project": {
                    "source": str(game),
                    "data": str(game / "data"),
                    "engine": "MVMZ",
                },
                "folder": str(folder),
                "action": "qa_apply",
                "options": {
                    "task": str(task),
                    "findings": [row["id"] for row in twins],
                },
            }
            # Both were undone, so they apply again whatever else changed.
            state = {
                "task": str(task),
                "current": False,
                "message": "",
                "findings": [{"id": row["id"], "state": "undone"} for row in twins],
                "questions": [],
            }
            actions = ModuleType("desktop.backend.workflow_actions")
            actions.validate_plan = lambda _plan: None
            with (
                replaced_modules({actions.__name__: actions}),
                patch.object(text, "qa_state", return_value=state),
                # The user edited the header's name on Lines.
                patch.object(
                    hand_edits,
                    "kept_from",
                    side_effect=lambda _plan, operations, _inventory: {
                        row["finding_id"]: "Elder" for row in operations
                    },
                ),
            ):
                rows = text.prepare_publication(plan)["publication"]
            [batch] = publication.records(folder)
            self.assertEqual(
                [row["id"] for row in batch["left_out"]], ["QA-0001", "QA-0002"]
            )
            self.assertEqual(
                [(row["path"], row["before"] == row["after"]) for row in rows],
                [("data/Map001.json", True)],
            )

    def test_writes_after_qa_keep_the_corrections_the_game_holds(self):
        # Text QA's apply writes its corrections into the game's files alone,
        # and a later write of the translation, such as Assistant-led's
        # injection run again, wrote over them: every correction reverted
        # (the user's Alvatia run, 2026-12-02). Guided's Apply did the same.
        import shutil
        from types import ModuleType

        from dazedtl.compatibility import text
        from dazedtl.compatibility.translation import TranslationEngine
        from dazedtl.translation import publication
        from util.qa import schema
        from util.qa.apply import _render_json_like, carry, correction_map
        from util.qa.fitting import _operation_writes
        from util.qa.records import _set_pointer
        from util.rpgmaker_qa_manifest import build_manifest

        from tests.engine import replaced_modules

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            game = root / "game"
            shutil.copytree(Path(__file__).parent / "fixtures/mz-game", game)
            output = game / "data/Map001.json"
            original = root / "original/Map001.json"
            original.parent.mkdir()
            shutil.copyfile(output, original)
            engine = TranslationEngine.__new__(TranslationEngine)
            engine.profile = root / "profile"
            staged = game / WORK / "work/staged/Map001.json"
            staged.parent.mkdir(parents=True)
            said = "They say a wand sleeps deep in the forest."

            def write(wand, corrections=None):
                # The injector stages the run's results over the original.
                document = json.loads(original.read_text(encoding="utf-8"))
                rows = document["events"][1]["pages"][0]["list"]
                rows[1]["parameters"][0] = "Oh, Mika. Thank you for coming."
                rows[2]["parameters"][0] = wand
                rows[8]["parameters"][0] = "I'm counting on you."
                staged.write_text(json.dumps(document, ensure_ascii=False), "utf-8")
                return engine.write_rpgmaker(
                    game, original, staged, output, corrections
                )

            def wand():
                rows = json.loads(output.read_text(encoding="utf-8"))["events"][1]
                return rows["pages"][0]["list"][2]["parameters"][0]

            write(said)
            # Guided's Apply of that output, with the game's workspace in
            # *folder*, which holds its Text QA tasks in either method.
            folder = root / "workspace/engine/workflows/native"
            translated = folder / "translated/Map001.json"
            translated.parent.mkdir(parents=True)
            translated.write_bytes(output.read_bytes())
            actions = ModuleType("desktop.backend.workflow_actions")
            actions.validate_plan = lambda _plan: None

            def apply():
                plan = {
                    "project": {
                        "source": str(game),
                        "data": str(game / "data"),
                        "engine": "MVMZ",
                    },
                    "folder": str(folder),
                    "action": "export_selected",
                    "options": {"files": ["Map001.json"]},
                }
                with replaced_modules({actions.__name__: actions}):
                    [row] = text.prepare_publication(plan)["publication"]
                publication.publish(folder, game, plan["publication"])
                return row

            apply()
            # A finished QA task whose finding corrects that line.
            task = folder / "text-qa/game/task"
            inventory = build_manifest(game / "data", "release")
            [line] = [row for row in inventory["records"] if "wand" in row["live"]]
            corrected = "Word is a wand sleeps deep in the forest."
            finding = {
                "id": "QA-0001",
                "source": line["source"],
                "current": line["live"],
                "correction": "Oh, Mika. Thank you for coming.\n" + corrected,
                "target_identities": [line["identity"]],
            }
            for name, value in (
                ("inventory.json", inventory),
                (
                    "task.json",
                    {
                        "schema": schema.TASK_SCHEMA,
                        "rules_version": schema.QA_RULES_VERSION,
                        "manifest_sha256": inventory["content_sha256"],
                        "game_root": str(game),
                        "data_root": str(game / "data"),
                    },
                ),
                (
                    "checkpoint.json",
                    {"schema": schema.CHECKPOINT_SCHEMA, "stage": "complete"},
                ),
                ("findings.json", {"findings": [finding]}),
            ):
                path = task / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value, ensure_ascii=False), "utf-8")

            def batch(kind):
                """Writes the finding into the game, or puts its line back,
                as Text QA's apply and undo do, in a batch made before
                batches kept their corrections."""
                raw = output.read_bytes()
                document = json.loads(raw)
                for operation in correction_map(
                    task, ["QA-0001"], undo=kind == "qa_undo"
                )["operations"]:
                    for pointer, value in _operation_writes(document, operation):
                        _set_pointer(document, pointer, value)
                plan = publication.freeze(
                    folder,
                    game,
                    {"data/Map001.json": _render_json_like(raw, document)},
                    kind,
                    task=str(task),
                    findings=["QA-0001"],
                )
                publication.publish(folder, game, plan)

            batch("qa_apply")
            self.assertEqual(wand(), corrected)
            # Guided's Apply of other lines' new text keeps it, and warns of
            # no later edit, since the correction it keeps is none.
            raw = translated.read_bytes()
            document = json.loads(raw)
            document["events"][1]["pages"][0]["list"][8]["parameters"][0] = "Go!"
            translated.write_bytes(_render_json_like(raw, document))
            row = apply()
            self.assertEqual((wand(), row["later_edits"]), (corrected, False))
            # Applied again, it leaves the file as it is.
            row = apply()
            self.assertEqual(
                (wand(), row["before"], row["later_edits"]),
                (corrected, row["after"], False),
            )
            # So does the injection run again.
            kept = write(said, text.qa_corrections(folder))
            self.assertEqual((wand(), kept.get("text_qa_kept")), (corrected, 1))
            # The batch's corrections, read from its task, are kept beside
            # it; a damaged record is read from the task again.
            [saved] = (folder / "text-publications").glob("*/corrections.json")
            saved.write_text('{"version": 1, "rules": 5}', "utf-8")
            self.assertEqual(len(text.qa_corrections(folder)["Map001.json"]), 1)
            # A correction undone in the game stays out.
            batch("qa_undo")
            write(said, text.qa_corrections(folder))
            self.assertEqual(wand(), said)
            # A translation changed since is written as it is, and QA reads
            # the game as changed.
            batch("qa_apply")
            changed = write("A wand rests there.", text.qa_corrections(folder))
            self.assertEqual(
                (wand(), "text_qa_kept" in changed), ("A wand rests there.", False)
            )
            # So is the same English of a source changed since, as a game
            # update's rebase writes it.
            write(said)
            written = json.loads(output.read_text(encoding="utf-8"))
            batch("qa_apply")
            written["events"][1]["pages"][0]["list"][1]["_original"] = "杖だ。"
            self.assertEqual(
                carry(
                    written,
                    json.loads(output.read_text(encoding="utf-8")),
                    text.qa_corrections(folder)["Map001.json"],
                ),
                [],
            )
