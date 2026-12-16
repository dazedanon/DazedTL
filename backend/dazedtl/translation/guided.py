"""User-driven RPG Maker workflow over preserved engines and shared project services."""

import re
from copy import deepcopy
from functools import partial
from pathlib import Path

from util.guidance_documents import defined, save_summary

from dazedtl.freshness import Digests
from dazedtl.settings.execution import batch_reasons, runnable_mode
from dazedtl.storage import write_json

from . import (
    checkpoint_records,
    comment_text,
    context_setup,
    hand_edits,
    preparation,
    reference_folders,
    speaker_setup,
)
from .event_text import EventText
from .files import project_path, read_json
from .full_estimate import FullEstimate
from .guided_actions import GuidedActions
from .guided_context import GuidedContext
from .guided_inputs import GuidedInputs
from .guided_inspection import RunInspection
from .guided_release import GuidedRelease
from .guided_runs import GuidedRuns
from .operations import checkout_issue, lifecycle
from .text_fit import TextFit

STEPS = {"setup", "context", "translate", "check", "release"}
PHASES = {"database", "dialogue", "variables", "advanced", "speakers"}
# Stages that earlier versions saved, and the stage that holds their work now.
LEGACY_STEPS = {
    "prepare": "setup",
    "advanced": "translate",
    "plugins": "translate",
    "images": "translate",
    "apply": "check",
    "layout": "check",
    "review": "release",
}
# Tasks that earlier versions saved inside a stage that no longer has them.
LEGACY_TASKS = {
    "backup": "setup",
    "extract": "setup",
    "format": "setup",
    "baseline": "setup",
    "image-text": "images",
    "image-manager": "images",
    "playtest": "qa",
    "tools": "qa",
    # Check's Pending changes and Line width check tasks were removed; their
    # stage opens on Text QA.
    "apply": "qa",
    "fitting": "qa",
}


def retained_position(value):
    """Opens positions saved by earlier stage layouts on the task that holds
    their work now, without rewriting the saved file."""
    value = dict(value)
    if "task" in value:
        value["task"] = LEGACY_TASKS.get(value["task"], value["task"])
    if "step" in value:
        value["step"] = LEGACY_STEPS.get(value["step"], value["step"])
    if value.get("task") in {"plugins", "images"}:
        value["step"] = "translate"
    elif value.get("task") == "qa":
        value["step"] = "check"
    saved = value.get("positions")
    positions = {}
    for old, task in saved.items() if isinstance(saved, dict) else ():
        current = LEGACY_STEPS.get(old, old)
        task = LEGACY_TASKS.get(task, task)
        # A stage's own saved task wins over one moved in from a retired stage.
        if current in STEPS and (old == current or current not in positions):
            positions[current] = task
    value["positions"] = positions
    return value


class Guided:
    def __init__(self, backend, projects, settings, translation):
        self.backend, self.projects, self.settings = backend, projects, settings
        self.translation = translation
        # Its launch check stands for the files Release puts in the patch.
        translation.guided_patch = lambda project_id, source: self.release_paths(
            project_id, source, "release_patch"
        )
        self.confirmations = {}
        self.batch_confirmations = {}
        self.observed_files = Digests()
        # Whether a game file lacks choice conditions, by its hash.
        self.unconditioned = Digests()
        self.layout_failures = {}
        from dazedtl.compatibility.observations import RunObservations

        self.observations = RunObservations()
        self.runs = GuidedRuns(self)
        self.event_text = EventText(self)
        self.text_fit = TextFit(self)
        self.full_estimate = FullEstimate(self)
        from .compare import Compare

        self.compare = Compare(self)
        from .batch_monitor import BatchMonitor

        self.batch_monitor = BatchMonitor(self)
        # Collaborators own their operations; Guided keeps them reachable by name
        # for API routes, the project helper and each other.
        self.actions = GuidedActions(self)
        self.pending_run = self.actions.pending_run
        self.submission_overlap = self.actions.submission_overlap
        self.saved_output = self.actions.saved_output
        self.preview = self.actions.preview
        self.execute = self.actions.execute
        self.inspection = RunInspection(self)
        # Collection reads a run's folder as its view does: a poll reads an
        # ended run's again only in turn.
        backend.workflows.run_reads = self.inspection.reading
        self.run_view = self.inspection.run_view
        self.discard_preparation = self.inspection.discard_preparation
        self.settle_empty_estimate = self.inspection.settle_empty_estimate
        self.payload = self.inspection.payload
        self.name_results = self.inspection.name_results
        self.provider_details = self.inspection.provider_details
        self.batch_cancel_preview = self.inspection.batch_cancel_preview
        self.batch_cancel = self.inspection.batch_cancel
        self.batch_collect = self.inspection.batch_collect
        self.inspect = self.inspection.inspect
        self.diagnostics = self.inspection.diagnostics
        self.release = GuidedRelease(self)
        self.form = self.release.form
        self.form_value = self.release.form_value
        self.release_defaults = self.release.release_defaults
        self.release_destination = self.release.release_destination
        self.validate_release_form = self.release.validate_release_form
        self.saved_form = self.release.saved_form
        self.release_artifacts = self.release.release_artifacts
        self.release_paths = self.release.release_paths
        self.release_known = self.release.release_known
        self.release_ready = self.release.release_ready
        self.patch_manifest = self.release.patch_manifest
        self.ace_packing = self.release.ace_packing
        self.context = GuidedContext(self)
        self.skill = self.context.skill
        self.event_text_request = self.context.event_text_request
        self.event_text_apply = self.context.event_text_apply
        self.event_text_view = self.context.event_text_view
        self.event_text_picker = self.context.event_text_picker
        self.comparisons_review = self.context.comparisons_review
        self.assistant_context = self.context.assistant_context
        self.reference_add = self.context.reference_add
        self.reference_remove = self.context.reference_remove
        self.context_status = self.context.context_status
        self.context_review = self.context.context_review
        self.speaker_findings = self.context.speaker_findings
        self.apply_speakers = self.context.apply_speakers
        self.speaker_configuration = self.context.speaker_configuration
        self.speakers = self.context.speakers

    def observed_digest(self, path):
        files = self.observations.files()
        if files is not None:
            return files.digest(path)
        path = Path(path)
        if path.is_symlink():
            raise ValueError("Observed artifacts cannot be symbolic links.")
        return self.observed_files.file(path, path.stat())

    def observed_digests(self, root, names):
        """observed_digest(observed_path(root, name)) for each name, from one
        listing of root during a poll."""
        files = self.observations.files()
        if files is not None:
            return files.digests_in(root, names)
        return {name: self.observed_digest(project_path(root, name)) for name in names}

    def observed_path(self, root, relative):
        """project_path, answered from one listing per folder during a poll."""
        files = self.observations.files()
        if files is not None:
            return files.project_path(root, relative)
        return project_path(root, relative)

    def idle(self, *, isolated_workers=False):
        # Apply and reload can coexist with frozen translation workers. Tool
        # operations still serialize writes to the game and working copies.
        busy = (
            self.backend.operations.running()
            if isolated_workers
            else self.backend.running()
        )
        if busy or self.translation.jobs.running():
            from dazedtl.compatibility.compare import running

            raise ValueError(
                running(self.backend.operations, self.projects)
                or "Finish or stop the current run before starting another action."
            )

    def record(self, project_id):
        """The project and its Guided work, which only opening Translation in
        Guided steps starts. An Assistant-led project that never did has none
        and nothing to initialize, so it is told whose command it ran, such as
        the helper's `context`."""
        project = self.projects.get(project_id)
        native = self.backend.workflows.projects.get(project.get("backend_id"))
        if not native or native["source"] != project["source"]:
            if project.get("method") == "len":
                raise ValueError(
                    "This reads Guided steps' work, which an Assistant-led project doesn't have; nothing needs initializing. The helper's state shows where this project's work stands."
                )
            raise ValueError("Open Translation to initialize this game's workspace.")
        if native["engine"] not in {"MVMZ", "ACE"}:
            raise ValueError(
                "Guided translation supports RPG Maker MV/MZ and VX Ace. WOLF support comes later."
            )
        return project, native

    def qa_focus(self, project_id):
        """The focus Text QA reviews in the project: its Check task's, or an
        Assistant-led project's Options choice, which is None when the
        review is off and only the mechanical checks run."""
        if self.projects.get(project_id).get("method") == "len":
            from .project import review_focus

            _record, project = self.translation.project(project_id)
            return review_focus(project.read()["options"])
        return self.saved_form(project_id)["text"]["focus"]

    def open(self, project_id):
        project = self.projects.get(project_id)
        if project.get("backend_id"):
            _, native = self.record(project_id)
            current = self.backend.describe(project["source"])
            if (
                current["source"] != project["source"]
                or current["engine"] != native["engine"]
            ):
                raise ValueError(
                    "The game location or engine changed. Open the correct game folder before continuing."
                )
            if any(native.get(key) != value for key, value in current.items()):
                updated = {**native, **current}
                self.backend.workflows.save(updated)
                self.backend.workflows.projects[native["id"]] = updated
            return
        self.idle()
        layout = self.backend.describe(project["source"])
        if layout["engine"] not in {"MVMZ", "ACE"}:
            raise ValueError(
                "Guided translation supports RPG Maker MV/MZ and VX Ace. Use Assistant-led for other engines."
            )
        self.settings.prepare_engine()
        pending = self.translation.drafts(project_id)["documents"]
        existing = set(self.backend.workflows.projects)
        native = self.backend.workflows.open(project["source"])["project"]
        if native["id"] not in existing:
            # Another game's optional text targets are not an audit of this game.
            # Retain existing project choices and all frozen runs when reopening.
            options = {**native["engine_options"], **EventText.unset()}
            options.update(
                {
                    key: False
                    for key in speaker_setup.KEYS
                    if type(options.get(key)) is bool
                }
            )
            native = self.backend.workflows.update(
                native["id"],
                native["revision"],
                {
                    "engine_options": options,
                    "selected": sorted(self.supported_files(native)),
                },
            )["project"]
        if pending:
            self.backend.workflows.draft(native["id"], {"documents": pending})
        # Persist registry ownership before publishing it in memory.
        data = deepcopy(self.projects.data)
        self.projects._get(data, project_id)["backend_id"] = native["id"]
        self.projects._commit(data)

    def ace_widths(self, project_id):
        """Earlier versions gave a VX Ace project MV/MZ's Line widths, which
        Ace's smaller windows cut off. A project still on exactly those,
        here and in the game's settings, takes Ace's, saved as widths set by
        hand are, and its applied text is fitted to them."""
        from util.game_settings import (
            DEFAULT_WRAP_WIDTHS,
            default_wrap_widths,
            load_game_wrap_widths,
        )

        _, native = self.record(project_id)
        if native["engine"] != "ACE" or native["widths"] != DEFAULT_WRAP_WIDTHS:
            return
        try:
            if load_game_wrap_widths(native["source"]) not in (
                None,
                DEFAULT_WRAP_WIDTHS,
            ):
                return
            result = self.backend.workflows.update(
                native["id"], native["revision"], {"widths": default_wrap_widths("ACE")}
            )
        except OSError, ValueError:
            # The game's settings can't be read or changed now, such as
            # during another save; the next look tries again.
            return
        self.text_fit.request(
            project_id, native, native["widths"], result["project"]["widths"]
        )

    def restored_widths(self, project_id):
        """A restore that changed the game's Line widths, such as going back
        past Save Line widths, leaves the widths the game uses now; the
        project takes them, as saved ones, so Line widths reads what the
        game's text was fitted to. The restore put that text back too, so
        nothing is fitted again."""
        _, native = self.record(project_id)
        folder = self.backend.workflows.folder(native["id"])
        widths = checkpoint_records.restored_widths(folder)
        if widths is None:
            return
        from util.game_settings import game_wrap_widths

        try:
            # Widths saved since the restore are the game's now.
            if widths != native["widths"] and widths == game_wrap_widths(
                native["source"]
            ):
                self.backend.workflows.update(
                    native["id"], native["revision"], {"widths": widths}
                )
        except OSError, ValueError:
            # The project can't be saved now, such as during another save;
            # the next look tries again.
            return
        checkpoint_records.took_widths(folder)

    def comment_text(self, project_id):
        """Comment text on, once, for a game whose plugins show players
        comment lines in Japanese (see :mod:`.comment_text`)."""
        _, native = self.record(project_id)
        try:
            comment_text.check(self.backend.workflows, native)
        except OSError, ValueError:
            # The project can't be saved now, such as during another save;
            # the next look tries again.
            return

    def path(self, project_id, name):
        self.projects.get(project_id)
        return (
            self.translation.workspace
            / "translation/projects"
            / project_id
            / ("guided-" + name + ".json")
        )

    def position(self, project_id, step, task=None, document=None):
        _, native = self.record(project_id)
        if step not in STEPS:
            raise ValueError("Choose a guided step.")
        if task is not None and (
            not isinstance(task, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,59}", task)
        ):
            raise ValueError("Choose a guided task.")
        documents = self.backend.workflows.read_documents(
            native["id"],
            self.backend.workflows.state(native["id"])
            .get("draft", {})
            .get("documents", {}),
        )
        if document is not None and (
            not isinstance(document, str) or document not in documents
        ):
            raise ValueError("Choose an existing guidance document.")
        position_path = self.path(project_id, "position")
        previous = (
            retained_position(read_json(position_path))
            if position_path.exists()
            else {}
        )
        document_path = self.path(project_id, "context-document")
        if document is not None or not document_path.exists():
            choice = document or context_setup.selected_document(
                document_path, previous, documents
            )
            write_json(document_path, {"name": choice})
        positions = {**previous.get("positions", {}), step: task}
        write_json(
            position_path,
            {**previous, "step": step, "task": task, "positions": positions},
        )
        return {"saved": True}

    def preferences(self, native):
        # Offline launches record "estimate"; new work starts on Batch, which
        # run_mode and the page read as Live while the connection can't run it.
        mode = native["mode"] if native["mode"] in {"batch", "translate"} else "batch"
        supported = self.supported_files(native)
        return {
            "revision": native["revision"],
            "values": {
                "selected": [name for name in native["selected"] if name in supported],
                "mode": mode,
                "engine_options": native["engine_options"],
                "widths": native["widths"],
                "phase1_comments": native["phase1_comments"],
            },
        }

    def run_mode(self, native):
        """The method Translate runs in: a saved Batch the connection cannot
        run is Live, which the page shows from the same rule."""
        return runnable_mode(
            self.settings, self.preferences(native)["values"]["mode"], "translate"
        )

    def translation_lines(self, project_id, pair, quotes):
        """The project's lines for its translation file (guided_lines), in
        the language pair *pair*, corner brackets written as quotes when
        *quotes*."""
        from .guided_lines import GuidedLines

        return GuidedLines(self, project_id, pair, quotes)

    def supported_files(self, native):
        return set(self.backend.phase_files(native, "database")) | set(
            self.backend.phase_files(native, "dialogue")
        )

    def changed_sources(self, native, files=None):
        """The files, every supported one by default, that the game changed
        since their working copies were made, such as by a game update."""
        files = self.supported_files(native) if files is None else files
        return self.inputs(native).status(sorted(files))["changed"]

    def inputs(self, native):
        return GuidedInputs(
            self.backend.workflows.folder(native["id"]),
            native["source"],
            native["data"],
            self.translation.engine.source_bindings,
            self.translation.engine.original_bytes,
            original_blobs=self.translation.engine.original_blobs,
            native_exports=native["engine"] == "ACE",
            observations=self.observations,
        )

    def owned_runs(self, native):
        return self.observations.once(
            ("owned", native["id"]), lambda: self._owned_runs(native)
        )

    def run_configuration(self, identity):
        return self.observations.configuration(self.backend, identity)

    def _owned_runs(self, native):
        owner = next(
            (
                item
                for item in self.projects.data["projects"]
                if item.get("backend_id") == native["id"]
            ),
            None,
        )
        recorded = list(self.runs.records(owner["id"])) if owner else []
        # Older runs may precede the registry. Their frozen workflow ownership is
        # authoritative, even after an estimate replaces the native pointer.
        historical = []
        for identity in getattr(getattr(self.backend, "manual", None), "jobs", {}):
            try:
                if (self.run_configuration(identity).get("workflow") or {}).get(
                    "id"
                ) == native["id"]:
                    historical.append(identity)
            except OSError, ValueError, KeyError:
                pass
        identities = list(
            dict.fromkeys(
                [
                    *reversed(recorded),
                    *reversed(historical),
                    native.get("manual_job"),
                    *reversed(native.get("collected", [])),
                    *reversed(native.get("kept_failed_runs", {})),
                    *self.inputs(native).record().get("retired_runs", []),
                ]
            )
        )
        # A resumed old job can own the native pointer or have a newer update
        # time. Neither makes it the latest attempt for this task.
        jobs = getattr(getattr(self.backend, "manual", None), "jobs", {})
        return sorted(
            (
                identity
                for identity in identities
                if not jobs.get(identity, {}).get("dazedtl_discard_preparation")
            ),
            key=lambda identity: jobs.get(identity, {}).get("created", ""),
            reverse=True,
        )

    def resyncing(self, native):
        return any(
            job.get("project_id") == native["id"]
            and job.get("action") == "refresh_sources"
            and job.get("status") in {"ready", "running", "waiting"}
            for job in self.backend.operations.jobs.values()
        )

    def applied_versions(self, native):
        """Each file's output hashes that went into the game.

        The latest Apply stays applied after Line widths, QA fixes or hand
        edits change the game file; only a later Apply or a restore replaces
        it. The outputs a run was built from count with it, so an earlier
        phase stays applied once a later phase's output goes in.
        """

        def read():
            receipt = (
                self.backend.workflows.folder(native["id"]) / "applied-outputs.json"
            )
            recorded = read_json(receipt).get("files", {}) if receipt.exists() else {}
            jobs = getattr(getattr(self.backend, "manual", None), "jobs", {})
            built_from = {}
            for identity in self.owned_runs(native):
                job = jobs.get(identity)
                if not job or job.get("mode") == "estimate":
                    continue
                try:
                    plan = self.run_configuration(identity)
                except OSError, ValueError, KeyError:
                    continue
                inputs = {
                    row["name"]: row["sha256"]
                    for row in plan.get("files", [])
                    if isinstance(row, dict)
                    and isinstance(row.get("name"), str)
                    and isinstance(row.get("sha256"), str)
                }
                for name, output in job.get("outputs", {}).items():
                    if inputs.get(name) not in {None, output}:
                        built_from.setdefault((name, output), set()).add(inputs[name])
            versions = {}
            # An applied copy that hand edits were written into counts with
            # the copy under them, such as a run's output.
            under = hand_edits.under(self.backend.workflows.folder(native["id"]))
            for name in {name for name, _ in built_from} | set(recorded):
                found = set(under(name, recorded[name])) if name in recorded else set()
                try:
                    found.add(
                        self.observed_digest(self.observed_path(native["data"], name))
                    )
                except OSError, ValueError:
                    pass
                pending = list(found)
                while pending:
                    for earlier in built_from.get((name, pending.pop()), ()):
                        if earlier not in found:
                            found.add(earlier)
                            pending.append(earlier)
                versions[name] = found
            return versions

        with self.observations.read():
            return self.observations.once(("applied", native["id"]), read)

    def fitted_outputs(self, native):
        """The outputs the latest Apply fitted to the Line widths on the way:
        each file's output hash and the hash of what went into the game."""

        def read():
            receipt = (
                self.backend.workflows.folder(native["id"]) / "applied-outputs.json"
            )
            record = read_json(receipt) if receipt.exists() else {}
            outputs = record.get("files", {})
            return {
                name: (outputs[name], value)
                for name, value in record.get("written", {}).items()
                if name in outputs
            }

        with self.observations.read():
            return self.observations.once(("fitted", native["id"]), read)

    def reads_data(self, native):
        """Whether the game reads its data files at all: a VX Ace game with an
        RGSS archive beside Game.exe reads only the archive, so none of its
        translated files are in the game."""
        return native["engine"] != "ACE" or self.observations.once(
            ("reads data", native["id"]),
            lambda: not self.backend.guided_ace_blocked(native["source"]),
        )

    def applied_outputs(self, native):
        """The translated files, which of them the game holds, and which of
        those were edited by hand since."""
        folder = self.backend.workflows.folder(native["id"])
        inputs = self.inputs(native)
        outputs = [
            row["name"]
            for row in native["files"]
            if inputs.saved("translated", row["name"])
        ]
        applied = []
        edited = []
        if not self.reads_data(native):
            return outputs, applied, edited
        versions = self.applied_versions(native)
        written = self.fitted_outputs(native)
        # A copy that hand edits were written into counts as the copy under
        # them too, such as a run's output applied again since.
        under = hand_edits.under(folder)
        for name in outputs:
            source = self.observed_path(
                native["source"],
                (Path(native["data"]) / name).relative_to(native["source"]).as_posix(),
            )
            output_hash = self.observed_digest(folder / "translated" / name)
            copies = under(name, output_hash)
            game_hash = self.observed_digest(source)
            # Apply may have fitted the output to the Line widths on the way.
            matches = game_hash == output_hash or (
                name in written
                and game_hash == written[name][1]
                and written[name][0] in copies
            )
            if matches or copies & set(versions.get(name, ())):
                applied.append(name)
                if not matches:
                    edited.append(name)
        return outputs, applied, edited

    def lacking_conditions(self, native, names):
        """The files of *names* whose game copy holds a choice without plugin
        conditions its source holds that its newest saved output lacks too,
        which an earlier translation file import left out (rpgmaker_blocks
        `lacking_conditions`): Apply puts them back, so they read as waiting
        for it, though DazedTL applied them. A choice whose output holds
        them was edited so in the game, and stays as it is."""
        folder = self.backend.workflows.folder(native["id"])

        def lacks(name):
            return bool(
                self._lacking(self.observed_path(native["data"], name))
                & self._lacking(folder / "translated" / name)
            )

        # A poll asks once per file, not once per saved run of it.
        return {
            name
            for name in names
            if self.observations.once(
                ("lacking conditions", native["id"], name), partial(lacks, name)
            )
        }

    def newest_output(self, native, name):
        """The hashes a file's newest saved output counts as: its working
        copy and the copies under that one's hand edits (hand_edits `under`),
        none while it has none."""

        def read():
            folder = self.backend.workflows.folder(native["id"])
            try:
                return hand_edits.under(folder)(
                    name, self.observed_digest(folder / "translated" / name)
                )
            except OSError, ValueError:
                return frozenset()

        return self.observations.once(("newest output", native["id"], name), read)

    def _lacking(self, path):
        """The places of the choices in the file at *path* that lack
        conditions, read once per version of it; a file that is gone lacks
        nothing Apply restores."""
        from util.rpgmaker_blocks import lacking_conditions

        try:
            digest = self.observed_digest(path)
            found = self.unconditioned.get(path, digest)
            if found is None:
                found = lacking_conditions(Path(path).read_bytes())
                self.unconditioned.put(path, digest, found)
        except OSError, ValueError:
            return frozenset()
        return found

    def output_runs(self, native, names):
        """The run, and its task (phase), that saved each file's newest
        translated copy, where a run's output is that copy. A run builds on
        the newest copy, so a later task's copy holds an earlier task's text
        too; a copy a later run saved unchanged stays the earlier run's."""
        folder = self.backend.workflows.folder(native["id"])
        jobs = getattr(getattr(self.backend, "manual", None), "jobs", {})
        # A copy that hand edits were written into is still its run's.
        under = hand_edits.under(folder)
        newest = {
            name: under(name, self.observed_digest(folder / "translated" / name))
            for name in names
        }
        found = {}
        for identity in reversed(self.owned_runs(native)):
            job = jobs.get(identity)
            if not job or job.get("mode") == "estimate":
                continue
            matched = [
                name
                for name, output in job.get("outputs", {}).items()
                if name in newest and name not in found and output in newest[name]
            ]
            if not matched:
                continue
            try:
                phase = (self.run_configuration(identity).get("workflow") or {}).get(
                    "phase"
                )
            except OSError, ValueError, KeyError:
                continue
            for name in matched:
                found[name] = {"run": identity, "task": phase}
        return found

    def readiness(self, project_id, native, value, source_status=None):
        outputs, applied, edited = self.applied_outputs(native)
        lacking = self.lacking_conditions(native, applied)
        applied = [name for name in applied if name not in lacking]
        state = lifecycle(self.translation.workspace, project_id)
        latest = self.text_fit.latest(native)
        return {
            **self.backend.guided_text_state(native, self.qa_focus(project_id)),
            "outputs": outputs,
            "applied": applied,
            "unapplied": sorted(
                set(outputs).intersection(native["selected"]) - set(applied)
            ),
            "runtime_edited": edited,
            "text_fit": {
                "pending": self.text_fit.pending(project_id),
                "waiting": self.text_fit.waiting(project_id),
                "job": latest["id"] if latest else None,
                **self.text_fit.misfits(native),
            },
            "delivery_available": bool(
                state.get("delivery") and Path(state["delivery"]["path"]).is_file()
            ),
        }

    def options_draft(self, project_id, value):
        _, native = self.record(project_id)
        if value is not None and (
            not isinstance(value, dict)
            or set(value) != {"revision", "values"}
            or type(value["revision"]) is not int
        ):
            raise ValueError("Invalid guided options draft.")
        if value is not None:
            self.validate_options(value["values"])
            value = context_setup.rebase_layout_draft(native, value)
            # A draft matching the saved options, such as after choosing the
            # method already in use, holds no edit to save, so it must not
            # hold up the next action.
            if value == self.preferences(native):
                value = None
        write_json(self.path(project_id, "draft"), value)
        return {"saved": True}

    @staticmethod
    def validate_options(values):
        import json

        if not isinstance(values, dict) or set(values) != {
            "selected",
            "mode",
            "engine_options",
            "widths",
            "phase1_comments",
        }:
            raise ValueError("Unknown guided setting.")
        if values["mode"] not in {"batch", "translate"}:
            raise ValueError("Guided translation supports Batch or Live API only.")
        if not isinstance(values["selected"], list) or any(
            not isinstance(name, str) for name in values["selected"]
        ):
            raise ValueError("Choose supported game files.")
        if len(set(values["selected"])) != len(values["selected"]):
            raise ValueError("Choose each game file once.")
        if (
            not isinstance(values["engine_options"], dict)
            or not isinstance(values["widths"], dict)
            or type(values["phase1_comments"]) is not bool
            or len(json.dumps(values)) > 200_000
        ):
            raise ValueError("Invalid guided options.")

    def save_options(self, project_id, revision, values):
        _, native = self.record(project_id)
        self.validate_options(values)
        if set(values["selected"]) - self.supported_files(native):
            raise ValueError(
                "Select files supported by this game's translation phases."
            )
        result = self.backend.workflows.update(native["id"], revision, values)
        self.text_fit.request(
            project_id, native, native["widths"], result["project"]["widths"]
        )
        self.options_draft(project_id, None)
        return self.preferences(result["project"])

    def checkout_waiting(self, project_id):
        """Why a write DazedTL starts by itself as it polls, such as a queued
        fit or reused names, waits on the game's Git checkout, or "". It
        waits rather than fails, since the game-write gateway would refuse
        it, and is read once per observation."""

        def read():
            translation = self.translation
            try:
                _, project = translation.project(project_id)
                status = translation.engine.git_status(
                    project.root, project.read()["options"]
                )
            except Exception:  # noqa: BLE001
                # Unread, the gateway checks again as it writes.
                return ""
            return checkout_issue(status) if status.get("configured") else ""

        return self.observations.once(("checkout", project_id), read)

    def start_queued(self, project_id):
        """Start queued work, such as a fit of new Line widths, before a
        snapshot reads what runs, so that snapshot already lists it."""
        if not self.text_fit.pending(project_id):
            return
        with self.observations.read():
            _, native = self.record(project_id)
            native = self.backend.workflows.state(native["id"])["project"]
            supported = self.supported_files(native)
            native["files"] = [r for r in native["files"] if r["name"] in supported]
            _, applied, _ = self.applied_outputs(native)
            self.text_fit.advance(project_id, native, applied)

    def state(self, project_id):
        self.start_queued(project_id)
        self.restored_widths(project_id)
        self.ace_widths(project_id)
        self.comment_text(project_id)
        with self.observations.read():
            return self._state(project_id)

    def _state(self, project_id):
        # Before anything reads the glossary this observation.
        self.runs.publish_names(project_id, self.record(project_id)[1])
        context = self.context_status(project_id)
        project, native = self.record(project_id)
        value = self.backend.workflows.state(native["id"])
        run_views = {}

        def run_view(identity, *, compact=False):
            key = (identity, compact)
            if key not in run_views:
                run_views[key] = self.run_view(identity, compact=compact)
            # Phase scope annotations must not leak into History or other phases.
            return dict(run_views[key])

        native = value["project"]
        supported = self.supported_files(native)
        native["files"] = [row for row in native["files"] if row["name"] in supported]
        native["selected"] = [name for name in native["selected"] if name in supported]
        database = set(self.backend.phase_files(native, "database"))
        for row in native["files"]:
            row["group"] = "database" if row["name"] in database else "dialogue"
        titles = self.backend.guided_titles(native)
        for row in native["files"]:
            if titles.get(row["name"]):
                row["title"] = titles[row["name"]]
        inputs = self.inputs(native)
        source_status = inputs.status(
            [row["name"] for row in native["files"]], self.observed_digest
        )
        source_status["retired"] = inputs.record().get("retired_runs", [])
        source_status["noRequests"] = inputs.no_requests()
        # Database files and Maps & events read each file's own lines; Maps
        # & events counts choice help while Comment text translates it. Many
        # files to read go to readers, so the look returns at once.
        counting = []
        source_status["lines"] = inputs.line_counts(
            {row["name"]: row["group"] for row in native["files"]},
            comment_text.markers(native["source"])
            if native["phase1_comments"]
            else frozenset(),
            counting,
            native["engine_options"],
        )
        if counting:
            source_status["counting"] = counting
        prepared = list(dict.fromkeys([*native["imported"], *source_status["ready"]]))
        if prepared != native["imported"]:
            native["imported"] = prepared
            self.backend.workflows.projects[native["id"]].update(imported=prepared)
            self.backend.workflows.save(self.backend.workflows.projects[native["id"]])
        position = self.path(project_id, "position")
        draft = self.path(project_id, "draft")
        saved_position = (
            retained_position(read_json(position)) if position.exists() else {}
        )
        documents = self.backend.workflows.read_documents(
            native["id"], value.get("draft", {}).get("documents", {})
        )
        paid = [
            self.backend.manual.jobs[identity]
            for identity in self.owned_runs(native)
            if identity in self.backend.manual.jobs
            and self.backend.manual.jobs[identity].get("mode") != "estimate"
        ]
        current_run = next(
            (
                job
                for job in paid
                if job["status"] in {"ready", "running", "waiting"}
                or (self.batch_monitor.view(job["id"]) or {}).get("state")
                in {"monitoring", "collecting"}
            ),
            None,
        )
        event_text = self.event_text.status(project_id, native)
        recovered = read_json(draft) if draft.exists() else None
        rebased = context_setup.rebase_layout_draft(native, recovered)
        if recovered != rebased:
            write_json(draft, rebased)
        unavailable, unread = batch_reasons(self.settings)
        return {
            **value,
            **self.runs.snapshot(project_id, native, source_status, run_view=run_view),
            "manual_job": run_view(current_run["id"]) if current_run else None,
            "step": saved_position.get("step", "setup"),
            "task": saved_position.get("task"),
            "positions": saved_position.get("positions", {})
            if isinstance(saved_position.get("positions", {}), dict)
            else {},
            "context_document": context_setup.selected_document(
                self.path(project_id, "context-document"), saved_position, documents
            ),
            "preferences": self.preferences(native),
            "options_draft": rebased,
            "form": self.saved_form(project_id),
            "preparation": self.preparation(native),
            "speaker_setup": self.speaker_findings(project_id, native),
            "speaker_scan": self.speakers(project_id),
            "context_setup": context,
            "reference_folders": reference_folders.describe(
                self.path(project_id, "reference-folders")
            ),
            "event_text": event_text,
            "full_estimate": self.full_estimate.status(project_id, native, event_text),
            "tools": self.backend.guided_tools(native),
            "artifacts": self.release_artifacts(
                project_id, value["jobs"], native["source"]
            ),
            "ace_packing": self.ace_packing(native),
            "documents": documents,
            "phase": project["phase"],
            "phase_files": [
                name
                for name in self.backend.phase_files(native, project["phase"])
                if name in native["selected"]
            ],
            "source_status": source_status,
            "readiness": self.readiness(project_id, native, value, source_status),
            "runs": [
                run_view(identity, compact=True)
                for identity in dict.fromkeys(
                    [*self.owned_runs(native), *native.get("kept_failed_runs", {})]
                )
                if identity in self.backend.manual.jobs
            ],
            "provider": {
                **self.settings.translation_defaults(),
                "batch_unavailable": unavailable,
                "batch_unread": unread,
                "credential_ready": self.settings.ready(),
                "connection": (self.settings.connection_summary() or {}).get(
                    "name", "No connection selected"
                ),
            },
        }

    def preparation(self, native):
        active = any(
            job.get("project_id") == native["id"]
            and job.get("action") in {"prepare_game", *preparation.LABELS}
            and job.get("status") in {"ready", "running", "waiting"}
            for job in self.backend.operations.jobs.values()
        )
        return preparation.state(
            native,
            self.backend.workflows.folder(native["id"]),
            active=active,
            observed=self.observations.files(),
        )

    def require_preparation(self, project_id, native):
        _, project = self.translation.project(project_id)
        options = project.read()["options"]
        if (
            not self.translation.engine.git_status(project.root, options)["configured"]
            and not self.preparation(native)["complete"]
        ):
            raise ValueError("Prepare the game files before saving its version.")

    def phase_select(self, project_id, phase):
        _project, _native = self.record(project_id)
        if phase not in PHASES:
            raise ValueError("Choose a supported RPG Maker phase.")
        data = deepcopy(self.projects.data)
        self.projects._get(data, project_id)["phase"] = phase
        self.projects._commit(data)
        return self.state(project_id)

    def clean(self, project_id, work=None):
        """Refuses `work` while a draft it reads is unsaved; by default the
        work that reads what translation requests carry."""
        self.translation.clean_drafts(project_id, *([work] if work else []))
        self.clean_options(project_id)

    def clean_options(self, project_id):
        path = self.path(project_id, "draft")
        if path.exists() and read_json(path) is not None:
            raise ValueError("Save or discard guided options before running an action.")

    def job(self, project_id):
        _, native = self.record(project_id)
        active = next(
            (
                identity
                for identity in self.owned_runs(native)
                if identity in self.backend.manual.jobs
                and self.backend.manual.jobs[identity].get("mode") != "estimate"
                and self.backend.manual.jobs[identity].get("status")
                in {"running", "waiting"}
            ),
            None,
        )
        identity = active or native.get("manual_job")
        if not identity or identity not in self.backend.manual.jobs:
            raise ValueError("There is no translation run for this project.")
        return self.backend.manual.jobs[identity]

    def answer(self, project_id, token, approved):
        from dazedtl.compatibility.preparations import temporary

        _, native = self.record(project_id)
        if type(approved) is not bool:
            raise ValueError("Choose whether to approve this submission.")
        job = next(
            (
                self.backend.manual.jobs[identity]
                for identity in self.owned_runs(native)
                if identity in self.backend.manual.jobs
                and (self.backend.manual.jobs[identity].get("approval") or {}).get(
                    "token"
                )
                == token
            ),
            None,
        )
        if not job:
            raise ValueError("This approval is no longer pending. Refresh the run.")
        if approved:
            if job.get("dazedtl_preapproval") and not job.get("dazedtl_approved"):
                record = self.runs.records(project_id).get(job["id"])
                if not record or self.runs.changed(
                    record,
                    self.runs.inputs(
                        project_id, native, record["phase"], record["mode"]
                    ),
                    reprice=False,
                ):
                    raise ValueError(
                        "The files or settings changed after preparation. Click Translate for a fresh estimate."
                    )
            if job.get("mode") == "batch":
                # Persist intent before signaling the native worker, closing the
                # gap between approval and its first provider manifest write.
                job["dazedtl_submission_intent"] = True
                self.backend.manual.save(job)
        result = self.backend.manual.answer(job["id"], token, approved)
        estimate = (
            (self.runs.records(project_id).get(job["id"]) or {}).get("estimate") or {}
        ).get("jobId")
        if (
            approved
            and estimate
            and temporary(self.backend.manual.jobs.get(estimate, {}))
        ):
            # The approved work replaces its estimate, which no Translate may
            # reopen now (see unchanged_estimate); removing it only tidies up.
            try:
                self.discard_preparation(project_id, estimate)
            except OSError, ValueError:
                pass
        return result

    def stop(self, project_id, run_id=None):
        _, native = self.record(project_id)
        if run_id is not None:
            if run_id not in self.owned_runs(native):
                raise ValueError("Choose a run owned by this project.")
            result = self.backend.manual.stop(run_id)
            if result.get("mode") == "estimate":
                records = self.runs.records(project_id)
                if run_id in records:
                    records[run_id]["preparation_mode"] = None
                    write_json(
                        self.path(project_id, "runs"), {"version": 1, "runs": records}
                    )
            return result
        operation = self.backend.operations.jobs.get(self.backend.operations.active)
        if operation and operation["project_id"] == native["id"]:
            return self.backend.operations.stop(operation["id"])
        return self.backend.manual.stop(self.job(project_id)["id"])

    def resume(self, project_id, run_id=None):
        self.idle()
        _, native = self.record(project_id)
        identity = run_id if run_id is not None else self.job(project_id)["id"]
        if not isinstance(identity, str) or identity not in self.owned_runs(native):
            raise ValueError("Choose a saved run belonging to this project.")
        from dazedtl.compatibility.preparations import temporary

        if temporary(self.backend.manual.jobs.get(identity, {})):
            raise ValueError(
                "Unapproved preparation cannot be resumed. Click Translate for a fresh estimate."
            )
        plan = self.backend.saved_run_configuration(identity)
        if (plan.get("workflow") or {}).get("id") != native["id"]:
            raise ValueError("This saved run belongs to another project.")
        batch = self.backend.manual.jobs.get(identity, {}).get("mode") == "batch"
        if batch:
            from dazedtl.compatibility.batch_continuation import (
                approved_binding,
                validate_submission_records,
            )

            root = self.backend.manual.folder(identity)
            approved_binding(root, self.backend.manual.jobs[identity], plan)
            validate_submission_records(root)

        # A newer approved run of its files may have translated the lines it
        # left, which a Resume of either mode would pay for again: a Live
        # run reuses only what its estimate found and what it saved itself.
        def start():
            self.settings.prepare_engine(resume=plan)
            if batch:
                return self.backend.manual.continue_batch(identity, explicit=True)
            return self.backend.manual.resume(identity)

        return self.batch_monitor.go_on(identity, plan, start)

    def output_folder(self, project_id):
        _, native = self.record(project_id)
        self.backend.workflows.state(native["id"])
        folder = project_path(
            self.backend.workflows.folder(native["id"]), "translated", exists=False
        )
        if not folder.is_dir():
            raise ValueError("No translated folder is available for this project.")
        return {"path": str(folder)}

    def export(self, project_id, run_id=None):
        """Retained for the legacy-run recovery helper, not the Guided UI."""
        self.idle()
        _, native = self.record(project_id)
        identity = run_id if run_id is not None else self.job(project_id)["id"]
        if not isinstance(identity, str) or identity not in self.owned_runs(native):
            raise ValueError("Choose a saved run belonging to this project.")
        if (self.backend.saved_run_configuration(identity).get("workflow") or {}).get(
            "id"
        ) != native["id"]:
            raise ValueError("This saved output belongs to another project.")
        return self.backend.manual.export(identity)

    def draft(self, project_id, documents):
        _, native = self.record(project_id)
        current = self.backend.workflows.state(native["id"]).get("draft", {})
        return self.backend.workflows.draft(
            native["id"], {**current, "documents": documents}
        )

    def save_guidance(self, native, changes, summary=None):
        """Saves a set of the game's guidance documents, which Git tracks, as
        one checkpoint named by what it saved, or by `summary`; returns the
        names it wrote."""
        from desktop.backend.guidance import written

        # Guidance is never the game's ace_json, so nothing packs.
        with self.backend.game_write(
            native["source"],
            native["id"],
            pack=False,
            paths=written(native["source"], changes),
            summary=summary or save_summary(changes),
            stage="Context",
        ):
            return self.backend.workflows.documents_save(native["id"], changes)

    def save_documents(self, project_id, documents):
        """Saves the guidance documents Save guidance sends, each at the
        revision its draft began from, skipping those whose file already
        holds their text, and creates every document Save creates even empty
        that has no file, which completes Guidance; the checkpoint is named
        by the documents whose text changed. Returns the documents and the
        names it wrote."""
        _, native = self.record(project_id)
        if not isinstance(documents, dict) or not all(
            isinstance(name, str)
            and isinstance(document, dict)
            and isinstance(document.get("text"), str)
            and isinstance(document.get("revision"), str)
            for name, document in documents.items()
        ):
            raise ValueError("Choose a guidance document.")
        from desktop.backend.guidance import holds

        draft = self.backend.workflows.state(native["id"]).get("draft", {})
        current = self.backend.workflows.read_documents(native["id"], documents)
        changes = {
            name: {"revision": document["revision"], "text": document["text"]}
            for name, document in documents.items()
            if name not in current or not holds(name, current[name], document["text"])
        }
        for name, document in current.items():
            if (
                name not in changes
                and document["state"] == "missing"
                and defined(name).created == "always"
            ):
                changes[name] = {"revision": document["revision"], "text": ""}
        edited = [
            name
            for name in changes
            if not holds(name, current.get(name, {}), changes[name]["text"])
        ]
        saved = (
            self.save_guidance(native, changes, save_summary(edited or changes))
            if changes
            else []
        )
        for name in documents:
            draft.get("documents", {}).pop(name, None)
        self.backend.workflows.draft(native["id"], draft)
        return {
            "documents": self.backend.workflows.read_documents(
                native["id"], draft.get("documents", {})
            ),
            "saved": saved,
        }
