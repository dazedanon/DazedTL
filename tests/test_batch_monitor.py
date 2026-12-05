"""Automatic reads/collection cannot resume unsent work or hold the API lock."""

import threading
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from dazedtl.compatibility import batch_control
from dazedtl.storage import write_json
from dazedtl.translation.batch_monitor import BatchMonitor
from dazedtl.translation.files import read_json

from tests.engine import replaced_modules


class BatchMonitorTests(unittest.TestCase):
    def fixture(self, root):
        batch = {"id": "paid", "provider": "openai", "custom_ids": {"one": "key"}}
        write_json(root / "log/batch_history.json", {"batches": [batch]})
        write_json(
            root / "log/batch_state.json",
            {"status": "partially_submitted", "batches": [batch]},
        )
        write_json(
            root / "log/batch_requests.json",
            {
                "key": {"payload": '{"Line1":"薬"}', "params": {}},
                "unsent": {"payload": '{"Line1":"盾"}', "params": {}},
            },
        )
        job: dict[str, Any] = {"id": "run", "mode": "batch", "status": "stopped"}
        source = str(root / "game")
        owner = {"id": "project", "backend_id": "native", "source": source}
        lock = threading.RLock()
        manual = SimpleNamespace(
            jobs={"run": job},
            folder=lambda _: root,
            controller=lambda _: SimpleNamespace(running=lambda: False),
            resume=Mock(),
            save=Mock(),
        )
        backend = SimpleNamespace(
            lock=lock,
            context=lambda: lock,
            allow_providers=True,
            manual=manual,
            saved_run_configuration=lambda _: {
                "mode": "batch",
                "workflow": {"id": "native"},
            },
            workflows=SimpleNamespace(
                projects={"native": {"id": "native", "source": source}}
            ),
        )

        def consume(identity):
            self.assertEqual(identity, "run")
            self.assertEqual(
                read_json(root / "log/batch_state.json")["status"], "fetched"
            )
            job["status"] = "running"

        manual.consume_batch = Mock(side_effect=consume)
        settings = SimpleNamespace(
            prepare_engine=Mock(),
            batch_connection=Mock(
                return_value={
                    "secret": "fixture",
                    "endpoint": "https://fixture.invalid",
                    "organization": "",
                }
            ),
        )
        guided = SimpleNamespace(
            backend=backend,
            settings=settings,
            projects=SimpleNamespace(data={"projects": [owner]}),
        )
        return BatchMonitor(guided), job, owner

    def test_openrouter_missing_results_block_consumption_and_survive_monitor_restart(
        self,
    ):
        # Provider completion/retention expiry must not become a consume/retry
        # loop or authorize replacement calls after reopening the application.
        from dazedtl.compatibility.openrouter_batch import ResultsUnavailable

        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            batch = {
                "id": "paid",
                "provider": "openrouter",
                "custom_ids": {"one": "key"},
            }
            write_json(root / "log/batch_history.json", {"batches": [batch]})
            write_json(
                root / "log/batch_state.json",
                {"status": "submitted", "batches": [batch]},
            )
            provider = Mock()
            provider.status.return_value = {
                "api_status": "completed",
                "counts": {"succeeded": 1},
            }
            provider.collect_terminal.side_effect = ResultsUnavailable(
                "Results expired; saved receipts were retained."
            )
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
                self.assertEqual(monitor.views["run"]["state"], "blocked")
                self.assertIn("expired", job["dazedtl_batch_results_error"])
                self.assertEqual(
                    read_json(root / "log/batch_state.json")["status"], "submitted"
                )
                previous = provider.status.call_count
                BatchMonitor(monitor.guided).tick()
                self.assertEqual(provider.status.call_count, previous)
                monitor.backend.manual.consume_batch.assert_not_called()
                provider.submit.assert_not_called()

    def test_refused_batch_reopens_its_retry_before_consume_without_resubmission(self):
        # Automatic collection must wait for an already authorized clarification
        # Batch and retain its receipt across app restart, without a Live fallback.
        # A second refusal must stay visible in the inspector even though native
        # consume receives an empty body to prevent accepting it as dialogue.
        from dazedtl.compatibility.process_view import (
            batch_results,
            payload,
            request_view,
            summary,
        )
        from dazedtl.translation.refusals import CLARIFICATION, POLICY

        for retry_text in (
            '{"Line1":"Potion"}',
            "I cannot help with this translation.",
        ):
            with self.subTest(retry=retry_text), TemporaryDirectory() as directory:
                root = Path(directory)
                monitor, job, _ = self.fixture(root)
                plan = {
                    "mode": "batch",
                    "workflow": {"id": "native"},
                    "dazedtl_request_policy": {"refusalRetry": POLICY},
                }
                monitor.backend.saved_run_configuration = lambda _: plan
                write_json(
                    root / "log/batch_requests.json",
                    {
                        "key": {
                            "payload": '{"Line1":"薬"}',
                            "params": {
                                "model": "fixture",
                                "messages": [
                                    {"role": "user", "content": '{"Line1":"薬"}'}
                                ],
                            },
                        }
                    },
                )
                original = {
                    "key": {
                        "text": "I cannot translate explicit sexual content.",
                        "prompt_tokens": 3,
                        "completion_tokens": 1,
                    }
                }
                provider = Mock()
                provider.status.return_value = {
                    "api_status": "completed",
                    "counts": {"succeeded": 1},
                    "ended": True,
                    "terminal_failure": False,
                }
                provider.collect_terminal.return_value = (
                    original,
                    [],
                    {"input_tokens": 3, "output_tokens": 1},
                )
                retry = {
                    "key": {
                        "text": retry_text,
                        "prompt_tokens": 5,
                        "completion_tokens": 2,
                    }
                }
                provider.collect.return_value = (
                    retry,
                    [],
                    {"input_tokens": 5, "output_tokens": 2},
                )
                provider.submit.return_value = {"id": "retry"}
                provider.input_tokens.return_value = 10
                module = ModuleType("util.batch_providers")
                module.batch_limits = lambda _: (50, 100_000)
                module._openai_batch_body = lambda provider, params: params
                module.batch_client = lambda _provider, client: client
                with (
                    patch.object(
                        batch_control, "TranslationProvider", return_value=provider
                    ),
                    replaced_modules({"util.batch_providers": module}),
                ):
                    monitor.tick()
                    monitor.backend.manual.consume_batch.assert_not_called()
                    provider.submit.assert_called_once()
                    sent = provider.submit.call_args.args[0]
                    self.assertEqual(
                        sent[0]["params"]["messages"][-1]["content"], CLARIFICATION
                    )
                    self.assertEqual(batch_results(root), original)
                    self.assertEqual(
                        request_view(root, job)["rows"][0]["state"], "submitted"
                    )
                    pending = payload(root, 0)["responseAttempts"]
                    self.assertEqual(
                        [attempt["kind"] for attempt in pending],
                        ["original", "clarification"],
                    )
                    self.assertEqual(
                        [attempt["batchId"] for attempt in pending], ["paid", "retry"]
                    )
                    self.assertEqual(pending[0]["response"], original["key"])
                    self.assertIsNone(pending[1]["response"])
                    self.assertEqual(pending[1]["payload"]["state"], "submitted")
                    self.assertEqual(
                        pending[1]["payload"]["messages"], sent[0]["params"]["messages"]
                    )
                    reopened = BatchMonitor(monitor.guided)
                    reopened.tick()
                    monitor.backend.manual.consume_batch.assert_called_once_with("run")
                    self.assertEqual(
                        batch_results(root)["key"]["text"],
                        "" if retry_text.startswith("I cannot") else retry_text,
                    )
                    before = {
                        path: path.read_bytes()
                        for path in root.rglob("*")
                        if path.is_file()
                    }
                    inspected = payload(root, 0)
                    self.assertEqual(
                        inspected["state"],
                        "rejected" if retry_text.startswith("I cannot") else "received",
                    )
                    self.assertEqual(
                        [
                            {key: attempt[key] for key in ("kind", "response")}
                            for attempt in inspected["responseAttempts"]
                        ],
                        [
                            {"kind": "original", "response": original["key"]},
                            {"kind": "clarification", "response": retry["key"]},
                        ],
                    )
                    original_detail, retry_detail = [
                        attempt["payload"] for attempt in inspected["responseAttempts"]
                    ]
                    self.assertEqual(
                        original_detail["usage"],
                        {"input_tokens": 3, "output_tokens": 1},
                    )
                    self.assertEqual(
                        retry_detail["usage"], {"input_tokens": 5, "output_tokens": 2}
                    )
                    self.assertEqual(original_detail["state"], "rejected")
                    self.assertEqual(retry_detail["state"], inspected["state"])
                    self.assertEqual(original_detail["exact"]["custom_id"], "one")
                    self.assertEqual(
                        retry_detail["exact"]["custom_id"], sent[0]["custom_id"]
                    )
                    self.assertEqual(
                        inspected["usage"], {"input_tokens": 8, "output_tokens": 3}
                    )
                    self.assertEqual(
                        {path: path.read_bytes() for path in before}, before
                    )
                    self.assertEqual(
                        summary(root, job)["usage"],
                        {"input_tokens": 8, "output_tokens": 3},
                    )
                    self.assertEqual(
                        [row["id"] for row in summary(root, job)["batches"]],
                        ["paid", "retry"],
                    )
                    # The clarification joins its original's group: both
                    # receipts hold the same request.
                    self.assertEqual(
                        [
                            (group["batches"], group["first"], group["total"])
                            for group in summary(root, job)["groups"]
                        ],
                        [(["paid", "retry"], 0, 1)],
                    )
                    self.assertEqual(
                        summary(root, job)["batches"][1]["originalBatchId"], "paid"
                    )
                    provider.submit.assert_called_once()
                    provider.live.assert_not_called()
                    job["status"] = "stopped"
                    BatchMonitor(monitor.guided).tick()
                    provider.submit.assert_called_once()

    def test_worker_returns_to_consume_after_a_clarification_wait(self):
        # The wait reports provider phases; left in place, the whole save pass
        # read "At provider" and every received file looked unfinished.
        from dazedtl.compatibility import batch_refusals
        from dazedtl.translation.refusals import POLICY

        from tests.engine import point

        calls = []
        native = point(
            lambda task, files, estimate_only, batch_phase=None: calls.append(
                ("native", batch_phase)
            )
        )
        translation = ModuleType("util.translation")
        translation.require_batch_result = point(lambda *args: None)
        translation._batch_results = {}
        tasks = ModuleType("util.translation_task")
        tasks.TranslationTask = type("Task", (), {"_run_files": native})
        history = ModuleType("util.batch_history")
        history.client_for_batch = Mock()
        task = SimpleNamespace(
            should_stop=False,
            _emit_batch_phase=lambda phase, *_: calls.append(("phase", phase)),
        )
        waiting = {"ready": False, "batches": [{"id": "retry", "items": [{}]}]}
        outcomes = iter([waiting, {"ready": True, "batches": []}])
        with (
            replaced_modules(
                {
                    "util.translation": translation,
                    "util.translation_task": tasks,
                    "util.batch_history": history,
                },
            ),
            patch("dazedtl.compatibility.provider_responses.install"),
            patch.object(
                batch_refusals,
                "advance_guided",
                side_effect=lambda *_, **__: next(outcomes),
            ),
            patch.object(batch_refusals.time, "sleep"),
        ):
            batch_refusals.install_worker(
                Path("run"),
                {"mode": "batch", "dazedtl_request_policy": {"refusalRetry": POLICY}},
            )
            native(task, ["Map001.json"], False, batch_phase="consume")
        self.assertEqual(
            calls,
            [("phase", "poll_status"), ("phase", "consume"), ("native", "consume")],
        )

    def test_old_pauses_monitor_then_consume_once_without_resubmitting(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            write_json(
                root / "log/batch_requests.json",
                {"key": {"payload": '{"Line1":"薬"}', "params": {}}},
            )
            provider = Mock()
            provider.status.return_value = {
                "api_status": "in_progress",
                "counts": {"processing": 1},
            }
            provider.collect_terminal.return_value = (
                {"key": {"text": '{"Line1":"Medicine"}'}},
                [],
                {},
            )
            queue = (root / "log/batch_requests.json").read_bytes()
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.backend.allow_providers = False
                monitor.tick()
                provider.status.assert_not_called()
                monitor.backend.allow_providers = True
                for change in (
                    {"status": "running"},
                    {"status": "waiting"},
                    {"status": "complete"},
                    {"dazedtl_preapproval": True},
                ):
                    original = deepcopy(job)
                    job.update(change)
                    monitor.tick()
                    job.clear()
                    job.update(original)
                provider.status.assert_not_called()
                # Missing state or unsent-only work must never start a worker.
                write_json(root / "log/batch_state.json", {"status": "queued"})
                monitor.tick()
                provider.status.assert_not_called()
                self.assertEqual(monitor.views["run"]["state"], "blocked")
                write_json(
                    root / "log/batch_state.json", {"status": "partially_submitted"}
                )
                monitor.tick()
                self.assertEqual(
                    monitor.views["run"]["batches"][0]["counts"], {"processing": 1}
                )
                monitor.backend.manual.consume_batch.assert_not_called()
                provider.status.return_value = {
                    "api_status": "cancelled",
                    "counts": {"succeeded": 1, "canceled": 0},
                }
                monitor.tick()
                monitor.backend.manual.consume_batch.assert_called_once_with("run")
                self.assertEqual((root / "log/batch_requests.json").read_bytes(), queue)
                self.assertEqual(
                    read_json(root / "log/batch_results.json")["key"]["text"],
                    '{"Line1":"Medicine"}',
                )
                monitor.tick()
                job["status"] = "failed"
                monitor.tick()
                self.assertEqual(monitor.views["run"]["state"], "save_error")
                monitor.backend.manual.consume_batch.assert_called_once()
                # Reopening after downloaded responses skips provider reads
                # entirely and performs only the guarded local save.
                reads = provider.status.call_count
                reopened = BatchMonitor(monitor.guided)
                reopened.tick()
                self.assertEqual(provider.status.call_count, reads)
                self.assertEqual(monitor.backend.manual.consume_batch.call_count, 2)
            monitor.backend.manual.resume.assert_not_called()
            provider.submit.assert_not_called()
            provider.live.assert_not_called()
            provider.cancel.assert_not_called()

    def test_unapproved_partial_queue_cannot_start_a_full_consume_even_after_restart(
        self,
    ):
        # Downloading one terminal chunk used to convert the whole queue to
        # fetched, then launch a worker that failed on every unsent file.
        from dazedtl.translation.refusals import POLICY

        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, _job, _ = self.fixture(root)
            provider = Mock()
            provider.status.return_value = {
                "api_status": "completed",
                "counts": {"succeeded": 1},
            }
            provider.collect_terminal.return_value = (
                {"key": {"text": "retained"}},
                [],
                {},
            )
            frozen = (root / "log/batch_requests.json").read_bytes()
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
                self.assertEqual(monitor.views["run"]["state"], "blocked")
                self.assertEqual(batch_control.unsent_requests(root), {"unsent"})
                self.assertEqual(
                    read_json(root / "log/batch_state.json")["status"], "fetched"
                )
                self.assertEqual(
                    read_json(root / "log/batch_results.json"),
                    {"key": {"text": "retained"}},
                )
                monitor.consumed.add("run")  # A worker launched by the older bug.
                monitor.backend.saved_run_configuration = lambda _: {
                    "mode": "batch",
                    "workflow": {"id": "native"},
                    "dazedtl_request_policy": {"refusalRetry": POLICY},
                }
                observed = []

                def reconcile(*_args, **_kwargs):
                    # Auto-refresh may observe the monitor between its local
                    # checks; a fetched, blocked run must stay inactive then.
                    observed.append(deepcopy(monitor.views.get("run")))
                    return {"ready": True, "batches": []}

                with patch(
                    "dazedtl.compatibility.batch_refusals.advance_guided",
                    side_effect=reconcile,
                ):
                    monitor.tick()
                    monitor.tick()
                self.assertEqual(
                    [view["state"] for view in observed], ["blocked", "blocked"]
                )
                self.assertEqual(monitor.views["run"]["state"], "blocked")
                reads = provider.status.call_count
                monitor = BatchMonitor(monitor.guided)
                with patch(
                    "dazedtl.compatibility.batch_refusals.advance_guided",
                    side_effect=reconcile,
                ):
                    monitor.tick()
                self.assertIsNone(observed[-1])
                self.assertEqual(monitor.views["run"]["state"], "blocked")
                self.assertEqual(provider.status.call_count, reads)
                with self.assertRaisesRegex(
                    ValueError, "1 requests were not submitted"
                ):
                    batch_control.require_complete_submission(root)
            self.assertEqual((root / "log/batch_requests.json").read_bytes(), frozen)
            monitor.backend.manual.consume_batch.assert_not_called()
            provider.submit.assert_not_called()
            provider.live.assert_not_called()

    def test_approved_remainder_continues_once_but_stopped_or_superseded_runs_do_not(
        self,
    ):
        # The original cost approval covers later chunks after an app restart.
        # It must not restart a withdrawn or overlapping superseded approval.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            job.update(
                dazedtl_approved=True,
                created="2026-10-05T00:00:00Z",
                files=["Map001.json"],
            )
            monitor.backend.manual.continue_batch = Mock(
                side_effect=lambda _: job.update(status="running")
            )
            provider = Mock()
            provider.status.return_value = {"api_status": "in_progress", "counts": {}}
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
                monitor.backend.manual.continue_batch.assert_called_once_with("run")
                provider.status.assert_not_called()
                monitor.tick()
                monitor.backend.manual.continue_batch.assert_called_once()
                job["status"] = "stopped"
                for guard in ("stopped", "canceled", "superseded"):
                    if guard == "stopped":
                        job["dazedtl_batch_stopped"] = True
                    if guard == "canceled":
                        job["dazedtl_batch_cancellations"] = {
                            "paid": {"status": "canceling"}
                        }
                    if guard == "superseded":
                        monitor.backend.manual.jobs["newer"] = {
                            **job,
                            "id": "newer",
                            "created": "2026-10-05T01:00:00Z",
                        }
                    monitor.check("run")
                    monitor.backend.manual.continue_batch.assert_called_once()
                    job.pop("dazedtl_batch_stopped", None)
                    job.pop("dazedtl_batch_cancellations", None)
                # A newer run that failed before it sent anything gives way,
                # and is set aside for good so it never resumes too.
                newer = monitor.backend.manual.jobs["newer"]
                newer["status"] = "failed"
                monitor.backend.manual.folder = lambda identity: (
                    root / identity if identity == "newer" else root
                )
                monitor.check("run")
                self.assertEqual(monitor.backend.manual.continue_batch.call_count, 2)
                self.assertEqual(
                    (newer["status"], newer["dazedtl_set_aside"]), ("canceled", "run")
                )
                monitor.backend.manual.jobs.pop("newer")
            monitor.backend.manual.consume_batch.assert_not_called()
            provider.submit.assert_not_called()
            provider.live.assert_not_called()

    def test_changed_translations_set_aside_the_stopped_live_runs_of_their_files(
        self,
    ):
        # An imported file's lines would be written over by a Resume of a
        # Live run of the file that stopped before finishing, and its lines
        # paid for again: the run is set aside and can't go on.
        from dazedtl.translation.batch_monitor import CHANGED, Owned

        with TemporaryDirectory() as directory:
            monitor, _job, owner = self.fixture(Path(directory))
            runs = {
                "stopped": ("translate", "stopped", ["Map001.json"]),
                "failed": ("translate", "failed", ["Map001.json", "Map002.json"]),
                "other": ("translate", "failed", ["Map002.json"]),
                "complete": ("translate", "complete", ["Map001.json"]),
                "running": ("translate", "running", ["Map001.json"]),
                "batch": ("batch", "stopped", ["Map001.json"]),
            }
            jobs = monitor.backend.manual.jobs
            jobs.clear()
            for identity, (mode, status, files) in runs.items():
                jobs[identity] = {"mode": mode, "status": status, "files": files}
            monitor.guided.owned_runs = lambda _native: list(runs)
            monitor.retire(owner, ["Map001.json"])
            self.assertEqual(
                {identity: job["status"] for identity, job in jobs.items()},
                {
                    "stopped": "canceled",
                    "failed": "canceled",
                    "other": "failed",
                    "complete": "complete",
                    "running": "running",
                    "batch": "stopped",
                },
            )
            self.assertEqual(jobs["failed"]["message"], CHANGED)
            start = Mock()
            with self.assertRaisesRegex(Owned, "Your translations"):
                monitor.go_on("failed", {}, start)
            start.assert_not_called()

    def test_stalled_read_releases_api_lock_and_late_results_cannot_cross_close_owner_or_worker(
        self,
    ):
        for change in ("close", "owner", "complete", "resume"):
            with self.subTest(change=change), TemporaryDirectory() as directory:
                root = Path(directory)
                monitor, job, owner = self.fixture(root)
                started, release = threading.Event(), threading.Event()
                provider = Mock()

                def status(_):
                    started.set()
                    if not release.wait(2):
                        raise RuntimeError("Fixture read was not released")
                    return {
                        "api_status": "in_progress"
                        if change == "complete"
                        else "completed",
                        "counts": {"succeeded": 1},
                    }

                provider.status.side_effect = status
                provider.collect_terminal.return_value = (
                    {"key": {"text": "saved"}},
                    [],
                    {},
                )
                before = {
                    path: path.read_bytes()
                    for path in root.rglob("*")
                    if path.is_file()
                }
                with patch.object(
                    batch_control, "TranslationProvider", return_value=provider
                ):
                    thread = threading.Thread(target=monitor.tick)
                    thread.start()
                    try:
                        self.assertTrue(started.wait(1))
                        acquired = monitor.backend.lock.acquire(timeout=0.1)
                        self.assertTrue(
                            acquired,
                            "A stalled provider read held the navigation/API lock",
                        )
                        if acquired:
                            if change == "close":
                                monitor.close()
                            elif change == "owner":
                                owner["source"] = str(root / "another-game")
                            else:
                                job["status"] = (
                                    "complete" if change == "complete" else "running"
                                )
                            monitor.backend.lock.release()
                    finally:
                        release.set()
                        thread.join(timeout=2)
                    self.assertFalse(thread.is_alive())
                self.assertEqual({path: path.read_bytes() for path in before}, before)
                self.assertFalse((root / "log/batch_results.json").exists())
                self.assertNotIn(
                    monitor.views.get("run", {}).get("state"),
                    {"monitoring", "collecting"},
                )
                provider.collect_terminal.assert_not_called()
                monitor.backend.manual.consume_batch.assert_not_called()
                provider.submit.assert_not_called()
                provider.live.assert_not_called()

    def test_all_rejected_batches_do_not_start_a_futile_save_or_retry_loop(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            provider = Mock()
            provider.status.return_value = {
                "api_status": "completed",
                "counts": {"succeeded": 0, "errored": 1, "processing": 0},
            }
            provider.collect_terminal.return_value = ({}, ["one"], {})
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
                reads = provider.status.call_count
                monitor.tick()
                self.assertEqual(provider.status.call_count, reads)
                self.assertNotIn("run", monitor.views)
                self.assertEqual(job["status"], "failed")
                monitor.backend.manual.consume_batch.assert_not_called()
                provider.submit.assert_not_called()
                provider.live.assert_not_called()

    def test_a_refused_thinking_effort_ends_the_batch_with_its_one_message(self):
        # Every request carries the run's effort, so a provider refusing it
        # ends a Batch as it stops a Live run: with the one message, which
        # marks the effort's check refused (settings/store refused_in_run).
        from dazedtl.settings import effort

        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            write_json(
                root / "plan.json",
                {
                    "settings": {"model": "stand-in"},
                    "dazedtl_request_policy": {
                        "thinkingEffort": "low",
                        "thinkingEffortRefusals": effort.REFUSALS,
                    },
                },
            )
            monitor.backend.manual.failed_run = Mock()
            provider = Mock()
            provider.status.return_value = {
                "api_status": "completed",
                "counts": {"succeeded": 0, "errored": 1, "processing": 0},
            }
            reason = (
                "{'code': 'invalid_request', 'message': 'Reasoning is not supported'}"
            )
            provider.collect_terminal.return_value = ({}, {"one": reason}, {})
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
            self.assertEqual(
                (job["status"], job["message"]),
                ("failed", effort.rejection("stand-in", "low")),
            )
            monitor.backend.manual.failed_run.assert_called_once_with("run")
            # The provider's reason stays beside its request.
            self.assertEqual(
                read_json(root / "log/batch_history.json")["batches"][0][
                    "provider_errors"
                ],
                [{"custom_id": "one", "message": reason}],
            )

    def test_a_batch_with_no_successful_response_ends_once_with_its_reason(self):
        # A Guided Batch the provider answered no request of ended twice: its
        # worker saved "N files failed. Actors.json: ..." and the monitor then
        # saved "No successful Batch responses...", so Run history and the
        # banner disagreed and only the first ending reached failed_run.
        from dazedtl.compatibility.process_view import empty_batch

        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            monitor.backend.manual.failed_run = Mock()
            provider = Mock()
            provider.status.return_value = {
                "api_status": "completed",
                "counts": {"succeeded": 0, "errored": 1, "processing": 0},
            }
            reason = "{'code': 'invalid_request', 'message': 'Model is gone'}"
            provider.collect_terminal.return_value = ({}, {"one": reason}, {})
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
            ending = (
                "The provider ended every request of the Batch with an error: "
                "Model is gone. Use Translate for a fresh estimate of remaining "
                "work."
            )
            self.assertEqual((job["status"], job["message"]), ("failed", ending))
            monitor.backend.manual.failed_run.assert_called_once_with("run")
            # A worker that ended the run itself ended it with the same one
            # message, which the monitor leaves as it is.
            self.assertEqual(empty_batch(root), ending)
            monitor.settled.clear()
            monitor.backend.manual.failed_run.reset_mock()
            monitor.backend.manual.save.reset_mock()
            monitor.tick()
            monitor.backend.manual.failed_run.assert_not_called()
            monitor.backend.manual.save.assert_not_called()
            self.assertIn("run", monitor.settled)
            # A worker that could not read its records as it ended ended it
            # with its own message, which the monitor ended a second time.
            job["message"] = "2 files failed. Actors.json: no response"
            monitor.settled.clear()
            monitor.tick()
            monitor.backend.manual.failed_run.assert_not_called()
            monitor.backend.manual.save.assert_not_called()
            self.assertEqual(job["message"], "2 files failed. Actors.json: no response")

    def test_a_worker_that_found_its_batch_ended_reads_as_collecting_until_checked(
        self,
    ):
        # A worker that finds its Batch canceled exits failed and leaves the
        # results to the next check, up to 30 seconds later; meanwhile its run
        # read as a failed, unconfirmed submission.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor, job, _ = self.fixture(root)
            batch = {
                "id": "paid",
                "provider": "openai",
                "custom_ids": {"one": "key"},
                "api_status": "cancelled",
            }
            history = {"batches": [batch]}
            state = {"status": "submitted", "batches": [batch]}
            queue = {"key": {"payload": '{"Line1":"薬"}', "params": {}}}
            job["status"] = "failed"

            def save(history=history, state=state, queue=queue):
                write_json(root / "log/batch_history.json", history)
                write_json(root / "log/batch_state.json", state)
                write_json(root / "log/batch_requests.json", queue)

            save()
            self.assertEqual(monitor.view("run")["state"], "collecting")
            # Only runs the next check collects read that way: not without
            # providers, while a worker runs, with unsent requests, before
            # every Batch ended, after collection, or with nothing to collect.
            ended = {**batch, "request_counts": {"succeeded": 0, "canceled": 1}}
            for change in (
                lambda: setattr(monitor.backend, "allow_providers", False),
                lambda: job.update(status="running"),
                lambda: save(queue={**queue, "unsent": queue["key"]}),
                lambda: save(
                    history={"batches": [{**batch, "api_status": "in_progress"}]}
                ),
                lambda: save(state={**state, "status": "fetched"}),
                lambda: save(history={"batches": [ended]}),
            ):
                change()
                self.assertIsNone(monitor.view("run"))
                monitor.backend.allow_providers = True
                job["status"] = "failed"
                save()
            monitor.views["run"] = {"state": "error", "message": "Retrying"}
            self.assertEqual(monitor.view("run")["state"], "error")
            monitor.views.clear()
            provider = Mock()
            provider.status.return_value = {
                "api_status": "cancelled",
                "counts": {"succeeded": 1, "canceled": 0},
            }
            provider.collect_terminal.return_value = (
                {"key": {"text": '{"Line1":"Medicine"}'}},
                [],
                {},
            )
            with patch.object(
                batch_control, "TranslationProvider", return_value=provider
            ):
                monitor.tick()
            monitor.backend.manual.consume_batch.assert_called_once_with("run")
            self.assertIsNone(monitor.view("run"))
            provider.submit.assert_not_called()
