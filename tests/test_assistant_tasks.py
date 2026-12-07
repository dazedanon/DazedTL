"""Copied assistant tasks say what is still waiting without asking each feature."""

import json
import os
import re
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dazedtl.translation.assistant_tasks import AssistantTasks

PROJECT = "0123456789abcdef0123456789abcdef"
# A task's text as its feature builds it, with what JSON must keep.
TEXT = 'Selected game: "ゲーム"\n\nInvestigate every plugin file.\r\n\tDone.\n'


class AssistantTaskTests(unittest.TestCase):
    def test_results_count_only_after_the_copy_and_dismissal_lasts_until_copied_again(
        self,
    ):
        with TemporaryDirectory() as folder:
            tasks = AssistantTasks(folder)
            report = Path(folder, "report.json")
            # A result from an earlier copy must not finish the new one.
            report.write_text("{}", encoding="utf-8")
            os.utime(report, (1_000_000_000, 1_000_000_000))
            handoff = {"kind": "qa", "requestId": "task", "expects": [report]}
            tasks.copied(PROJECT, handoff, TEXT, by_user=True)
            [row] = tasks.view(PROJECT)
            self.assertLess(row["resultAt"], row["copiedAt"])
            # Saved after the copy; set explicitly, since file times come
            # from a coarser clock than the copy time.
            report.write_text('{"saved": true}', encoding="utf-8")
            later = time.time() + 1
            os.utime(report, (later, later))
            [row] = tasks.view(PROJECT)
            self.assertGreaterEqual(row["resultAt"], row["copiedAt"])
            self.assertNotIn("finishedAt", row)
            # A task that keeps working after its results reads its last one.
            last = Path(folder, "last.json")
            tasks.copied(PROJECT, {**handoff, "finish": last}, TEXT, by_user=True)
            self.assertIsNone(tasks.view(PROJECT)[0]["finishedAt"])
            last.write_text("{}", encoding="utf-8")
            os.utime(last, (later, later))
            [row] = tasks.view(PROJECT)
            self.assertGreaterEqual(row["finishedAt"], row["copiedAt"])

            tasks.dismiss(PROJECT, "qa")
            self.assertTrue(AssistantTasks(folder).view(PROJECT)[0]["dismissed"])
            tasks.copied(PROJECT, handoff, TEXT, by_user=True)
            self.assertFalse(tasks.view(PROJECT)[0]["dismissed"])
            # A task copied before records existed can be dismissed too.
            tasks.dismiss(PROJECT, "plugins")
            self.assertTrue(
                {row["kind"]: row for row in tasks.view(PROJECT)}["plugins"][
                    "dismissed"
                ]
            )
            with self.assertRaises(ValueError):
                tasks.copied(
                    PROJECT, {**handoff, "kind": "unknown"}, TEXT, by_user=True
                )

    def test_a_validation_report_is_read_again_once_it_changes(self):
        # A failing report read as passing, or a later passing one hidden by
        # the cache, would end the walkthrough early or never: only a passing
        # report saved after the page's last save finishes it.
        with TemporaryDirectory() as folder:
            tasks = AssistantTasks(folder)
            report = Path(folder, "validation-report.json")
            page = Path(folder, "WALKTHROUGH.html")
            tasks.copied(
                PROJECT,
                {
                    "kind": "walkthrough",
                    "requestId": "",
                    "expects": [page],
                    "validation": report,
                },
                TEXT,
                by_user=True,
            )
            [row] = tasks.view(PROJECT)
            self.assertIsNone(row["validation"])
            self.assertTrue(row["unfinished"])
            moment = time.time() + 1
            page.write_text("<html>", encoding="utf-8")
            os.utime(page, (moment, moment))
            self.assertTrue(tasks.view(PROJECT)[0]["unfinished"])
            for text, outcome, unfinished in (
                ('{"status": "failed", "summary": {"errors": 2}}', (False, 2), True),
                # The same size as the failing report; only its time changed.
                ('{"status": "passed", "summary": {"errors": 0}}', (True, 0), False),
                # A report still being written has no outcome yet.
                ('{"status": "pass', None, True),
            ):
                report.write_text(text, encoding="utf-8")
                moment += 1
                os.utime(report, (moment, moment))
                [row] = tasks.view(PROJECT)
                validation = row["validation"]
                self.assertEqual(
                    validation and (validation["passed"], validation["errors"]),
                    outcome,
                )
                self.assertEqual(row["unfinished"], unfinished)
            # A passing report older than the page's last save does not count.
            report.write_text('{"status": "passed"}', encoding="utf-8")
            os.utime(page, (moment + 2, moment + 2))
            self.assertTrue(tasks.view(PROJECT)[0]["unfinished"])


class Clock:
    """The time util.workers stamps records with, moved by hand."""

    def __init__(self):
        self.at = datetime.now(UTC)

    def __call__(self):
        self.at += timedelta(seconds=1)
        return self.at.isoformat()


class HandedTaskTests(unittest.TestCase):
    """A task the user's Copy hands to a worker of the pasted session."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.tasks = AssistantTasks(self.folder)
        clocked = patch("util.workers.now", Clock())
        clocked.start()
        self.addCleanup(clocked.stop)
        self.report = self.folder / "report.json"
        self.handoff = {
            "kind": "plugins",
            "requestId": "request",
            "expects": [self.report],
        }

    def copy(self, by_user=True, **handoff):
        return self.tasks.copied(
            PROJECT, {**self.handoff, **handoff}, TEXT, by_user=by_user
        )

    def task(self, **options):
        return self.tasks.task(PROJECT, "plugins", **options)

    def started(self):
        """The worker the orchestrator is told to start now."""
        [start] = self.task()["start"]
        return start["worker"]

    def test_the_copy_hands_out_the_orchestrators_lines_and_the_worker_gets_the_text(
        self,
    ):
        """Catches a task's instructions changed or cut by the wrapping, and
        lines that name a command the worker can't run as printed."""
        lines = self.copy()
        self.assertNotIn(TEXT, lines)
        worker = re.search(r"You are DazedTL worker (\S+)\. Run `([^`]+)`", lines)
        self.assertEqual(worker[1], "plugins-1")
        # PowerShell's form, on Windows, quotes each argument.
        self.assertTrue(
            worker[2]
            .replace("'", "")
            .endswith(f"--project {PROJECT} task --kind plugins --worker plugins-1")
        )
        self.assertIn("--alone", lines)
        brief = self.task(worker="plugins-1")
        self.assertEqual(brief["brief"], TEXT)
        self.assertEqual(brief["role"], "worker")
        self.assertIn("task --kind plugins --worker plugins-1 --finish", brief["next"])
        # Asking again under its name prints it again.
        self.assertEqual(self.task(worker="plugins-1")["brief"], TEXT)

    def test_one_worker_holds_a_task_until_its_report_or_release(self):
        """Catches two workers on one task's files, a task copied again into
        a fresh session that waits forever on a worker that is gone, and a
        task restarted forever."""
        self.copy()
        self.task(worker="plugins-1")
        with self.assertRaisesRegex(ValueError, "held by plugins-1"):
            self.task(worker="intruder")
        held = self.task()
        self.assertEqual(held["holder"], "plugins-1")
        self.assertNotIn("start", held)
        self.assertIn("release it with", held["next"])
        self.assertIn("task --kind plugins --release", held["next"])
        # A blocked report is asked once and not counted.
        self.task(worker="plugins-1", finish=True, blocked="The plugin's password.")
        asked = self.task()
        self.assertEqual(asked["blocked"], "The plugin's password.")
        self.assertNotIn("start", asked)
        self.task(answer="It is hunter2.")
        name = self.started()
        self.assertIn(
            "The user answered: It is hunter2.", self.task(worker=name)["brief"]
        )
        # Two releases with no report stop the task from naming a worker.
        self.task(release=True)
        self.task(worker=self.started())
        self.task(release=True)
        capped = self.task()
        self.assertNotIn("start", capped)
        self.assertIn(
            "Plugin files ended twice without a report: ask the user to copy the"
            " task again in DazedTL",
            capped["next"],
        )
        # A released worker's next command is told to stop.
        for told in (
            lambda: self.task(worker=name),
            lambda: self.task(worker=name, finish=True),
        ):
            with self.assertRaisesRegex(ValueError, "You were released. Stop"):
                told()
        # The user's own Copy starts the count again and frees the holder.
        self.copy()
        fresh = self.started()
        self.task(worker=fresh)
        self.copy()
        with self.assertRaisesRegex(ValueError, "You were released. Stop"):
            self.task(worker=fresh, finish=True)
        self.assertIn("start", self.task())

    def test_a_stopped_worker_stops_the_task_until_the_user_copies_again(self):
        """Catches a task whose model refuses the work being handed to
        another worker that refuses too, and a stop the task's row never
        shows or shows after the user's next copy."""
        self.copy()
        self.task(worker="plugins-1")
        with self.assertRaisesRegex(ValueError, "--finish"):
            self.task(worker="plugins-1", stopped="Refused.")
        ended = self.task(worker="plugins-1", finish=True, stopped="Refused.")
        self.assertIn("tells the user", ended["next"])
        [row] = self.tasks.view(PROJECT)
        self.assertEqual(row["stopped"], "Refused.")
        told = self.task()
        self.assertNotIn("start", told)
        self.assertIn("Refused. Tell the user", told["next"])
        self.copy()
        [row] = self.tasks.view(PROJECT)
        self.assertIsNone(row["stopped"])
        self.assertIn("start", self.task())

    def test_a_task_done_after_ends_with_no_report_shows_no_stop(self):
        """Catches a task row reading Blocked after the session finished
        alone a task two workers ended without a report."""
        self.copy()
        for _ in range(2):
            self.task(worker=self.started())
            self.task(release=True)
        self.task(alone="The user said so")
        self.report.write_text("{}", encoding="utf-8")
        later = time.time() + 5
        os.utime(self.report, (later, later))
        self.task(finish=True)
        [row] = self.tasks.view(PROJECT)
        self.assertIsNone(row["stopped"])

    def test_a_copy_pasted_again_names_another_worker(self):
        """Catches two sessions given copies of one task each starting a
        worker of the same name, which one holder's name would let both
        work on its files."""
        first = self.copy()
        second = self.copy()
        self.assertIn("worker plugins-1.", first)
        self.assertIn("worker plugins-2.", second)
        self.assertIn("If it ends saying the user copied the task again, stop", first)
        with self.assertRaisesRegex(
            ValueError, "You were released. Stop .* the user copied the task again"
        ):
            self.task(worker="plugins-1")
        # The first session's orchestrator, asking what is next, is never told
        # to start the name the second session's lines gave out.
        again = self.started()
        self.assertNotEqual(again, "plugins-2")
        self.assertEqual(self.task(worker="plugins-2")["brief"], TEXT)
        with self.assertRaisesRegex(ValueError, "held by plugins-2"):
            self.task(worker=again)

    def test_the_orchestrator_is_told_what_the_record_says(self):
        """Catches an orchestrator sent to start workers it needs no more:
        a task an assistant's own call took over, one whose worker saved
        everything but has not ended, one capped, or the same question
        asked twice naming two workers."""
        self.copy()
        self.assertEqual(self.started(), self.started())
        # Capped, no new name takes the text.
        for _ in range(2):
            self.task(worker=self.started())
            self.task(release=True)
        with self.assertRaisesRegex(ValueError, "ended twice without a report"):
            self.task(worker="plugins-99")
        # The final check's assistant took over what is left: no worker
        # takes the user's older copy.
        self.copy()
        named = self.started()
        self.copy(by_user=False)
        self.assertIn("pasted whole", self.task()["next"])
        with self.assertRaisesRegex(ValueError, "not copied for a worker"):
            self.task(worker=named)
        # A worker that saved every result is done; it has its report left.
        self.copy()
        self.task(worker=self.started())
        self.report.write_text("{}", encoding="utf-8")
        later = time.time() + 5
        os.utime(self.report, (later, later))
        done = self.task()
        self.assertEqual(done["state"], "done")
        self.assertIn("holder", done)
        self.assertNotIn("start", done)

    def test_an_assistants_copy_gets_the_text_and_frees_no_worker(self):
        """Catches the final check's assistant, whose helper call records a
        copy of Plugin files, releasing a running worker, resetting its own
        cap, or being handed lines that tell it to start a worker."""
        self.copy()
        self.task(worker="plugins-1")
        self.assertEqual(self.copy(by_user=False), TEXT)
        self.assertEqual(self.task()["holder"], "plugins-1")
        self.task(release=True)
        self.task(worker=self.started())
        self.task(release=True)
        counted = self.tasks._load(PROJECT)["plugins"]["counted"]
        self.copy(by_user=False)
        self.assertEqual(self.tasks._load(PROJECT)["plugins"]["counted"], counted)
        # The worker that held it still prints the user's copy.
        self.copy()
        self.assertEqual(self.task(worker=self.started())["brief"], TEXT)

    def test_the_helpers_plugin_task_hands_its_caller_the_text(self):
        """Catches the gate missing an assistant's call: the helper's
        `plugins --task` goes through the same copy as the user's Copy."""
        from dazedtl.api.server import Application, assistant_dispatch

        self.copy()
        self.task(worker="plugins-1")
        app = SimpleNamespace(assistant_tasks=self.tasks, closing=False)
        app.plugins_action = lambda project_id, _action, _options: (
            Application._handed_off(
                app, project_id, {"text": TEXT, "handoff": dict(self.handoff)}
            )
        )
        helper = assistant_dispatch(
            app,
            lambda _name, params: Application.plugins_task(app, params["project_id"]),
        )
        self.assertEqual(helper("plugins_task", {"project_id": PROJECT})["text"], TEXT)
        self.assertEqual(self.task()["holder"], "plugins-1")
        # The user's Copy, through the same path, hands out the lines.
        self.assertNotEqual(Application.plugins_task(app, PROJECT)["text"], TEXT)
        self.assertNotIn("holder", self.task())

    def test_working_alone_prints_the_text_and_records_why(self):
        """Catches a session told to work alone, or unable to start
        subagents, that can't get the task's text."""
        self.copy()
        alone = self.task(alone="The user said to work alone.")
        self.assertEqual(alone["brief"], TEXT)
        self.assertEqual(alone["role"], "orchestrator")
        with self.assertRaisesRegex(ValueError, "the session that started you"):
            self.task(worker="plugins-1")
        self.task(finish=True)
        [end] = json.loads(
            (self.folder / "assistant-tasks" / f"{PROJECT}.json").read_text(
                encoding="utf-8"
            )
        )["tasks"]["plugins"]["ends"]
        self.assertEqual(end["alone"], "The user said to work alone.")

    def test_where_the_task_stands(self):
        """Catches an orchestrator told the wrong next move once its worker
        ends: done, results missing, or outdated."""
        self.assertEqual(self.task()["state"], "not_copied")
        self.copy()
        self.assertEqual(self.task()["state"], "with_assistant")
        self.task(worker="plugins-1")
        self.assertEqual(self.task()["state"], "with_assistant")
        self.task(worker="plugins-1", finish=True)
        # Done with no results saved: started again, and counted.
        missing = self.task()
        self.assertNotEqual(missing["start"][0]["worker"], "plugins-1")
        self.report.write_text("{}", encoding="utf-8")
        later = time.time() + 5
        os.utime(self.report, (later, later))
        self.assertEqual(self.task()["state"], "done")
        outdated = self.task(outdated=lambda: "1 plugin file changed.")
        self.assertEqual(outdated["state"], "outdated")
        self.assertIn("1 plugin file changed.", outdated["next"])
        # Names & glossary saves its results before the file it saves last.
        last = self.folder / "last.json"
        self.copy(finish=last)
        self.report.write_text("{}", encoding="utf-8")
        os.utime(self.report, (later + 5, later + 5))
        self.assertEqual(self.task()["state"], "results_saved")

    def test_coordinator_tasks_and_tasks_copied_before_are_pasted_whole(self):
        """Catches Text QA or the thorough investigation, whose own text
        makes the pasted session their coordinator, being handed to a worker
        that may start no subagents; and a task copied before this change
        stranded."""
        self.assertEqual(self.copy(coordinator=True), TEXT)
        with self.assertRaisesRegex(ValueError, "pasted whole"):
            self.task(worker="plugins-1")
        self.assertIn("pasted whole", self.task()["next"])
        # A record saved before tasks were handed to workers.
        path = self.folder / "assistant-tasks" / f"{PROJECT}.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "tasks": {
                        "walkthrough": {
                            "requestId": "",
                            "copiedAt": "2026-11-01T10:00:00.000+00:00",
                            "expects": [str(self.report)],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        self.report.write_text("{}", encoding="utf-8")
        old = self.tasks.task(PROJECT, "walkthrough")
        self.assertEqual(old["state"], "done")
        self.assertFalse(self.tasks.view(PROJECT)[0]["unfinished"])


if __name__ == "__main__":
    unittest.main()
