"""Warm history must stay cheap without hiding changed ownership or receipts."""

import os
import re
import sqlite3
import time
import tracemalloc
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dazedtl.compatibility import observations, process_view
from dazedtl.compatibility.dazedmtl import ExistingBackend
from dazedtl.compatibility.observations import RECHECKS, RunObservations
from dazedtl.compatibility.run_evidence import Evidence
from dazedtl.storage import write_json
from dazedtl.translation.files import digest, live_path, project_path


class ObservationTests(unittest.TestCase):
    def test_plan_headers_of_a_long_history_survive_between_polls(self):
        # A poll checks every saved run, so a history past the old 128-run
        # cache rebuilt every plan header on every poll.
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            runs = {}
            for index in range(150):
                folder = base / f"run{index}"
                write_json(folder / "plan.json", {"workflow": {"id": "w"}})
                runs[f"run{index}"] = {
                    "plan_hash": digest((folder / "plan.json").read_bytes())
                }
            backend = ExistingBackend.__new__(ExistingBackend)
            backend.manual = SimpleNamespace(folder=lambda i: base / i, jobs=runs)
            cache = RunObservations()
            with patch.object(
                backend,
                "saved_run_configuration",
                wraps=backend.saved_run_configuration,
            ) as read:
                for _ in range(2):
                    with cache.read():
                        for identity in runs:
                            cache.configuration(backend, identity)
                self.assertEqual(read.call_count, 150)

    def test_an_ended_runs_folder_is_read_once_and_still_follows_every_change(self):
        # A poll read every saved run's folder for its view, about a
        # millisecond a run, so a history of 200 runs took a third of a
        # second per poll. An ended run's answers are kept, and its record
        # changing, a file changing while it was read, the Batch monitor
        # writing there and a change nobody announced must each still show.
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            jobs = {}
            for index in range(20):
                write_json(base / f"run{index}/log/answer.json", {"text": "first"})
                jobs[f"run{index}"] = {"id": f"run{index}", "status": "complete"}
            cache = RunObservations()
            read = []

            def answer(identity):
                read.append(identity)
                return (base / identity / "log/answer.json").read_text("utf-8")

            def poll(watched=(), ended=True):
                with cache.read():
                    return {
                        identity: cache.run_reads(
                            base / identity,
                            job,
                            ended=ended,
                            watched=identity in watched,
                        ).read("answer", lambda identity=identity: answer(identity))
                        for identity, job in jobs.items()
                    }

            with patch.object(
                observations, "process_stamp", wraps=observations.process_stamp
            ) as stamped:
                first = poll()
                self.assertEqual(len(read), 20)
                # The poll after a read confirms nothing changed during it.
                self.assertEqual(poll(), first)
                self.assertEqual(stamped.call_count, 40)
                for _ in range(10):
                    before = stamped.call_count
                    self.assertEqual(poll(), first)
                    self.assertLessEqual(stamped.call_count - before, RECHECKS)
                self.assertEqual(len(read), 20)
                # A change nobody announced shows within a few polls.
                write_json(base / "run5/log/answer.json", {"text": "second, by hand"})
                seen = next(
                    count for count in range(1, 10) if "second" in poll()["run5"]
                )
                self.assertLessEqual(seen, 2 * -(-20 // RECHECKS))
                self.assertEqual(read[20:], ["run5"])
                # A worker starts or ends by changing the run's record.
                write_json(base / "run3/log/answer.json", {"text": "third, by a run"})
                jobs["run3"] = {**jobs["run3"], "status": "failed"}
                self.assertIn("third", poll()["run3"])
                # The Batch monitor's writes show at once.
                write_json(base / "run7/log/answer.json", {"text": "fourth, collected"})
                self.assertIn("fourth", poll(watched={"run7"})["run7"])
                self.assertEqual(read[20:], ["run5", "run3", "run7"])
                # A working run, and anything outside a poll, reads each time.
                count = len(read)
                poll(ended=False)
                self.assertEqual(len(read), count + 20)
                cache.run_reads(base / "run0", jobs["run0"], ended=True).read(
                    "answer", lambda: answer("run0")
                )
                self.assertEqual(len(read), count + 21)

    def test_a_watched_run_is_compared_on_every_look_between_polls(self):
        # Looks between polls, such as an Apply's collection, leave rechecks
        # to the polls, and one stopped comparing a run the Batch monitor
        # writes into, so it applied without the output that just landed.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_json(root / "log/answer.json", {"text": "first"})
            job = {"id": "run", "status": "complete"}
            cache = RunObservations()

            def look(poll=False):
                with cache.read(poll=poll):
                    return [
                        cache.run_reads(root, job, ended=True, watched=True).read(
                            "answer",
                            lambda: (root / "log/answer.json").read_text("utf-8"),
                        )
                        for _ in range(2)
                    ]

            look(poll=True)
            look(poll=True)
            write_json(root / "log/answer.json", {"text": "second, collected"})
            with patch.object(
                observations, "process_stamp", wraps=observations.process_stamp
            ) as stamped:
                self.assertIn("second", look()[0])
                # Once in each look, not on every read within it.
                before = stamped.call_count
                look()
                self.assertEqual(stamped.call_count - before, 1)

    def test_kept_run_reads_drop_a_file_changed_mid_read_a_failed_read_and_new_inputs(
        self,
    ):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "log/answer.json"
            write_json(path, {"text": "first"})
            job = {"id": "run", "status": "complete"}
            cache = RunObservations()

            def poll(compute, given=None):
                with cache.read():
                    return cache.run_reads(root, job, ended=True).read(
                        "answer", compute, given
                    )

            def torn():
                # The worker's last write lands while the poll reads.
                value = path.read_text("utf-8")
                write_json(path, {"text": "second, written during the read"})
                return value

            self.assertIn("first", poll(torn))
            self.assertIn("second", poll(lambda: path.read_text("utf-8")))

            # A read that fails, as a file another program holds open does on
            # Windows, is read again instead of failing for good.
            def failing():
                raise OSError("The file is in use.")

            other = RunObservations()
            with other.read(), self.assertRaises(OSError):
                other.run_reads(root, job, ended=True).read("answer", failing)
            with other.read():
                self.assertEqual(
                    other.run_reads(root, job, ended=True).read("answer", lambda: 1),
                    1,
                )
            # An answer computed from more than the folder follows that too.
            given = {"applied": []}
            self.assertEqual(poll(lambda: "nothing applied", given), "nothing applied")
            given["applied"].append("Items.json")
            self.assertEqual(poll(lambda: "applied", given), "applied")
            self.assertEqual(poll(lambda: "unread", given), "applied")

    def test_plan_observations_follow_replacements_and_never_replace_execution_validation(
        self,
    ):
        # Same-size replacements with a retained mtime must not keep an old
        # owner, and a warm UI must not bypass the execution plan hash check.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "plan.json"
            plan = {
                "workflow": {"id": "first"},
                "settings": {"language": "English"},
                "dazedtl_continuation": {"text": "Not needed in a history observation"},
            }
            write_json(path, plan)
            backend = ExistingBackend.__new__(ExistingBackend)
            backend.manual = SimpleNamespace(
                folder=lambda _: root,
                jobs={"run": {"plan_hash": digest(path.read_bytes())}},
            )
            cache = RunObservations()
            with patch.object(
                backend,
                "saved_run_configuration",
                wraps=backend.saved_run_configuration,
            ) as read:
                for _ in range(2):
                    with cache.read():
                        view = cache.configuration(backend, "run")
                        self.assertEqual(view["workflow"]["id"], "first")
                        self.assertNotIn("dazedtl_continuation", view)
                self.assertEqual(read.call_count, 1)
                self.assertIn(
                    "dazedtl_continuation", cache.configuration(backend, "run")
                )
                self.assertEqual(read.call_count, 2)
                before = path.stat()
                write_json(path, {**plan, "workflow": {"id": "other"}})
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertEqual(path.stat().st_size, before.st_size)
                with (
                    cache.read(),
                    self.assertRaisesRegex(ValueError, "configuration changed"),
                ):
                    cache.configuration(backend, "run")
                backend.manual.jobs["run"]["plan_hash"] = digest(path.read_bytes())
                with cache.read():
                    self.assertEqual(
                        cache.configuration(backend, "run")["workflow"]["id"], "other"
                    )
                path.unlink()
                with cache.read(), self.assertRaises(ValueError):
                    cache.configuration(backend, "run")

    def test_history_cache_refreshes_output_loss_fragments_and_poll_changes_without_cross_run_leaks(
        self,
    ):
        # Positive saved-output evidence must disappear on disk changes even
        # when the in-memory job is unchanged; new fragments and polling
        # receipts must update independently, without sharing mutable UI rows.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            filename = "Map001.json"
            output = root / "translated" / filename
            write_json(output, {"text": "Potion"})
            plan = {"mode": "batch", "selected": [filename]}
            write_json(root / "plan.json", plan)
            job = {
                "id": "run",
                "mode": "batch",
                "status": "complete",
                "phase": "done",
                "files": [filename],
                "completed": [filename],
                "outputs": {filename: digest(output.read_bytes())},
                "plan_hash": digest((root / "plan.json").read_bytes()),
            }
            write_json(root / "job.json", job)
            entry = {
                "payload": '{"Line1":"薬"}',
                "params": {},
                "dazedtl_file": filename,
                "dazedtl_sources": ["owned"],
            }
            write_json(root / "log/batch_requests.json", {"request": entry})
            batch = {
                "id": "batch",
                "status": "consumed",
                "api_status": "completed",
                "custom_ids": {"one": "request"},
                "request_counts": {"succeeded": 1},
            }
            write_json(root / "log/batch_history.json", {"batches": [batch]})
            write_json(
                root / "log/batch_state.json", {"status": "fetched", "batches": [batch]}
            )
            write_json(
                root / "log/batch_results.json",
                {"request": {"text": '{"translations":["Potion"]}'}},
            )
            cache = RunObservations()

            def observe(folder=root, current=job):
                with cache.read():
                    return cache.process(folder, current, plan)

            with (
                patch.object(
                    process_view, "summary", wraps=process_view.summary
                ) as summarize,
                patch.object(
                    process_view, "request_view", wraps=process_view.request_view
                ) as read_requests,
            ):
                first = observe()
                self.assertEqual(first["files"][filename]["states"], ["saved"])
                first["files"][filename]["states"][0] = "changed by UI"
                self.assertEqual(observe()["files"][filename]["states"], ["saved"])
                self.assertEqual(summarize.call_count, 1)
                self.assertEqual(read_requests.call_count, 1)
                output.unlink()
                self.assertTrue(observe()["retryBlocked"])
                self.assertEqual(summarize.call_count, 2)
                fragment = root / "log/batch_requests.json.parts/new.json"
                write_json(
                    fragment, {"later": {**entry, "payload": '{"Line1":"回復"}'}}
                )
                # A fragment still being written is no evidence yet, and a
                # changed run reads its queue (every fragment) once.
                writing = fragment.with_name("next.json.1.2.tmp")
                writing.write_text('{"partial', encoding="utf-8")
                with patch.object(
                    process_view, "queue", wraps=process_view.queue
                ) as read_queue:
                    self.assertEqual(observe()["prepared"], 2)
                self.assertEqual(read_queue.call_count, 1)
                writing.unlink()
                fragment.unlink()
                self.assertEqual(observe()["prepared"], 1)
                # Another project can use the same run ID; absolute roots own
                # the cached evidence, and action reads still reconstruct it.
                other = root / "other"
                other.mkdir()
                self.assertEqual(observe(other)["prepared"], 0)
                before = summarize.call_count
                cache.process(root, job, plan)
                self.assertEqual(summarize.call_count, before + 1)
                write_json(
                    root / "log/batch_history.json",
                    {"batches": [{**batch, "api_status": "in_progress"}]},
                )
                pending = {
                    **deepcopy(job),
                    "status": "running",
                    "phase": "poll_status",
                    "batch_detail": [
                        {
                            "id": "batch",
                            "api_status": "finalizing",
                            "counts": {"succeeded": 1},
                        }
                    ],
                }
                self.assertEqual(
                    observe(current=pending)["batches"][0]["status"], "finalizing"
                )
                pending["dazedtl_batch_cancellations"] = {
                    "batch": {"status": "cancelling"}
                }
                self.assertEqual(
                    observe(current=pending)["batches"][0]["status"], "cancelling"
                )

    def test_new_and_wal_ledger_writes_invalidate_both_summary_and_ledger_caches(
        self,
    ):
        # A worker opens its ledger before creating the tables, so a poll can
        # read an empty database. A committed WAL update need not touch the
        # main database file. Caching only that file leaves prepared rows
        # visible after provider submission.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "log/dazedtl-process.sqlite3"
            path.parent.mkdir()
            sqlite3.connect(path).close()
            cache = RunObservations()
            job, plan = (
                {"mode": "translate", "status": "running"},
                {"mode": "translate"},
            )
            with cache.read():
                self.assertEqual(cache.process(root, job, plan)["files"], {})
            evidence = Evidence(root, "translate")
            evidence.local.filename, evidence.local.sources = "Map001.json", ["owned"]
            evidence.prepared(
                {"messages": [{"role": "user", "content": '{"Line1":"薬"}'}]}
            )
            connection = sqlite3.connect(path)
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA wal_autocheckpoint=0")
                signature = process_view.file_stamp(path)
                with cache.read():
                    self.assertEqual(
                        cache.process(root, job, plan)["files"]["Map001.json"][
                            "states"
                        ],
                        ["prepared"],
                    )
                connection.execute("UPDATE requests SET state='submitted'")
                connection.commit()
                self.assertEqual(process_view.file_stamp(path), signature)
                with cache.read():
                    view = cache.process(root, job, plan)
                    self.assertEqual(
                        view["files"]["Map001.json"]["states"], ["submitted"]
                    )
                    self.assertTrue(view["retryBlocked"])
                # A Live run's ledger changes with every request. The rows
                # its view keeps hold no request bodies, which held
                # gigabytes on long runs; the exact payload reads them.
                self.assertNotIn("params", process_view.ledger_records(root)[0])
                self.assertEqual(
                    process_view.payload(root, 0)["messages"][0]["content"],
                    '{"Line1":"薬"}',
                )
            finally:
                connection.close()

    def test_a_changing_batch_queue_keeps_one_copy_between_polls(self):
        # A collecting Batch's queue file changes between polls, and a large
        # game's queue is about 100 MB; a read cached per change kept a full
        # copy of each version.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "log/batch_requests.json"

            def change(version):
                write_json(
                    path,
                    {
                        f"r{n}": {"params": f"{version} {n} " + "x" * 60}
                        for n in range(2000)
                    },
                )
                past = time.time() - 60 + version
                os.utime(path, (past, past))

            tracemalloc.start()
            try:
                change(0)
                start = tracemalloc.get_traced_memory()[0]
                self.assertEqual(process_view.queue(root)["r1"]["params"][:4], "0 1 ")
                copy = tracemalloc.get_traced_memory()[0] - start
                for version in range(1, 6):
                    change(version)
                    self.assertEqual(len(process_view.queue(root)), 2000)
                grown = tracemalloc.get_traced_memory()[0] - start
            finally:
                tracemalloc.stop()
            self.assertLess(grown, 2 * copy)

    def test_a_polls_file_view_answers_like_project_path_and_rereads_changed_files(
        self,
    ):
        # Polls list each folder once and reuse digests by stat signature. A
        # wrong answer would let a link through or show a changed game file's
        # estimate as current; a file rewritten within one clock tick keeps
        # its signature.
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / "www/data/Map001.json"
            write_json(path, {"text": "one"})
            cache = RunObservations()

            def observed(read):
                with cache.read():
                    return read(cache.files())

            self.assertEqual(
                observed(
                    lambda files: files.project_path(root, "www/data/Map001.json")
                ),
                project_path(root, "www/data/Map001.json"),
            )
            self.assertEqual(live_path(root, "www/data/Map001.json"), path)
            write_json(root / "Map001.json", {})
            with self.assertRaises(ValueError):
                live_path(root, "/Map001.json")  # Rooted, not inside root.
            try:
                (root / "www/data/Linked.json").symlink_to(path)
            except OSError:  # Windows without the symbolic link privilege
                pass
            for relative in (
                "www/data/Linked.json",
                "www/data/Missing.json",
                "../Map001.json",
                "www\\data\\Map001.json",
            ):
                with self.assertRaises(ValueError) as expected:
                    project_path(root, relative)
                with self.assertRaisesRegex(
                    ValueError, re.escape(str(expected.exception))
                ):
                    observed(lambda files: files.project_path(root, relative))
                # A live run file is checked by its folder, with the same answer.
                with self.assertRaisesRegex(
                    ValueError, re.escape(str(expected.exception))
                ):
                    live_path(root, relative)
            self.assertEqual(
                observed(lambda files: files.digest(path)), digest(path.read_bytes())
            )
            stamp = path.stat()
            path.write_bytes(path.read_bytes().replace(b"one", b"two"))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(
                observed(lambda files: files.digest(path)), digest(path.read_bytes())
            )
            # A settled file is read once, then again only after it changes.
            settled = time.time_ns() - 3600 * 10**9
            os.utime(path, ns=(settled, settled))
            current = observed(lambda files: files.digest(path))
            with patch("builtins.open", side_effect=AssertionError("read again")):
                self.assertEqual(observed(lambda files: files.digest(path)), current)
            write_json(path, {"text": "three"})
            os.utime(path, ns=(settled, settled))
            self.assertEqual(
                observed(lambda files: files.digest(path)), digest(path.read_bytes())
            )
