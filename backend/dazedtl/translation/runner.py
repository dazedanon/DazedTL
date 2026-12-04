"""Transport-independent acceptance, submission journaling, and safe resume."""

import os
import re
import time
from contextlib import nullcontext
from functools import partial

from dazedtl.compatibility import transmission
from dazedtl.compatibility.batch_window import (
    CHUNK_POLICY,
    RUN_POLICY,
    chunk_tokens,
    job_tokens,
    reserve_run,
)
from dazedtl.compatibility.transmission import answered
from dazedtl.storage import write_json

from . import unit_results
from .batch_refusals import advance, outline, started
from .files import digest, read_json
from .jobs import FAILED_VALIDATION, finished_message, unsaved_message, withdraw
from .organize import DELIVERED, delivered, holders
from .refusals import (
    MESSAGE as REFUSAL_MESSAGE,
)
from .refusals import (
    POLICY as REFUSAL_POLICY,
)
from .refusals import (
    ClarifyOnce,
    refused,
)
from .requests import delivered_params, from_provider, provider_sources
from .results import Results, kept

# A Batch collection accepts thousands of responses in one pass, and each save
# rewrites the whole record, so it saves at most this often and once at the
# end. Every response is saved before it is accepted, and recover() rebuilds
# acceptance from those files and the results, so an interrupted collection
# loses nothing and its provider job is only collected again.
SAVE_INTERVAL = 1.0
# An API run under this policy sends a provider payload that several of its
# requests share once, as Guided queues a scene two maps repeat once: their
# lines are the same text in the same order under the same keys, so the
# result the first of them saves answers the others line by line. The plan
# freezes the policy and each other request's first (askers), so earlier
# runs send every request.
SHARED_PAYLOADS = "shared-payloads-v1"
# The run record's message of the failed chunk after which a Batch run with
# several chunks in flight (CHUNK_POLICY) sends no further chunk; the run
# ends with it once the chunks sent before it ended, and a Resume of that
# failed run sends the rest, as it does for a run sending one at a time.
STOPPED_SENDING = "stopped_sending"
# The STOPPED_SENDING of a chunk with requests not saved, which the run says
# in its requests' words (Runner.stopped); runs halted before it keep their
# message.
UNSAVED = "unsaved"
# A chunk's message of why it must be reconciled (unconfirmed).
UNRESOLVED = "unresolved"
UNMATCHED = "Returned request IDs are incomplete or belong to another job. Attach the matching job before proceeding."


def unconfirmed(chunk):
    """Whether the chunk's provider job must be attached (attach_batch)
    before the run goes on: its submission may have succeeded without a
    recorded job ID, or its job's results did not match its requests. A run
    with several chunks in flight then sends no further chunk but collects
    the chunks known to be sent, and ends uncertain with the first such
    chunk's message (UNRESOLVED); a run sending one at a time ends at once."""
    return chunk["state"] == "unmatched" or (
        chunk["state"] == "submitting" and not chunk["id"]
    )


def askers(requests):
    """Each of the requests whose provider payload an earlier one of them
    also sends, by ID, with that earlier request's ID."""
    first, found = {}, {}
    for row in requests:
        sender = first.setdefault(digest(row["params"]), row)
        if sender is not row and list(sender["sources"].values()) == list(
            row["sources"].values()
        ):
            found[row["id"]] = sender["id"]
    return found


# The message of a request never sent because the request whose payload it
# asks got no translation (Runner.save), around that request's ID.
_ASKS = ("Not sent: it asks what ", " asks, which got no translation.")


def asked(row):
    """The ID of the request whose payload a request's saved state *row*
    says it asked and so was never sent, or None."""
    message = row.get("message") or ""
    if row["state"] == "failed" and message.startswith(_ASKS[0]):
        return message[len(_ASKS[0]) :].removesuffix(_ASKS[1])
    return None


_KEPT = "Kept in the original text, as no usable translation: "


def kept_message(failing):
    """The note of an accepted request whose failing lines kept their source
    text (results.kept), naming each and why; empty when none did."""
    if not failing:
        return ""
    return _KEPT + "; ".join(
        f"{identity} ({reason})" for identity, reason in failing.items()
    )


def kept_lines(message, identities):
    """kept_message's failing lines back from a saved request's *message*,
    for the request's unit *identities*: each one it names, with why."""
    if not message.startswith(_KEPT):
        return {}
    body = message[len(_KEPT) :]
    starts = sorted(
        (found.start(), found.end(), identity)
        for identity in identities
        for found in [re.search(rf"(?:^|; ){re.escape(identity)} \(", body)]
        if found
    )
    ends = [start for start, _end, _identity in starts[1:]] + [len(body)]
    return {
        identity: body[opened:end].removesuffix(")")
        for (_start, opened, identity), end in zip(starts, ends)
    }


class JobRetries:
    """Assistant-led's clarification journal: the run record's
    `refusal_retries`, the clarified payload sent for each request."""

    def __init__(self, job):
        self.job = job

    def __contains__(self, identity):
        return identity in self.job.get("refusal_retries", {})

    def record(self, identity, params):
        self.job.setdefault("refusal_retries", {})[identity] = params


class Changed(ValueError):
    """The game changed since the user approved the run (Runner.changed)."""


class Runner:
    def __init__(
        self, store, identity, provider, validate_current, checkpoint=lambda: None
    ):
        self.store = store
        # A worker builds a runner for every poll; the record may have changed
        # since, the frozen plan cannot have.
        self.job, self.plan = store.load(identity, reuse=True)
        self.provider = provider
        self.validate_current = validate_current
        self.checkpoint = checkpoint
        self.results = Results(self.plan["source"])
        self.folder = store.folder(identity)
        self.requests = {row["id"]: row for row in self.plan["requests"]}
        # The request whose answer answers each request asking its payload
        # (askers), which is never sent itself.
        self.sender = (
            self.plan["askers"]
            if self.plan.get("shared_payloads") == SHARED_PAYLOADS
            else {}
        )
        self.askers = {}
        for asker, sender in self.sender.items():
            self.askers.setdefault(sender, []).append(asker)
        # The earlier lines each request quotes, whose delivered translation
        # a Live run sends with it (delivered).
        self.preceding = (
            self.plan["preceding"] if self.plan.get("delivered") == DELIVERED else {}
        )
        self.holders = None
        # The plan's OpenAI Batch token allowance, and whether its chunks
        # take a quarter of it each, several in flight, or, in runs frozen
        # before CHUNK_POLICY, all of it, one at a time.
        limits = self.plan.get("batch_limits") or []
        self.token_limit = limits[2] if len(limits) > 2 else None
        self.several = (
            bool(self.token_limit) and self.plan.get("batch_chunks") == CHUNK_POLICY
        )
        # Why the game no longer matches the approved plan, "" while it does,
        # or None before this pass checked (changed).
        self.checked = None
        # Whether its worker has sent nothing yet: a Batch's first pass, or
        # a Live pass before its first send (unchanged).
        self.first = True
        self.saved = time.monotonic()
        # Sums of request_usage, kept as rows change; see record_usage.
        self.request_totals = None

    def save(self, status=None, message=None):
        if status is not None:
            self.job["status"] = status
        if message is not None:
            self.job["message"] = message
        # A request asking the payload of one that failed is never sent in
        # this run; the next organize sends it. One whose sender's outcome is
        # unknown waits, owed (RunStore.owed), for its attached Batch.
        for asker, sender in self.sender.items():
            if (
                self.job["states"][asker]["state"] == "pending"
                and self.job["states"][sender]["state"] == "failed"
            ):
                row: dict[str, object] = {
                    "state": "failed",
                    "message": sender.join(_ASKS),
                }
                # It is quoted again as its sender is.
                if self.job["states"][sender].get(FAILED_VALIDATION):
                    row[FAILED_VALIDATION] = True
                self.job["states"][asker] = row
        self.store.save(self.job)
        self.saved = time.monotonic()

    def response_path(self, identity, *, original=False):
        suffix = (
            "-clarified"
            if not original and identity in self.job.get("refusal_retries", {})
            else ""
        )
        return self.folder / "responses" / (digest(identity) + suffix + ".json")

    def sources(self, identity):
        """The request's source lines under the keys its provider saw."""
        return provider_sources(self.requests[identity], self.plan["configuration"])

    def delivered(self, identity):
        """The translation this run delivered for the earlier lines a request
        quotes (organize.delivered): each is held by a request accepted
        before it, since Live sends its requests in plan order. It joins the
        request only at send time, so the request's fingerprint and compiled
        payload stay the bytes the user approved."""
        quoted = self.preceding.get(identity)
        if not quoted:
            return None
        if self.holders is None:
            self.holders = holders(self.plan["requests"])
        return delivered(
            quoted, self.holders, self.job["states"], self.requests, self.results
        )

    def accept(self, identity, response):
        request = self.requests[identity]
        write_json(self.response_path(identity), response)
        self.record_usage(identity, response)
        try:
            if refused(response, self.sources(identity)):
                raise ValueError(REFUSAL_MESSAGE)
            # A line that fails the content check keeps its source text, as
            # Guided's Batch keeps it, so no retry pays for the lines that
            # passed.
            output, failing = kept(
                request,
                from_provider(request, self.plan["configuration"], response["text"]),
                codes=self.results.codes,
            )
            self.results.accept(
                request,
                output,
                {
                    "run_id": self.job["id"],
                    "mode": self.plan["configuration"]["mode"],
                    "model": self.plan["configuration"]["model"],
                },
            )
            self.job["states"][identity] = {
                "state": "accepted",
                "message": kept_message(failing),
            }
            self.answer(identity, output, failing)
        except ValueError as exc:
            self.job["states"][identity] = {
                "state": "failed",
                "message": str(exc),
                FAILED_VALIDATION: True,
            }
        # Each Live request is a paid call of its own.
        if (
            self.plan["configuration"]["mode"] != "batch"
            or time.monotonic() - self.saved >= SAVE_INTERVAL
        ):
            self.save()
        self.checkpoint()

    def answer(self, sender, output=None, failing=None):
        """Saves sender's translations, output or else its saved result, for
        each request asking its payload, line by line in order; failing names
        the lines sender kept in their source text (kept), which the askers
        keep too."""
        waiting = [
            asker
            for asker in self.askers.get(sender, ())
            if self.job["states"][asker]["state"] != "accepted"
        ]
        request = self.requests[sender]
        if waiting and output is None:
            output = (self.results.get(request) or {}).get("translations")
        if not output:
            return
        lines = list(request["sources"])
        for asker in waiting:
            row = self.requests[asker]
            try:
                # The asker's line at each position of the sender's.
                mapped = dict(zip(lines, row["sources"], strict=True))
                self.results.accept(
                    row,
                    {mapped[identity]: output[identity] for identity in lines},
                    {
                        "run_id": self.job["id"],
                        "mode": self.plan["configuration"]["mode"],
                        "model": self.plan["configuration"]["model"],
                    },
                )
                self.job["states"][asker] = {
                    "state": "accepted",
                    "message": kept_message(
                        {
                            mapped[identity]: reason
                            for identity, reason in (failing or {}).items()
                        }
                    ),
                }
            except ValueError as exc:
                self.job["states"][asker] = {
                    "state": "failed",
                    "message": str(exc),
                    FAILED_VALIDATION: True,
                }

    @staticmethod
    def received(response):
        """A Live response with the UTC time it arrived, which prices its
        usage (provider_costs time_price_factor): the provider's ``created``
        when it gives one, else now."""
        from util.provider_costs import received_at

        response = dict(response)
        response["received_at"] = received_at(response.pop("created", None))
        return response

    def record_usage(self, identity, response):
        from util.provider_costs import (
            joined_received_at,
            time_priced_route,
            uncached_usage,
        )

        times = [response.get("received_at")]
        if identity in self.job.get("refusal_retries", {}):
            original = read_json(self.response_path(identity, original=True))
            times.insert(0, original.get("received_at"))
            response = {
                key: (response.get(key, 0) if type(response.get(key, 0)) is int else 0)
                + (original.get(key, 0) if type(original.get(key, 0)) is int else 0)
                for key in set(response) | set(original)
                if key.endswith("tokens")
            }

        row = uncached_usage(response)
        rows = self.job.setdefault("request_usage", {})
        # Recovery records every saved response again, so summing all rows
        # each time would cost the square of a large run's requests.
        if self.request_totals is None:
            self.request_totals = {
                key: sum(other[key] for other in rows.values()) for key in row
            }
        previous = rows.get(identity, dict.fromkeys(row, 0))
        for key, value in row.items():
            self.request_totals[key] += value - previous[key]
        self.job["usage"] = dict(self.request_totals)
        # The time that prices the row (estimate_prices.usage_cost); a row
        # without one, as rows saved before they held one, reads as peak.
        configuration = self.plan["configuration"]
        when = joined_received_at(
            time_priced_route(configuration.get("endpoint"), configuration["model"]),
            *times,
        )
        rows[identity] = {**row, "received_at": when} if when else row

    def recover(self):
        # A waiting Batch recovers on every poll, so the saved responses and
        # results are each listed once rather than looked up per request.
        try:
            with os.scandir(self.folder / "responses") as entries:
                responses = {entry.name for entry in entries if entry.is_file()}
        except FileNotFoundError:
            responses = set()
        accepted = self.results.saved()
        for identity, request in self.requests.items():
            path = self.response_path(identity)
            response = read_json(path) if path.name in responses else None
            if response is not None:
                self.record_usage(identity, response)
            fingerprint = request["fingerprint"]
            if fingerprint in accepted and self.results.get(
                request, accepted[fingerprint]
            ):
                # An accepted request keeps its note of the lines it kept.
                if self.job["states"][identity]["state"] != "accepted":
                    self.job["states"][identity] = {"state": "accepted", "message": ""}
            elif response is not None:
                self.accept(identity, response)
            elif self.job["states"][identity]["state"] == "sending":
                self.job["states"][identity] = {
                    "state": "uncertain",
                    "message": "The connection ended without a saved response. Check provider usage before explicitly retrying.",
                }
        self.settle()
        # Requests asking a payload whose answer is saved, as an interruption
        # right after saving it leaves them.
        for sender in self.askers:
            self.answer(sender)
        if self.plan["configuration"]["mode"] == "batch":
            self.record_batch_usage()
        self.save()

    def settle(self):
        """Sets aside each request not sent yet whose lines another run
        translated since this one was quoted (unit_results.settled), as runs
        saved before the in-flight rule saw lines could both hold them: it is
        saved with their translations and accepted, as a request whose own
        receipt another run saved is, and leaves the chunk it waited in, so
        no start or Resume pays for its lines again. A chunk left with none
        is canceled, as withdraw cancels one."""
        settled = set()
        for identity, (translations, origins) in unit_results.settled(
            self.store, self.job, self.plan
        ).items():
            try:
                self.results.accept(
                    self.requests[identity],
                    translations,
                    {"run_id": self.job["id"], unit_results.SETTLED: origins},
                )
            except ValueError:
                continue  # Sent as approved.
            self.job["states"][identity] = {"state": "accepted", "message": ""}
            settled.add(identity)
        for chunk in self.job["batches"]:
            if chunk["id"] or chunk["state"] not in {"pending", "queued"}:
                continue
            left = [item for item in chunk["items"] if item["request"] not in settled]
            if left:
                chunk["items"] = left
            else:
                chunk["state"] = "canceled"

    def record_batch_usage(self):
        receipts = [batch["usage"] for batch in self.job["batches"] if "usage" in batch]
        if receipts:
            self.job["usage"] = {
                key: sum(row.get(key, 0) for row in receipts)
                for key in set().union(*receipts)
            }

    def send_live(self, params, tries):
        """The provider's answer to one Live request, sent once, with each
        HTTP try it made added to *tries*, which say whether a failed request
        was billed (transmission.ended), as in a Guided run."""
        transmission.install()
        with transmission.watching() as watched:
            try:
                return self.received(self.provider.live(params))
            finally:
                tries.extend(watched)

    def live(self):
        clarify = ClarifyOnce(
            self.plan["configuration"].get("refusalRetry"), JobRetries(self.job)
        )
        for identity, request in self.requests.items():
            state = self.job["states"][identity]["state"]
            # A request asking another's payload waits for its answer.
            if state != "pending" or identity in self.sender:
                continue
            if self.store.stopped(self.job["id"]):
                self.save("stopped", "Stopped at a saved request boundary.")
                return
            if not self.current():
                return
            params = request["params"]
            lines = self.delivered(identity)
            # Journaled with the send, so the request shows what was sent.
            if lines:
                self.job.setdefault("delivered", {})[identity] = lines
                params = delivered_params(params, lines, request["context"])
            else:
                self.job.get("delivered", {}).pop(identity, None)
            self.job["states"][identity] = {
                "state": "sending",
                "message": "Awaiting provider response.",
            }
            self.save("running", "Translating " + identity)
            self.first = False
            tries = []
            try:
                response = self.send_live(params, tries)
            except Exception as exc:  # noqa: BLE001
                # Only tries that prove it unbilled let it be sent again.
                status, outcome = transmission.ended(tries, exc)
                certain = outcome != "maybe"
                effort = certain and self.refused_effort([exc.__cause__ or exc])
                self.job["states"][identity] = {
                    "state": "failed" if certain else "uncertain",
                    "message": effort
                    or (
                        "The provider could not be reached."
                        if outcome == "unreached"
                        else (
                            "Provider rejected the request"
                            if outcome == "refused"
                            else "The provider failed the request"
                        )
                        + " (HTTP "
                        + str(status)
                        + ")."
                    )
                    if certain
                    else "The request outcome is uncertain. It will not be sent again automatically.",
                }
                if effort:
                    # Every request of the run carries the same effort, so
                    # Resume would be refused alike (owed).
                    withdraw(self.job, effort, self.sender)
                self.save(
                    "failed" if certain else "uncertain",
                    self.job["states"][identity]["message"],
                )
                return
            self.accept(identity, response)
            if refused(response, self.sources(identity)) and clarify.allowed(identity):
                if self.store.stopped(self.job["id"]):
                    self.save("stopped", "Stopped before the clarification retry.")
                    return
                if not self.current():
                    return
                params = clarify.begin(identity, params)
                self.job["states"][identity] = {
                    "state": "sending",
                    "message": "Clarifying the translation context once.",
                }
                self.save("running", self.job["states"][identity]["message"])
                tries = []
                try:
                    response = self.send_live(params, tries)
                except Exception as exc:  # noqa: BLE001
                    certain = transmission.ended(tries, exc)[1] != "maybe"
                    self.job["states"][identity] = {
                        "state": "failed" if certain else "uncertain",
                        "message": "The clarification retry failed. Review the saved request before further paid work.",
                    }
                    self.save(
                        "failed" if certain else "uncertain",
                        self.job["states"][identity]["message"],
                    )
                    return
                self.accept(identity, response)
        self.finish()

    def batch(self):
        if not self.job["batches"]:
            pending = [
                row
                for row in self.plan["requests"]
                if self.job["states"][row["id"]]["state"] == "pending"
                and row["id"] not in self.sender
            ]
            limit = self.plan["batch_limits"]
            import json

            chunks, chunk, size, tokens, counted = [], [], 0, 0, []
            schema = None
            same_schema = self.plan["configuration"].get(
                "openrouterStructuredOutputs"
            ) and self.plan["configuration"]["model"].startswith("google/")
            token_limit = self.token_limit
            # The most tokens a chunk packs (see several).
            packed = (
                (job_tokens(token_limit) if self.several else token_limit)
                if token_limit
                else 0
            )
            for index, row in enumerate(pending):
                item = {
                    "custom_id": "dtl-" + self.job["id"][:12] + "-" + str(index),
                    "request": row["id"],
                }
                length = (
                    len(json.dumps(row["params"], ensure_ascii=False).encode("utf-8"))
                    + 1024
                )
                # A plan frozen without counts (see compile_run) is counted
                # here, before anything is sent, so packing stays exact.
                request_tokens = (
                    row["input_tokens"]
                    if "input_tokens" in row
                    else self.provider.input_tokens(row["params"])
                    if token_limit
                    else 0
                )
                if length > limit[1] or token_limit and request_tokens > token_limit:
                    raise ValueError(
                        "A request exceeds the provider's Batch file limit. Split the scene with source context."
                    )
                if chunk and (
                    len(chunk) >= limit[0]
                    or size + length > limit[1]
                    or token_limit
                    and tokens + request_tokens > packed
                    or same_schema
                    and schema != row["params"].get("response_format")
                ):
                    chunks.append({"state": "pending", "id": "", "items": chunk})
                    counted.append(tokens)
                    chunk, size, tokens = [], 0, 0
                chunk.append(item)
                schema = row["params"].get("response_format")
                size += length
                tokens += request_tokens
            if chunk:
                chunks.append({"state": "pending", "id": "", "items": chunk})
                counted.append(tokens)
            if token_limit:
                # The window asks each chunk's tokens again; spare it counting.
                for row, known in zip(chunks, counted, strict=True):
                    chunk_tokens(self.job, row, None, None, known)
            self.job["batches"] = chunks
            self.save()
        # With several chunks in flight a pass goes on past one still
        # processing, and ends waiting with the last such chunk's message.
        waiting, held = None, False
        for chunk in self.job["batches"]:
            if chunk["state"] in {"complete", "canceled", "rejected"}:
                continue
            if self.store.stopped(self.job["id"]):
                self.save(
                    "stopped",
                    "Polling stopped. Saved provider jobs remain available for collection.",
                )
                return
            if unconfirmed(chunk) and not chunk["id"]:
                for item in chunk["items"]:
                    # A later pass keeps the message its submission gave.
                    if self.job["states"][item["request"]]["state"] != "uncertain":
                        self.job["states"][item["request"]] = {
                            "state": "uncertain",
                            "message": "Attach the matching provider job before resuming.",
                        }
                chunk.setdefault(
                    UNRESOLVED,
                    "Submission may have succeeded; a provider job ID must be reconciled.",
                )
                if not self.several:
                    self.save("uncertain", chunk[UNRESOLVED])
                    return
                continue
            if self.several and unconfirmed(chunk):
                # An unmatched job is attached before it is polled again.
                continue
            cancel = self.store.cancel_requested(self.job["id"])
            if cancel and not chunk["id"]:
                chunk["state"] = "canceled"
                for item in chunk["items"]:
                    self.job["states"][item["request"]] = {
                        "state": "failed",
                        "message": "Canceled before submission; no request was sent.",
                    }
                self.save()
                continue
            if not chunk["id"]:
                # Chunks are sent in order, so every later one is unsent too.
                if self.several and (
                    STOPPED_SENDING in self.job or self.unresolved_message()
                ):
                    if chunk["state"] == "queued":
                        chunk["state"] = "pending"
                    break
                if held:
                    break
                if not self.submit(chunk):
                    # Queued for room, or sending stopped (halt), the chunks
                    # sent before it are still collected.
                    if self.several and (
                        chunk["state"] in {"queued", "rejected", "submitting"}
                        or STOPPED_SENDING in self.job
                    ):
                        if chunk["state"] == "queued":
                            waiting = self.job["message"]
                        break
                    return
            policy = self.plan["configuration"].get("refusalRetry") == REFUSAL_POLICY
            # A clarification journal starts only after this job ended, so a
            # cancellation then belongs to the clarification Batches.
            journaled = policy and started(self.folder, chunk["id"])
            if cancel and not journaled and not chunk.get("cancel_requested"):
                try:
                    self.provider.cancel(chunk["id"])
                except Exception as exc:  # noqa: BLE001
                    chunk["cancel_error"] = type(exc).__name__
                chunk["cancel_requested"] = True
                self.save()
            if journaled:
                # The clarification journal holds this job's responses, and a
                # clarification can wait for hours, so a poll does not
                # download the job's whole output again.
                responses = usage = None
            else:
                collected = self.collect(chunk, cancel)
                if collected is None:
                    # A canceled run submits nothing more, so the pass that
                    # collects its canceled job also settles the later chunks.
                    if cancel and chunk["state"] == "complete":
                        continue
                    if not self.several:
                        return
                    # Still processing, a provider failure that halted
                    # further sends (halt), or unmatched (unconfirmed).
                    if chunk["state"] not in {"complete", "unmatched"}:
                        waiting = self.job["message"]
                    continue
                responses, usage = collected
            # A canceled run starts no clarification but settles a started one.
            if journaled or policy and not cancel:
                from contextlib import contextmanager

                @contextmanager
                def retry_commit():
                    if self.store.stopped(self.job["id"]):
                        raise ValueError(
                            "Stopped before submitting a clarification Batch."
                        )
                    if changed := self.changed():
                        raise Changed(changed)
                    yield

                from dazedtl.compatibility.batch_window import (
                    reserve_run_clarification,
                )

                limits = self.plan["batch_limits"]
                count = getattr(self.provider, "input_tokens", lambda _: 0)
                if not journaled:
                    # The window reads this record, which must show its
                    # ended job before a clarification asks for room.
                    self.save()
                clarify = partial(
                    advance,
                    self.folder,
                    chunk["id"],
                    {
                        item["request"]: self.requests[item["request"]]["params"]
                        for item in chunk["items"]
                    },
                    responses,
                    usage,
                    self.provider,
                    limits=limits,
                    input_tokens=count,
                    commit=retry_commit,
                    cancel=cancel,
                    reserve=partial(
                        reserve_run_clarification,
                        self.store.workspace,
                        self.plan["configuration"],
                        count=count,
                        limit=self.token_limit,
                    ),
                    sources={
                        item["request"]: self.sources(item["request"])
                        for item in chunk["items"]
                    },
                )
                # A game changed since its approval sends no clarification
                # still unsent, which fails, and waits for no room for it,
                # while the job's responses and any clarification already
                # sent are still collected and saved; it starts none either.
                # Checking the game takes a while, so a poll checks it only
                # while a clarification may still be unsent (its outline, or
                # none yet after an interruption).
                unsent = journaled and any(
                    batch["state"] == "pending"
                    for batch in chunk.get("clarification_batches")
                    or [{"state": "pending"}]
                )
                try:
                    retried = clarify(allow_submit=not (unsent and self.changed()))
                except Changed:
                    retried = {
                        "ready": True,
                        "responses": responses,
                        "usage": usage,
                        "batches": [],
                    }
                # The journal keeps the clarified payloads and responses, and
                # this record is saved on every poll, so it keeps an outline.
                chunk["clarification_batches"] = [
                    outline(batch) for batch in retried["batches"]
                ]
                responses, usage = retried["responses"], retried["usage"]
                if not retried["ready"]:
                    usage_keys = set(usage).union(
                        *(batch.get("usage", {}) for batch in retried["batches"])
                    )
                    chunk["usage"] = {
                        key: usage.get(key, 0)
                        + sum(
                            batch.get("usage", {}).get(key, 0)
                            for batch in retried["batches"]
                        )
                        for key in usage_keys
                    }
                    # The first poll accepts the original responses; only those
                    # an interruption left queued are new later, and the final
                    # pass below accepts every response again.
                    for identity, response in responses.items():
                        state = self.job["states"][identity]["state"]
                        if state == "queued" and not refused(
                            response, self.sources(identity)
                        ):
                            self.accept(identity, response)
                    self.record_batch_usage()
                    self.save(
                        "uncertain" if retried.get("uncertain") else "waiting",
                        "Reconcile the clarification Batch submission."
                        if retried.get("uncertain")
                        else "Cancellation requested. Waiting for the provider's final status and any completed results."
                        if cancel
                        else "Waiting for available Batch token capacity."
                        if retried.get("waiting_capacity")
                        else "Waiting for the Batch clarification of refused requests.",
                    )
                    if not self.several or retried.get("uncertain"):
                        return
                    waiting = self.job["message"]
                    # Room frees for the clarification of sent work first.
                    held = held or bool(retried.get("waiting_capacity"))
                    continue
            # Only a started clarification leaves the provider job uncollected.
            assert responses is not None and usage is not None
            for item in chunk["items"]:
                identity = item["request"]
                if identity in responses:
                    self.accept(identity, responses[identity])
                elif self.job["states"][identity]["state"] != "accepted":
                    self.job["states"][identity] = {
                        "state": "failed",
                        "message": "No successful response was returned for this request.",
                    }
            chunk.update(state="complete", usage=usage)
            self.record_batch_usage()
            self.save()
            # A canceled run submits nothing more, so it settles every chunk.
            if not cancel and any(
                self.job["states"][item["request"]]["state"] == "failed"
                for item in chunk["items"]
            ):
                self.halt(UNSAVED)
                if not self.several:
                    return
        if self.several:
            unresolved = self.unresolved_message()
            halted = unresolved or self.job.get(STOPPED_SENDING)
            canceled = self.store.cancel_requested(self.job["id"])
            if waiting:
                self.save(
                    "waiting",
                    self.stopped(halted, collecting=True)
                    + " Collecting the batches already sent."
                    if halted and not canceled
                    else waiting,
                )
                return
            if unresolved:
                # A failed chunk's STOPPED_SENDING stays, so the run ends
                # failed once the reconciled chunk is collected.
                self.save("uncertain", unresolved)
                return
            if halted:
                del self.job[STOPPED_SENDING]
                if not canceled:
                    self.save("failed", self.stopped(halted))
                    return
        self.finish()

    def unresolved(self, chunk, message):
        """Records why the chunk is unconfirmed: the run ends uncertain with
        `message`, or, with several chunks in flight, first collects the
        chunks known to be sent, saved at the pass's end (batch)."""
        chunk[UNRESOLVED] = message
        if not self.several:
            self.save("uncertain", message)

    def unresolved_message(self):
        """The message of the run's first unconfirmed chunk, or None."""
        return next(
            (
                chunk.get(UNRESOLVED, UNMATCHED)
                for chunk in self.job["batches"]
                if unconfirmed(chunk)
            ),
            None,
        )

    def refused_effort(self, errors):
        """The run's one message when the provider refused its thinking
        effort (settings/effort) in any of *errors*, by the refusal rule the
        run froze, else ""."""
        from dazedtl.settings import effort

        configuration = self.plan["configuration"]
        level = configuration.get("thinkingEffort")
        rule = configuration.get("thinkingEffortRefusals")
        if any(effort.rejected(error, level, rule) for error in errors):
            return effort.rejection(configuration["model"], level)
        return ""

    def halt(self, message):
        """Sends no further chunk after a failed one: the run ends failed with
        `message`, or, with several chunks in flight, first collects the
        chunks sent before it (STOPPED_SENDING)."""
        if self.several:
            self.job.setdefault(STOPPED_SENDING, message)
            self.save()
        else:
            self.save("failed", self.stopped(message))

    def stopped(self, message, collecting=False):
        """What the run says for why it stopped sending (halt): for a chunk
        with requests not saved (UNSAVED), what its requests' states say when
        it is said, so it counts every chunk collected by then."""
        return (
            unsaved_message(self.job, collecting=collecting)
            if message == UNSAVED
            else message
        )

    def changed(self):
        """Why the game no longer matches what the user approved, or "" while
        it does (validate_current), checked once a pass, for the Batches it
        sends. A Batch run whose game changed sends nothing more, but still
        collects and saves what it sent (halt): a receipt is bound to its
        request, and the next organize keeps each line whose unit is
        unchanged (unit_results)."""
        if self.checked is None:
            try:
                self.validate_current()
                self.checked = ""
            except ValueError as exc:
                self.checked = str(exc)
            self.unchanged(self.checked)
        return self.checked

    def current(self):
        """Whether a Live run's game still matches what the user approved
        (validate_current), checked before each send; once it does not, the
        run ends failed with why."""
        try:
            self.validate_current()
        except ValueError as exc:
            self.unchanged(str(exc))
            self.save("failed", str(exc))
            return False
        return True

    def unchanged(self, reason):
        """Gives up the requests not sent yet (withdraw) when *reason* says
        the game no longer matches the approval before this worker sent
        anything, as it starts or Resume does: the run's message asks for a
        new estimate, which may quote their lines only once no run owes them
        (owed). A change found after the worker sent keeps them for a Resume
        once the game matches again, such as after a Git merge is finished."""
        if reason and self.first:
            withdraw(self.job, reason, self.sender)

    def room(self, chunk):
        """Whether the provider's Batch window has room for the chunk now,
        held while it is sent; runs frozen before RUN_POLICY never wait."""
        limit = self.token_limit
        if self.plan.get("batch_window") != RUN_POLICY or not limit:
            return nullcontext(True)
        count = self.provider.input_tokens
        return reserve_run(
            self.store.workspace,
            self.plan["configuration"],
            chunk_tokens(self.job, chunk, lambda: self.requests, count),
            count,
            limit,
        )

    def submit(self, chunk):
        """Sends the unsent chunk once the window has room, and whether the
        pass goes on; a chunk without room stays queued, sending nothing."""
        # A connection that cannot create the Batch refuses before the chunk
        # is recorded as maybe sent, so it stays unsent.
        self.provider.check_submit()
        # Checking the game takes a while on a big one, so it runs outside
        # the window's lock, which other runs wait on; a run whose game
        # changed waits for no room it would not use.
        if changed := self.changed():
            self.halt(changed)
            return False
        with self.room(chunk) as available:
            if available:
                return self.send(chunk)
        chunk["state"] = "queued"
        self.save("waiting", "Waiting for available Batch token capacity.")
        return False

    def send(self, chunk):
        """Submits the chunk the window holds room for, and whether the pass
        goes on."""
        # Durable intent comes before the call, including each exact
        # correlation ID, and before the window's room is released.
        chunk["state"] = "submitting"
        for item in chunk["items"]:
            self.job["states"][item["request"]] = {
                "state": "queued",
                "message": "Submitting provider job.",
            }
        self.save("running", "Submitting a provider batch.")
        try:
            value = self.provider.submit(
                [
                    {
                        "custom_id": item["custom_id"],
                        "params": self.requests[item["request"]]["params"],
                    }
                    for item in chunk["items"]
                ]
            )
        except Exception as exc:  # noqa: BLE001
            # A create the provider refused outright left no Batch; any other
            # error may follow a created one.
            code, outcome = answered(exc)
            certain = outcome == "refused"
            for item in chunk["items"]:
                self.job["states"][item["request"]] = {
                    "state": "failed" if certain else "uncertain",
                    "message": "Provider rejected submission (HTTP " + str(code) + ")."
                    if certain
                    else "Submission outcome is uncertain; inspect the provider job list.",
                }
            if certain:
                chunk["state"] = "rejected"
                self.halt("Review the rejected submission.")
            else:
                self.unresolved(
                    chunk, "The provider submission must be reconciled before retrying."
                )
            return False
        chunk.update(id=value["id"], state="submitted")
        self.save()
        return True

    def collect(self, chunk, cancel):
        """The ended provider job's responses and usage, or None when this
        pass ends with the job still processing, failed or unmatched."""
        status = self.provider.status(chunk["id"])
        chunk.update(api_status=status["api_status"], counts=status["counts"])
        if not status["ended"]:
            message = (
                "Provider batch is still processing."
                if not cancel
                else "Cancellation requested. Waiting for the provider's final status and any completed results."
            )
            if self.several:
                # A large record is saved once a pass, at its end (batch).
                self.job["message"] = message
            else:
                self.save("waiting", message)
            return None
        if status["terminal_failure"]:
            mapping = {item["custom_id"]: item["request"] for item in chunk["items"]}
            responses, errors, usage = self.provider.collect_terminal(
                chunk["id"], mapping
            )
            matched = set(responses) | {
                mapping[identity] for identity in errors if identity in mapping
            }
            if chunk.get("attached") and matched != set(mapping.values()):
                chunk["state"] = "unmatched"
                for item in chunk["items"]:
                    if item["request"] not in matched:
                        self.job["states"][item["request"]] = {
                            "state": "uncertain",
                            "message": "The attached terminal job did not verify this request ID.",
                        }
                for identity, response in responses.items():
                    self.accept(identity, response)
                self.unresolved(
                    chunk,
                    "Verify the attached provider job before preparing any retry.",
                )
                return None
            for identity, response in responses.items():
                self.accept(identity, response)
            for item in chunk["items"]:
                if self.job["states"][item["request"]]["state"] != "accepted":
                    self.job["states"][item["request"]] = {
                        "state": "failed",
                        "message": "Provider job ended with "
                        + status["api_status"]
                        + ".",
                    }
            chunk.update(state="complete", usage=usage)
            if not cancel:
                self.halt(
                    "The provider batch failed. Review remaining work before paying for a retry."
                )
            return None
        mapping = {item["custom_id"]: item["request"] for item in chunk["items"]}
        responses, errors, usage = self.provider.collect(chunk["id"], mapping)
        known_errors = {mapping[identity] for identity in errors if identity in mapping}
        unmatched = set(mapping.values()) - set(responses) - known_errors
        if unmatched:
            for identity in unmatched:
                if self.job["states"][identity]["state"] != "accepted":
                    self.job["states"][identity] = {
                        "state": "uncertain",
                        "message": "The provider results did not identify this request. Reconcile the job; do not resubmit it.",
                    }
            for identity, response in responses.items():
                if identity in mapping.values():
                    self.accept(identity, response)
            chunk["state"] = "unmatched"
            self.unresolved(chunk, UNMATCHED)
            return None
        # The provider's message for each errored request, by its ID.
        refused = self.refused_effort(
            errors.values() if isinstance(errors, dict) else ()
        )
        if refused:
            # Every request of the run carries the same effort, so the run
            # says so once and sends nothing more.
            for identity, response in responses.items():
                self.accept(identity, response)
            for identity in known_errors:
                if self.job["states"][identity]["state"] != "accepted":
                    self.job["states"][identity] = {
                        "state": "failed",
                        "message": refused,
                    }
            chunk.update(state="complete", usage=usage)
            if not cancel:
                withdraw(self.job, refused, self.sender)
                self.halt(refused)
            return None
        return responses, usage

    def finish(self):
        states = {row["state"] for row in self.job["states"].values()}
        if states <= {"accepted"}:
            self.save("complete", finished_message(self.job))
        elif "uncertain" in states:
            self.save("uncertain", unsaved_message(self.job))
        else:
            self.save(
                "failed",
                unsaved_message(self.job, self.store.cancel_requested(self.job["id"])),
            )

    def step(self, recover=True):
        """One pass of the run. Recovery rebuilds acceptance from the saved
        responses and results after an interruption; a worker that saved
        every change its earlier passes made can skip it."""
        self.first = recover
        if recover:
            self.recover()
        uncertain = {
            identity
            for identity, row in self.job["states"].items()
            if row["state"] == "uncertain"
        }
        # With several chunks in flight a Batch pass collects the chunks sent
        # beside unconfirmed ones, and sends nothing more (unconfirmed).
        if uncertain and not (
            self.several
            and self.plan["configuration"]["mode"] == "batch"
            and uncertain
            <= {
                item["request"]
                for chunk in self.job["batches"]
                if unconfirmed(chunk)
                for item in chunk["items"]
            }
        ):
            self.finish()
            return
        if self.plan["configuration"]["mode"] == "batch":
            self.batch()
        else:
            self.live()
