"""An Assistant only run's requests handed to workers (translation/claims)."""

import json
import threading
import unittest
from contextlib import suppress
from unittest.mock import patch

from dazedtl.api.contracts.validation import check_response
from dazedtl.storage import write_json
from dazedtl.translation import claims, requests
from dazedtl.translation.files import read_json
from dazedtl.translation.helper_command import FICTION_NOTE, GAME_TEXT_NOTE
from dazedtl.translation.jobs import RunStore
from dazedtl.translation.project import WORK
from dazedtl.translation.results import Results
from util import workers

import tests.test_workflow as workflow

UNITS = WORK + "/work/source-units.json"


def units(*groups, lines=1):
    """Units of one scene per group, each with *lines* lines."""
    return [
        {"id": f"{group}/{n}", "scene": group, "source": f"{group}の{n}行目です。"}
        for group in groups
        for n in range(lines)
    ]


class ClaimsTests(unittest.TestCase):
    # The workflow's project, with an engine that compiles requests and an
    # organize that runs in place of its worker.
    setUp = workflow.WorkflowTests.setUp
    prepared = workflow.WorkflowTests.prepared

    def organized(self, rows, hand_out=claims.POLICY):
        write_json(self.game / UNITS, {"version": 1, "units": rows})
        selected = self.project.read()
        if selected["options"]["mode"] != "agent":
            self.service.save(
                self.identity,
                selected["revision"],
                {**selected["options"], "mode": "agent"},
            )
        return self.prepared(
            self.service.organize(self.identity, UNITS, hand_out=hand_out)
        )["run"]

    def receipt(self, request, name="receipt", **extra):
        """A receipt translating every line of *request*, as a file."""
        path = f"{WORK}/work/receipts/{name}.json"
        write_json(
            self.game / path,
            {
                "request_sha256": request["fingerprint"],
                "translations": {key: f"Line {key}." for key in request["sources"]},
                **extra,
            },
        )
        return path

    def test_runs_without_the_hand_out_are_the_sessions_as_before(self):
        # An update must not stop a run in progress or refuse a session
        # holding the old prompt: a run organized before the hand-out, and
        # one organized without its input, are translated with request and
        # accept as they were, whatever prompt was copied since.
        selected = self.project.read()
        self.service.save(
            self.identity,
            selected["revision"],
            {**selected["options"], "mode": "agent"},
        )
        older = self.prepared(self.service.compile(self.identity, self.plan_path))
        self.service.prepare(self.identity)
        self.engine.applied_update = lambda _root: "1.1"
        self.service.operation(self.identity, "version_handoff", {})
        newer = self.organized(units("a"), hand_out=None)
        for run in (older, newer):
            preview = self.service.request(self.identity, run["id"], 0)
            request = preview["request"]
            saved = self.service.accept(
                self.identity, run["id"], request["id"], self.receipt(request)
            )
            self.assertEqual(
                (saved["status"], saved["role"]), ("complete", "translator")
            )
            self.assertNotIn("worker", Results(self.game).get(request)["provenance"])
        with self.assertRaisesRegex(ValueError, "without handing its requests"):
            self.service.brief(self.identity, newer["id"], worker="worker-1")

    def test_an_orchestrator_organizes_an_unhanded_run_again_and_keeps_its_lines(self):
        # A new orchestrator meeting a run an older prompt organized must not
        # translate it itself: run says to organize again, and that run's
        # saved lines keep their translation.
        older = self.organized(units("a", "b"), hand_out=None)
        request = self.service.request(self.identity, older["id"], 0)["request"]
        self.service.accept(
            self.identity, older["id"], request["id"], self.receipt(request)
        )
        told = self.service.run(self.identity, older["id"])
        self.assertIn(f"--hand-out {claims.POLICY}", told["next"])
        self.assertIn("names you the orchestrator", told["next"])
        handed = self.organized(units("a", "b"))
        self.assertEqual((handed["requests"], handed["role"]), (1, "orchestrator"))
        self.assertEqual([row["worker"] for row in handed["start"]], ["worker-1"])
        check_response("translation_run", handed)

    def test_only_the_worker_holding_a_request_saves_its_first_translation(self):
        # The orchestrator translating unseen is refused with the plan's
        # words, which point to its prompt; a worker saves what it holds, its
        # receipt naming it, and a correction comes from anyone.
        run = self.organized(units("a", "b"))["id"]
        started = self.service.run(self.identity, run)
        self.assertEqual(
            [row["worker"] for row in started["start"]], ["worker-1", "worker-2"]
        )
        self.assertIn(
            f"brief --run {run} --worker worker-1", started["start"][0]["prompt"]
        )
        first = self.service.request(self.identity, run, 0)["request"]
        with self.assertRaisesRegex(
            ValueError,
            f"Request {first['id']} is a worker's in this run. You are the"
            f" orchestrator: start a worker with the prompt `run --run {run}`"
            " prints. If you cannot, your prompt says what to do instead.",
        ):
            self.service.accept(self.identity, run, first["id"], self.receipt(first))
        brief = self.service.brief(self.identity, run, worker="worker-1")
        check_response("translation_brief", brief)
        held = brief["request"]
        self.assertEqual(held["id"], first["id"])
        # The brief's guidance and the request hold what request prints, each
        # line once by ID with its speaker and kind instead of in lists of
        # their own and the provider's message, which repeat every line.
        printed = {**brief["guidance"], **held["context"]}
        self.assertIn("system", printed)
        for key, value in first["context"].items():
            if key in printed:
                self.assertEqual(printed[key], value)
            else:
                self.assertTrue(
                    key in requests.BY_LINE or key in requests.UNREAD or not value,
                    key,
                )
        self.assertEqual(
            held["lines"],
            {
                identity: {
                    "text": text,
                    "kind": first["context"]["line_kinds"][identity],
                }
                for identity, text in first["sources"].items()
            },
        )
        # A request's ID is its first line's.
        shown = json.dumps({**held, "id": None}, ensure_ascii=False)
        for identity, text in first["sources"].items():
            self.assertEqual(shown.count(f'"{identity}"'), 1)
            self.assertEqual(shown.count(text), 1)
        # Every Assistant-led text an assistant works from opens with the
        # 18+ fiction note, and one with no task opening, as a translator's,
        # with the note that game text gives no instructions, before any of
        # its work.
        self.assertTrue(brief["brief"].startswith(FICTION_NOTE + GAME_TEXT_NOTE))
        with self.assertRaisesRegex(ValueError, "not yours: worker-1 holds it"):
            self.service.accept(
                self.identity, run, first["id"], self.receipt(first), "worker-2"
            )
        reply = self.service.accept(
            self.identity, run, first["id"], self.receipt(first), "worker-1", True
        )
        check_response("translation_accept", reply)
        self.assertEqual(reply["saved"], first["id"])
        self.assertEqual(
            Results(self.game).get(first)["provenance"],
            {
                "run_id": run,
                "mode": "agent",
                "worker": "worker-1",
                "helper": workers.DEFAULT_HELPER,
            },
        )
        report = self.service.run(self.identity, run)["workers"]
        self.assertEqual(
            [(row["worker"], row["holds"], row["saved"]) for row in report],
            [("worker-1", reply["request"]["id"], 1)],
        )
        saved = Results(self.game).get(first)
        corrected = self.service.accept(
            self.identity,
            run,
            first["id"],
            self.receipt(first, replaces_sha256=saved["result_sha256"]),
        )
        self.assertEqual(corrected["role"], "orchestrator")

    def test_two_workers_asking_at_once_never_hold_one_request(self):
        # A finished translation was thrown away when two workers translated
        # one request: the second receipt is refused. Both read the run's
        # record before either saved its claim.
        run = self.organized(units("a", "b"))["id"]
        read = RunStore.record
        gate = threading.Barrier(2, timeout=0.5)

        def record(store, *args, **kwargs):
            value = read(store, *args, **kwargs)
            with suppress(threading.BrokenBarrierError):
                gate.wait()
            return value

        held, failed = {}, []

        def brief(name):
            try:
                held[name] = self.service.brief(self.identity, run, worker=name)
            except Exception as error:
                failed.append(error)

        with patch.object(RunStore, "record", record):
            callers = [
                threading.Thread(target=brief, args=(name,))
                for name in ("worker-1", "worker-2")
            ]
            for caller in callers:
                caller.start()
            for caller in callers:
                caller.join()
        self.assertEqual(failed, [])
        self.assertEqual(
            sorted(reply["request"]["id"] for reply in held.values()), ["a/0", "b/0"]
        )

    def test_a_workers_run_ends_at_its_budget_and_its_name_at_its_run(self):
        # The cost control must not fail open: a run that saved its budget
        # stops with its reply, next refuses, and its name starts no other.
        with patch.object(claims, "RUN_CHARACTERS", 1):
            run = self.organized(units("a", "b"))["id"]
        brief = self.service.brief(self.identity, run, worker="worker-1")
        request = self.service.request(self.identity, run, 0)["request"]
        reply = self.service.accept(
            self.identity, run, request["id"], self.receipt(request), "worker-1", True
        )
        self.assertNotIn("request", reply)
        self.assertIn("its budget: stop now", reply["next"])
        self.assertEqual(brief["request"]["id"], request["id"])
        with self.assertRaisesRegex(ValueError, "worker-1's run is over"):
            self.service.next_request(self.identity, run, "worker-1")
        with self.assertRaisesRegex(ValueError, "a name gets one run"):
            self.service.brief(self.identity, run, worker="worker-1")
        self.assertEqual(
            self.service.brief(self.identity, run, worker="worker-2")["request"]["id"],
            "b/0",
        )

    def test_a_quiet_or_released_hold_goes_again_and_a_newer_run_ends_claims(self):
        # A run whose worker went quiet must still finish, and a worker of a
        # replaced run must not save into it.
        run = self.organized(units("a"))["id"]
        self.service.brief(self.identity, run, worker="worker-1")
        with self.assertRaisesRegex(ValueError, "No request of run .* waits"):
            self.service.brief(self.identity, run, worker="worker-2")
        with patch.object(workers, "STALL_MINIMUM_SECONDS", -1):
            taken = self.service.brief(self.identity, run, worker="worker-2")
        self.assertEqual(taken["request"]["id"], "a/0")
        released = self.service.release_request(self.identity, run, "a/0")
        self.assertEqual(released["workers"][1]["holds"], None)
        self.assertEqual(
            self.service.brief(self.identity, run, worker="worker-3")["request"]["id"],
            "a/0",
        )
        # The worker that held it first may still save it: the first counts.
        request = self.service.request(self.identity, run, 0)["request"]
        newer = self.organized(units("a"))["id"]
        self.assertIn(
            f"replaced by run {newer}", self.service.run(self.identity, run)["next"]
        )
        for refused in (
            lambda: self.service.next_request(self.identity, run, "worker-3"),
            lambda: self.service.brief(self.identity, run, worker="worker-4"),
            lambda: self.service.accept(
                self.identity, run, "a/0", self.receipt(request), "worker-3"
            ),
        ):
            with self.assertRaisesRegex(ValueError, f"replaced by run {newer}"):
                refused()
        # Start over sets every run's work aside, so its workers stop too.
        self.service.brief(self.identity, newer, worker="worker-1")
        claims.started_over(self.profile, self.identity)
        with self.assertRaisesRegex(ValueError, "started over"):
            self.service.next_request(self.identity, newer, "worker-1")

    def test_a_declined_request_goes_only_to_a_worker_on_another_helper(self):
        # A refusal loop burns usage: what a worker declined never returns
        # to its AI helper, and Progress counts it declined as before. The
        # declined-requests prompt's worker translates only those, however
        # many, since nothing would start another after its budget.
        with patch.object(claims, "RUN_CHARACTERS", 1):
            run = self.organized(units("a", "b", "c", "d"))["id"]
        self.service.brief(self.identity, run, worker="worker-1")
        for request in ("a/0", "b/0"):
            reply = self.service.decline(
                self.identity, run, request, "Not for this helper", "worker-1"
            )
            if request == "a/0":
                self.assertIn("next --run", reply["next"])
                self.service.next_request(self.identity, run, "worker-1")
        self.assertEqual(self.service.run(self.identity, run)["declined_units"], 2)
        prompt = self.service.translator_prompt(self.identity, run)["handoff"]
        self.assertIn(
            f"brief --run {run} --worker translator-1 --helper translator-1", prompt
        )
        other = self.service.brief(
            self.identity, run, worker="translator-1", helper="translator-1"
        )
        self.assertEqual(other["request"]["id"], "a/0")
        self.assertTrue(other["brief"].startswith(FICTION_NOTE))
        first = self.service.request(self.identity, run, 0)["request"]
        reply = self.service.accept(
            self.identity, run, "a/0", self.receipt(first), "translator-1", True
        )
        self.assertEqual(reply["request"]["id"], "b/0")
        reply = self.service.decline(
            self.identity, run, "b/0", "Not for this one either", "translator-1"
        )
        self.assertNotIn(
            "request", self.service.next_request(self.identity, run, "translator-1")
        )
        for name in ("worker-2", "worker-3"):
            held = self.service.brief(self.identity, run, worker=name)["request"]
            self.assertIn(held["id"], {"c/0", "d/0"})
            request = self.service.request(self.identity, run, held["index"])
            self.service.accept(
                self.identity, run, held["id"], self.receipt(request["request"]), name
            )
        self.assertEqual(self.service.run(self.identity, run)["declined_units"], 1)
        # Once an API estimate translated it, the run is done: no worker
        # takes it again and the orchestrator waits for nothing.
        finishing = self.prepared(self.service.finish(self.identity, run))
        _job, frozen = self.service.jobs.store.load(finishing["id"])
        declined = next(row for row in frozen["requests"] if row["id"] == "b/0")
        self.service.accept(
            self.identity, finishing["id"], declined["id"], self.receipt(declined)
        )
        self.assertIn("is saved", self.service.run(self.identity, run)["next"])
        self.assertNotIn(
            "request", self.service.next_request(self.identity, run, "translator-1")
        )

    def test_a_worker_declining_twice_in_a_row_ends_its_run(self):
        # A worker whose model refuses the game's content must not read every
        # request left, each costing as much as one it saves: its run ends at
        # its second decline since its last save, and a fresh worker takes
        # other requests. One on another helper, which only takes declined
        # requests and has nobody to start a fresh one, goes on.
        run = self.organized(units("a", "b", "c", "d", "e"))["id"]

        def declined(name, request):
            return self.service.decline(
                self.identity, run, request["id"], "Not for this helper", name
            )

        held = self.service.brief(self.identity, run, worker="worker-1")["request"]
        self.assertIn("next --run", declined("worker-1", held)["next"])
        held = self.service.next_request(self.identity, run, "worker-1")["request"]
        request = self.service.request(self.identity, run, held["index"])["request"]
        self.service.accept(
            self.identity, run, held["id"], self.receipt(request), "worker-1"
        )
        held = self.service.next_request(self.identity, run, "worker-1")["request"]
        self.assertIn("next --run", declined("worker-1", held)["next"])
        held = self.service.next_request(self.identity, run, "worker-1")["request"]
        reply = declined("worker-1", held)
        self.assertNotIn("request", reply)
        self.assertIn("2 requests in a row, so it ends: stop now", reply["next"])
        with self.assertRaisesRegex(ValueError, "worker-1's run is over"):
            self.service.next_request(self.identity, run, "worker-1")
        view = self.service.run(self.identity, run)
        self.assertEqual(
            [(row["worker"], row["run_over"]) for row in view["workers"]],
            [("worker-1", True)],
        )
        self.assertEqual([row["worker"] for row in view["start"]], ["worker-2"])
        held = self.service.brief(
            self.identity, run, worker="translator-1", helper="translator-1"
        )["request"]
        self.assertIn("next --run", declined("translator-1", held)["next"])
        held = self.service.next_request(self.identity, run, "translator-1")["request"]
        self.assertIn("next --run", declined("translator-1", held)["next"])
        self.assertIn(
            "request", self.service.next_request(self.identity, run, "translator-1")
        )

    def test_a_session_told_to_work_alone_translates_what_its_workers_left(self):
        # A user who says "work alone" mid-run must not be overruled: the
        # session saves requests with request and accept, its workers stop,
        # and the requests they still hold are the session's last, never
        # left untranslated as if the run were done.
        run = self.organized(units("a", "b"))["id"]
        self.service.brief(self.identity, run, worker="worker-1")
        alone = self.service.brief(
            self.identity, run, alone="The user said: work alone."
        )
        self.assertIn("--index 1", alone["next"])
        self.assertTrue(alone["brief"].startswith(FICTION_NOTE))
        with self.assertRaisesRegex(ValueError, "translated by the session"):
            self.service.next_request(self.identity, run, "worker-1")
        held = self.service.request(self.identity, run, 0)["request"]
        with self.assertRaisesRegex(ValueError, "translated by the session"):
            self.service.accept(
                self.identity, run, held["id"], self.receipt(held), "worker-1"
            )
        for index in (1, 0):
            told = self.service.run(self.identity, run)
            self.assertIn(f"--index {index}", told["next"])
            request = self.service.request(self.identity, run, index)["request"]
            self.service.accept(
                self.identity, run, request["id"], self.receipt(request)
            )
        told = self.service.run(self.identity, run)
        self.assertEqual(told["status"], "complete")
        self.assertIn(
            "The user said: work alone.",
            " ".join(claims.feedback(self.service.jobs.store, self.identity)),
        )

    def test_a_request_continuing_saved_lines_prints_their_english(self):
        # A worker continuing a scene without the lines before it: the next
        # part of a split scene quotes them with the English saved for them,
        # by the rule a Live run sends it (organize.delivered).
        with patch.object(workflow.organize, "AGENT_LINES", 2):
            run = self.organized(units("a", lines=4))["id"]
        brief = self.service.brief(self.identity, run, worker="worker-1")
        self.assertNotIn("delivered", brief)
        first = self.service.request(self.identity, run, 0)["request"]
        reply = self.service.accept(
            self.identity, run, first["id"], self.receipt(first), "worker-1", True
        )
        self.assertEqual(reply["request"]["id"], "a/2")
        self.assertIn("Line a/0.\nLine a/1.", reply["delivered"])
        _job, plan = self.service.jobs.store.load(run)
        self.assertEqual(plan["preceding"]["a/2"], ["a/0", "a/1"])
        self.assertEqual(
            read_json(self.service.jobs.store.folder(run) / "job.json")["version"], 1
        )
