"""Collect saved Batches and their frozen, bounded clarification allowance."""

import threading
from contextlib import contextmanager, suppress
from copy import deepcopy
from datetime import UTC, datetime

from dazedtl.compatibility import batch_control
from dazedtl.compatibility.batch_continuation import BatchContinuationError
from dazedtl.compatibility.openrouter_batch import ResultsUnavailable
from dazedtl.compatibility.preparations import sent_nothing, temporary
from dazedtl.compatibility.process_view import saved

# Worker states after which this monitor finishes a run's saved Batches.
ENDED = {"stopped", "interrupted", "failed", "canceled"}
# Why a saved run may not go on (BatchMonitor.go_on).
OWNED = "A newer approved run owns these files. Continue that run instead."
SET_ASIDE = (
    "An older run of these files went on in its place. "
    "Click Translate for a fresh estimate."
)
CHANGED = (
    "Your translations of its files changed after this run stopped, so it "
    "sends nothing more. Click Translate for a fresh estimate."
)


class Owned(ValueError):
    """Another run keeps a saved run from going on (BatchMonitor.go_on)."""


class BatchMonitor:
    def __init__(self, guided):
        self.guided = guided
        self.backend = guided.backend
        self.stopping = threading.Event()
        self.worker = None
        self.busy = set()
        self.consumed = set()
        self.settled = set()
        self.views = {}

    def start(self):
        if self.backend.allow_providers and self.worker is None:
            self.worker = threading.Thread(
                target=self._run, name="saved-batch-monitor", daemon=True
            )
            self.worker.start()

    def close(self):
        # An in-flight read may finish later, but cannot commit or launch work.
        with self.backend.lock:
            self.stopping.set()
        if self.worker:
            self.worker.join(timeout=1)

    def _run(self):
        while not self.stopping.is_set():
            self.tick()
            self.stopping.wait(30)

    def tick(self):
        with self.backend.lock:
            identities = list(self.backend.manual.jobs)
        for identity in identities:
            if self.stopping.is_set():
                return
            try:
                self.check(identity)
            except BatchContinuationError as error:
                with self.backend.lock:
                    self.views[identity] = {"state": "blocked", "message": str(error)}
            except ResultsUnavailable as error:
                with self.backend.lock:
                    self.views[identity] = {"state": "blocked", "message": str(error)}
                    job = self.backend.manual.jobs.get(identity)
                    if job and not self.backend.manual.controller(identity).running():
                        job["dazedtl_batch_results_error"] = str(error)
                        self.backend.manual.save(job)
            except Exception:  # noqa: BLE001
                # Provider errors can contain credentials; keep background
                # feedback fixed and retain the last successful observation.
                with self.backend.lock:
                    self.views[identity] = {
                        **self.views.get(identity, {}),
                        "state": "error",
                        "message": "Could not check or collect this Batch. Check its saved connection in Settings; the app will retry automatically.",
                    }
            finally:
                with self.backend.lock:
                    self.busy.discard(identity)

    def _owned(self, identity):
        plan = self.backend.saved_run_configuration(identity)
        native_id = (plan.get("workflow") or {}).get("id")
        native = self.backend.workflows.projects.get(native_id)
        owner = next(
            (
                project
                for project in self.guided.projects.data["projects"]
                if project.get("backend_id") == native_id
            ),
            None,
        )
        if (
            not native
            or not owner
            or owner["source"] != native["source"]
            or plan.get("batch_link")
        ):
            raise ValueError("The original Batch owner is unavailable.")
        return plan

    def go_on(self, identity, plan, start):
        """Starts the saved run with *start* and returns what it returns, or
        raises Owned when another run keeps it from going on.

        A newer approved run of its files and phase owns them while it may
        still send them. One that failed or was canceled having sent nothing
        gives way, and once *start* succeeds it is canceled for good, so
        only one of them ever goes on and no line is paid for twice. The
        check, the start and the cancel share the lock, so no other run
        takes the files between them."""
        manual = self.backend.manual
        with self.backend.lock:
            if manual.jobs[identity].get("dazedtl_set_aside"):
                raise Owned(manual.jobs[identity].get("message") or SET_ASIDE)
            released = []
            for other_id, other in self._newer(identity, plan):
                ended_unsent = other.get("status") in {
                    "failed",
                    "canceled",
                } and sent_nothing(other, manual.folder(other_id))
                if not ended_unsent:
                    raise Owned(OWNED)
                released.append(other)
            started = start()
            for other in released:
                other.update(
                    status="canceled",
                    message=SET_ASIDE,
                    dazedtl_set_aside=identity,
                )
                manual.save(other)
            return started

    def retire(self, native, names):
        """Sets aside each Live run of the project that holds one of the
        files *names* and stopped before finishing, once their translations
        changed outside a run, such as by an imported file: its Resume would
        pay for their lines again and write its output over them. What it
        saved stays collected, as `jobs` retires an Assistant-led run."""
        manual = self.backend.manual
        with self.backend.lock:
            for identity in self.guided.owned_runs(native):
                job = manual.jobs.get(identity)
                if (
                    not job
                    or temporary(job)
                    or job.get("mode") != "translate"
                    or job.get("status") not in {"failed", "stopped", "interrupted"}
                    or job.get("dazedtl_set_aside")
                    or not set(names) & set(job.get("files", []))
                ):
                    continue
                job.update(
                    status="canceled", message=CHANGED, dazedtl_set_aside="changed"
                )
                manual.save(job)

    def _newer(self, identity, plan):
        """Each newer approved run of the run's files and phase, by id."""
        job = self.backend.manual.jobs[identity]
        workflow = plan.get("workflow") or {}
        for other_id, other in self.backend.manual.jobs.items():
            if (
                other_id == identity
                or other.get("created", "") <= job.get("created", "")
                or not other.get("dazedtl_approved")
                or other.get("mode") not in {"batch", "translate"}
                or not set(other.get("files", [])) & set(job.get("files", []))
            ):
                continue
            other_workflow = (
                self.backend.saved_run_configuration(other_id).get("workflow") or {}
            )
            # Phases translate different text of the same files, such as a
            # map's dialogue and its variables; a plan saved without its
            # phase may hold any.
            phases = {other_workflow.get("phase"), workflow.get("phase")}
            if other_workflow.get("id") == workflow.get("id") and (
                len(phases) == 1 or None in phases
            ):
                yield other_id, other

    @contextmanager
    def _commit(self, identity, expected):
        with self.backend.context():
            job = self.backend.manual.jobs[identity]
            if (
                self.stopping.is_set()
                or job["status"] not in ENDED
                or self.backend.manual.controller(identity).running()
                or self._owned(identity) != expected
            ):
                raise ValueError("The Batch owner or worker changed during collection.")
            yield

    def _checks(self, identity, job):
        """Whether this monitor checks a run: a saved Batch whose worker ended."""
        return (
            self.backend.allow_providers
            and not self.stopping.is_set()
            and job.get("mode") == "batch"
            and not temporary(job)
            and job["status"] in ENDED
            and not self.backend.manual.controller(identity).running()
        )

    def watches(self, identity):
        """Whether this monitor may still write into a run's folder: it
        saves the provider's answers and results there without changing the
        run's record."""
        job = self.backend.manual.jobs.get(identity)
        return bool(
            job and identity not in self.settled and self._checks(identity, job)
        )

    def view(self, identity):
        """This monitor's latest view of a run. A worker that ended after every
        provider Batch ended, with every request submitted, leaves the results
        to the next check, which collects them; until then the run reads as
        collecting rather than failed."""
        if identity in self.views:
            return self.views[identity]
        job = self.backend.manual.jobs.get(identity)
        if (
            not job
            or identity in self.settled
            or identity in self.consumed
            or job.get("dazedtl_batch_results_error")
            or not self._checks(identity, job)
        ):
            return None
        try:
            root = self.backend.manual.folder(identity)
            history = saved(root, "batch_history.json").get("batches", [])
            # The saved receipts are read first: they rule out older runs
            # without reading their plans.
            collectable = (
                bool(history)
                and all(
                    batch.get("api_status") in batch_control.TERMINAL
                    for batch in history
                )
                and saved(root, "batch_state.json").get("status")
                in {"submitted", "partially_submitted"}
                and not batch_control.unsent_requests(root)
                and not batch_control.no_successful_results(root)
                and bool(self._owned(identity))
            )
        except OSError, ValueError:
            return None
        # The run's waiting line reads its finished Batch rows.
        return {"state": "collecting", "message": ""} if collectable else None

    def check(self, identity):
        with self.backend.context():
            job = self.backend.manual.jobs[identity]
            if not self._checks(identity, job):
                self.views.pop(identity, None)
                return
            root = self.backend.manual.folder(identity)
            history = saved(root, "batch_history.json").get("batches", [])
            if not history and not job.get("dazedtl_batch_approval"):
                return
            if identity in self.settled:
                self.views.pop(identity, None)
                return
            plan = self._owned(identity)
            if job.get("dazedtl_batch_results_error"):
                self.views[identity] = {
                    "state": "blocked",
                    "message": job["dazedtl_batch_results_error"],
                }
                return
            # The approval covers the entire frozen queue. A local app close
            # does not revoke it or turn the first provider chunk into the run.
            remaining = batch_control.unsent_requests(root)
            restartable = job["status"] in {"stopped", "interrupted"} or job.get(
                "dazedtl_consume_only"
            )
            if (
                remaining
                and restartable
                and job.get("dazedtl_approved")
                and not job.get("dazedtl_batch_stopped")
                and not job.get("dazedtl_batch_cancellations")
                and job["status"] != "canceled"
            ):

                def start():
                    self.guided.settings.prepare_engine(resume=plan)
                    self.backend.manual.continue_batch(identity)

                with suppress(Owned):
                    self.go_on(identity, plan, start)
                    self.consumed.discard(identity)
                    self.views.pop(identity, None)
                    return
            if not history:
                return
            if batch_control.no_successful_results(root):
                self._finish_empty(identity)
                return
            if identity in self.consumed and not batch_control.unsent_requests(root):
                self.views[identity] = {
                    "state": "save_error",
                    "message": "Saving the collected responses did not finish. Review the run error, then retry saving results.",
                }
                return
            state = saved(root, "batch_state.json").get("status")
            if state not in {"submitted", "partially_submitted", "fetched"}:
                self.views[identity] = {
                    "state": "blocked",
                    "message": "The saved Batch state is incomplete. View requests to inspect its retained submission receipts.",
                }
                return
            batches = [
                deepcopy(batch_control.receipt(root, batch["id"])) for batch in history
            ]
            connections = {
                batch["id"]: self.guided.settings.batch_connection(batch, plan)
                for batch in batches
            }
            self.busy.add(identity)
            # Rechecking a recovery record is not provider or local work.
            # Keep its last outcome visible until there is new evidence.
        resolve = lambda batch: connections[batch["id"]]
        if state != "fetched":
            observed = []
            for batch in batches:
                with batch_control.connection(
                    batch, resolve, receipt_root=root
                ) as provider:
                    current = provider.status(batch["id"])
                observed.append(
                    {
                        "id": batch["id"],
                        "status": current["api_status"],
                        "counts": current.get("counts") or {},
                    }
                )
            pending = any(
                row["status"] not in batch_control.TERMINAL for row in observed
            )
            with self._commit(identity, plan):
                self.views[identity] = {
                    "state": "monitoring" if pending else "collecting",
                    "message": "",
                    "batches": observed,
                    "checkedAt": datetime.now(UTC).isoformat(),
                }
            if pending:
                return
            batch_control.collect(
                root, resolve, commit=lambda: self._commit(identity, plan)
            )
        if (plan.get("dazedtl_request_policy") or {}).get("refusalRetry"):
            from dazedtl.compatibility.batch_refusals import advance_guided

            outcome = advance_guided(
                root,
                plan,
                resolve,
                commit=lambda: self._commit(identity, plan),
                allow_submit=job.get("status") != "canceled"
                and not job.get("dazedtl_batch_cancellations")
                and not job.get("dazedtl_batch_stopped"),
            )
            if not outcome["ready"]:
                with self._commit(identity, plan):
                    self.views[identity] = {
                        "state": "blocked"
                        if outcome.get("uncertain")
                        else "monitoring",
                        "phase": "poll_capacity"
                        if outcome.get("waiting_capacity")
                        else "poll_status",
                        "message": "Reconcile the clarification Batch submission."
                        if outcome.get("uncertain")
                        else "Waiting for available Batch token capacity."
                        if outcome.get("waiting_capacity")
                        else "Waiting for the Batch clarification of refused requests.",
                        "batches": [
                            {
                                "id": batch["id"],
                                "status": batch.get("api_status", "validating"),
                                "counts": batch.get("counts", {}),
                            }
                            for batch in outcome["batches"]
                            if batch["id"]
                        ],
                    }
                return
        with self._commit(identity, plan):
            if batch_control.no_successful_results(root):
                self._finish_empty(identity)
                return
            remaining = len(batch_control.unsent_requests(root))
            if remaining:
                self.views[identity] = {
                    "state": "blocked",
                    "message": f"{remaining:,} requests were not submitted. Collected responses are retained; "
                    "this stopped or superseded run will not submit more work automatically.",
                }
                return
            self.guided.settings.prepare_engine(resume=plan)
            # Only fetched responses can reach the local consume worker.
            # In particular a partially submitted queue is never resumed.
            self.backend.manual.consume_batch(identity)
            self.consumed.add(identity)
            self.views.pop(identity, None)

    def _finish_empty(self, identity):
        """Ends a run whose provider answered none of its Batch requests with
        the one message (process_view empty_batch), unless its worker already
        ended it, so with that message or, when it could not read its records,
        its own: a run ends once."""
        from dazedtl.compatibility.process_view import (
            NO_SUCCESSFUL_RESPONSES,
            empty_batch,
        )

        job = self.backend.manual.jobs[identity]
        if job["status"] != "failed":
            message = (
                empty_batch(self.backend.manual.folder(identity))
                or NO_SUCCESSFUL_RESPONSES
            )
            job.update(status="failed", phase="failed", approval=None, message=message)
            self.backend.manual.save(job)
            self.backend.manual.failed_run(identity)
        self.settled.add(identity)
        self.views.pop(identity, None)
