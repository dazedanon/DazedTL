"""Hermetic process evidence and state response mapping, without providers."""

import json
import re
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from dazedtl.compatibility import process_view, request_scope, state_requests
from dazedtl.compatibility.run_evidence import Evidence
from dazedtl.settings.store import Settings
from dazedtl.storage import write_json
from dazedtl.translation.files import digest

from tests.engine import point, replaced_modules


class ProcessTests(unittest.TestCase):
    def test_live_provider_errors_retain_sanitized_bodies_without_changing_submission_guards(
        self,
    ):
        # OpenRouter's useful failure was in metadata.raw; retaining only its
        # generic message hid the cause. Wrapped SDK and text errors also lost
        # their bodies. Retention must not expose secrets or authorize a retry.
        secret = "fixture-private-value"
        raw = json.dumps(
            {
                "error": "Unsupported response schema",
                "api_key": "nested-private-value",
                "detail": "x" * 2200 + " tail detail",
                "authorization": "Bearer hidden",
            }
        )
        nested = {
            "error": {
                "message": "Provider returned error",
                "code": 400,
                "metadata": {
                    "provider_name": "Fixture host",
                    "raw": raw,
                    "echo": secret,
                    "X-API-Key": "header-private-value",
                },
            }
        }
        cases = [
            ("nested", nested, 400, False),
            ("wrapped", nested, 400, True),
            (
                "text",
                "Upstream unavailable\nBearer sk-fixture-token\n" + secret,
                502,
                False,
            ),
            ("http_body", None, 503, False),
            ("transport", None, None, False),
            ("bounded", "x" * 63_998 + secret + "tail" * 1000, 500, False),
        ]
        with TemporaryDirectory() as temporary:
            for name, body, status, wrapped in cases:
                with self.subTest(name=name):
                    root = Path(temporary) / name
                    evidence = Evidence(root, "translate")
                    failure = RuntimeError(
                        "Private exception request headers must not be saved: " + secret
                    )
                    failure.body, failure.status_code = body, status
                    if name == "http_body":
                        failure.response = SimpleNamespace(
                            text="<html>Gateway unavailable</html>"
                        )
                    params = {
                        "model": "fixture",
                        "messages": [{"role": "user", "content": '{"Line1":"薬"}'}],
                    }
                    calls = []

                    def native(user):
                        calls.append(user)
                        evidence.record(params)
                        if wrapped:
                            try:
                                raise failure
                            except RuntimeError:
                                raise ValueError(
                                    "Native wrapper also contains private request details"
                                )
                        raise failure

                    translation = SimpleNamespace(
                        queue_batch_request=point(lambda *_: "unused"),
                        _join_queued_request=point(lambda kept, _entry: kept),
                        _write_request_debug_log=point(lambda *_: None),
                        translateText=point(native),
                        translateAI=point(lambda text: None),
                        openai=SimpleNamespace(api_key=secret),
                    )
                    evidence.install(translation)
                    with self.assertRaises((RuntimeError, ValueError)):
                        translation.translateText('{"Line1":"薬"}')
                    payload = process_view.payload(root, 0)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(
                        payload["state"],
                        "failed" if status == 400 and not wrapped else "uncertain",
                    )
                    self.assertIsNone(payload["response"])
                    self.assertIsNone(payload["translations"])
                    self.assertIsNone(payload["usage"])
                    detail = payload["error"]
                    self.assertEqual(detail["status"], status)
                    retained = json.dumps(detail)
                    for private in (
                        secret,
                        "nested-private-value",
                        "header-private-value",
                        "sk-fixture-token",
                        "Bearer hidden",
                        "Private exception",
                        "Native wrapper",
                    ):
                        self.assertNotIn(private, retained)
                    if name in {"nested", "wrapped"}:
                        metadata = detail["body"]["error"]["metadata"]
                        self.assertEqual(metadata["provider_name"], "Fixture host")
                        self.assertEqual(
                            json.loads(metadata["raw"])["error"],
                            "Unsupported response schema",
                        )
                        self.assertTrue(
                            json.loads(metadata["raw"])["detail"].endswith(
                                "tail detail"
                            )
                        )
                    elif name == "text":
                        self.assertIn("Upstream unavailable", detail["body"])
                    elif name == "http_body":
                        self.assertEqual(
                            detail["body"], "<html>Gateway unavailable</html>"
                        )
                    elif name == "transport":
                        self.assertNotIn("body", detail)
                    elif name == "bounded":
                        self.assertTrue(detail["body"].endswith("[response truncated]"))
                        self.assertLess(len(detail["body"]), 64_100)
                    # Reading the saved failure cannot change its receipt.
                    before = evidence.path.read_bytes()
                    self.assertEqual(process_view.payload(root, 0)["error"], detail)
                    self.assertEqual(evidence.path.read_bytes(), before)

    def test_live_failures_count_as_failed_only_when_no_try_could_be_billed(
        self,
    ):
        # SDK clients retry inside one recorded request, so a response lost
        # after the provider processed it can precede a refused connection.
        # Only tries that never connected, were refused outright or failed by
        # the model server itself prove that resending cannot charge twice.
        # The tries go through a real SDK client, whose HTTP library is the
        # one that must be observed. A gateway's timeout was sent again by the
        # SDK's retries and the engine's, 15 times; under the resend policy
        # the engine sends a request again only when the same rule proves it
        # unbilled and another try may pass (RequestUnprocessedError).
        import socket

        import anthropic
        import openai
        from dazedtl.compatibility import resends
        from dazedtl.settings.preferences import RESENDS

        class Unprocessed(Exception):
            pass

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        self.addCleanup(server.close)
        replies = []

        def serve():
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                with connection:
                    # The whole request, or Windows resets the connection
                    # before the client reads the reply.
                    request = b""
                    while b"\r\n\r\n" not in request:
                        chunk = connection.recv(65536)
                        if not chunk:
                            break
                        request += chunk
                    head, _, body = request.partition(b"\r\n\r\n")
                    length = re.search(rb"(?i)content-length: *(\d+)", head)
                    while length and len(body) < int(length[1]):
                        chunk = connection.recv(65536)
                        if not chunk:
                            break
                        body += chunk
                    connection.sendall(replies.pop(0))

        threading.Thread(target=serve, daemon=True).start()
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        # Windows retries a refused local connection for about two seconds but
        # rejects 0.0.0.0 at once; elsewhere it is refused locally. Neither
        # ever connects.
        dead = f"http://0.0.0.0:{closed.getsockname()[1]}/"
        closed.close()
        live = f"http://127.0.0.1:{server.getsockname()[1]}/"
        refusal = b"HTTP/1.1 402 Payment Required\r\nContent-Length: 0\r\n\r\n"
        # A provider's own server error bills nothing; a gateway's timeout, or
        # any error from another host, may follow a billed answer
        # (transmission.FAILED). Under this path the server stands in for
        # OpenAI's own API, as in test scenarios.
        own = live + "api.openai.com/v1"
        crash = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n"
        timeout = b"HTTP/1.1 504 Gateway Timeout\r\nContent-Length: 0\r\n\r\n"
        limited = b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 0\r\n\r\n"
        # Claude's overload streamed after its 200, the 529 it stands for
        # (transmission.STREAMED); "claude" in an address sends through
        # Anthropic's SDK.
        event = (
            b"event: error\n"
            b'data: {"type":"error","error":{"type":"overloaded_error",'
            b'"message":"Overloaded"}}\n\n'
        )
        overloaded = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Content-Length: %d\r\n\r\n%s" % (len(event), event)
        )
        # (name, addresses tried, answers, record state, sent again)
        cases = [
            ("refused connection", [dead], [], "failed", True),
            # Sent again, it would be refused alike.
            ("refused request", [live], [refusal], "failed", False),
            ("rate limited", [live], [limited], "failed", True),
            ("server error", [own, own], [crash, crash], "failed", True),
            ("another host's server error", [live], [crash], "uncertain", False),
            ("gateway timeout", [own], [timeout], "uncertain", False),
            ("streamed overload", [own + "/claude"], [overloaded], "failed", True),
            (
                "another host's streamed overload",
                [live + "claude"],
                [overloaded],
                "uncertain",
                False,
            ),
            (
                "lost response, then refused connection",
                [live, dead],
                [b""],
                "uncertain",
                False,
            ),
        ]
        params = {
            "model": "fixture",
            "messages": [{"role": "user", "content": '{"Line1":"薬"}'}],
        }
        with (
            TemporaryDirectory() as temporary,
            patch.dict("os.environ", {"DAZEDTL_TEST_OPENAI_ENDPOINT": own}),
        ):
            for name, urls, answers, state, resent in cases:
                with self.subTest(name=name):
                    replies[:] = answers
                    root = Path(temporary) / name
                    evidence = Evidence(root, "translate")

                    def tries(urls, evidence):
                        def native(user):
                            evidence.record(params)
                            last = None
                            for url in urls:
                                options = {
                                    "api_key": "fixture-key",
                                    "base_url": url,
                                    "max_retries": 0,
                                    "timeout": 5,
                                }
                                try:
                                    if "claude" in url:
                                        with anthropic.Anthropic(
                                            **options
                                        ).messages.stream(
                                            max_tokens=16, **params
                                        ) as stream:
                                            stream.get_final_message()
                                    else:
                                        openai.OpenAI(
                                            **options
                                        ).chat.completions.create(**params)
                                except (
                                    openai.OpenAIError,
                                    anthropic.AnthropicError,
                                ) as error:
                                    last = error
                            # As the engine raises it, over the SDK's error.
                            raise RuntimeError("Connection error.") from last

                        return native

                    translation = SimpleNamespace(
                        queue_batch_request=point(lambda *_: "unused"),
                        _join_queued_request=point(lambda kept, _entry: kept),
                        _write_request_debug_log=point(lambda *_: None),
                        translateText=point(tries(urls, evidence)),
                        translateAI=point(lambda text: None),
                        openai=SimpleNamespace(api_key="fixture-key"),
                        RequestUnprocessedError=Unprocessed,
                    )
                    evidence.install(translation)
                    resends.configure(translation, {"resends": RESENDS})
                    failure = None
                    try:
                        translation.translateText('{"Line1":"薬"}')
                    except Unprocessed as error:
                        failure, sent_again = error.__cause__, True
                    except RuntimeError as error:
                        failure, sent_again = error, False
                    self.assertEqual(str(failure), "Connection error.")
                    self.assertEqual(sent_again, resent)
                    self.assertEqual(process_view.payload(root, 0)["state"], state)

    def test_live_clarification_groups_require_exact_ownership_and_preserve_each_receipt(
        self,
    ):
        # Interleaved retries used to become unrelated selector rows. Grouping
        # must preserve both bodies/usage and never merge similar game requests.
        from dazedtl.translation.refusals import clarified

        for legacy in (False, True):
            with self.subTest(legacy=legacy), TemporaryDirectory() as temporary:
                root = Path(temporary)
                evidence = Evidence(root, "translate")
                params = {
                    "model": "fixture",
                    "messages": [{"role": "user", "content": '{"Line1":"薬"}'}],
                }
                refusal = {"text": "I cannot help with this translation."}

                def record(
                    parameters,
                    filename="Items.json",
                    sources=("owned",),
                    response=None,
                    parent=None,
                ):
                    evidence.local.filename, evidence.local.sources = (
                        filename,
                        list(sources),
                    )
                    evidence.prepared(
                        parameters,
                        "rejected" if response else "submitted",
                        clarification_of=parent,
                    )
                    identity = evidence.local.current
                    if response:
                        with evidence.connect() as connection:
                            connection.execute(
                                "UPDATE requests SET raw_response=?,usage=? WHERE id=?",
                                (
                                    json.dumps(response),
                                    json.dumps(
                                        {"prompt_tokens": 3, "completion_tokens": 1}
                                    ),
                                    identity,
                                ),
                            )
                    return identity

                original = record(params, response=refusal)
                record(params, filename="Other.json", response=refusal)
                retry = record(clarified(params), parent=None if legacy else original)
                before = evidence.path.read_bytes()
                job = {"mode": "translate", "status": "running"}
                summary = process_view.summary(root, job)
                (group,) = process_view.request_view(root, job)["groups"]
                self.assertEqual(
                    [row["indices"] for row in group["rows"]], [[0, 2], [1]]
                )
                self.assertTrue(summary["retryBlocked"])
                original_payload = process_view.payload(root, 0)
                retry_payload = process_view.payload(root, 2)
                self.assertEqual(
                    original_payload["responseAttempts"],
                    retry_payload["responseAttempts"],
                )
                self.assertEqual(
                    [
                        attempt["payload"]["index"]
                        for attempt in retry_payload["responseAttempts"]
                    ],
                    [0, 2],
                )
                self.assertEqual(
                    retry_payload["responseAttempts"][0]["response"], refusal
                )
                self.assertIsNone(retry_payload["responseAttempts"][1]["response"])
                self.assertEqual(evidence.path.read_bytes(), before)
                accepted = {"text": '{"Line1":"Potion"}'}
                with evidence.connect() as connection:
                    connection.execute(
                        "UPDATE requests SET state='validated',raw_response=?,response=?,usage=? WHERE id=?",
                        (
                            json.dumps(accepted),
                            '["Potion"]',
                            '{"prompt_tokens":5,"completion_tokens":2}',
                            retry,
                        ),
                    )
                attempts = process_view.payload(root, 0)["responseAttempts"]
                self.assertEqual(attempts[1]["payload"]["translations"], ["Potion"])
                self.assertEqual(
                    attempts[1]["payload"]["usage"],
                    {"input_tokens": 5, "output_tokens": 2},
                )
                self.assertEqual(
                    attempts[0]["payload"]["usage"],
                    {"input_tokens": 3, "output_tokens": 1},
                )
                self.assertEqual(attempts[0]["payload"]["exact"], params)
                self.assertEqual(attempts[1]["payload"]["exact"], clarified(params))
                # A changed owner, context, or ambiguous historical parent must
                # leave the raw request independently inspectable.
                for changed in ("file", "source", "context", "ambiguous"):
                    with (
                        self.subTest(changed=changed),
                        evidence.connect() as connection,
                    ):
                        if changed == "file":
                            connection.execute(
                                "UPDATE requests SET filename='Foreign.json' WHERE id=?",
                                (retry,),
                            )
                        if changed == "source":
                            connection.execute(
                                "UPDATE requests SET sources='[\"other\"]' WHERE id=?",
                                (retry,),
                            )
                        if changed == "context":
                            connection.execute(
                                "UPDATE requests SET params=? WHERE id=?",
                                (
                                    json.dumps(
                                        clarified({**params, "model": "different"})
                                    ),
                                    retry,
                                ),
                            )
                        if changed == "ambiguous":
                            connection.execute(
                                "UPDATE requests SET clarification_of=NULL WHERE id=?",
                                (retry,),
                            )
                            connection.execute(
                                "UPDATE requests SET filename='Items.json' WHERE id=2"
                            )
                    self.assertNotIn("responseAttempts", process_view.payload(root, 2))
                    with evidence.connect() as connection:
                        connection.execute(
                            "UPDATE requests SET filename=?,sources=?,params=? WHERE id=?",
                            (
                                "Items.json",
                                '["owned"]',
                                json.dumps(clarified(params)),
                                retry,
                            ),
                        )

    def test_inspector_requests_group_attempts_by_file_and_batch_receipt(self):
        # Observations no longer carry request rows; the inspector reads these
        # groups a page at a time, so attempts and Batch membership are settled
        # here once. A retry must not become another source request.
        def row(index, state, file, **extra):
            return {
                "index": index,
                "state": state,
                "file": file,
                "sourceItems": 1,
                **extra,
            }

        original, other = (
            row(0, "rejected", "Items.json"),
            row(1, "validated", "Other.json"),
        )
        retry = row(2, "submitted", "Items.json", clarificationOf=0)
        self.assertEqual(
            [
                (request["indices"], request["state"])
                for request in process_view.attempts([original, other, retry])
            ],
            [([0, 2], "submitted"), ([1], "validated")],
        )
        self.assertEqual(original["state"], "rejected")
        validation = row(2, "submitted", "Items.json", retryOf=0)
        self.assertEqual(len(process_view.attempts([original, other, validation])), 2)
        for foreign in ({"file": "Foreign.json"}, {"clarificationOf": 99}):
            self.assertEqual(
                len(process_view.attempts([original, other, {**retry, **foreign}])),
                3,
            )
        # The latest attempt must not inherit a finished marker from its parent.
        (latest,) = process_view.attempts(
            [
                row(0, "submitted", None, providerFinished=True),
                row(1, "submitted", None, clarificationOf=0),
            ]
        )
        self.assertNotIn("providerFinished", latest)
        rows = [
            row(0, "submitted", "CommonEvents.json"),
            row(1, "submitted", "Map001.json"),
            row(2, "received", "CommonEvents.json"),
            row(3, "queued", "CommonEvents.json"),
            row(4, "uncertain", "Map001.json"),
        ]
        receipts = [
            {"id": "original", "indices": {0, 2}},
            {
                "id": "retry",
                "indices": {2},
                "clarification": True,
                "original": "original",
            },
            {"id": "other", "indices": {1}},
            {"id": "legacy", "indices": set()},
        ]

        def groups(receipts, mode="batch"):
            return [
                (group["id"], group["batches"], [row["index"] for row in group["rows"]])
                for group in process_view.request_groups(rows, receipts, mode)
            ]

        self.assertEqual(
            groups(receipts),
            [
                ("original", ["original", "retry"], [0, 2]),
                ("other", ["other"], [1]),
                ("legacy", ["legacy"], []),
                ("unsent", [], [3]),
                ("unlinked", [], [4]),
            ],
        )
        # A clarification whose original is missing stays its own group, and
        # counts or file names never fill a Batch without its receipt keys.
        orphan = [receipts[0], {**receipts[1], "original": "missing"}, *receipts[2:]]
        self.assertEqual(
            groups(orphan)[:2],
            [("original", ["original"], [0, 2]), ("retry", ["retry"], [2])],
        )
        self.assertEqual(
            groups([{**receipt, "indices": set()} for receipt in receipts])[0][2], []
        )
        # Live requests are one group, each file's requests together.
        self.assertEqual(
            groups(receipts, "translate"), [("requests", [], [0, 2, 3, 1, 4])]
        )
        requests = process_view.attempts(rows)
        files = process_view.file_requests(requests, receipts)
        self.assertEqual(
            files["CommonEvents.json"],
            {
                "first": 0,
                "requests": 3,
                "lines": 3,
                "done": 0,
                "states": ["submitted", "received", "queued"],
                "submitted": [{"batches": ["original"], "finished": False}],
            },
        )
        self.assertEqual(
            [request["index"] for request in process_view.attention(requests)], [0, 4]
        )
        # A clarification with its own index cannot borrow its parent's Batch.
        clarified = process_view.attempts(
            [
                row(0, "rejected", "Items.json"),
                {**retry, "clarificationOf": 0, "index": 1},
            ]
        )
        for held, batches in (({0}, []), ({1}, ["retry"])):
            self.assertEqual(
                process_view.file_requests(
                    clarified, [{"id": "retry", "indices": held}]
                )["Items.json"]["submitted"],
                [{"batches": batches, "finished": False}],
            )
        # A page holds the requested index; a clarification ID names its group.
        view = {
            "groups": [
                {
                    "id": "batch",
                    "batches": ["batch", "clarification"],
                    "rows": [{"index": n, "indices": [n]} for n in range(250)],
                },
                {
                    "id": "unsent",
                    "batches": [],
                    "rows": [{"index": 250, "indices": [250, 251]}],
                },
            ]
        }

        def page(group, index):
            value = process_view.request_page(view, group, index)
            return (value["group"], value["offset"], value["previous"], value["next"])

        self.assertEqual(page(None, 201), ("batch", 200, 100, None))
        self.assertEqual(page("clarification", None), ("batch", 0, None, 100))
        self.assertEqual(page("batch", 251), ("unsent", 0, None, None))
        self.assertEqual(page("missing", 999), ("batch", 0, None, 100))
        self.assertIsNone(process_view.request_page({"groups": []})["group"])
        # Review issues did nothing on the first failed request's Response; it
        # steps to the next issue, which may lie past the page or its group.
        rows = view["groups"][0]["rows"]
        rows[150]["state"] = "submitted"
        rows[230]["state"] = "failed"
        view["groups"][1]["rows"][0]["state"] = "rejected"

        def issues(index, unconfirmed=False):
            value = process_view.request_page(view, None, index, unconfirmed)
            return value["issues"], value["nextIssue"], value["firstIssue"]

        self.assertEqual(issues(5, unconfirmed=True), ([], 150, 150))
        self.assertEqual(issues(5), ([], 230, 230))
        self.assertEqual(issues(201), ([230], 250, 230))
        self.assertEqual(issues(251), ([250], None, 230))

    def test_older_live_retries_count_once_only_after_a_replaced_attempt(self):
        # Runs saved before retries recorded their first attempt showed a
        # fully translated file as 50 / 100 lines. Only a replaced attempt
        # proves that the next attempt at the same lines was its retry.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = Evidence(root, "translate")
            params = {"messages": [{"role": "user", "content": '{"Line1":"薬"}'}]}
            for filename, state in (
                ("Map001.json", "rejected"),
                ("Other.json", "validated"),
                ("Map001.json", "validated"),
                ("Map001.json", "rejected"),
                ("Map001.json", "validated"),
            ):
                evidence.local.filename, evidence.local.sources = filename, ["a"]
                evidence.prepared(params, state)
            with evidence.connect() as connection:
                connection.execute(
                    "UPDATE requests SET error=? WHERE id=1",
                    (json.dumps({"code": "replaced_response", "message": "Replaced"}),),
                )
            job = {"mode": "translate", "status": "complete"}
            value = process_view.summary(root, job)
            (group,) = process_view.request_view(root, job)["groups"]
            self.assertEqual(
                [row["indices"] for row in group["rows"]], [[0, 2], [3], [4], [1]]
            )
            self.assertEqual(value["rejected"], 1)
            self.assertEqual(
                value["files"]["Map001.json"],
                {
                    "first": 0,
                    "requests": 3,
                    "lines": 3,
                    "done": 2,
                    "states": ["validated", "rejected"],
                },
            )

    def test_saved_refusal_verdicts_are_read_again_under_a_new_rule(self):
        # Refusal verdicts are kept beside the ledger across restarts. One kept
        # under an older rule must not hide a refusal the new rule finds in a
        # response an older worker accepted.
        from dazedtl.translation import refusals

        with TemporaryDirectory() as temporary:
            root = Path(temporary)

            def state():
                # Each read is a restart's first.
                process_view._LEDGERS.entries.clear()
                (row,) = process_view.ledger_records(root) or [None]
                return row and row["state"]

            evidence = Evidence(root, "translate")
            evidence.local.filename, evidence.local.sources = "Items.json", ["a"]
            params = {"messages": [{"role": "user", "content": '{"Line1":"薬"}'}]}
            evidence.prepared(params, "validated")
            with evidence.connect() as connection:
                connection.execute(
                    "UPDATE requests SET raw_response=? WHERE id=1",
                    (json.dumps({"text": "Translation declined."}),),
                )
            with (
                patch.object(refusals, "RULES_VERSION", 0),
                patch.object(refusals, "refused", return_value=False),
            ):
                self.assertEqual(state(), "validated")
            self.assertEqual(state(), "rejected")
            # The next restart reads the verdict this one kept.
            with patch.object(refusals, "refused", side_effect=AssertionError):
                self.assertEqual(state(), "rejected")

    def test_completed_live_rejections_release_only_exact_returned_attempts(self):
        # Old Live rows stopped at "received" and blocked all later estimates.
        # Only a complete, unchanged run and exact unambiguous rejection record
        # can settle them; earlier response bodies must not be invented.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = Evidence(root, "translate")
            source = {"Line1": "薬"}
            evidence.local.filename, evidence.local.sources = "Map001.json", ["owned"]
            for prefix in ("", "Retry formatting. ", "Retry formatting. "):
                evidence.prepared(
                    {
                        "messages": [
                            {"role": "system", "content": "Frozen context"},
                            {"role": "user", "content": prefix + json.dumps(source)},
                        ]
                    },
                    "received",
                )
            plan = {"mode": "translate", "selected": ["Map001.json"]}
            write_json(root / "plan.json", plan)
            output = {"name": "薬"}
            write_json(root / "translated/Map001.json", output)
            job = {
                "id": "old",
                "mode": "translate",
                "status": "complete",
                "files": ["Map001.json"],
                "completed": ["Map001.json"],
                "logicalPhase": "dialogue",
                "outputs": {
                    "Map001.json": digest(
                        (root / "translated/Map001.json").read_bytes()
                    )
                },
                "plan_hash": digest((root / "plan.json").read_bytes()),
            }
            write_json(root / "job.json", job)
            path = root / "log/mismatchHistory.txt"
            body = json.dumps({"Line1": "I cannot translate explicit sexual content."})
            record = (
                "Validation mismatch: Map001.json\nOriginal text kept after 3 attempts.\nInput:\n"
                + json.dumps(source)
                + "\nProvider output:\n"
                + body
                + "\n\n"
            )
            path.write_text(record, encoding="utf-8")
            original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            value = process_view.summary(root, job)
            self.assertEqual(
                (value["received"], value["rejected"], value["retryBlocked"]),
                (3, 3, False),
            )
            self.assertEqual(
                [process_view.payload(root, i)["response"] for i in range(3)],
                [None, None, {"text": body}],
            )
            self.assertEqual(process_view.payload(root, 2)["responseOrigin"], "log")
            self.assertEqual({p: p.read_bytes() for p in original}, original)
            current = root / "estimate"
            write_json(
                current / "log/estimate_requests.json",
                {
                    "request": {
                        "payload": json.dumps(source),
                        "params": {},
                        "dazedtl_file": "Map001.json",
                        "dazedtl_sources": ["owned"],
                    }
                },
            )
            estimate = {**job, "mode": "estimate"}
            self.assertEqual(
                request_scope.overlap(current, estimate, [(root, job)]), []
            )
            for change in (
                "output",
                "plan",
                "running",
                "missing",
                "context",
                "uncertain",
                "ambiguous",
                "forged",
            ):
                with self.subTest(change=change):
                    if change == "output":
                        write_json(root / "translated/Map001.json", {"name": "Changed"})
                    if change == "plan":
                        write_json(
                            root / "plan.json", {**plan, "selected": ["Other.json"]}
                        )
                    if change == "running":
                        write_json(root / "job.json", {**job, "status": "running"})
                    if change == "missing":
                        path.unlink()
                    if change == "context":
                        with evidence.connect() as connection:
                            connection.execute(
                                "UPDATE requests SET params=? WHERE id=1",
                                (
                                    json.dumps(
                                        {
                                            "messages": [
                                                {
                                                    "role": "system",
                                                    "content": "Other scene",
                                                },
                                                {
                                                    "role": "user",
                                                    "content": json.dumps(source),
                                                },
                                            ]
                                        }
                                    ),
                                ),
                            )
                    if change == "uncertain":
                        with evidence.connect() as connection:
                            connection.execute(
                                "UPDATE requests SET state='submitted' WHERE id=1"
                            )
                    if change == "ambiguous":
                        path.write_text(record + record, encoding="utf-8")
                    if change == "forged":
                        path.write_text(
                            "Malformed provider output\n" + record, encoding="utf-8"
                        )
                    self.assertTrue(process_view.summary(root, job)["retryBlocked"])
                    self.assertTrue(
                        request_scope.overlap(current, estimate, [(root, job)])
                    )
                    for p, data in original.items():
                        p.write_bytes(data)

    def test_ended_batch_waits_for_download_without_losing_submission_protection(
        self,
    ):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            entry = {
                "payload": '{"Line1":"薬"}',
                "params": {},
                "dazedtl_file": "Items.json",
            }
            write_json(root / "log/batch_requests.json", {"one": entry, "two": entry})
            first = {
                "id": "first",
                "custom_ids": {"first-request": "one"},
                "api_status": "completed",
                "request_counts": {
                    "processing": 0,
                    "succeeded": 1,
                    "errored": 0,
                    "canceled": 0,
                    "expired": 0,
                },
            }
            second = {
                "id": "second",
                "custom_ids": {"second-request": "two"},
                "api_status": "validating",
            }
            state = {"status": "partially_submitted", "batches": [first, second]}
            write_json(root / "log/batch_history.json", {"batches": [first, second]})
            write_json(root / "log/batch_state.json", state)
            job = {"mode": "batch", "status": "running"}
            value = process_view.summary(root, job)
            groups = process_view.request_view(root, job)["groups"]
            # The inspector may identify finished rows without pretending a
            # response was downloaded or authorizing another paid submission.
            self.assertEqual(
                [
                    (group["id"], row["state"], row.get("providerFinished", False))
                    for group in groups
                    for row in group["rows"]
                ],
                [("first", "submitted", True), ("second", "submitted", False)],
            )
            self.assertEqual(
                value["files"]["Items.json"]["submitted"],
                [
                    {"batches": ["first"], "finished": True},
                    {"batches": ["second"], "finished": False},
                ],
            )
            self.assertEqual((value["uncertain"], value["received"]), (0, 0))
            self.assertTrue(value["retryBlocked"])
            # Known completion does not excuse missing downloaded responses,
            # broken mappings, incomplete counts or a conflicting submission.
            for change in ("fetched", "mapping", "counts", "duplicate"):
                history, manifest = deepcopy([first, second]), deepcopy(state)
                if change == "fetched":
                    manifest["status"] = "fetched"
                if change == "mapping":
                    manifest["batches"][0]["custom_ids"] = {"other-request": "one"}
                if change == "counts":
                    history[0]["request_counts"].pop("succeeded")
                if change == "duplicate":
                    history.append({**first, "id": "unmatched"})
                write_json(root / "log/batch_history.json", {"batches": history})
                write_json(root / "log/batch_state.json", manifest)
                value = process_view.summary(root, job)
                row = process_view.request_view(root, job)["rows"][0]
                self.assertEqual(row["state"], "uncertain", change)
                self.assertNotIn("providerFinished", row, change)
                self.assertTrue(value["retryBlocked"], change)
            # Aggregate partial success cannot identify which source finished;
            # a new clarification must not inherit the original's completion.
            write_json(root / "log/batch_history.json", {"batches": [first, second]})
            write_json(root / "log/batch_state.json", state)
            clarification = [
                {
                    "batches": [
                        {"id": "retry", "state": "submitted", "items": [{"key": "one"}]}
                    ]
                }
            ]
            with patch(
                "dazedtl.compatibility.batch_refusals.records",
                return_value=clarification,
            ):
                rows = list(request_scope.requests(root, job))
            self.assertFalse(rows[0]["providerFinished"])
            # An ended Batch finished every request it held, failed and
            # canceled ones included, though its counts never say which; one
            # still being canceled is at the provider. Neither is in doubt
            # while the app collects it, and neither releases the guard.
            for status, counts, finished in (
                ("completed", {"errored": 1}, True),
                ("cancelled", {"canceled": 1}, True),
                ("cancelling", {"processing": 1}, False),
            ):
                partial = {
                    **first,
                    "api_status": status,
                    "custom_ids": {"first-request": "one", "second-request": "two"},
                    "request_counts": {**first["request_counts"], **counts},
                }
                write_json(root / "log/batch_history.json", {"batches": [partial]})
                write_json(
                    root / "log/batch_state.json",
                    {"status": "submitted", "batches": [partial]},
                )
                value = process_view.summary(root, job)
                self.assertEqual(
                    [
                        (row["state"], row.get("providerFinished", False))
                        for row in process_view.request_view(root, job)["rows"]
                    ],
                    [("submitted", finished)] * 2,
                    status,
                )
                self.assertEqual(value["uncertain"], 0, status)
                self.assertTrue(value["retryBlocked"], status)

    def test_source_locations_accept_native_event_originals_without_indexing_metadata(
        self,
    ):
        # Estimation previously crashed on valid scalar/list event originals
        # before preparing any request. Database field originals still apply.
        data = {
            "events": [
                None,
                {
                    "pages": [
                        {
                            "list": [
                                {
                                    "code": 101,
                                    "parameters": ["", 0, 0, 2, "Name"],
                                    "_original": "名前",
                                },
                                {
                                    "code": 401,
                                    "parameters": ["残りの台詞"],
                                    "_original": "保存済みの台詞",
                                },
                                {
                                    "code": 102,
                                    "parameters": [["選択肢", "Quit"], 0],
                                    "_original": ["元の選択肢", "やめる"],
                                },
                                {
                                    "code": 401,
                                    "parameters": ["別の台詞"],
                                    "_original": None,
                                },
                            ]
                        }
                    ]
                },
            ],
            "item": {"name": "Potion", "_original": {"name": "薬"}},
        }
        before = json.dumps(data, ensure_ascii=False)
        locations = request_scope.source_locations(data)
        self.assertEqual(
            locations["残りの台詞"], ["/events/1/pages/0/list/1/parameters/0"]
        )
        self.assertEqual(
            locations["選択肢"], ["/events/1/pages/0/list/2/parameters/0/0"]
        )
        self.assertEqual(
            locations["別の台詞"], ["/events/1/pages/0/list/3/parameters/0"]
        )
        self.assertEqual(locations["薬"], ["/item/name"])
        for metadata in ("名前", "保存済みの台詞", "元の選択肢", "やめる", "Potion"):
            self.assertNotIn(metadata, locations)
        self.assertEqual(json.dumps(data, ensure_ascii=False), before)

    def test_continuation_translates_new_text_inside_a_previously_translated_file_only_once(
        self,
    ):
        from dazedtl.translation.guided_runs import GuidedRuns

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "current"
            data = [{"name": "Potion", "_original": {"name": "薬"}}, {"name": "毒"}]
            write_json(root / "files/Items.json", data)
            key = request_scope.identities(
                "Items.json", "database", ["薬"], request_scope.source_locations(data)
            )[0]
            inputs = {
                "phase": "database",
                "files": ["Items.json", "States.json"],
                "source": {
                    "Items.json": {"identity": "items-source"},
                    "States.json": {"identity": "states-source"},
                },
            }
            record = {
                **inputs,
                "files": ["Items.json"],
                "source": {"Items.json": inputs["source"]["Items.json"]},
            }
            jobs = {
                "older": {
                    "created": "2026-10-04T18:00:00Z",
                    "updated": "2026-10-04T23:00:00Z",
                },
                "newer": {
                    "created": "2026-10-04T20:00:00Z",
                    "updated": "2026-10-04T20:00:00Z",
                },
            }
            folder = lambda identity: Path(temporary) / identity
            records = {"newer": record, "older": record}
            runs = GuidedRuns(
                SimpleNamespace(
                    backend=SimpleNamespace(
                        manual=SimpleNamespace(jobs=jobs, folder=folder),
                        saved_run_configuration=lambda _: {
                            "workflow": {"id": "project"}
                        },
                    )
                )
            )
            runs.records = lambda _: records
            history = []
            for identity, wording in [("older", "Medicine"), ("newer", "Potion")]:
                saved = Evidence(folder(identity), "translate")
                with saved.connect() as connection:
                    connection.execute(
                        "INSERT INTO validated_items VALUES (?,?,?)",
                        (key, "薬", json.dumps(wording)),
                    )
                    if identity == "newer":
                        connection.execute(
                            "INSERT INTO validated_provenance VALUES (?,?)",
                            (key, "Items.json"),
                        )
                history.append(saved.path)
            before = {
                path: path.read_bytes()
                for path in [*history, root / "files/Items.json"]
            }
            continuation = runs.continuation("project", {"id": "project"}, inputs)
            self.assertEqual(continuation[key], {"source": "薬", "response": "Potion"})
            records = dict(reversed(list(records.items())))
            self.assertEqual(
                runs.continuation("project", {"id": "project"}, inputs), continuation
            )
            self.assertEqual({path: path.read_bytes() for path in before}, before)
            plan = {
                "workflow": {"phase": "database"},
                "dazedtl_continuation": continuation,
            }
            sent = []

            def native_ai(text, history, filename):
                sent.append(text)
                return [
                    [{"薬": "Potion", "毒": "Poison"}[value] for value in text],
                    [3, 4],
                ]

            def translator():
                return SimpleNamespace(
                    queue_batch_request=point(lambda *_: "unused"),
                    _join_queued_request=point(lambda kept, _entry: kept),
                    BATCH_LOCK=threading.RLock(),
                    _batch_queue_pending={},
                    _write_request_debug_log=point(lambda *_: None),
                    translateText=point(lambda *_: None),
                    translateAI=point(native_ai),
                    _thread_local=threading.local(),
                    last_translation_had_mismatch=lambda: False,
                    get_batch_phase=lambda: None,
                )

            first = translator()
            Evidence(root, "translate", plan).install(first)
            self.assertEqual(
                first.translateAI(["薬", "毒"], [], "Items.json")[0],
                ["Potion", "Poison"],
            )
            self.assertEqual(sent, [["毒"]])
            again = translator()
            Evidence(root, "translate", plan).install(again)
            self.assertEqual(
                again.translateAI(["薬", "毒"], [], "Items.json")[0],
                ["Potion", "Poison"],
            )
            self.assertEqual(sent, [["毒"]])
            # A run frozen with the source-text v2 policy reuses no saved line
            # the response check reads as left, such as one an older build
            # saved with Japanese in it, which the engine sends again: the
            # reuse would answer it on every run while it reads untranslated.
            from util.source_text import source_left

            stale_root = Path(temporary) / "stale"
            write_json(stale_root / "files/Items.json", data)
            stale = translator()
            stale.translateAI = point(
                lambda text, history, config, filename: (
                    sent.append(text) or [["Potion"], [3, 4]]
                )
            )
            stale.validate_translation_content = lambda sources, responses, *_: (
                True,
                [
                    index
                    for index, pair in enumerate(zip(sources, responses))
                    if source_left(pair[1], pair[0])
                ],
                [],
            )
            leftover = {key: {"source": "薬", "response": "薬 Potion"}}
            Evidence(
                stale_root,
                "translate",
                {**plan, "dazedtl_continuation": leftover},
                source_aware=True,
            ).install(stale)
            config = SimpleNamespace(langRegex="[぀-ヿ一-鿿]")
            self.assertEqual(
                stale.translateAI(["薬"], [], config, "Items.json")[0], ["Potion"]
            )
            self.assertEqual(sent, [["毒"], ["薬"]])
            sent.pop()
            # An estimate needs no request for reused text, but the file still
            # has text to write and must not look finished. Translated names
            # the grouped map-name pass sends unfiltered need nothing.
            estimate_root = Path(temporary) / "estimate"
            write_json(estimate_root / "files/Items.json", data)
            self.assertIsNone(process_view.translatable_files(root))
            estimated = translator()
            estimated.translateAI = point(
                lambda text, history, config, filename: (
                    sent.append(text) or [text, [0, 0]]
                )
            )
            Evidence(estimate_root, "estimate", plan).install(estimated)
            config = SimpleNamespace(langRegex="[぀-ヿ一-鿿]")
            estimated.translateAI(["薬"], [], config, "Items.json")
            estimated.translateAI(["Village"], [], config, "Map001.json")
            self.assertEqual(sent, [["毒"], ["Village"]])
            self.assertEqual(
                process_view.translatable_files(estimate_root), {"Items.json"}
            )
            # A failed segment before a reusable span must not discard earlier
            # successes, omit its usage, or prevent the later segment running.
            retry_root = Path(temporary) / "mixed"
            values = ["失敗", "既存", "成功"]
            write_json(retry_root / "files/Items.json", values)
            keys = request_scope.identities(
                "Items.json", "database", values, request_scope.source_locations(values)
            )
            mixed_plan = {
                "workflow": {"phase": "database"},
                "dazedtl_continuation": {
                    keys[1]: {"source": values[1], "response": "Reused"}
                },
            }
            mixed = translator()
            calls = []

            def mixed_ai(text, history, config, filename):
                calls.append(text)
                mixed._thread_local.last_translation_had_mismatch = text == [values[0]]
                return [text if text == [values[0]] else ["Translated"], [3, 4]]

            mixed.translateAI = point(mixed_ai)
            mixed.last_translation_had_mismatch = lambda: getattr(
                mixed._thread_local, "last_translation_had_mismatch", False
            )
            Evidence(retry_root, "translate", mixed_plan).install(mixed)
            # Runs frozen before shared stretches keep one request per span.
            config = SimpleNamespace(batchSize=50)
            self.assertEqual(
                mixed.translateAI(values, [], config, "Items.json"),
                [[values[0], "Reused", "Translated"], [6, 8]],
            )
            self.assertEqual(calls, [[values[0]], [values[2]]])
            self.assertTrue(mixed.last_translation_had_mismatch())
            self.assertEqual(
                Evidence(retry_root, "translate", mixed_plan).reused[keys[2]][
                    "response"
                ],
                "Translated",
            )
            # Spans that fit one request share it, each labelled with the
            # lines before it, and their results return to their places.
            shared_root = Path(temporary) / "shared"
            write_json(shared_root / "files/Items.json", values)
            shared = translator()
            sent = []

            def shared_ai(text, history, config, filename):
                sent.append((text, history))
                return [[value + "!" for value in text], [5, 6]]

            shared.translateAI = point(shared_ai)
            shared._request_context_parts = lambda history, *_: (history, [])
            Evidence(
                shared_root, "translate", mixed_plan, share_stretches=True
            ).install(shared)
            self.assertEqual(
                shared.translateAI(values, ["前"], config, "Items.json"),
                [[values[0] + "!", "Reused", values[2] + "!"], [5, 6]],
            )
            ((text, history),) = sent
            self.assertEqual(text, [values[0], values[2]])
            self.assertEqual(history["source_items"], [])
            # Its note is the one Guided runs froze (util/request_packing).
            self.assertEqual(
                history["instructions"][-1],
                "These lines are separate stretches of one scene; the lines between "
                "them were translated earlier. Each stretch below lists the lines "
                "just before it, with their earlier English after →; continue the "
                "scene from them. Keep every line in the same format as its source "
                "line, including any name at its start. The stretches:"
                "\n- line 1\n  前\n- line 2\n  失敗\n  既存 → Reused",
            )

    def test_every_reuse_stretch_after_a_calls_start_quotes_its_translated_neighbours(
        self,
    ):
        # A Guided rerun resending one stretch of a partly reused scene sent
        # it with no preceding line on MV/MZ dialogue, whose history is "",
        # so its voice could break from the reused English around it.
        from util import translation

        values = ["一", "二", "三", "四"]
        keys = request_scope.identities(
            "Items.json", "database", values, request_scope.source_locations(values)
        )
        english = dict(zip(values, ["One", "Two", "Three", "Four"]))
        heading = (
            "These lines continue a scene whose other lines were translated "
            "earlier. Each stretch of them below lists the lines just before it, "
            "with their earlier Spanish after →; continue the scene from them. "
            "Keep every line in the same format as its source line, including "
            "any name at its start. The stretches:"
        )
        with TemporaryDirectory() as temporary:

            def sent(reused, history, neighbours):
                root = Path(temporary) / f"{reused}-{neighbours}-{len(sent.runs)}"
                sent.runs.append(root)
                write_json(root / "files/Items.json", values)
                plan = {
                    "workflow": {"phase": "database"},
                    "dazedtl_continuation": {
                        keys[index]: {
                            "source": values[index],
                            "response": english[values[index]],
                        }
                        for index in reused
                    },
                }
                requests = []

                def ai(text, history, config, filename):
                    requests.append((text, history))
                    return [[value + "!" for value in text], [1, 1]]

                fake = SimpleNamespace(
                    queue_batch_request=point(lambda *_: "unused"),
                    _join_queued_request=point(lambda kept, _entry: kept),
                    BATCH_LOCK=threading.RLock(),
                    _batch_queue_pending={},
                    _write_request_debug_log=point(lambda *_: None),
                    translateText=point(lambda *_: None),
                    translateAI=point(ai),
                    _request_context_parts=translation._request_context_parts,
                    _thread_local=threading.local(),
                    last_translation_had_mismatch=lambda: False,
                    get_batch_phase=lambda: None,
                )
                Evidence(
                    root,
                    "translate",
                    plan,
                    share_stretches=True,
                    stretch_neighbours=neighbours,
                ).install(fake)
                config = SimpleNamespace(batchSize=50, language="Spanish")
                fake.translateAI(values, history, config, "Items.json")
                return requests

            sent.runs = []
            # One stretch after reused lines quotes them, whatever the call's
            # history holds; a list's source before them stays, without the
            # lines the note quotes.
            quoted = heading + "\n- lines 1-2\n  一 → One\n  二 → Two"
            for history, source in [("", []), (["前"], ["前"])]:
                self.assertEqual(
                    sent([0, 1], history, True),
                    [
                        (
                            ["三", "四"],
                            {"instructions": [quoted], "source_items": source},
                        )
                    ],
                )
            self.assertEqual(
                sent([0, 1, 2], ["前"], True),
                [
                    (
                        ["四"],
                        {
                            "instructions": [
                                heading + "\n- line 1\n  二 → Two\n  三 → Three"
                            ],
                            "source_items": ["前", "一"],
                        },
                    )
                ],
            )
            # Runs frozen before the policy build today's requests.
            self.assertEqual(sent([0, 1], "", False), [(["三", "四"], "")])
            self.assertEqual(
                sent([0, 1], ["前"], False), [(["三", "四"], ["前", "一", "二"])]
            )
            # A stretch at the call's start keeps the call's own history.
            for neighbours in [True, False]:
                self.assertEqual(
                    sent([2, 3], ["前"], neighbours), [(["一", "二"], ["前"])]
                )
            # Sharing a request with a later stretch, it still does, and only
            # the later one is labelled.
            self.assertEqual(
                sent([1, 2], ["前"], True),
                [
                    (
                        ["一", "四"],
                        {
                            "instructions": [
                                heading + "\n- line 2\n  二 → Two\n  三 → Three"
                            ],
                            "source_items": ["前"],
                        },
                    )
                ],
            )

    def test_a_run_approved_before_the_short_output_measure_reuses_what_its_estimate_counted(
        self,
    ):
        # The short-output check began measuring lines without their codes,
        # so a saved line of codes and a mark failed it: a Live run approved
        # under an estimate that counted the line as reused sent it again,
        # paid work beyond the approval.
        from dazedtl.compatibility.worker_policy import configure_short_outputs
        from dazedtl.settings.preferences import SHORT_OUTPUTS
        from util import translation

        source = "\\c[2]今日はとても良い天気ですね。\\c[0]"
        locations = request_scope.source_locations([source])
        (key,) = request_scope.identities("Items.json", "database", [source], locations)
        plan = {
            "workflow": {"phase": "database"},
            "dazedtl_continuation": {
                key: {"source": source, "response": "\\c[2].\\c[0]"}
            },
        }
        config = SimpleNamespace(langRegex="[぀-ヿ一-鿿]", language="English")
        with (
            TemporaryDirectory() as temporary,
            patch.object(translation, "CONTENT_TEXT", True),
        ):

            def sends(mode, policy):
                root = Path(temporary) / f"{mode}-{len(policy)}"
                write_json(root / "files/Items.json", [source])
                sent = []
                fake = SimpleNamespace(
                    queue_batch_request=point(lambda *_: "unused"),
                    _join_queued_request=point(lambda kept, _entry: kept),
                    BATCH_LOCK=threading.RLock(),
                    _batch_queue_pending={},
                    _write_request_debug_log=point(lambda *_: None),
                    translateText=point(lambda *_: None),
                    translateAI=point(
                        lambda text, history, config, filename: (
                            sent.append(text) or [["Lovely weather."], [3, 4]]
                        )
                    ),
                    validate_translation_content=translation.validate_translation_content,
                    _thread_local=threading.local(),
                    last_translation_had_mismatch=lambda: False,
                    get_batch_phase=lambda: None,
                )
                # The worker applies the run's frozen policy before it reads.
                configure_short_outputs(translation, {"version": 1, **policy})
                Evidence(root, mode, plan, source_aware=True).install(fake)
                fake.translateAI([source], [], config, "Items.json")
                return sent

            # Frozen before the policy, the estimate counted the line as
            # reused, and the run it approved reuses it.
            self.assertEqual(sends("estimate", {}), [])
            self.assertEqual(sends("translate", {}), [])
            # A new estimate prices the line, and its run sends it.
            current = {"shortOutputs": SHORT_OUTPUTS}
            self.assertEqual(sends("estimate", current), [[source]])
            self.assertEqual(sends("translate", current), [[source]])

    def test_a_run_approved_before_the_small_kana_repair_keeps_its_replies_as_they_were(
        self,
    ):
        # The reply cleanup began writing stranded small kana as Latin
        # letters; a run approved before keeps writing its lines one way.
        from dazedtl.compatibility.worker_policy import configure_small_kana
        from dazedtl.settings.preferences import SMALL_KANA
        from util import translation

        with patch.object(translation, "SMALL_KANA", True):
            for policy, repaired in (
                (None, False),
                ({"version": 1}, False),
                ({"version": 1, "smallKana": SMALL_KANA}, True),
            ):
                configure_small_kana(translation, policy)
                self.assertIs(translation.SMALL_KANA, repaired)

    def test_finished_batch_receipts_are_settled_only_with_verified_unmodified_output(
        self,
    ):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "old"
            current = Path(temporary) / "new"
            plan = {"mode": "batch", "selected": ["Items.json"]}
            write_json(root / "plan.json", plan)
            output = [{"name": "Potion"}]
            write_json(root / "translated/Items.json", output)
            job = {
                "id": "old",
                "mode": "batch",
                "status": "complete",
                "logicalPhase": "database",
                "files": ["Items.json"],
                "completed": ["Items.json"],
                "outputs": {
                    "Items.json": digest((root / "translated/Items.json").read_bytes())
                },
                "plan_hash": digest((root / "plan.json").read_bytes()),
            }
            write_json(root / "job.json", job)
            entry = {
                "payload": '{"Line1":"薬"}',
                "params": {},
                "dazedtl_sources": ["item"],
                "dazedtl_file": "Items.json",
            }
            write_json(root / "log/batch_requests.json", {"key": entry})
            write_json(
                root / "log/batch_results.json", {"key": {"text": '{"Line1":"Potion"}'}}
            )
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            "id": "paid",
                            "status": "consumed",
                            "api_status": "completed",
                            "custom_ids": {"one": "key"},
                        }
                    ]
                },
            )
            write_json(current / "log/estimate_requests.json", {"key": entry})
            new = {**job, "id": "new", "mode": "estimate"}
            self.assertEqual(
                next(iter(request_scope.requests(root, job)))["state"], "saved"
            )
            self.assertEqual(request_scope.overlap(current, new, [(root, job)]), [])
            write_json(root / "translated/Items.json", [{"name": "Unverified edit"}])
            self.assertEqual(
                next(iter(request_scope.requests(root, job)))["state"], "received"
            )
            self.assertTrue(request_scope.overlap(current, new, [(root, job)]))
            write_json(root / "translated/Items.json", output)
            write_json(root / "job.json", {**job, "mismatches": {"Items.json": 1}})
            self.assertTrue(request_scope.overlap(current, new, [(root, job)]))
            # Expanding file scope must not match identical text from a
            # different known file, or resurrect explicitly retired sources.
            write_json(
                current / "log/estimate_requests.json",
                {
                    "other": {
                        **entry,
                        "dazedtl_sources": [],
                        "dazedtl_file": "States.json",
                    }
                },
            )
            scope = ["Items.json", "States.json"]
            self.assertEqual(
                request_scope.overlap(
                    current, {**new, "files": scope}, [(root, {**job, "files": scope})]
                ),
                [],
            )
            write_json(current / "log/estimate_requests.json", {"key": entry})
            self.assertEqual(
                request_scope.overlap(
                    current, new, [(root, {**job, "retiredFiles": ["Items.json"]})]
                ),
                [],
            )

    def test_batch_skipped_file_labels_require_complete_provenance_and_preserve_deduplicated_callers(
        self,
    ):
        from dazedtl.settings.preferences import GENERATION_PARAMETERS

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            files = ["Actors.json", "Classes.json", "Armors.json"]
            plan = {
                "mode": "batch",
                "selected": files,
                "dazedtl_request_policy": {
                    "generationParameters": GENERATION_PARAMETERS
                },
            }
            write_json(root / "plan.json", plan)
            evidence = Evidence(root, "batch")
            # Two files may share one provider request; neither was skipped.
            for name in files[:2]:
                evidence.local.filename, evidence.local.sources = (
                    name,
                    ["source-" + name],
                )
                evidence.prepared({"messages": []})
            items = [{"file": "Classes.json"}]
            job = {"mode": "batch", "phase": "poll_status", "files": files}
            self.assertEqual(
                process_view.no_request_files(root, job, items), ["Armors.json"]
            )
            # The Live names pass before a Batch prepares no file's requests.
            evidence.local.filename, evidence.local.sources = "speakers", ["name"]
            evidence.prepared({"messages": []}, "validated")
            self.assertEqual(
                process_view.no_request_files(
                    root, job, [*items, {"file": None, "names": True}]
                ),
                ["Armors.json"],
            )
            self.assertEqual(
                process_view.no_request_files(root, {**job, "phase": "collect"}, items),
                [],
            )
            write_json(root / "log/batch_state.json", {"status": "submitted"})
            self.assertEqual(
                process_view.no_request_files(root, {**job, "phase": "failed"}, items),
                ["Armors.json"],
            )
            self.assertEqual(
                process_view.no_request_files(
                    root, {**job, "mode": "translate"}, items
                ),
                [],
            )
            self.assertEqual(
                process_view.no_request_files(
                    root, {**job, "errors": {"Armors.json": "Parse failed"}}, items
                ),
                [],
            )
            self.assertEqual(
                process_view.no_request_files(root, job, [{"file": None}]), []
            )
            write_json(root / "plan.json", {**plan, "dazedtl_request_policy": {}})
            self.assertEqual(process_view.no_request_files(root, job, items), [])
            write_json(root / "plan.json", plan)
            evidence.local.filename = None
            evidence.prepared({"messages": []})
            self.assertEqual(process_view.no_request_files(root, job, items), [])

    def test_a_runs_receipts_hold_each_live_response_however_its_file_ends(self):
        # Stop ended a Live worker before it reported what its files had paid
        # for, so those responses never reached their cost or the run's TOTAL.
        # The ledger counts each response as it arrives, under the file whose
        # request it answered; a run started before keeps the receipts it
        # saved and adds what its later attempts paid for.
        def paid(tokens_in, tokens_out, cost):
            return {"input": tokens_in, "output": tokens_out, "cost": cost, "usage": {}}

        def ledger(folder):
            """Pays for a response of each file named, in the run in *folder*."""
            evidence = Evidence(folder, "translate")
            translation = SimpleNamespace(
                queue_batch_request=point(lambda *_: "unused"),
                _join_queued_request=point(lambda kept, _entry: kept),
                _write_request_debug_log=point(lambda *_: None),
                translateText=point(lambda *_: None),
                translateAI=point(lambda text: None),
                record_paid=point(lambda *_: None),
            )
            evidence.install(translation)

            def respond(name, figures):
                evidence.local.filename, evidence.local.sources = name, ["line"]
                evidence.prepared({"messages": []}, "received")
                translation.record_paid(figures)

            return respond

        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "run"
            older = Path(temporary) / "older"
            respond = ledger(root)
            respond("Map001.json", paid(10, 2, 0.5))
            respond(process_view.NAMES_FILE, paid(4, 1, 0.125))
            respond("Map002.json", paid(6, 1, 0.25))
            # A replayed response pays for nothing.
            respond("Map003.json", paid(0, 0, 0.0))
            # The older run's ledger holds a response from before, which its
            # saved receipts count, and one a later attempt paid for.
            Evidence(older, "translate").prepared({"messages": []}, "validated")
            ledger(older)("Map002.json", paid(6, 1, 0.25))
            files = ["Map001.json", "Map002.json", "Map003.json"]
            job = {"mode": "translate", "status": "stopped", "files": files}
            seconds = {"Map001.json": 2.5}
            self.assertEqual(
                process_view.file_receipts(root, {**job, "file_seconds": seconds}),
                {
                    "Map001.json": {
                        "input": 10,
                        "output": 2,
                        "cost": 0.5,
                        "seconds": 2.5,
                    },
                    process_view.NAMES_FILE: {
                        "input": 4,
                        "output": 1,
                        "cost": 0.125,
                        "seconds": 0,
                    },
                    "Map002.json": {
                        "input": 6,
                        "output": 1,
                        "cost": 0.25,
                        "seconds": 0,
                    },
                },
            )
            saved = {"Map001.json": {"cost": 0.75, "seconds": 3.0}}
            self.assertEqual(
                process_view.file_metrics(
                    older, {**job, "file_metrics": saved, "file_seconds": seconds}
                ),
                {
                    "Map001.json": {"cost": 0.75, "seconds": 5.5},
                    "Map002.json": {"cost": 0.25, "seconds": 0},
                },
            )
            # A run from before the ledger keeps the receipts its log retained.
            line = "Map003.json: [Input: 1][Output: 1][Cost: $0.0100][0.5s] ✓"
            self.assertEqual(
                process_view.file_metrics(Path(temporary), {**job, "log": [line]}),
                {"Map003.json": {"cost": 0.01, "seconds": 0.5}},
            )

    def test_batch_names_pass_is_its_own_group_before_the_queue(self):
        # The Live names pass before a Batch was filed under the last scanned
        # map: it read as Batch work without a receipt, counted as that map's
        # lines, and vanished once the queue held the Batch's requests.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = Evidence(root, "batch")
            # A validation retry at the names is one request, never rejected.
            for filename, state, text in (
                ("speakers", "rejected", "兵士"),
                ("speakers", "validated", "兵士"),
                ("Map001.json", "prepared", "村"),
            ):
                evidence.local.filename, evidence.local.sources = filename, [text]
                evidence.prepared(
                    {
                        "messages": [
                            {"role": "user", "content": json.dumps({"Line1": text})}
                        ]
                    },
                    state,
                )
            with evidence.connect() as connection:
                connection.execute(
                    "UPDATE requests SET error=? WHERE id=1",
                    (json.dumps({"code": "replaced_response", "message": "Replaced"}),),
                )
                connection.execute("UPDATE requests SET retry_of=1 WHERE id=2")
            job = {"mode": "batch", "status": "canceled"}

            def groups():
                view = process_view.request_view(root, job)
                self.assertEqual(process_view.summary(root, job, view)["rejected"], 0)
                return [
                    (group["label"], [row["indices"] for row in group["rows"]])
                    for group in view["groups"]
                ], {name: entry["lines"] for name, entry in view["files"].items()}

            self.assertEqual(
                groups(),
                (
                    [("Names and labels · Live", [[0, 1]]), ("Not submitted", [[2]])],
                    {"Map001.json": 1},
                ),
            )
            # The queue grows while collecting; the names keep their numbers.
            entry = {
                "payload": '{"Line1":"村"}',
                "params": {"messages": []},
                "dazedtl_file": "Map001.json",
            }
            batch = {
                "id": "batch",
                "custom_ids": {"custom": "two"},
                "api_status": "in_progress",
            }
            write_json(root / "log/batch_requests.json", {"one": entry, "two": entry})
            write_json(root / "log/batch_history.json", {"batches": [batch]})
            write_json(
                root / "log/batch_state.json",
                {"status": "submitted", "batches": [batch]},
            )
            job["status"] = "running"
            self.assertEqual(
                groups(),
                (
                    [
                        ("Names and labels · Live", [[0, 1]]),
                        ("Batch 1", [[3]]),
                        ("Not submitted", [[2]]),
                    ],
                    {"Map001.json": 2},
                ),
            )
            provider = SimpleNamespace(_openai_batch_body=lambda _p, params: params)
            with replaced_modules({"util.batch_providers": provider}):
                self.assertEqual(
                    [
                        (value["source"], value["total"])
                        for value in (
                            process_view.payload(root, index, job) for index in range(4)
                        )
                    ],
                    [({"Line1": "兵士"}, 4)] * 2 + [({"Line1": "村"}, 4)] * 2,
                )
                # The submission review numbers only the queue it submits.
                prepared = process_view.payload(root, 1, job, prepared=True)
                self.assertEqual(
                    (prepared["source"], prepared["index"], prepared["total"]),
                    ({"Line1": "村"}, 1, 2),
                )
                with self.assertRaises(ValueError):
                    process_view.payload(root, 2, job, prepared=True)
                self.assertEqual(
                    len(process_view.payload(root, 0, job)["responseAttempts"]), 2
                )
                self.assertEqual(process_view.payload(root, 3, job)["index"], 3)
                with self.assertRaises(ValueError):
                    process_view.payload(root, 4, job)

    def test_batch_map_names_count_under_the_maps_they_name(self):
        # A Batch requests every map's display name while it parses the first
        # map. Those lines counted as that map's, so a refused name of another
        # map made it need review, and each named map lacked its name line.
        from dazedtl.compatibility.batch_validation import canonical

        names = ["村", "神殿", "塔"]
        files = [["Map001.json"], ["Map002.json", "Map003.json"], ["Map004.json"]]
        with TemporaryDirectory() as temporary:

            def collect(root, mode, plan=None, line_names=True):
                evidence = Evidence(root, mode, plan, line_names=line_names)

                def native_ai(
                    text, history, config, filename, line_files=None, line_places=None
                ):
                    # The translator names the lines each request sends.
                    for start in range(0, len(text), 2):
                        lines = text[start : start + 2]
                        content = json.dumps(
                            {f"Line{n + 1}": value for n, value in enumerate(lines)},
                            ensure_ascii=False,
                        )
                        params = {"messages": [{"role": "user", "content": content}]}
                        translation._thread_local.request_lines = list(
                            range(start, start + len(lines))
                        )
                        evidence.record(params)
                        translation.queue_batch_request(content)
                    return [text, [0, 0]]

                def queue(content):
                    translation._batch_queue_pending[content] = {
                        "payload": content,
                        "params": {},
                    }
                    return content

                translation = SimpleNamespace(
                    queue_batch_request=point(queue),
                    _join_queued_request=point(lambda kept, _entry: kept),
                    BATCH_LOCK=threading.RLock(),
                    _batch_queue_pending={},
                    _write_request_debug_log=point(lambda *_: None),
                    translateText=point(lambda *_: None),
                    translateAI=point(native_ai),
                    require_batch_result=point(lambda *_: None),
                    cache_translation=point(lambda *_: None),
                    _thread_local=threading.local(),
                    last_translation_had_mismatch=lambda: False,
                    get_batch_phase=lambda: "collect",
                )
                evidence.install(translation)
                config = SimpleNamespace(batchSize=2)
                translation.translateAI(
                    names,
                    [],
                    config,
                    "Map001.json",
                    line_files=files,
                    line_places=["/displayName"] * len(names),
                )
                return evidence, translation._batch_queue_pending

            root = Path(temporary) / "batch"
            evidence, queued = collect(root, "batch")
            # Requests and their identities stay the first map's, which asks.
            self.assertEqual(
                [
                    (entry["dazedtl_file"], entry.get("dazedtl_line_files"))
                    for entry in queued.values()
                ],
                [("Map001.json", files[:2]), ("Map001.json", files[2:])],
            )
            # A run frozen with the line-names policy records each line's
            # place in every map it names, beside requests an older run
            # queues the same.
            place = "/displayName"
            self.assertEqual(
                [entry["dazedtl_lines"] for entry in queued.values()],
                [
                    {
                        "Map001.json": [[place, False]],
                        "Map002.json": [[False, place]],
                        "Map003.json": [[False, place]],
                    },
                    {"Map004.json": [[place]]},
                ],
            )
            _, older = collect(Path(temporary) / "older", "batch", line_names=False)
            self.assertEqual(
                older,
                {
                    key: {
                        name: value
                        for name, value in entry.items()
                        if name != "dazedtl_lines"
                    }
                    for key, entry in queued.items()
                },
            )
            write_json(root / "log/batch_requests.json", queued)
            results = {key: {"text": key} for key in queued}
            write_json(root / "log/batch_results.json", results)
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            "id": "batch",
                            "api_status": "completed",
                            "custom_ids": {str(n): key for n, key in enumerate(queued)},
                        }
                    ]
                },
            )
            with evidence.connect() as connection:
                connection.executemany(
                    "INSERT INTO batch_validation"
                    "(request_key,filename,source,response_hash,state) "
                    "VALUES (?,?,?,?,?)",
                    [
                        (
                            key,
                            "Map001.json",
                            canonical(json.loads(key)),
                            digest(results[key]),
                            state,
                        )
                        for key, state in zip(queued, ("validated", "rejected"))
                    ],
                )
            job = {"mode": "batch", "status": "complete"}
            view = process_view.request_view(root, job)
            self.assertEqual(
                [(row["file"], row.get("files")) for row in view["rows"]],
                [
                    (
                        "Map001.json",
                        {"Map001.json": 1, "Map002.json": 1, "Map003.json": 1},
                    ),
                    ("Map004.json", None),
                ],
            )
            # A name two maps share is a line of both.
            self.assertEqual(
                {
                    name: (
                        entry["first"],
                        entry["lines"],
                        entry["done"],
                        entry["states"],
                    )
                    for name, entry in view["files"].items()
                },
                {
                    "Map001.json": (0, 1, 1, ["validated"]),
                    "Map002.json": (0, 1, 1, ["validated"]),
                    "Map003.json": (0, 1, 1, ["validated"]),
                    "Map004.json": (1, 1, 0, ["rejected"]),
                },
            )
            self.assertEqual(
                process_view.summary(root, job, view)["validationIssues"],
                [{"file": "Map004.json", "rejected": 1}],
            )
            # Lines reads which line the ended Batch left, and why.
            self.assertEqual(
                view["lines"],
                {
                    "names": {},
                    "files": {
                        "Map004.json": {
                            "places": {place: ["unkept", ""]},
                            "texts": {},
                            "whole": [],
                        }
                    },
                },
            )
            # An estimate finds each map's text, and a reused name leaves the
            # rest in one request that keeps their maps.
            reused = request_scope.identities("Map001.json", None, names[:1])[0]
            root = Path(temporary) / "estimate"
            _, queued = collect(
                root,
                "estimate",
                {
                    "dazedtl_continuation": {
                        reused: {"source": "村", "response": "Village"}
                    }
                },
            )
            self.assertEqual(
                [entry.get("dazedtl_line_files") for entry in queued.values()],
                [files[1:]],
            )
            self.assertEqual(
                process_view.translatable_files(root),
                {name for group in files for name in group},
            )

    def test_grouped_map_names_reuse_each_maps_own_translation(self):
        # A Batch identified its grouped map display names in the first map,
        # so names a Live run had translated went out again, as did every name
        # once a selection started at another map.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            maps = {"Map001.json": "村", "Map002.json": "神殿", "Map003.json": "塔"}
            for name, title in maps.items():
                write_json(root / "files" / name, {"displayName": title})

            def identity(name, title):
                document = json.loads(
                    (root / "files" / name).read_text(encoding="utf-8")
                )
                locations = request_scope.source_locations(document)
                return request_scope.identities(name, None, [title], locations)[0]

            # A Live run saved Map002's name under Map002; an older Batch saved
            # Map003's under the first map of its selection.
            plan = {
                "dazedtl_continuation": {
                    identity("Map002.json", "神殿"): {
                        "source": "神殿",
                        "response": "Temple",
                    },
                    identity("Map001.json", "塔"): {
                        "source": "塔",
                        "response": "Tower",
                    },
                }
            }
            sent = []

            def native_ai(text, history, config, filename, line_files=None):
                sent.append(list(text))
                return [[value + "!" for value in text], [0, 0]]

            def run(identities):
                translation = SimpleNamespace(
                    queue_batch_request=point(lambda *_: "unused"),
                    _join_queued_request=point(lambda kept, _entry: kept),
                    BATCH_LOCK=threading.RLock(),
                    _batch_queue_pending={},
                    _write_request_debug_log=point(lambda *_: None),
                    translateText=point(lambda *_: None),
                    translateAI=point(native_ai),
                    _thread_local=threading.local(),
                    last_translation_had_mismatch=lambda: False,
                    get_batch_phase=lambda: None,
                )
                Evidence(
                    root, "translate", plan, map_name_identities=identities
                ).install(translation)
                sent.clear()
                return translation.translateAI(
                    list(maps.values()),
                    "地名",
                    SimpleNamespace(batchSize=50),
                    "Map001.json",
                    line_files=[[name] for name in maps],
                )[0]

            self.assertEqual(run(True), ["村!", "Temple", "Tower"])
            self.assertEqual(sent, [["村"]])
            # A name is saved under the map it names, for a run of any selection.
            saved = Evidence(root, "translate").reused
            self.assertEqual(saved[identity("Map001.json", "村")]["response"], "村!")
            # Runs frozen before the policy keep the first map's identities, so
            # a Batch's consume rebuilds the requests it collected.
            self.assertEqual(run(False), ["村!", "神殿!", "Tower"])
            self.assertEqual(sent, [["神殿"]])

    def test_checkpoint_resume_reads_partial_json_without_mutating_frozen_inputs(self):
        from dazedtl.compatibility import checkpoints
        from dazedtl.storage import write_bytes

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = [{"name": "薬", "description": "説明"}]
            partial = [
                {"name": "Potion", "description": "説明", "_original": {"name": "薬"}}
            ]
            plan = {"mode": "translate", "files": [{"name": "Items.json"}]}
            write_json(root / "plan.json", plan)
            write_json(root / "files/Items.json", source)
            original = (root / "files/Items.json").read_bytes()
            module = SimpleNamespace(
                saveProgress=point(
                    lambda data, name, **_: (
                        write_json(root / "translated" / name, data),
                        True,
                    )[1]
                ),
                open=point(open),
            )
            checkpoints.install(module, root, plan)
            module.saveProgress(partial, "Items.json")
            self.assertIn("Items.json", checkpoints.outputs(root, plan))
            # A fresh worker sees the checkpoint even if the previous process died.
            replacement = SimpleNamespace(
                saveProgress=module.saveProgress, open=point(open)
            )
            checkpoints.install(replacement, root, plan)
            with replacement.open(
                root / "files/Items.json", encoding="utf-8"
            ) as stream:
                self.assertEqual(json.load(stream), partial)
            self.assertEqual((root / "files/Items.json").read_bytes(), original)
            # Never bless bytes written after the last durable checkpoint receipt.
            write_bytes(root / "translated/Items.json", b'{"different":"unreceipted"}')
            self.assertEqual(checkpoints.outputs(root, plan), {})
            with replacement.open(
                root / "files/Items.json", encoding="utf-8"
            ) as stream:
                self.assertEqual(json.load(stream), source)
            # Batch consumption keeps its frozen request grouping and uses receipts.
            plan["mode"] = "batch"
            write_json(root / "plan.json", plan)
            (root / checkpoints.INDEX).unlink()
            batch = SimpleNamespace(
                saveProgress=point(
                    lambda data, name, **_: (
                        write_json(root / "translated" / name, data),
                        True,
                    )[1]
                ),
                open=point(open),
            )
            checkpoints.install(batch, root, plan)
            batch.saveProgress(partial, "Items.json")
            with batch.open(root / "files/Items.json", encoding="utf-8") as stream:
                self.assertEqual(json.load(stream), source)
            write_json(
                root / "plan.json", {**plan, "files": [{"name": "Foreign.json"}]}
            )
            with self.assertRaises(ValueError):
                checkpoints.outputs(root, plan)

    def test_concurrent_file_workers_keep_every_checkpoint_receipt(self):
        # Concurrent files save from separate workers, each with its own
        # checkpoint layer. A lock private to each let one worker's receipt
        # replace another's, so a stopped run's finished files read as unsaved
        # and were translated again.
        from dazedtl.compatibility import checkpoints

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = [
                f"Map{worker}{number:02d}.json"
                for worker in range(4)
                for number in range(10)
            ]
            plan = {"mode": "translate", "files": [{"name": name} for name in names]}
            write_json(root / "plan.json", plan)

            def worker(index):
                module = SimpleNamespace(
                    saveProgress=point(
                        lambda data, name, **_: (
                            write_json(root / "translated" / name, data),
                            True,
                        )[1]
                    ),
                    open=point(open),
                )
                checkpoints.install(module, root, plan)
                for name in names[index * 10 : (index + 1) * 10]:
                    module.saveProgress([{"name": name}], name)

            workers = [
                threading.Thread(target=worker, args=(index,)) for index in range(4)
            ]
            for thread in workers:
                thread.start()
            for thread in workers:
                thread.join()
            self.assertEqual(sorted(checkpoints.outputs(root, plan)), sorted(names))

    def test_consumed_batch_recovers_only_exact_validated_translations_without_inventing_raw_responses(
        self,
    ):
        # Native cleanup used to leave successful requests looking merely
        # prepared. Local accepted values are usable only with exact identities.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = Evidence(root, "batch")
            params = {"messages": [{"role": "user", "content": '{"Line1":"薬"}'}]}
            evidence.local.sources = ["owned-source"]
            evidence.local.filename = "Items.json"
            evidence.prepared(params)
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            "id": "paid",
                            "status": "consumed",
                            "api_status": "completed",
                            "custom_ids": {"one": "key"},
                        }
                    ]
                },
            )
            with evidence.connect() as connection:
                connection.execute(
                    "INSERT INTO validated_items VALUES (?,?,?)",
                    ("owned-source", "薬", '"Potion"'),
                )
            before = evidence.path.read_bytes()
            payload = process_view.payload(root, 0)
            self.assertEqual(
                (payload["state"], payload["response"], payload["responseOrigin"]),
                ("validated", ["Potion"], "validated"),
            )
            self.assertEqual(
                process_view.summary(root, {"mode": "batch"})["received"], 1
            )
            self.assertEqual(evidence.path.read_bytes(), before)
            with evidence.connect() as connection:
                connection.execute(
                    "UPDATE validated_items SET source='Different source'"
                )
            payload = process_view.payload(root, 0)
            self.assertIsNone(payload["response"])
            self.assertEqual(payload["state"], "uncertain")

    def test_batch_cleanup_preserves_exact_requests_responses_and_submission_mapping(
        self,
    ):
        # Normal fetch and consume clear native scratch files; the inspector
        # and overlap checks must retain the original paid request evidence.
        from dazedtl.compatibility import batch_evidence

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            entry = {
                "payload": '{"Line1":"薬"}',
                "params": {"messages": []},
                "provider": "openai",
            }
            requests, results = (
                {"key": entry},
                {"key": {"text": '{"Line1":"Potion"}', "prompt_tokens": 12}},
            )
            queue_file, result_file, state_file = (
                root / "log" / name
                for name in (
                    "batch_requests.json",
                    "batch_results.json",
                    "batch_state.json",
                )
            )
            state = {
                "status": "submitted",
                "batches": [{"id": "paid", "custom_ids": {"one": "key"}}],
            }
            for path, value in (
                (queue_file, requests),
                (result_file, results),
                (state_file, state),
            ):
                write_json(path, value)
            read = lambda path, **_: (
                json.loads(path.read_bytes()) if path.exists() else {}
            )
            native = SimpleNamespace(
                BATCH_QUEUE_FILE=queue_file,
                BATCH_RESULTS_FILE=result_file,
                BATCH_STATE_FILE=state_file,
                _read_batch_queue=lambda **_: read(queue_file),
                _read_batch_file=read,
                _clear_run_batch_queue=point(
                    lambda **_: queue_file.unlink(missing_ok=True)
                ),
                batch_failure_reason=point(lambda _error: None),
            )
            batch_evidence.install(native, root, {"mode": "translate"})
            with patch.object(batch_evidence, "preserve") as preserve:
                native._clear_run_batch_queue(queue_file=queue_file)
            preserve.assert_not_called()
            write_json(queue_file, requests)
            batch_evidence.install(native, root, {"mode": "batch"})
            # Unapproved preparation creates no durable archive.
            native._clear_run_batch_queue(queue_file=queue_file)
            self.assertFalse((root / "log" / batch_evidence.ARCHIVE).exists())
            write_json(queue_file, requests)
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            **state["batches"][0],
                            "status": "fetched",
                            "api_status": "completed",
                        }
                    ]
                },
            )
            native._clear_run_batch_queue(queue_file=queue_file)
            write_json(state_file, {"status": "fetched", "batches": []})
            native._clear_run_batch_queue(queue_file=queue_file)
            result_file.unlink()
            state_file.unlink()
            with replaced_modules(
                {
                    "util.batch_providers": SimpleNamespace(
                        _openai_batch_body=lambda _p, params: params
                    )
                },
            ):
                payload = process_view.payload(root, 0)
            self.assertEqual(
                (payload["state"], payload["response"], payload["exact"]["custom_id"]),
                ("received", results["key"], "one"),
            )
            self.assertEqual(process_view.queue(root), requests)
            self.assertTrue(
                process_view.summary(root, {"mode": "batch"})["resultsCollected"]
            )
            with self.assertRaisesRegex(ValueError, "conflicts"):
                batch_evidence.preserve(
                    root, {"key": {**entry, "payload": '{"Line1":"Changed"}'}}, {}, {}
                )
            # A response downloaded again can record usage the first download
            # did not; it is the same paid response, unlike changed text.
            batch_evidence.preserve(
                root,
                {},
                {"key": {**results["key"], "cache_creation_1h_input_tokens": 0}},
                {},
            )
            with self.assertRaisesRegex(ValueError, "conflicts"):
                batch_evidence.preserve(
                    root, {}, {"key": {**results["key"], "text": "{}"}}, {}
                )

    def test_source_overlap_survives_new_chunking_and_protects_approval_send_gap(self):
        # Protect duplicated payment when a second review arrives before the
        # first approved Batch has written its remote manifest. Model/chunk IDs
        # do not identify the logical source, and disjoint fields stay usable.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            old, new = root / "old", root / "new"
            a, b = request_scope.identities("Items.json", "database", ["薬", "毒"])
            row = lambda text, keys: {
                "payload": json.dumps({"Line1": text}),
                "params": {},
                "provider": "openai",
                "dazedtl_sources": keys,
                "dazedtl_file": "Items.json",
            }
            write_json(old / "log/batch_requests.json", {"old-hash": row("薬", [a])})
            write_json(old / "log/batch_state.json", {"status": "queued"})
            write_json(
                new / "log/estimate_requests.json",
                {"different-model-hash": row("薬", [a])},
            )
            job = {
                "id": "old",
                "mode": "batch",
                "files": ["Items.json"],
                "logicalPhase": "database",
                "status": "running",
            }
            estimate = {**job, "id": "new", "mode": "estimate"}
            self.assertFalse(request_scope.overlap(new, estimate, [(old, job)]))
            job["dazedtl_submission_intent"] = True
            self.assertEqual(len(request_scope.overlap(new, estimate, [(old, job)])), 1)
            job.update(keptForHistory=True, created="2020-01-01", status="interrupted")
            self.assertEqual(len(request_scope.overlap(new, estimate, [(old, job)])), 1)
            # The reader must not call a possibly paid request unsent.
            provider = SimpleNamespace(_openai_batch_body=lambda _p, params: params)
            with replaced_modules({"util.batch_providers": provider}):
                self.assertEqual(
                    process_view.payload(old, 0, job)["state"], "uncertain"
                )
            write_json(
                new / "log/estimate_requests.json", {"different-group": row("毒", [b])}
            )
            self.assertFalse(request_scope.overlap(new, estimate, [(old, job)]))
            job["logicalPhase"] = "dialogue"
            write_json(
                new / "log/estimate_requests.json", {"different-group": row("薬", [a])}
            )
            self.assertFalse(request_scope.overlap(new, estimate, [(old, job)]))

    def test_state_coalescing_preserves_fields_controls_originals_and_saved_consume_mapping(
        self,
    ):
        # Protect the 45 calls / 112 fields -> 8 compatible calls case, including
        # exact writer association, glossary separation and no duplicate consume.
        # The party actor's name rides along so its glossary entry reaches the
        # grouped requests.
        counts = [1] * 15 + [3] * 20 + [5] * 3 + [2] + [3] * 4 + [4] * 2
        fields = ["name", "description", "message1", "message2", "message3", "message4"]
        data: list[Any] = [None] + [
            {
                "id": i + 1,
                **{
                    field: f"項目{i + 1}_{field}" + (f"語彙{i}" if i >= 39 else "")
                    for field in fields[:count]
                },
            }
            for i, count in enumerate(counts)
        ]
        data[1]["name"] += r"\C[2]"
        emitted = []
        malformed = [False]
        module = SimpleNamespace(
            TRANSLATION_CONFIG=SimpleNamespace(langRegex="項目|他", vocab="")
        )
        module._entry_field_needs_translation = lambda item, field: str(
            item.get(field, "")
        ).startswith("項目")

        def translate(text, history, *extra, **options):
            emitted.append((deepcopy(text), history, extra, options))
            values = ["EN:" + value for value in text]
            return [values[:-1] if malformed[0] else values, [len(text), len(text) * 2]]

        module.translateAI = point(translate)

        def search(item, _bar):
            keys = [
                key
                for key in fields
                if item.get(key) and module._entry_field_needs_translation(item, key)
            ]
            if not keys:
                return [0, 0]
            source = [item.get("_original", {}).get(key, item[key]) for key in keys]
            output, tokens = module.translateAI(
                source, "State instructions", False, glossary_names=("ミカ",)
            )
            item.setdefault("_original", {}).update(zip(keys, source))
            item.update(zip(keys, output))
            return tokens

        module.searchSS = search

        def parse(values, _filename):
            for item in values:
                if item:
                    module.searchSS(item, None)
            return values

        module.parseSS = point(parse)

        def context(config, payload, _format, _history, speaker_names=()):
            assert speaker_names == ("ミカ",), speaker_names
            values = list(json.loads(payload).values())
            glossary = next(
                (value.split("語彙")[1] for value in values if "語彙" in value), ""
            ) + "".join(term for term in config.vocab.split() if term in payload)
            return "Frozen game context", glossary, "", payload

        freeze: list[str | None] = [None]
        translation = SimpleNamespace(
            protect_script_codes=lambda value: (value, {}),
            createContextParts=context,
            batch_glossary_freeze=lambda: freeze[0],
        )
        with TemporaryDirectory() as temporary:
            state_requests.configure(module, translation, temporary, 50)
            actual = module.parseSS(deepcopy(data), "States.json")
            built = deepcopy(emitted)
            self.assertEqual(len(emitted), 8)
            self.assertEqual(sum(len(row[0]) for row in emitted), 112)
            self.assertTrue(all(len(row[0]) <= 50 for row in emitted))
            self.assertIn('"stateId": 1', emitted[0][1])
            self.assertIn('"field": "name"', emitted[0][1])
            self.assertEqual(
                {tuple(row[3]["glossary_names"]) for row in emitted}, {("ミカ",)}
            )
            # A grouped request names each line's place in the file, for the
            # run's line record, from the fields its saved calls hold.
            self.assertEqual(
                [place for row in emitted for place in row[3]["line_places"]],
                [
                    f"/{index}/{field}"
                    for row in emitted
                    for value in row[0]
                    for index, field in re.findall(r"^項目(\d+)_([a-z]+\d?)", value)
                ],
            )
            for before, after in zip(data[1:], actual[1:]):
                self.assertEqual(after["id"], before["id"])
                for field in before.keys() - {"id"}:
                    self.assertEqual(after[field], "EN:" + before[field])
                    self.assertEqual(after["_original"][field], before[field])
            saved = next((Path(temporary) / "log").glob("dazedtl-state-groups-*.json"))
            frozen = saved.read_bytes()
            # A growing consume-time glossary must not regroup paid requests.
            translation.createContextParts = Mock(
                side_effect=AssertionError("Must use saved mapping")
            )
            emitted.clear()
            self.assertEqual(module.parseSS(deepcopy(data), "States.json"), actual)
            self.assertEqual(len(emitted), 8)
            self.assertEqual(saved.read_bytes(), frozen)
            partial = deepcopy(data)
            partial[1:21] = deepcopy(actual[1:21])
            emitted.clear()
            self.assertEqual(module.parseSS(partial, "States.json"), actual)
            self.assertEqual(len(emitted), 8)
            malformed[0] = True
            untouched = deepcopy(data)
            with self.assertRaisesRegex(ValueError, "response IDs"):
                module.parseSS(untouched, "States.json")
            self.assertEqual(untouched, data)
            malformed[0] = False
            emitted.clear()
            self.assertEqual(
                module.translateAI(["他"], "Other database field")[0], ["EN:他"]
            )
            self.assertEqual(len(emitted), 1)
            changed = deepcopy(data)
            changed[1]["name"] += "変更"
            with self.assertRaisesRegex(ValueError, "frozen source"):
                module.parseSS(changed, "States.json")
            self.assertEqual(len(emitted), 1)
            state_requests.restore(module)
            # Native per-state requests resume, without grouped field context.
            emitted.clear()
            module.parseSS(changed, "States.json")
            self.assertTrue(emitted)
            self.assertEqual({row[1] for row in emitted}, {"State instructions"})
            # Saving a Batch groups by its glossary freeze, not by names that
            # earlier files harvested, whether it submitted its estimate's
            # requests (nothing saved) or a save stored a harvested grouping.
            translation.createContextParts = context
            module.TRANSLATION_CONFIG.vocab = "項目5_name"
            harvested = Path(temporary) / "harvested"
            state_requests.configure(module, translation, harvested, 50)
            emitted.clear()
            module.parseSS(deepcopy(data), "States.json")
            self.assertNotEqual(emitted, built)
            state_requests.restore(module)
            freeze[0] = ""
            batch = Path(temporary) / "batch"
            state_requests.configure(module, translation, batch, 50)
            emitted.clear()
            self.assertEqual(module.parseSS(deepcopy(data), "States.json"), actual)
            self.assertEqual(emitted, built)
            grouping = (batch / "log" / saved.name).read_bytes()
            (batch / "log" / saved.name).write_bytes(
                (harvested / "log" / saved.name).read_bytes()
            )
            emitted.clear()
            self.assertEqual(module.parseSS(deepcopy(data), "States.json"), actual)
            self.assertEqual(emitted, built)
            self.assertEqual(
                json.loads((batch / "log" / saved.name).read_bytes()),
                json.loads(grouping),
            )
            state_requests.restore(module)

    def test_process_counts_payload_and_partial_failure_do_not_rewrite_queue(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue = {
                "a": {
                    "payload": '{"Line1":"防御"}',
                    "params": {"model": "fixture", "messages": []},
                    "provider": "openai",
                },
                "b": {
                    "payload": '{"Line1":"毒"}',
                    "params": {"model": "fixture", "messages": []},
                    "provider": "openai",
                },
            }
            write_json(root / "log/batch_requests.json", {"a": queue["a"]})
            write_json(
                root / "log/batch_requests.json.parts/fragment.json", {"b": queue["b"]}
            )
            # A newly accepted Batch has null counts/errors while validating.
            # Its screen refresh and saved payload must stay readable, and
            # unknown work must remain protected from another submission.
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            "id": "batch-fixture",
                            "custom_ids": {"req-000000": "a"},
                            "api_status": "in_progress",
                            "request_counts": None,
                            "provider_errors": None,
                        }
                    ]
                },
            )
            pending = process_view.summary(root, {"mode": "batch", "status": "running"})
            self.assertEqual(
                (pending["failed"], pending["errors"], pending["batches"][0]["counts"]),
                (0, [], {}),
            )
            self.assertTrue(pending["retryBlocked"])
            provider = SimpleNamespace(
                _openai_batch_body=lambda _provider, params: params
            )
            with replaced_modules({"util.batch_providers": provider}):
                self.assertEqual(process_view.payload(root, 0)["state"], "uncertain")
            pending_batch = process_view.saved(root, "batch_history.json")["batches"][0]
            rejected_batch = {
                **pending_batch,
                "id": "batch-rejected",
                "api_status": "completed",
                "request_counts": {
                    "processing": 0,
                    "succeeded": 0,
                    "errored": 1,
                    "canceled": 0,
                    "expired": 0,
                },
            }
            write_json(
                root / "log/batch_state.json",
                {
                    "status": "submitted",
                    "batches": [
                        {"id": row["id"], "custom_ids": row["custom_ids"]}
                        for row in [pending_batch, rejected_batch]
                    ],
                },
            )
            # A rejected duplicate must not release still-pending work, in
            # either receipt order. Known pending work is not "uncertain".
            for rows in [
                [pending_batch, rejected_batch],
                [rejected_batch, pending_batch],
            ]:
                write_json(root / "log/batch_history.json", {"batches": rows})
                known = process_view.summary(root, {"mode": "batch"})
                self.assertTrue(known["retryBlocked"])
                self.assertEqual(known["uncertain"], 0)
                with replaced_modules({"util.batch_providers": provider}):
                    self.assertEqual(
                        process_view.payload(root, 0)["state"], "submitted"
                    )
            (root / "log/batch_state.json").unlink()
            write_json(
                root / "log/batch_history.json",
                {
                    "batches": [
                        {
                            "id": "batch-fixture",
                            "custom_ids": {"req-000000": "a"},
                            "api_status": "completed",
                            "request_counts": {"errored": 1},
                            "provider_errors": [{"message": "Batch stopped"}],
                        }
                    ]
                },
            )
            frozen = (root / "log/batch_requests.json").read_bytes()
            value = process_view.summary(
                root, {"mode": "batch", "completed": [], "appliedOutputs": []}
            )
            self.assertEqual(
                (
                    value["prepared"],
                    value["submitted"],
                    value["remaining"],
                    value["received"],
                    value["failed"],
                ),
                (2, 1, 1, 0, 1),
            )
            self.assertTrue(
                value["retryBlocked"]
            )  # Missing manifest/count proof remains unresolved.
            self.assertIsNone(value["usage"])
            # A request error must stay beside its own response; a Batch-wide
            # error must not be assigned to an unsent request with no ID.
            history = process_view.saved(root, "batch_history.json")
            # A fetch keeps the provider's error object as Python's text,
            # which reads as its message, not as that text.
            history["batches"][0]["provider_errors"].append(
                {
                    "custom_id": "req-000000",
                    "message": "{'code': 'invalid_request', "
                    "'message': 'Unsupported temperature'}",
                }
            )
            write_json(root / "log/batch_history.json", history)
            value = process_view.summary(root, {"mode": "batch"})
            self.assertEqual(value["runErrors"], ["Batch stopped"])
            self.assertEqual(
                value["errors"], ["Batch stopped", "Unsupported temperature."]
            )
            provider = SimpleNamespace(
                _openai_batch_body=lambda _provider, params: params
            )
            with replaced_modules({"util.batch_providers": provider}):
                self.assertEqual(
                    process_view.payload(root, 0)["exact"]["custom_id"], "req-000000"
                )
                self.assertEqual(
                    process_view.payload(root, 0)["error"]["message"],
                    "Unsupported temperature.",
                )
                self.assertEqual(process_view.payload(root, 1)["state"], "queued")
                self.assertIsNone(process_view.payload(root, 1)["error"])
                # Per-request usage must not inherit whole-Batch totals, or
                # turn missing/invalid provider counts into zero-token usage.
                self.assertIsNone(process_view.payload(root, 0)["usage"])
                write_json(
                    root / "log/batch_results.json",
                    {
                        "results": {
                            "a": {
                                "text": '{"Line1":"Guard"}',
                                "prompt_tokens": 42,
                                "completion_tokens": 5,
                                "cache_read_input_tokens": 0,
                                "thinking_tokens": None,
                                "total_tokens": -1,
                                "cache_creation_input_tokens": True,
                            }
                        }
                    },
                )
                self.assertEqual(
                    process_view.payload(root, 0)["usage"],
                    {
                        "input_tokens": 42,
                        "output_tokens": 5,
                        "cache_read_input_tokens": 0,
                    },
                )
                self.assertIsNone(process_view.payload(root, 1)["usage"])
            with self.assertRaises(ValueError):
                process_view.payload(root, True)
            self.assertEqual((root / "log/batch_requests.json").read_bytes(), frozen)
            self.assertNotIn(
                "sk-fixture",
                process_view.clean_message("Bearer sk-fixture; api_key=private-value"),
            )

    def test_provider_error_read_is_sanitized_scoped_and_never_submits_or_rewrites(
        self,
    ):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            history = {
                "batches": [
                    {
                        "id": "batch-fixture",
                        "provider": "openai",
                        "key_name": "fixture-key",
                        "custom_ids": {"req-1": "source-hash"},
                    }
                ]
            }
            write_json(root / "log/batch_history.json", history)
            frozen = (root / "log/batch_history.json").read_bytes()
            client = Mock()
            client.with_options.return_value = client
            connection = {
                "runtime_name": "fixture-key",
                "provider": "openai",
                "protocol": "openai",
                "secret": "fixture-private-value",
                "keyless": False,
                "endpoint": "https://provider.invalid/v1",
                "organization": "fixture-org",
            }
            # The submitted account must resolve from canonical settings even
            # when another account is active and the legacy vault is absent.
            settings = object.__new__(Settings)
            current = {
                "connections": [
                    connection,
                    {
                        **connection,
                        "runtime_name": "other-key",
                        "secret": "other-fixture-value",
                    },
                ],
                "active": "other-key",
            }
            settings._read = lambda: deepcopy(current)
            plan = {
                "settings": {
                    "api": connection["endpoint"],
                    "organization": "fixture-org",
                }
            }
            resolve = lambda batch: settings.batch_connection(batch, plan)
            providers = SimpleNamespace(
                retrieve_batch=Mock(
                    return_value={
                        "api_status": "completed",
                        "counts": {"errored": 1},
                        "errors": [],
                        "error_file_id": "file-fixture",
                    }
                ),
                get_client=Mock(return_value=client),
                _download_file_text=Mock(
                    return_value=json.dumps(
                        {
                            "custom_id": "req-1",
                            "response": {
                                "body": {
                                    "error": {
                                        "code": "unsupported_value",
                                        "param": "temperature",
                                        "message": "Unsupported temperature 0. fixture-private-value",
                                    }
                                }
                            },
                        }
                    )
                    + "\n"
                    + json.dumps(
                        {
                            "custom_id": "unrelated-request",
                            "error": {"message": "Unrelated private request"},
                        }
                    )
                ),
            )
            with replaced_modules({"util.batch_providers": providers}):
                result = process_view.provider_details(root, resolve)
            error = result["batches"][0]["errors"][0]
            self.assertEqual(
                (error["code"], error["param"]), ("unsupported_value", "temperature")
            )
            self.assertIn("Unsupported temperature 0.", error["message"])
            self.assertNotIn("fixture-private-value", json.dumps(result))
            self.assertNotIn("Unrelated private request", json.dumps(result))
            providers.get_client.assert_called_once_with(
                "openai",
                api_key="fixture-private-value",
                api_url=connection["endpoint"],
                max_retries=0,
            )
            client.with_options.assert_called_once_with(
                timeout=20, max_retries=0, organization="fixture-org"
            )
            client.batches.create.assert_not_called()
            client.files.create.assert_not_called()
            client.batches.cancel.assert_not_called()
            self.assertEqual((root / "log/batch_history.json").read_bytes(), frozen)
            for change in [
                lambda: current["connections"].pop(0),
                lambda: connection.update(endpoint="https://other.invalid/v1"),
                lambda: connection.update(organization="different-org"),
            ]:
                baseline = deepcopy(current)
                change()
                with (
                    replaced_modules({"util.batch_providers": providers}),
                    self.assertRaises(ValueError),
                ):
                    process_view.provider_details(root, resolve)
                current.clear()
                current.update(baseline)
                connection = current["connections"][0]
            providers.get_client.assert_called_once()
            # A Kimi Batch names Kimi, while its connection speaks OpenAI's protocol.
            connection.update(
                provider="kimi", endpoint="https://api.moonshot.ai/v1", organization=""
            )
            plan["settings"].update(api=connection["endpoint"], organization="")
            self.assertEqual(
                resolve({**history["batches"][0], "provider": "kimi"})["endpoint"],
                connection["endpoint"],
            )

    def test_batch_phase_feedback_uses_receipts_instead_of_stale_scan_progress(self):
        job = {
            "mode": "batch",
            "status": "waiting",
            "phase": "submit",
            "message": "Scanning speakers… 3/3",
            "progress": {"current": 3, "total": 3, "file": "Classes.json"},
            "approval": {"kind": "batch"},
        }
        frozen = deepcopy(job)
        waiting = process_view.phase_feedback(job)
        self.assertIn("Review the cost", waiting["message"])
        self.assertIsNone(waiting["progress"])
        self.assertEqual(job, frozen)
        job.update(
            status="running",
            phase="poll_status",
            approval=None,
            # A finished Batch's requests and its failures count once, against
            # the requests sent, beside a Batch still running.
            process={
                "batches": [
                    {
                        "status": "completed",
                        "total": 150,
                        "counts": {"processing": 0, "succeeded": 148, "errored": 2},
                    },
                    {
                        "status": "in_progress",
                        "total": 154,
                        "counts": {"processing": 27, "succeeded": 127},
                    },
                ]
            },
        )
        polling = process_view.phase_feedback(job)
        self.assertIn(
            "277 of 304 requests done (2 failed), 1 of 2 Batches finished",
            polling["message"],
        )
        self.assertIn("Files fill in when every Batch finishes", polling["message"])
        self.assertIsNone(polling["progress"])
        job["status"] = "stopped"
        self.assertEqual(process_view.phase_feedback(job), polling)
        job["process"]["batches"][1]["status"] = "completed"
        self.assertIn(
            "of 304 requests, 2 failed", process_view.phase_feedback(job)["message"]
        )
        del job["process"]["batches"][0]
        # A refusal clarification still waits after its original Batch ended.
        clarification = {"status": "in_progress", "counts": {}, "clarification": True}
        job["process"]["batches"].append(clarification)
        self.assertIn("clarification", process_view.phase_feedback(job)["message"])
        clarification["status"] = "completed"
        self.assertIn(
            "The Batch has finished", process_view.phase_feedback(job)["message"]
        )
        job.update(status="failed", message="Actual provider failure")
        self.assertEqual(process_view.phase_feedback(job), {})
        job.update(mode="translate", status="running", phase="translate")
        self.assertEqual(process_view.phase_feedback(job), {})
        job.update(
            phase="preparing",
            process={
                "groups": [{"total": 1}],
                "attention": [{"state": "submitted"}],
            },
            itemProgress={"file": "Map010.json", "current": 25, "total": 5887},
        )
        live = process_view.phase_feedback(job)
        self.assertEqual(live["phase"], "translate")
        self.assertEqual({**job, **live}["itemProgress"], job["itemProgress"])
        self.assertIn("Waiting", live["message"])
        # Rejected receipts do not end the worker's parsing of this file.
        job["process"]["attention"] = [{"state": "rejected"}]
        self.assertEqual(
            {**job, **process_view.phase_feedback(job)}["itemProgress"],
            job["itemProgress"],
        )
        job.update(
            status="complete", process={"validationIssues": [{"file": "Map001.json"}]}
        )
        finished = process_view.phase_feedback(job)
        self.assertEqual(finished["phase"], "done")
        self.assertIsNone(finished["progress"])
        self.assertIsNone(finished["itemProgress"])
        self.assertIn("rejected", finished["message"])

    def test_live_receipt_usage_and_validation_are_separate_from_preparation(self):
        with TemporaryDirectory() as temporary:
            evidence = Evidence(temporary, "translate")
            evidence.prepared({"model": "fixture", "messages": []})
            self.assertIsNone(process_view.payload(temporary, 0)["usage"])
            summary = lambda: process_view.summary(temporary, {"mode": "translate"})
            self.assertEqual(
                (summary()["prepared"], summary()["received"], summary()["validated"]),
                (1, 0, 0),
            )
            interrupted = lambda: process_view.summary(
                temporary, {"mode": "translate", "status": "interrupted"}
            )
            # A stopped worker may have sent its last payload before receiving or
            # validating it. The saved run must not offer an unguarded retry.
            self.assertFalse(interrupted()["retryBlocked"])
            self.assertEqual(interrupted()["uncertain"], 0)
            evidence.update("submitted")
            self.assertTrue(interrupted()["retryBlocked"])
            self.assertEqual(interrupted()["uncertain"], 1)
            evidence.update(
                "received",
                {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            )
            self.assertEqual((summary()["received"], summary()["validated"]), (1, 0))
            self.assertTrue(interrupted()["retryBlocked"])
            self.assertEqual(interrupted()["uncertain"], 0)
            self.assertEqual(summary()["usage"]["total_tokens"], 15)
            evidence.update(
                "validated",
                {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            )
            self.assertEqual(summary()["validated"], 1)
            self.assertFalse(interrupted()["retryBlocked"])
            self.assertEqual(process_view.payload(temporary, 0)["state"], "validated")
            self.assertEqual(
                process_view.payload(temporary, 0)["usage"],
                {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15},
            )
            # Live request failures likewise must not become run-wide errors.
            evidence.update(
                "rejected",
                error=json.dumps({"message": "Response did not match the source IDs."}),
            )
            self.assertIn("Response did not match the source IDs.", summary()["errors"])
            self.assertEqual(summary()["runErrors"], [])
            self.assertEqual(
                process_view.payload(temporary, 0)["error"]["message"],
                "Response did not match the source IDs.",
            )
