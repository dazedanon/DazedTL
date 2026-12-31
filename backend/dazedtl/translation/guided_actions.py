"""Previews and executes Guided actions behind one-use confirmations."""

from __future__ import annotations

import uuid
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dazedtl.actions import ACTIONS, GUIDED, spec
from dazedtl.compatibility.event_text import OTHER as ADVANCED_CODES
from dazedtl.settings import language_pair
from dazedtl.storage import write_json

from . import preparation
from .files import digest, evidence, project_path, read_json, verify_evidence
from .window_title import refresh as refresh_window_title

if TYPE_CHECKING:
    from .guided import Guided

MANIFEST = ".dazedtl/guided/runtime-manifest.json"


@dataclass
class PreviewContext:
    """The checked request every action family prepares its review from."""

    project_id: str
    action: str
    project: dict[str, Any]
    native: dict[str, Any]
    value: dict[str, Any]
    options: dict[str, Any]
    files: list[str] | None
    run_output: dict[str, Any] | None
    release_status: dict[str, Any] | None


@dataclass
class ActionPlan:
    """What a reviewed run or lifecycle operation will do once confirmed."""

    label: str
    paths: list[str]
    options: dict[str, Any]
    expected: dict[str, Any] | None = None
    manifest: dict[str, Any] | None = None
    run_inputs: dict[str, Any] | None = None
    quote: dict[str, Any] | None = None
    # The game's guard the run's inputs read, which the review freezes.
    guard: dict[str, Any] | None = None


class GuidedActions:
    def __init__(self, guided: Guided):
        self.guided = guided

    def require_ready(self, project_id, native, action, changed):
        """Translation readiness and unchanged sources for publishing actions."""
        if ACTIONS[action].ready:
            self.guided.translation.ready(project_id)
        if ACTIONS[action].family == "text" and self.guided.changed_sources(native):
            raise ValueError(changed)

    def require_current_sources(self, native, files):
        """Refuse an Apply of a file the game changed since its working copy.

        A game update records the new release's file as the original, so its
        translated copy still holds the old release's text; Apply would put
        that over the update until Reload from game brings the new text in.
        """
        changed = self.guided.changed_sources(native, files)
        if changed:
            named = ", ".join(changed[:3]) + (
                f" and {len(changed) - 3} more" if len(changed) > 3 else ""
            )
            raise ValueError(
                f"{named} changed in the game. Reload "
                f"{'it' if len(changed) == 1 else 'them'} from the game before applying."
            )

    def require_idle_files(self, native, files):
        """Refuse a run on files an unfinished run will still save results into.

        Starting copies each file's working translation into the new run's
        inputs, so a run that is still saving would lose its later results.
        A Batch saves only while it consumes provider results; submitting
        and waiting at the provider write nothing.
        """
        from dazedtl.compatibility.preparations import temporary

        busy = sorted(
            {
                name
                for identity in self.guided.owned_runs(native)
                if (job := self.guided.backend.manual.jobs.get(identity))
                and job.get("status") in {"running", "waiting"}
                and not temporary(job)
                and (job.get("mode") != "batch" or job.get("phase") == "consume")
                for name in job.get("files", [])
            }
            & set(files)
        )
        if busy:
            raise ValueError(
                f"{', '.join(busy)} {'is' if len(busy) == 1 else 'are'} still "
                "translating. Wait for that run to finish or stop it first."
            )

    @staticmethod
    def pending_run(value):
        job = value.get("manual_job")
        if job and job.get("status") in {"running", "waiting"}:
            raise ValueError(
                "Wait for the active worker before changing runtime files."
            )

    def submission_overlap(self, native, quote):
        """Advisory for a new cost review, never authority to deny a new run."""
        from dazedtl.compatibility.request_scope import overlap

        current = quote["jobId"]
        job = self.guided.run_view(current, compact=True)
        previous = [
            (
                self.guided.backend.manual.folder(identity),
                self.guided.run_view(identity, compact=True),
            )
            for identity in self.guided.owned_runs(native)
            if identity
            and identity != current
            and identity in self.guided.backend.manual.jobs
        ]
        return overlap(self.guided.backend.manual.folder(current), job, previous)

    def saved_output(self, native, run_id, files):
        """A complete Batch or Live run's retained output, for reapplying."""
        if (
            not isinstance(run_id, str)
            or run_id not in self.guided.owned_runs(native)
            or run_id not in self.guided.backend.manual.jobs
        ):
            raise ValueError("Choose a saved run belonging to this project.")
        plan = self.guided.backend.saved_run_configuration(run_id)
        if (plan.get("workflow") or {}).get("id") != native["id"]:
            raise ValueError("This saved run belongs to another project.")
        job = self.guided.run_view(run_id)
        if (
            job.get("mode") not in {"batch", "translate"}
            or job.get("status") != "complete"
            or job.get("temporary")
        ):
            raise ValueError(
                "Wait for this run to finish saving its results before reapplying it."
            )
        outputs = job.get("outputs", {})
        requested = sorted(outputs) if files is None else files
        if (
            not isinstance(requested, list)
            or not requested
            or any(not isinstance(name, str) for name in requested)
            or len(set(requested)) != len(requested)
            or set(requested)
            - (
                set(outputs)
                & set(job.get("files", []))
                & self.guided.supported_files(native)
            )
        ):
            raise ValueError("Choose retained output files from this run.")
        if set(requested) - set(job.get("availableOutputs", [])):
            raise ValueError(
                "Saved output is missing or changed. Its files cannot be reapplied."
            )
        return {
            "run_id": run_id,
            "folder": str(self.guided.backend.manual.folder(run_id)),
            "outputs": {name: outputs[name] for name in requested},
        }, list(requested)

    def preview(
        self, project_id, action, files=None, options: dict[str, Any] | None = None
    ):
        context = self.preview_context(project_id, action, files, options)
        if ACTIONS[action].family == "run":
            plan = self.plan_run(context)
        elif ACTIONS[action].family == "lifecycle":
            plan = self.plan_lifecycle(context)
        else:
            return self.preview_native(context)
        return self.confirm(context, plan)

    def preview_context(self, project_id, action, files, options):
        """Checks every action shares before its family prepares a review."""
        row = spec(action)
        if row.family not in GUIDED:
            raise ValueError("Choose a supported guided action.")
        if action != "start":
            self.guided.idle(isolated_workers=row.isolated)
        project, native = self.guided.record(project_id)
        self.guided.clean(project_id)
        options = {} if options is None else deepcopy(options)
        if not isinstance(options, dict):
            raise ValueError("Action options must be an object.")
        run_output = None
        if action == "export_selected" and options:
            if set(options) != {"run_id"}:
                raise ValueError("Choose a saved Batch to reapply.")
            run_output, files = self.saved_output(native, options["run_id"], files)
        if native["engine"] == "ACE" and row.writes_text:
            blocked = self.guided.backend.guided_ace_blocked(project["source"])
            if blocked:
                raise ValueError(blocked)
        self.guided.settings.prepare_engine()
        value = self.guided.backend.workflows.state(native["id"])
        self.require_ready(
            project_id,
            native,
            action,
            "Original sources changed. Review source changes before replacing runtime text.",
        )
        if action.startswith("ace_") and native["engine"] != "ACE":
            raise ValueError("Ace preparation applies to RPG Maker VX Ace games.")
        if action in {"prepare_game", "format_data"}:
            preparation.require_data(native)
        if action == "format_plugins" and native["engine"] == "ACE":
            raise ValueError("Ace does not use plugins.js.")
        if (row.tools or action == "playtest_status") and native["engine"] != "MVMZ":
            raise ValueError("TL Inspector and Forge support RPG Maker MV/MZ games.")
        if action in {"release", "release_patch"}:
            # Its title is the game's before the review reads it.
            refresh_window_title(
                native["source"],
                lambda **write: self.guided.backend.game_write(
                    native["source"], native["id"], **write
                ),
            )
            release_status = self.guided.release_ready(project_id, native, value)
        else:
            release_status = None
        if action == "git_setup":
            self.guided.require_preparation(project_id, native)
            if type(options.get("untranslated")) is not bool:
                raise ValueError(
                    "Choose whether this game is untranslated or already contains translations."
                )
        return PreviewContext(
            project_id,
            action,
            project,
            native,
            value,
            options,
            files,
            run_output,
            release_status,
        )

    def plan_run(self, context):
        """A translation, estimate or speaker run for the selected phase."""
        project_id, project = context.project_id, context.project
        native = context.native
        value, options = context.value, context.options
        if (
            set(options) - {"mode", "preparation_mode"}
            or options.get("mode") not in {"batch", "translate", "estimate", "speakers"}
            or "preparation_mode" in options
            and (
                options["mode"] != "estimate"
                or options["preparation_mode"] not in {"batch", "translate"}
            )
        ):
            raise ValueError(
                "Choose Batch, Live API, a cost estimate, or speaker collection."
            )
        mode = options["mode"]
        if options.get("preparation_mode") and options[
            "preparation_mode"
        ] != self.guided.run_mode(native):
            raise ValueError(
                "Save the intended translation mode before preparing its estimate."
            )
        phase = "speakers" if mode == "speakers" else project["phase"]
        if phase == "speakers" and mode != "speakers":
            raise ValueError("Choose a translation phase first.")
        if phase == "advanced":
            settings = native["engine_options"]
            if not any(settings.get(key) is True for key in ADVANCED_CODES):
                raise ValueError(
                    "Audit advanced text and enable only confirmed player-visible sources, or skip this phase."
                )
            if (
                settings.get("CODE122") is True
                and not settings.get("CODE122_VAR_RANGES", "").strip()
            ):
                raise ValueError(
                    "Enter the variable IDs confirmed by the audit before translating variables (122)."
                )
        paths = [
            name
            for name in self.guided.backend.phase_files(native, phase)
            if name in native["selected"]
        ]
        if not paths:
            raise ValueError("Select game files belonging to this phase first.")
        self.require_idle_files(native, paths)
        if self.guided.changed_sources(native):
            raise ValueError(
                "The original source changed. Review source changes and refresh the working copies before preparing a new run."
            )
        if value["project"].get("collection_error"):
            raise ValueError(value["project"]["collection_error"])
        options["phase"] = phase
        if phase == "variables":
            comparisons = self.guided.runs.comparisons(native)
            if not comparisons["matches"]:
                raise ValueError(
                    "Translate the relevant audited assignments first. No saved mappings match the selected comparisons. "
                    + comparisons["message"]
                )
            if comparisons["status"] != "ready":
                raise ValueError(
                    "Review every matched literal and its variable uses before updating comparisons."
                )
        if phase == "advanced":
            self.guided.event_text.require(project_id, native)
        run_inputs = None
        quote = None
        guard = None
        if mode != "speakers":
            target_mode = self.guided.run_mode(native) if mode == "estimate" else mode
            guard = self.guided.runs.guard(native)
            matched, run_inputs = self.guided.runs.quote(
                project_id, native, phase, target_mode, guard=guard
            )
            if mode != "estimate":
                if not matched["current"]:
                    raise ValueError(
                        "Calculate a current estimate for this phase, selection, and settings before reviewing translation."
                    )
                quote = {
                    "jobId": matched["job"]["id"],
                    "fingerprint": run_inputs["fingerprint"],
                    "value": matched["job"]["estimate"],
                    "model": matched["job"].get("model", ""),
                    "connection": (self.guided.settings.connection_summary() or {}).get(
                        "name", ""
                    ),
                }
                try:
                    quote["repeatSubmission"] = bool(
                        self.submission_overlap(native, quote)
                    )
                except OSError, ValueError, KeyError:
                    # Unreadable historical evidence cannot veto a separately
                    # approved run either; keep the repeat-charge notice.
                    quote["repeatSubmission"] = True
        label = {
            "batch": "Prepare Batch translation",
            "translate": "Start Live API translation",
            "estimate": "Estimate selected phase",
            "speakers": "Collect speaker names",
        }[mode]
        return ActionPlan(
            label, paths, options, run_inputs=run_inputs, quote=quote, guard=guard
        )

    def plan_lifecycle(self, context):
        """Version baselines, resync and release lifecycle operations."""
        project_id, action = context.project_id, context.action
        project = context.project
        native, files = context.native, context.files
        options: dict[str, Any] = context.options
        release_status = context.release_status
        paths, expected, manifest = [], None, None
        label = ACTIONS[action].label
        allowed = (
            {"version", "original", "untranslated"}
            if action == "git_setup"
            else {"output"}
            if action == "release_patch"
            else set()
        )
        if set(options) - allowed:
            raise ValueError("Unknown guided action option.")
        if action == "refresh_sources":
            if (
                not isinstance(files, list)
                or not files
                or any(not isinstance(name, str) for name in files)
                or len(set(files)) != len(files)
                or set(files) - self.guided.supported_files(native)
            ):
                raise ValueError("Select supported files to refresh.")
            paths = files
            options = {
                "sources": self.guided.inputs(native).sources(
                    paths, self.guided.inputs(native).record()["inputs"], fresh=True
                )
            }
        if action in {"git_setup", "release_patch"}:
            paths = self.guided.release_paths(project_id, project["source"], action)
            manifest = self.guided.patch_manifest(project_id, paths, action)
            expected = evidence(project["source"], [*paths, *manifest["inputs"]])
        if action == "release_patch":
            from .release import destination, git_identity, output_hash

            output = destination(
                project["source"],
                self.guided.translation.workspace,
                self.guided.backend.source,
                options.get("output"),
            )
            options = {
                "output": str(output),
                "output_hash": output_hash(output),
                "source_inputs_sha256": digest(self.guided.inputs(native).record()),
                "git": git_identity(release_status),
            }
        return ActionPlan(label, paths, options, expected=expected, manifest=manifest)

    def preview_native(self, context):
        """Engine workflow actions, reviewed by the engine's own plan and token."""
        project_id, action = context.project_id, context.action
        project = context.project
        native, value, files = context.native, context.value, context.files
        run_output = context.run_output
        options: dict[str, Any] = context.options
        paths = []
        if action == "prepare_game":
            # Set up starts: a game without its own languages keeps the pair
            # Settings name, before the review binds the game's settings.
            language_pair.record(self.guided.settings, project["source"])
        if action == "import":
            supported = self.guided.supported_files(native)
            if not isinstance(files, list) or any(
                not isinstance(name, str) or name not in supported for name in files
            ):
                raise ValueError(
                    "Select supported RPG Maker files from this project's list."
                )
            options = {"files": files or []}
        elif action == "export_selected" and run_output:
            paths = files
            options = {"files": paths, "run_id": run_output["run_id"]}
        elif action == "export_selected":
            if value["project"].get("collection_error"):
                raise ValueError(value["project"]["collection_error"])
            requested = native["selected"] if files is None else files
            if (
                not isinstance(requested, list)
                or any(not isinstance(name, str) for name in requested)
                or len(set(requested)) != len(requested)
                or set(requested) - set(native["selected"])
            ):
                raise ValueError("Choose saved outputs within the selected scope.")
            paths = [
                name
                for name in requested
                if self.guided.inputs(native).path("translated", name).is_file()
            ]
            if files is not None and paths != files:
                raise ValueError(
                    "The selected run outputs are no longer available. Review current outputs."
                )
            if not paths:
                raise ValueError(
                    "No saved translation output is available for these files yet."
                )
            options = {"files": paths}
        if action == "export_selected":
            self.require_current_sources(native, paths)
        if action == "release":
            from .release import destination, game_folder

            if set(options) != {"output"}:
                raise ValueError("Choose the release destination.")
            output = destination(
                project["source"],
                self.guided.translation.workspace,
                self.guided.backend.source,
                options["output"],
            )
            game_folder(output, native["engine"])
            options["output"] = str(output)
        family = ACTIONS[action].family
        # The project's translation records, which a text batch's review
        # reads: Text QA's apply finds where the assistant's units place an
        # Assistant-led game's hand edits (hand_edits `kept_from`).
        linked = {
            "workspace": str(self.guided.translation.workspace),
            "project_id": project_id,
        }
        result = (
            self.guided.backend.guided_text_preview(
                native["id"], action, options, linked
            )
            if family == "text"
            else self.guided.backend.guided_export_preview(
                native["id"], paths, run_output=run_output
            )
            if run_output
            else self.guided.backend.guided_export_preview(native["id"], paths)
            if family == "apply"
            else self.guided.backend.guided_preparation_preview(
                native["id"], action, options
            )
            if family == "preparation"
            else self.guided.backend.workflows.preview(native["id"], action, options)
        )
        token = result["token"]
        if action == "runtime_undo":
            # A game set up before Git kept its original files undoes from
            # the backup it saved then, which the project's records name.
            self.guided.backend.workflows.previews[token]["original"] = linked
        if ACTIONS[action].tools:
            configured = self.guided.saved_form(project_id)["release"]["tools"]
            if (
                not configured["hotkey"].strip()
                or not configured["forgeHotkey"].strip()
            ):
                raise ValueError("Choose hotkeys for the playtest tools.")
            self.guided.backend.guided_configure_tools(token, configured)
        if action == "release":
            result.update(
                self.guided.backend.guided_release_preview(
                    token, self.guided.release_known(project_id, project["source"])
                )
            )
        if action == "export_selected":
            # Translate's Apply publishes each file's newest copy, which may
            # hold another task's saved output: its receipt names the runs
            # whose output it publishes, and the review names their tasks.
            found = {} if run_output else self.guided.output_runs(native, paths)
            frozen = self.guided.backend.workflows.previews.get(token)
            if frozen is not None:
                frozen["output_runs"] = sorted({row["run"] for row in found.values()})
            result.update(self.guided.backend.guided_text_publication(token))
            for row in result.get("publication", []):
                task = found.get(Path(row["path"]).name, {}).get("task")
                if task:
                    row["task"] = task
        reviewed_paths = (
            paths or result.get("paths") or result["options"].get("files", [])
        )
        self.guided.confirmations = {
            token: {
                "project_id": project_id,
                "action": action,
                "native": True,
                "paths": list(reviewed_paths),
                "revision": native["revision"],
                "phase": project["phase"],
                "settings_revision": self.guided.settings.describe()["revision"],
            }
        }
        # Routine preparation uses the same one-use plan and execution checks,
        # without asking the user to confirm the button they just clicked.
        return {
            **result,
            "action": action,
            "paths": reviewed_paths,
            "confirmation": (
                bool(result.get("overwrite"))
                if action == "release"
                else result["confirmation"] and not ACTIONS[action].one_click
            ),
        }

    def confirm(self, context, plan):
        """Freezes a reviewed plan behind a one-use token."""
        from dazedtl.compatibility.packed_game import came_packed

        from .release import patch_summary, public_version

        project_id, action = context.project_id, context.action
        project = context.project
        native, release_status = context.native, context.release_status
        label, paths, options = plan.label, plan.paths, plan.options
        expected, manifest = plan.expected, plan.manifest
        run_inputs, quote = plan.run_inputs, plan.quote
        token = uuid.uuid4().hex
        self.guided.confirmations = {
            token: {
                "project_id": project_id,
                "action": action,
                "options": options,
                "paths": paths,
                "evidence": expected,
                "manifest": manifest,
                "guard": self.guided.runs.guard(native)
                if plan.guard is None
                else plan.guard,
                "revision": native["revision"],
                "phase": project["phase"],
                "settings_revision": self.guided.settings.describe()["revision"],
                "run_inputs": run_inputs if action == "start" else None,
                "estimate": quote if action == "start" else None,
            }
        }
        destination = (
            options["output"] if action == "release_patch" else project["source"]
        )
        archive = (
            self.guided.backend.guided_ace_archive(project["source"])
            if action == "release_patch" and native["engine"] == "ACE"
            else None
        )
        # The patch ZIP carries GameUpdate's config only when it stamps the
        # verified public version (release.public_version).
        updater = "gameupdate/patch-config.txt"
        held = action == "release_patch" and (
            updater in paths or (Path(project["source"]) / updater).is_file()
        )
        stamp = public_version(project["source"]) if held else None
        omitted = [updater] if held and not stamp else []
        shown = [name for name in paths if name not in omitted]
        return {
            "token": token,
            "action": action,
            "label": label,
            "destination": destination,
            "files": len(shown),
            "paths": shown,
            "options": options,
            "estimate": quote if action == "start" else None,
            "run": {
                "model": quote["model"],
                "connection": quote["connection"],
                "mode": options["mode"],
            }
            if action == "start" and quote
            else None,
            "confirmation": not ACTIONS[action].one_click
            and not (action == "start" and options["mode"] == "estimate"),
            "package": patch_summary(
                shown, omitted, stamp, archive, came_packed(project["source"])
            )
            if action == "release_patch"
            else None,
            "overwrite": bool(options.get("output_hash"))
            if action == "release_patch"
            else False,
            "game_version": release_status.get("original_version")
            if action == "release_patch"
            else None,
            "additions": [
                name
                for name, row in manifest["files"].items()
                if row.get("original_sha256", "") is None
            ]
            if manifest
            else [],
        }

    def execute(self, project_id, token):
        confirmed = self.guided.confirmations.get(token)
        if not confirmed or confirmed["project_id"] != project_id:
            raise ValueError("The action changed. Review a new preview.")
        self.guided.clean(project_id)
        project, native = self.guided.record(project_id)
        self.guided.confirmations.pop(token)
        action = confirmed["action"]
        row = ACTIONS[action]
        if action != "start":
            self.guided.idle(isolated_workers=row.isolated)
        else:
            # Translate runs beside DazedTL's other work, so it asks no gate;
            # a look at the game gives way to it all the same (jobs.running).
            self.guided.translation.jobs.running(project_id)
        self.require_ready(
            project_id,
            native,
            action,
            "Original sources changed after review. Review current sources first.",
        )
        if action in {"release", "release_patch"}:
            release_status = self.guided.release_ready(
                project_id, native, self.guided.backend.workflows.state(native["id"])
            )
        else:
            release_status = None
        if confirmed.get("native"):
            if (
                confirmed["revision"] != native["revision"]
                or confirmed["phase"] != project["phase"]
                or confirmed["settings_revision"]
                != self.guided.settings.describe()["revision"]
            ):
                raise ValueError(
                    "The selection or settings changed. Review the action again."
                )
            if action == "release":
                self.guided.backend.guided_release_validate(token)
            if action == "export_selected":
                self.require_current_sources(native, confirmed["paths"])
            return self.guided.backend.workflows.execute(token)
        guard = self.guided.runs.guard(native)
        if (
            confirmed["guard"] != guard
            or confirmed["revision"] != native["revision"]
            or confirmed["phase"] != project["phase"]
            or confirmed["settings_revision"]
            != self.guided.settings.describe()["revision"]
        ):
            raise ValueError(
                "The game, selection, or settings changed. Review the action again."
            )
        if confirmed["evidence"]:
            verify_evidence(project["source"], confirmed["evidence"])
            if (
                self.guided.release_paths(project_id, project["source"], action)
                != confirmed["paths"]
            ):
                raise ValueError(
                    "The runtime file list changed. Review the complete patch again."
                )
        options = confirmed["options"]
        if action == "release_patch":
            from .release import git_identity

            if git_identity(release_status) != options["git"]:
                raise ValueError(
                    "Version tracking changed. Review the current patch scope again."
                )
        if action == "start":
            return self.execute_run(project_id, native, confirmed, guard)
        return self.execute_lifecycle(project_id, project, native, confirmed, options)

    def execute_run(self, project_id, native, confirmed, guard):
        """Rechecks a run's estimate binding, with the game's guard execute
        just compared, before starting it."""
        options = confirmed["options"]
        if confirmed["run_inputs"]:
            current = self.guided.runs.inputs(
                project_id,
                native,
                options["phase"],
                confirmed["run_inputs"]["mode"],
                guard=guard,
            )
            if self.guided.runs.changed(
                confirmed["run_inputs"], current, reprice=False
            ):
                raise ValueError(
                    "The estimate inputs changed. Refresh the estimate and review this run again."
                )
            if options["mode"] != "estimate":
                # The review bound these inputs in the run's own mode.
                matched = self.guided.runs.match(
                    project_id, native, options["phase"], current
                )
                if (
                    not matched["current"]
                    or matched["job"]["id"] != confirmed["estimate"]["jobId"]
                ):
                    raise ValueError(
                        "The matching estimate changed. Review a new preview."
                    )
        return self._start(
            project_id,
            options["mode"],
            options["phase"],
            confirmed["paths"],
            confirmed["run_inputs"],
            confirmed["estimate"],
            options.get("preparation_mode"),
        )

    def execute_lifecycle(self, project_id, project, native, confirmed, options):
        """Runs a reviewed lifecycle operation after rechecking its scope."""
        action = confirmed["action"]
        if action == "refresh_sources":
            return self.guided.backend.guided_refresh(
                native, confirmed["paths"], options["sources"]
            )
        if action == "git_setup":
            self.guided.require_preparation(project_id, native)
        if action in {"git_setup", "release_patch"}:
            if confirmed["manifest"] != self.guided.patch_manifest(
                project_id, confirmed["paths"], action
            ):
                raise ValueError(
                    "The original or runtime scope changed. Review the patch again."
                )
            write_json(
                project_path(project["source"], MANIFEST, exists=False),
                confirmed["manifest"],
            )
            options = {**options, "manifest": MANIFEST}
        if action == "release_patch":
            from .release import output_hash

            inputs = self.guided.inputs(native)
            current = inputs.record()
            if (
                digest(current) != options["source_inputs_sha256"]
                or output_hash(options["output"]) != options["output_hash"]
            ):
                raise ValueError(
                    "The source pass or release destination changed. Review a new package preview."
                )
            if not inputs.index.exists():
                write_json(inputs.index, current)
            payload = {
                "version": 1,
                "project_id": project_id,
                "manifest": MANIFEST,
                "evidence": evidence(
                    project["source"],
                    [
                        MANIFEST,
                        *confirmed["paths"],
                        *confirmed["manifest"].get("inputs", []),
                    ],
                ),
                "source_inputs": inputs.index.relative_to(
                    self.guided.translation.workspace
                ).as_posix(),
                "source_inputs_sha256": digest(current),
                "git": options["git"],
                "output": options["output"],
                "output_hash": options["output_hash"],
            }
            path = self.guided.path(project_id, "release-" + uuid.uuid4().hex)
            write_json(path, payload)
            return self.guided.translation.guided_operation(
                project_id,
                "release_patch",
                {
                    "plan": path.relative_to(
                        self.guided.translation.workspace
                    ).as_posix(),
                    "sha256": digest(payload),
                },
            )
        return self.guided.translation.operation(project_id, action, options)

    def scanned_speakers(self, identity):
        """The speaker scan an estimate recorded for the Batch after it; the
        preparation's worker uses it only when its own inputs match."""
        try:
            value = read_json(
                project_path(
                    self.guided.backend.manual.folder(identity),
                    "log/speaker_scan.json",
                )
            )
        except OSError, ValueError:
            return None
        if (
            not isinstance(value, dict)
            or value.get("version") != 1
            or not isinstance(value.get("inputs"), str)
            or not isinstance(value.get("collected"), list)
            or not all(isinstance(name, str) for name in value["collected"])
        ):
            return None
        return {"inputs": value["inputs"], "collected": value["collected"]}

    def unchanged_estimate(self, project_id, native, phase, run_inputs):
        """The phase's latest estimate when it reads current for these inputs
        (GuidedRuns.reading), as saved or priced again after a model switch
        or a pricing fix, which Translate reopens instead of estimating again.
        Paid work started from it ends that, and so does a Claude count it
        still needs."""
        from dazedtl.compatibility.preparations import temporary

        manual = self.guided.backend.manual
        latest = self.guided.runs.latest_estimate(project_id, native, phase)
        if latest is None:
            return None
        identity, job, _record = latest
        records = self.guided.runs.records(project_id)
        if (
            not temporary(job)
            or not self.guided.runs.reading(
                project_id, native, identity, run_inputs
            ).current
            or any(
                (row.get("estimate") or {}).get("jobId") == identity
                and not temporary(manual.jobs.get(other, {}))
                for other, row in records.items()
            )
        ):
            return None
        estimate = job["estimate"]
        if (
            estimate.get("provider") == "anthropic"
            and estimate.get("approximate_input")
            and manual.allow_providers
            and self.guided.backend.saved_run_configuration(identity).get(
                "dazedtl_claude_count"
            )
            is not False
        ):
            return None
        return identity

    def write_saved(self, project_id, phase, files, run_inputs, estimate):
        """Starts the Live run that writes an estimate's *files* when it found
        nothing to send: it reuses earlier replies and the engine's own
        translations, gets no credential, and stops a file rather than send
        a request for it (manual_environment.local_run). The project's mode
        stays as it was."""
        return self._start(
            project_id, "translate", phase, files, run_inputs, estimate, local_only=True
        )

    def _start(
        self,
        project_id,
        mode,
        phase,
        files,
        run_inputs=None,
        estimate=None,
        preparation_mode=None,
        local_only=False,
    ):
        _, native = self.guided.record(project_id)
        if self.guided.resyncing(native):
            raise ValueError(
                "Wait for the working files to finish resyncing before preparing translation."
            )
        if mode == "estimate":
            from dazedtl.compatibility.preparations import temporary

            assert run_inputs is not None  # An estimate binds to its inputs.
            unchanged = self.unchanged_estimate(project_id, native, phase, run_inputs)
            records = self.guided.runs.records(project_id)
            for identity in self.guided.owned_runs(native):
                job = self.guided.backend.manual.jobs.get(identity)
                record = records.get(identity, {})
                if identity == unchanged or record.get("phase") != phase:
                    continue
                if job and temporary(job):
                    self.guided.discard_preparation(project_id, identity)
                elif job and job.get("approval"):
                    self.guided.answer(project_id, job["approval"]["token"], False)
            if unchanged:
                return {
                    **self.guided.run_view(unchanged),
                    "logicalPhase": phase,
                    "preparationMode": preparation_mode,
                }
        if preparation_mode:
            assert run_inputs is not None  # Preparation follows a confirmed estimate.
            for identity, record in reversed(
                list(self.guided.runs.records(project_id).items())
            ):
                job = self.guided.backend.manual.jobs.get(identity)
                if (
                    job
                    and job.get("mode") == "estimate"
                    and job.get("status") in {"ready", "running", "waiting"}
                    and record.get("preparation_mode") == preparation_mode
                    and not self.guided.runs.changed(record, run_inputs, reprice=False)
                ):
                    return self.guided.run_view(identity)
        self.require_idle_files(native, files)
        self.guided.inputs(native).prepare(files)
        native["imported"] = list(dict.fromkeys([*native["imported"], *files]))
        self.guided.backend.workflows.save(native)
        self.guided.settings.prepare_engine(
            mode=mode, pair=self.guided.runs.pair(native)
        )
        self.guided.backend.manual.source_versions = (
            run_inputs.get("file_versions", {}) if run_inputs else {}
        )
        self.guided.backend.manual.reused_names = (
            run_inputs.get("reused_names", []) if run_inputs else []
        )
        self.guided.backend.manual.continuation = (
            self.guided.runs.continuation(project_id, native, run_inputs)
            if run_inputs
            else {}
        )
        from dazedtl.compatibility.request_scope import requests

        self.guided.backend.manual.reserved_sources = (
            list(
                requests(
                    self.guided.backend.manual.folder(estimate["jobId"]),
                    self.guided.run_view(estimate["jobId"]),
                )
            )
            if estimate
            else []
        )
        previous_mode = self.guided.preferences(native)["values"]["mode"]
        if mode != "speakers":
            self.guided.backend.workflows.update(
                native["id"], native["revision"], {"mode": mode}
            )
        try:
            self.guided.backend.manual.temporary_preparation = mode in {
                "estimate",
                "batch",
            }
            self.guided.backend.manual.local_only = local_only
            # A Batch preparation follows its estimate and counts the requests it
            # submits with Claude's own count; a Live review shows the estimate's.
            self.guided.backend.manual.claude_count = not (
                mode == "estimate" and run_inputs and run_inputs["mode"] == "batch"
            )
            # That estimate also scans speakers beside its own worker, and the
            # preparation reuses the scan instead of reading every file again.
            self.guided.backend.manual.speaker_scan = bool(
                mode == "estimate" and run_inputs and run_inputs["mode"] == "batch"
            )
            self.guided.backend.manual.scanned_speakers = (
                self.scanned_speakers(estimate["jobId"])
                if mode == "batch" and estimate
                else None
            )
            # It may also submit the estimate's requests instead of building
            # the same ones again.
            self.guided.backend.manual.adopt_from = (
                str(self.guided.backend.manual.folder(estimate["jobId"]))
                if mode == "batch" and estimate
                else None
            )
            # Lines an earlier run saved a refusal note for go out again.
            restored = {}
            self.guided.backend.manual.prepare_inputs = lambda: restored.update(
                self.guided.inputs(native).restore_refusals(files)
            )
            job = self.guided.backend.guided_phase(native["id"], phase, files)
            if run_inputs:
                if restored:
                    # The run binds to its working copies as restored, which
                    # the next Translate and the estimate's review read.
                    run_inputs = self.guided.runs.inputs(
                        project_id,
                        native,
                        phase,
                        run_inputs["mode"],
                        names=run_inputs["files"],
                    )
                self.guided.runs.remember(
                    project_id, job, run_inputs, estimate, preparation_mode
                )
            # A Batch preparation waits for its own approval, so until then its
            # estimate stays for the next Translate (see unchanged_estimate).
            if (
                estimate
                and mode != "batch"
                and self.guided.backend.manual.jobs.get(estimate["jobId"], {}).get(
                    "dazedtl_preapproval"
                )
            ):
                self.guided.discard_preparation(project_id, estimate["jobId"])
            return {**job, "logicalPhase": phase, "preparationMode": preparation_mode}
        finally:
            self.guided.backend.manual.temporary_preparation = False
            self.guided.backend.manual.continuation = None
            self.guided.backend.manual.source_versions = None
            self.guided.backend.manual.reused_names = None
            self.guided.backend.manual.reserved_sources = None
            self.guided.backend.manual.claude_count = True
            self.guided.backend.manual.speaker_scan = False
            self.guided.backend.manual.scanned_speakers = None
            self.guided.backend.manual.adopt_from = None
            self.guided.backend.manual.prepare_inputs = None
            self.guided.backend.manual.local_only = False
            # An estimate, and a local-only run in the Live mode, leave the
            # project's mode as it was.
            if mode == "estimate" or local_only:
                current = self.guided.backend.workflows.projects[native["id"]]
                self.guided.backend.workflows.update(
                    native["id"], current["revision"], {"mode": previous_mode}
                )
