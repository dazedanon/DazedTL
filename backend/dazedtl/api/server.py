"""Small line-delimited API for the clean Electron application."""

import argparse
import json
import os
import platform
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dazedtl import system
from dazedtl.api.contracts.methods import METHODS
from dazedtl.api.local import LocalAPI
from dazedtl.compatibility import game_write, original_files, original_record
from dazedtl.compatibility.compare import running as compare_running
from dazedtl.compatibility.dazedmtl import ExistingBackend
from dazedtl.compatibility.runtime import ENGINE_ROOT
from dazedtl.compatibility.translation import TranslationEngine
from dazedtl.diagnostics import FOLDER, Diagnostics
from dazedtl.foreign_work import ForeignWorkError
from dazedtl.images import ImageService
from dazedtl.images.editor import ImageEditor
from dazedtl.images.native_translation import ImageNativeTranslation
from dazedtl.languages import reading_game
from dazedtl.movies.service import MovieService
from dazedtl.plugins import PluginService
from dazedtl.plugins.service import receipt_label
from dazedtl.projects import location
from dazedtl.projects.languages import ProjectLanguages
from dazedtl.projects.location import Locations, RecentFolders
from dazedtl.projects.store import Projects, working_method
from dazedtl.settings import language_pair, preferences
from dazedtl.settings.store import Settings
from dazedtl.storage import WorkspaceLock
from dazedtl.system import private_stdin
from dazedtl.translation import derived, launch_check
from dazedtl.translation.assistant_tasks import AssistantTasks
from dazedtl.translation.exchange import Exchange
from dazedtl.translation.files import read_json
from dazedtl.translation.guided import Guided
from dazedtl.translation.line_tasks import LineTasks
from dazedtl.translation.manual import Manual
from dazedtl.translation.playtest import Playtest
from dazedtl.translation.service import Translation, assistant_request
from dazedtl.translation.text_qa import TextQA
from dazedtl.watchdog import Watchdog

RPC_OUTPUT = sys.stdout
from dazedtl.api import views

# Read-only image previews run on a few workers beside the request loop. Every
# other request, the project helper's included, runs one at a time behind the
# lock that every snapshot needs, so work that takes seconds on a big game
# starts an operation worker instead of running inside its request.
CONCURRENT = frozenset({"images_preview"})
PREVIEW_WORKERS = 4
# Every other request waits behind the one running, so one this slow already
# leaves the interface without answers.
REQUEST_STALL_SECONDS = 30

PROTOCOL = json.loads(
    Path(__file__).with_name("protocol.json").read_text(encoding="utf-8")
)


class Application:
    def __init__(self, workspace, allow_providers, failure=None):
        self.closing = False
        # The games whose original files this backend started recording.
        self.recorded_games = set()
        # The games this backend took TL Inspector out of plugins.js in.
        self.unlisted_games = set()
        self.recent_folders = RecentFolders()
        # Records errors the app handles itself, such as one unreadable project.
        self.failure = failure or (lambda *_args, **_kwargs: None)
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.workspace_lock = WorkspaceLock(self.workspace)
        location.use(self.workspace)
        self.projects = Projects(self.workspace)
        self.projects.data["screen"] = "project"
        self.backend = ExistingBackend(self.workspace / "engine", allow_providers)
        with self.backend.context():
            self.settings = Settings(self.workspace, self.backend)
        self.translation = Translation(
            self.workspace,
            self.projects,
            self.settings,
            TranslationEngine(self.workspace / "engine"),
        )
        # A run its server refused a checked thinking effort in marks that
        # check refused, so Settings stops offering the level.
        self.backend.manual.run_failed = self.settings.refused_in_run
        self.translation.jobs.run_failed = self.settings.refused_in_run
        self.guided = Guided(
            self.backend, self.projects, self.settings, self.translation
        )
        self.manual = Manual(self.translation)
        self.exchange = Exchange(self.translation, self.guided)
        self.images = ImageService(
            self.projects, self.translation, self.settings, self.backend
        )
        self.movies = MovieService(
            self.projects, self.translation, self.settings, self.backend
        )
        self.text_qa = TextQA(self.guided)
        self.playtest = Playtest(self.guided, self.text_qa)
        self.plugins = PluginService(
            self.projects,
            self.translation,
            self.backend,
            context=self.guided.assistant_context,
            labels=self.text_qa.plugin_labels,
            capture=self.playtest.check_labels,
            captured=self.playtest.labels,
            seen=self.playtest.seen_plugin_text,
        )
        self.assistant_tasks = AssistantTasks(
            self.workspace, lambda project_id: self.projects.get(project_id)["source"]
        )
        self.line_tasks = LineTasks(self.exchange, self.assistant_tasks)
        self.image_editor = ImageEditor(self.images)
        self.image_native = ImageNativeTranslation(self.images, self.image_editor)
        self.translation.image_units = self.images.progress_units
        self.translation.movie_units = self.movies.progress_units
        self.text_qa.pictures = self.images.pictures_drawing
        self.translation.review_state = self.review_step
        self.translation.qa_outside = self.text_qa.outside_saved
        self.translation.qa_unfinished = self.text_qa.unfinished
        self.translation.legacy_actions = {
            "resume": lambda identity: views.job(self.guided.resume(identity)),
            "stop": lambda identity: views.job(self.guided.stop(identity)),
            "answer": lambda identity, token, approved: views.job(
                self.guided.answer(identity, token, approved)
            ),
            "export": self.guided.export,
        }
        self.locations = Locations(
            self.projects,
            detect=self.translation.engine.detect,
            has_work=self.has_work,
            busy=lambda: self.backend.running() or self.translation.jobs.running(),
            waits=lambda: compare_running(self.backend.operations, self.projects),
            relocate=self.relocate,
        )
        self.languages = ProjectLanguages(
            self.projects,
            self.settings,
            holds=self.locations.holds,
            has_work=self.has_work,
        )
        current = self.projects.current
        if current and self.locations.holds(current):
            # The game open when the app last closed is opened again.
            self.locations.keep(current)
            self.languages.keep(current)
        self.guided.batch_monitor.start()

    def has_work(self, project):
        """Whether a project holds work of its own, which a move never
        replaces with another project: runs, Batches, estimates, applied text
        or Text QA."""
        if any(
            run["kind"] != "operation"
            for run in self.translation.jobs.store.list(project["id"])
        ):
            return True
        runs = self.guided.path(project["id"], "runs")
        if runs.exists() and read_json(runs).get("runs"):
            return True
        native = self.backend.workflows.projects.get(project.get("backend_id"))
        if not native:
            return False
        folder = self.backend.workflows.folder(native["id"])
        return bool(
            native.get("manual_job")
            or any((folder / "text-publications").glob("*"))
            or any(folder.glob("text-qa-*.json"))
        )

    def relocate(self, project, before):
        """Publishes a project's move from the folder before to the records
        that keep its game in memory, and to older records that name it."""
        if project.get("backend_id"):
            with self.backend.lock:
                self.backend.workflows.relocate(
                    project["backend_id"], project["source"]
                )
        self.assistant_tasks.relocate(project["id"], before)

    def record_originals(self, project):
        """Starts recording the open game's original files once, before any
        task changes them, unless its Git is set up; a refused write starts
        a stopped or failed record again."""
        from util.paths import game_git_set_up

        root = Path(project["source"])
        if (
            str(root) not in self.recorded_games
            and not game_git_set_up(root)
            and original_files.has_files(root)
        ):
            self.recorded_games.add(str(root))
            try:
                original_record.start(root)
            except OSError:
                pass  # A refused write starts it again and says why.

    def unlist_inspector(self, project):
        """Takes TL Inspector out of the open game's plugins.js once per
        session, as its own checkpoint, before queued work starts and never
        while an operation runs, which may write plugins.js itself. It runs
        in the request, so no other request starts one meanwhile; a game
        needs it once, and the check costs one read of plugins.js."""
        from dazedtl.compatibility.guided import inspector_listed, unlist_inspector

        root = Path(project["source"])
        if (
            str(root) in self.unlisted_games
            or self.backend.running()
            or self.translation.jobs.busy(looks=True)
        ):
            return
        self.unlisted_games.add(str(root))
        if inspector_listed(root):
            try:
                unlist_inspector(root)
            except Exception as error:  # noqa: BLE001 - the next session tries again
                self.failure(error, "unlist_inspector")

    def originals_stop(self, project_id):
        """Stops recording the project's original game files; a write that
        needs them starts the record again."""
        original_record.stop(self.projects.get(project_id)["source"])
        return self.state()

    def state(self):
        value = self.projects.state()
        project = value["project"]
        available = bool(project) and self.locations.holds(project)
        if available:
            self.record_originals(project)
            self.unlist_inspector(project)
            # A game unpacked once opened is recognized only then.
            if self.locations.recognize(project):
                value = self.projects.state()
                project = value["project"]
        if project and project.get("backend_id") and available:
            # Queued work starts before this reads what runs.
            try:
                self.guided.start_queued(project["id"])
            except ValueError, OSError, RuntimeError, subprocess.SubprocessError:
                pass  # The snapshot reports an unreadable project.
        value.update(
            running=self.backend.running() or self.translation.jobs.busy(),
            provider_ready=self.settings.ready(),
            observing=bool(project),
            recent=self.recent_folders.mark(value["recent"], project, available),
        )
        if project:
            project = dict(project)
            languages = available and self.languages.view(project)
            if languages:
                project["languages"] = languages
            if available and (record := original_record.view(project["source"])):
                project["originals"] = record
            project.update(
                available=available,
                status="Project open",
                detail="Choose the next task for this project.",
                next_label="Continue setup",
            )
            if not project["available"]:
                project.update(location.UNAVAILABLE, next_label="Find game folder")
            elif project.get("backend_id"):
                try:
                    native = self.backend.workflows.state(project["backend_id"])
                except ValueError, OSError, KeyError:
                    project.update(
                        status="Saved phased work unavailable",
                        detail="The saved job reference was retained for recovery.",
                    )
                    value["project"] = project
                    return value
                job = native["manual_job"]
                latest = native["jobs"][0] if native["jobs"] else None
                if native["project"].get("imported"):
                    project.update(
                        status="Translation workspace ready",
                        detail="Review the selected scope and saved guidance before starting a run.",
                        next_label="Continue translation",
                    )
                if latest and latest["status"] == "running":
                    project.update(
                        status="Preparing files",
                        detail=latest["label"],
                        next_label="View progress",
                    )
                elif job:
                    if job["status"] == "waiting":
                        project.update(
                            status="Approval needed",
                            detail="Review the pending request to continue.",
                            next_label="Review request",
                        )
                    elif job["status"] == "running":
                        project.update(
                            status="Batch awaiting results"
                            if job["mode"] == "batch"
                            and job["phase"].startswith("poll")
                            else "Translation running",
                            detail="",
                            next_label="View progress",
                        )
                    elif job["status"] == "complete":
                        project.update(
                            status="Estimate ready"
                            if job["mode"] == "estimate"
                            else "Translation ready",
                            detail="",
                            next_label="Review results",
                        )
                    elif job["status"] == "canceled":
                        project.update(
                            status="Translation workspace ready",
                            detail="Review scope and guidance before starting a run.",
                            next_label="Continue translation",
                        )
                    else:
                        project.update(
                            status="Run ended", detail="", next_label="Review run"
                        )
                elif latest and latest["status"] in {"failed", "interrupted"}:
                    project.update(
                        status="Preparation " + latest["status"],
                        next_label="Review progress",
                    )
            value["project"] = project
        return value

    def snapshot(self):
        state = self.state()
        project = state["project"]
        current = legacy = None
        error = ""
        foreign = {}
        plugins, plugin_error = None, ""
        if project and project["available"]:
            try:
                plugins = self.plugins.state(project["id"])
            except ForeignWorkError as exc:
                foreign["pluginsForeign"] = exc.summary
            except (
                ValueError,
                OSError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as exc:
                plugin_error = self.unreadable(exc)
        if project and project["available"]:
            try:
                current = self.translation.state(project["id"])
                project["method"] = working_method(
                    project,
                    bool(
                        current["jobs"] or (current["progress"] or {}).get("updated_at")
                    ),
                )
                project["next_label"] = "Open translation"
                project["engine_label"] = current["engine"]
                project["engine"] = self.translation.engine.detect(project["source"])
                # A look at the game is the assistant's tool, which the
                # project's card does not show.
                seen = launch_check.unshown(current["jobs"])
                own = [job for job in seen if job.get("own", True)]
                # A Manual project has no assistant: its user estimates the
                # file their own tools wrote.
                manual = current["manual"]
                if own:
                    job = own[0]
                    if (
                        job["quote"]
                        and job["status"] == "ready"
                        and not job["approved"]
                    ):
                        # A prepared run is not working; it waits for the user.
                        outdated = job.get("settings_changed") or job.get(
                            "pricing_changed"
                        )
                        project.update(
                            status="Estimate is out of date"
                            if outdated
                            else "Estimate may still change"
                            if job.get("preparing")
                            else "Estimate needs your approval",
                            detail=(
                                "Estimate again on Progress."
                                if manual
                                else "Ask your assistant for a new estimate."
                            )
                            if outdated
                            else "Your assistant is still preparing the text."
                            if job.get("preparing")
                            else "Approve it on Progress.",
                        )
                    else:
                        project.update(
                            status=job["label"]
                            + " · "
                            + job["status"].replace("_", " "),
                            detail=job["message"],
                            operation=views.pick(job, ("label", "status", "message")),
                        )
                elif current["progress"] and current["progress"].get("phase"):
                    project.update(
                        status="Last reported: " + current["progress"]["phase"],
                        detail=current["progress"].get("next_action", ""),
                    )
                elif manual:
                    project.update(
                        status="Text file loaded"
                        if manual["loaded"]
                        else "Ready for your text file",
                        detail="Estimate its cost on Progress."
                        if manual["loaded"]
                        else "Load the file your own tools wrote on Text.",
                    )
                else:
                    project.update(
                        status="Ready for project setup",
                        detail="Choose a translation mode and prepare the starting prompt.",
                    )
                if project.get("backend_id"):
                    legacy = views.guided(
                        self.guided.state(project["id"]), project["id"]
                    )
                    # Plugin files applies and restores have no job of their
                    # own, so they join the operations the app watches.
                    legacy["operations"] += [
                        {
                            "id": row["id"],
                            "label": receipt_label(row),
                            "action": "plugin_receipt",
                            "status": row["status"],
                            "message": "",
                            "result": {"files": len(row["files"])},
                            "created": row.get("saved") or "",
                            "updated": row.get("saved") or "",
                            "log": [],
                        }
                        for row in (plugins or {}).get("receipts", [])
                    ]
                    run = legacy["run"]
                    active_tool = next(
                        (
                            job
                            for job in legacy["operations"]
                            if job["status"] == "running"
                        ),
                        None,
                    )
                    if active_tool:
                        project.update(
                            status=active_tool["label"],
                            detail=active_tool["message"],
                            operation=views.pick(
                                active_tool, ("label", "status", "message")
                            ),
                        )
                    elif run and run["status"] in {"running", "waiting"}:
                        project.update(
                            status="Guided run · " + run["status"],
                            detail=run["message"],
                            operation={
                                "label": "Guided run",
                                **views.pick(run, ("status", "message")),
                            },
                        )
                    else:
                        # The latest finished activity, whichever part of the
                        # app ran it: setup jobs, Guided operations or runs.
                        latest = max(
                            [
                                *seen[:1],
                                *legacy["operations"],
                                *(
                                    {**item, "label": "Translation run"}
                                    for item in legacy["runs"]
                                ),
                            ],
                            key=lambda item: item.get("updated") or "",
                            default=None,
                        )
                        if latest:
                            project.update(
                                status=latest["label"]
                                + " · "
                                + latest["status"].replace("_", " "),
                                detail=latest.get("message") or "",
                                operation=views.pick(
                                    latest, ("label", "status", "message")
                                ),
                            )
                        elif not current["progress"]:
                            project.update(
                                status="Guided workflow ready",
                                detail="Continue from " + legacy["step"] + ".",
                            )
                elif (
                    project["engine"] in {"MVMZ", "ACE"}
                    and not current["jobs"]
                    and not current["progress"]
                ):
                    project.update(
                        status="Ready for guided setup",
                        detail="Preserve the original, prepare game files, and choose a translation scope.",
                    )
            # A project that cannot be read, such as one whose Git cannot run
            # (engine errors are RuntimeErrors), must not close the workspace:
            # Settings and its updates stay reachable.
            except (
                ValueError,
                OSError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as exc:
                error = self.unreadable(exc)
                project.pop("operation", None)
                project.update(
                    status="Project unavailable",
                    detail=error,
                    next_label="Open translation",
                )
        images, image_error = None, ""
        if project and project["available"]:
            try:
                images = self.images.state(project["id"])
            except ForeignWorkError as exc:
                foreign["imagesForeign"] = exc.summary
            except (
                ValueError,
                OSError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as exc:
                image_error = self.unreadable(exc)
        assistant_tasks = []
        if project and project["available"]:
            try:
                assistant_tasks = self.assistant_tasks.view(project["id"])
            except ValueError, OSError, RuntimeError, subprocess.SubprocessError:
                assistant_tasks = []
        compare = []
        if project:
            compare = [
                views.compare_operation(job)
                for job in self.guided.compare.operations(project["id"])[:40]
            ]
        return {
            "application": views.application(state),
            "assistantTasks": assistant_tasks,
            "compareOperations": compare,
            "translation": current,
            "translationError": error,
            "guided": legacy,
            "images": images,
            "imagesError": image_error,
            "plugins": plugins,
            "pluginsError": plugin_error,
            **foreign,
        }

    def unreadable(self, error):
        """A project's read failure in words. A tool's own message is a Python
        command list, so it goes to diagnostics instead."""
        if isinstance(error, subprocess.SubprocessError):
            self.failure(error, "workspace_snapshot")
            return "A tool this project needs could not finish. Use Report a problem for the details."
        return str(error)

    def recheck(self, project_id):
        """Rechecks files the user may have edited outside the app."""
        project = self.state()["project"]
        if not project or project["id"] != project_id or not project["available"]:
            return {"checked": 0}
        # Remotes added outside the app, such as by publishing, fill in the
        # game's GameUpdate repository.
        self.translation.game_update.sync(project_id)
        return {"checked": self.images.recheck(project_id)}

    def _handed_off(self, project_id, result):
        """Records the task a copy handed to the assistant; the reply keeps
        only what the renderer reads. Every copy of a task passes here: the
        user's own Copy hands out the orchestrator's lines, and an
        assistant's helper call the task's text (assistant_tasks)."""
        handoff = result.pop("handoff", None)
        if handoff:
            result["text"] = self.assistant_tasks.copied(
                project_id,
                handoff,
                result["text"],
                by_user=not assistant_request.get(),
            )
        return result

    def guided_task(
        self,
        project_id,
        kind,
        worker=None,
        alone=None,
        finish=False,
        blocked=None,
        stopped=None,
        release=False,
        answer=None,
    ):
        """The helper's `task --kind`: a copied task's text for its worker,
        its end report and release, and where it stands (assistant_tasks)."""
        self.projects.get(project_id)
        return self.assistant_tasks.task(
            project_id,
            kind,
            lambda: self._task_outdated(project_id, kind),
            worker=worker,
            alone=alone,
            finish=finish,
            blocked=blocked,
            stopped=stopped,
            release=release,
            answer=answer,
        )

    def _task_outdated(self, project_id, kind):
        """What a copied task's feature says when the results its assistant
        saved no longer match the game, as its panel reads Outdated; else
        "". Names & glossary and Event text sources compare their findings
        with the game's files, and Plugin files counts files changed since
        its assistant finished."""
        if kind == "names":
            found = self.guided.speaker_findings(project_id)
        elif kind == "event_text":
            _record, native = self.guided.record(project_id)
            found = self.guided.event_text.status(project_id, native)
        elif kind == "plugins":
            state = self.plugins.state(project_id)
            left = state["counts"]["left"]
            if state["awaiting"] or state["counts"]["ready"] or not left:
                return ""
            return f"{left} plugin {'file' if left == 1 else 'files'} changed since its assistant finished."
        else:
            return ""
        return found["message"] if found["status"] == "stale" else ""

    def guided_skill(self, project_id, name):
        return self._handed_off(project_id, self.guided.skill(project_id, name))

    def images_action(self, project_id, action, options=None):
        return self._handed_off(
            project_id, self.images.action(project_id, action, options)
        )

    def translation_images(self, project_id, step, root=None):
        """One Images step for an Assistant-led project's own assistant. A
        Guided project's Images task stays the user's to apply."""
        record, project = self.translation.project(project_id)
        if record.get("method") != "len":
            raise ValueError(
                "The helper's image steps are for Assistant-led projects; Guided translates images in its Images task."
            )
        if not project.read()["options"]["include_images"]:
            raise ValueError(
                "Image text is outside this project's scope; report any remaining baked text instead."
            )
        result = self.images.assistant(project_id, step, root)
        try:
            self.translation.sync_media(project_id)
        except ValueError as exc:
            result["problems"].append("Progress was not updated: " + str(exc))
        return result

    def translation_movies(self, project_id, step, movie=None, every=None):
        """One movie step, or a movie tool, for a project's assistant; the
        movie service says which a Guided project's assistant may take. Only
        an Assistant-led project's progress counts its movies."""
        record, _project = self.translation.project(project_id)
        result = self.movies.assistant(project_id, step, movie, every)
        if movie is None and record.get("method") == "len":
            try:
                self.translation.sync_media(project_id, if_new=True)
            except ValueError as exc:
                result["problems"].append("Progress was not updated: " + str(exc))
        return result

    def translation_qa(
        self,
        project_id,
        step,
        findings=None,
        question="",
        choice="",
        since="",
        everything=False,
    ):
        """One text QA step for the project's assistant or the Text QA task;
        apply and undo go through the app's publication, never a direct write."""
        return self.text_qa.run(
            project_id, step, findings, question, choice, since, everything
        )

    def translation_qa_check(self, project_id, answers=None):
        """Text QA's text-only rules over the exported translations of an
        Assistant-led game on an engine Text QA can't read; writes only its
        report in the game's work folder."""
        return self.text_qa.check(project_id, answers)

    def review_step(self, project_id):
        """Where Text QA's review of an Assistant-led game stands for its
        orchestrator (phases): QA's own step, and for MV/MZ the next round
        while the playtest holds text problems waiting for it."""
        step = self.text_qa.review_step(project_id)
        if step and step["step"] == "done":
            try:
                waiting = self.playtest.run(project_id, "status").get("waiting", 0)
            except ValueError, OSError:
                waiting = 0
            if waiting:
                step = {**step, "step": "prepare"}
        return step

    def translation_playtest(self, project_id, step, stops=None, widths=None):
        """The release playtest for the project's assistant, and its layout
        check; both play the game and write nothing into it. Its fix step
        writes the assistant's fixes once a play with them in place breaks
        nothing new."""
        return self.playtest.run(project_id, step, stops, widths)

    def plugins_action(self, project_id, action, options=None):
        return self._handed_off(
            project_id, self.plugins.action(project_id, action, options)
        )

    def plugins_task(self, project_id):
        """What is left of the Plugin files task, for the final check's
        assistant, such as text the playtest saw that Plugin files kept;
        unlike Copy, never a recheck of every decision."""
        return self.plugins_action(project_id, "plugin_task", {"recheck": False})

    def plugins_apply(self, project_id):
        """Applies the checked plugin files for the final check's assistant,
        as Apply to game does."""
        return self.plugins.action(project_id, "apply")

    def assistant_task_dismiss(self, project_id, kind):
        self.projects.get(project_id)
        return self.assistant_tasks.dismiss(project_id, kind)

    def open_project(self, source):
        root = self.game_folder(source)
        with reading_game(root):
            self.languages.keep(self.locations.open(root))
            self.sync_game_update()
            return self.state()

    def game_folder(self, source):
        root = Path(source).expanduser().resolve(strict=True)
        if not root.is_dir() or root == root.parent:
            raise ValueError("Choose a game folder.")
        for protected in (
            self.backend.source,
            self.workspace,
            Path(__file__).resolve().parents[3],
        ):
            if root.is_relative_to(protected) or protected.is_relative_to(root):
                raise ValueError(
                    "Choose a game folder separate from application and workspace storage."
                )
        return root

    def select_project(self, project_id):
        project = self.projects.get(project_id)
        if self.locations.holds(project):
            # Its game may name another project, which moved here.
            self.locations.open(project["source"], project)
        else:
            self.projects.select(project_id)
        self.languages.keep(self.projects.current)
        self.sync_game_update()
        return self.state()

    def locate_project(self, project_id, source):
        """Find game folder: the project continues with its game at source."""
        root = self.game_folder(source)
        with reading_game(root):
            self.languages.keep(self.locations.find(project_id, root))
            self.sync_game_update()
            return self.state()

    def remove_project(self, project_id):
        self.projects.remove(project_id)
        return self.state()

    def project_method(self, project_id, method):
        """Choose a game's method; Guided steps link the game's Guided workspace."""
        if method == "guided":
            self.guided.open(project_id)
        self.projects.choose_method(project_id, method)
        return self.state()

    def navigate(self, screen):
        # "manual" is the former manual screen, kept as a compatibility route
        # into Translation so a saved project that names it keeps its
        # identity: it links the game's Guided workspace and lands on the
        # Translate task.
        if screen in {"guided", "manual"}:
            if not self.projects.current:
                raise ValueError("Open a game project first.")
            self.guided.open(self.projects.current["id"])
            if screen == "manual":
                self.guided.position(self.projects.current["id"], "translate")
        self.projects.navigate(screen)
        return self.state()

    def settings_get(self):
        return self.settings.describe()

    def settings_save(self, revision, connection_id, values, model_options):
        self.guided.idle()
        chosen, source = preferences.chosen(values, draft=True)
        refused = language_pair.problem(source, chosen["language"])
        if refused:
            raise ValueError(refused)
        if (source, chosen["language"]) != (
            self.settings.source_language(),
            self.settings.language(),
        ):
            # Games with work keep the pair they translate.
            self.languages.keep_every()
        return self.settings.save(revision, connection_id, values, model_options)

    def project_languages(self, project_id, source, target):
        """Set up's choice of the game's languages."""
        self.guided.idle()
        if self.backend.running() or self.translation.jobs.running():
            raise ValueError(
                compare_running(self.backend.operations, self.projects)
                or "Wait for the current operation to finish before changing the languages."
            )
        self.languages.change(project_id, source, target)
        return self.state()

    def project_languages_lock(self, project_id):
        """Why Set up can't change the game's languages, read as its dialog
        opens."""
        project = self.projects.get(project_id)
        # Saving names a missing folder itself.
        if not self.locations.holds(project):
            return {"reason": ""}
        return {"reason": self.languages.locked(project)}

    def settings_publishing(self, revision, forge, host, owner, branch, translator):
        settings = self.settings.save_publishing(
            revision,
            {
                "forge": forge,
                "host": host,
                "username": owner,
                "branch": branch,
                "translator": translator,
            },
        )
        self.sync_game_update()
        return settings

    def settings_window_title(self, translator):
        """The window title `translator` gives the open game, for Settings'
        preview."""
        from util import window_title

        project = self.projects.current
        root = project["source"] if project and self.locations.holds(project) else None
        return {"title": window_title.preview(root, translator)}

    def project_game_update(self, project_id, action, repo=None):
        return self.translation.game_update.act(project_id, action, repo)

    def sync_game_update(self):
        """The open game's GameUpdate config follows Settings and its
        remotes, and its window title Settings' translator name."""
        project = self.projects.current
        if project and self.locations.holds(project):
            self.translation.game_update.sync(project["id"])
            self.translation.window_titles.sync(project["id"])

    def settings_draft(self, revision, connection_id, values, model_options):
        return self.settings.draft(revision, connection_id, values, model_options)

    def settings_model_defaults(self, connection_id, model):
        return self.resolve_batch_support(connection_id=connection_id, model=model)

    def resolve_batch_support(self, *, connection_id=None, model=None, persist=False):
        """Model selection checks endpoints without holding the engine/app lock."""
        with self.backend.lock:
            if self.closing:
                if persist:
                    return None
                raise ValueError(
                    "The app is closing. Reopen it before checking model defaults."
                )
            lookup = self.settings.batch_lookup(
                connection_id=connection_id, model=model
            )
        endpoints = None
        if lookup is not None:
            from dazedtl.settings.openrouter import check_endpoints

            connection = {**lookup["connection"], "model": lookup["model"]}
            endpoints = check_endpoints(connection, connection["catalog"])
        with self.backend.context(), self.translation.engine.context():
            if self.closing:
                if persist:
                    return None
                raise ValueError(
                    "The app closed while checking model defaults. Try again after reopening it."
                )
            if lookup is not None:
                endpoints = self.settings.retain_batch_endpoints(
                    lookup, endpoints, persist=persist
                )
            if not persist:
                return self.settings.model_defaults(
                    connection_id, model, batch_endpoints=endpoints
                )

    def reading(self, params):
        """Reads text in the source language of the request's game, so the
        engine's readers it calls follow that game's language. A project
        whose game folder is gone has no text to read until Find game folder
        finds it, which reads the found game itself."""
        try:
            project = self.projects.get(params["project_id"])
        except KeyError, TypeError, ValueError:
            return nullcontext()
        if not Path(project["source"]).is_dir():
            return nullcontext()
        return reading_game(project["source"])

    def error_roots(self, params):
        """The folders a failure may name files in: the request's game and the profile."""
        roots = [self.workspace]
        try:
            roots.insert(0, Path(self.projects.get(params["project_id"])["source"]))
        except KeyError, TypeError, ValueError:
            pass
        return [*roots, *(root.resolve() for root in roots)]

    def explain(self, exc, params):
        return views.error(exc, self.error_roots(params))

    def prepare_model_pricing(self, name, params):
        """Only explicit price/estimate actions may perform public price reads."""
        explicit = name in {"settings_model_defaults", "compare_model"}
        prepares = (
            name == "guided_preview"
            and params.get("action") == "start"
            or name
            in {
                "translation_compile",
                "translation_organize",
                "translation_finish",
                "translation_reestimate",
            }
            or name == "images_editor_translation_preview"
        )
        if not explicit and not prepares:
            return
        with self.backend.lock:
            if self.closing:
                raise ValueError(
                    "The app is closing. Reopen it before preparing requests."
                )
            if name in {"translation_compile", "translation_organize"}:
                _record, project = self.translation.project(params.get("project_id"))
                if project.read()["options"]["mode"] == "agent":
                    return
            lookup = self.settings.pricing_lookup(
                connection_id=params.get("connection_id") if explicit else None,
                model=params.get("model") if explicit else None,
                explicit=explicit,
                any_connection=name == "compare_model",
            )
        if lookup is None:
            return
        from dazedtl.settings.openrouter import live_prices

        try:
            prices = live_prices(lookup["model"], lookup["host"])
        except ValueError:
            with self.backend.lock:
                active = self.settings.pricing_selection(lookup)
                cached = self.settings.connection_defaults(active, lookup["model"])
                if cached["inputRate"] is not None and cached["outputRate"] is not None:
                    return  # Retain the labeled stale quote when its route still matches.
            raise
        with self.backend.lock:
            if self.closing:
                raise ValueError(
                    "The app closed while reading prices. Try again after reopening it."
                )
            self.settings.retain_prices(lookup, prices)

    def openrouter_hosts(self, model=""):
        return self.settings.openrouter_hosts(model)

    def settings_revert(self, revision, connection_id):
        return self.settings.revert(revision, connection_id)

    def connection_save(self, **params):
        self.guided.idle()
        return self.settings.save_connection(**params)

    def connection_select(self, revision, connection_id):
        self.guided.idle()
        return self.settings.select(revision, connection_id)

    def connection_check(self, revision, connection_id):
        self.guided.idle()
        return self.settings.check_connection(revision, connection_id)

    def connection_effort_check(self, connection_id, model, level):
        return self.settings.check_effort(connection_id, model, level)

    def connection_usage(self, connection_id):
        return self.settings.connection_usage(connection_id)

    def connection_remove(self, revision, connection_id, unfinished):
        self.guided.idle()
        return self.settings.remove_connection(revision, connection_id, unfinished)


def routes(app):
    """Each method's handler and the view that shapes its result."""
    methods = {
        "workspace_snapshot": (app.snapshot, lambda value, _params: value),
        "workspace_recheck": (app.recheck, lambda value, _params: value),
        "project_languages_lock": (
            app.project_languages_lock,
            lambda value, _params: value,
        ),
        **{
            name: (getattr(app, name), lambda value, _params: views.application(value))
            for name in (
                "open_project",
                "select_project",
                "locate_project",
                "remove_project",
                "navigate",
                "project_method",
                "project_languages",
                "originals_stop",
            )
        },
        **{
            name: (getattr(app, name), lambda value, _params: views.settings(value))
            for name in (
                "settings_get",
                "settings_save",
                "settings_revert",
                "connection_save",
                "connection_select",
                "connection_check",
                "connection_remove",
            )
        },
        "connection_usage": (app.connection_usage, lambda value, _params: value),
        "connection_effort_check": (
            app.connection_effort_check,
            lambda value, _params: value,
        ),
        "settings_draft": (app.settings_draft, lambda value, _params: value),
        "settings_publishing": (
            app.settings_publishing,
            lambda value, _params: views.settings(value),
        ),
        "project_game_update": (app.project_game_update, lambda value, _params: value),
        "settings_window_title": (
            app.settings_window_title,
            lambda value, _params: value,
        ),
        "settings_model_defaults": (
            app.settings_model_defaults,
            lambda value, _params: value,
        ),
        "openrouter_hosts": (
            app.openrouter_hosts,
            lambda value, _params: views.openrouter_hosts(value),
        ),
        "guided_phase_select": (
            app.guided.phase_select,
            lambda value, params: views.guided(value, params["project_id"]),
        ),
        "guided_preview": (
            app.guided.preview,
            lambda value, _params: views.preview(value),
        ),
        **{
            "guided_" + name: (
                getattr(app.guided, name),
                lambda value, _params: views.job(value),
            )
            for name in ("execute", "answer", "stop", "resume")
        },
        "guided_output_folder": (
            app.guided.output_folder,
            lambda value, _params: value,
        ),
        "guided_release_destination": (
            app.guided.release_destination,
            lambda value, _params: value,
        ),
        "guided_payload": (app.guided.payload, lambda value, _params: value),
        "guided_name_results": (app.guided.name_results, lambda value, _params: value),
        "guided_discard_preparation": (
            app.guided.discard_preparation,
            lambda value, _params: value,
        ),
        "guided_settle_empty_estimate": (
            app.guided.settle_empty_estimate,
            lambda value, _params: {**value, "run": views.job(value["run"])},
        ),
        "guided_full_estimate": (
            app.guided.full_estimate.start,
            lambda value, _params: views.job(value),
        ),
        "guided_provider_details": (
            app.guided.provider_details,
            lambda value, _params: value,
        ),
        "compare_state": (app.guided.compare.state, lambda value, _params: value),
        "compare_estimate": (
            app.guided.compare.estimate,
            lambda value, _params: views.job(value),
        ),
        "compare_translate": (
            app.guided.compare.translate,
            lambda value, _params: views.job(value),
        ),
        "compare_marks": (app.guided.compare.marks, lambda value, _params: value),
        "compare_request": (app.guided.compare.request, lambda value, _params: value),
        "compare_model": (app.guided.compare.model, lambda value, _params: value),
        "compare_use": (app.guided.compare.use, lambda value, _params: value),
        "compare_stop": (
            app.guided.compare.stop,
            lambda value, _params: views.job(value),
        ),
        "guided_batch_cancel_preview": (
            app.guided.batch_cancel_preview,
            lambda value, _params: value,
        ),
        "guided_batch_cancel": (app.guided.batch_cancel, lambda value, _params: value),
        "guided_batch_collect": (
            app.guided.batch_collect,
            lambda value, _params: views.job(value),
        ),
        "translation_speakers": (
            app.guided.speakers,
            lambda value, _params: views.speaker_scan(value),
        ),
        **{
            "guided_" + name: (getattr(app.guided, name), lambda value, _params: value)
            for name in (
                "position",
                "options_draft",
                "save_options",
                "apply_speakers",
                "form",
                "context_status",
                "context_review",
                "reference_add",
                "reference_remove",
                "event_text_request",
                "event_text_apply",
                "event_text_view",
                "event_text_picker",
                "comparisons_review",
            )
        },
        "guided_skill": (app.guided_skill, lambda value, _params: value),
        # A copied task's worker and orchestrator, through the project helper.
        "guided_task": (app.guided_task, lambda value, _params: value),
        "assistant_task_dismiss": (
            app.assistant_task_dismiss,
            lambda value, _params: value,
        ),
        "guided_draft": (app.guided.draft, lambda value, _params: value),
        "guided_save_documents": (
            app.guided.save_documents,
            lambda value, _params: views.documents_saved(value),
        ),
    }
    for name in (
        "state",
        "save",
        "draft",
        "documents",
        "save_document",
        "prepare",
        "game_version",
        "backups",
        "word_spacing",
        "window_title",
        "hook_probes",
        "launch_check",
        "screen_proof",
        "update_task",
        "release",
        "compile",
        "organize",
        "run",
        "brief",
        "request",
        "results",
        "start",
        "stop",
        "accept",
        "decline",
        "finish",
        "reestimate",
        "translator_prompt",
        "review",
        "progress",
        "feedback",
        "operation",
        "attach_batch",
        "resolve_uncertain",
        "identify",
        "legacy",
    ):
        methods["translation_" + name] = (
            getattr(app.translation, name),
            lambda value, _params: value,
        )
    # A worker's next request, and a request a worker holds handed back.
    methods["translation_next"] = (
        app.translation.next_request,
        lambda value, _params: value,
    )
    methods["translation_release_request"] = (
        app.translation.release_request,
        lambda value, _params: value,
    )
    # The orchestrator's phases and their workers (translation/phases).
    for name, function in (
        ("orchestrate", app.translation.orchestrate),
        ("phase_brief", app.translation.phase_brief),
        ("phase_finish", app.translation.phase_finish),
        ("phase_release", app.translation.phase_release),
    ):
        methods["translation_" + name] = (function, lambda value, _params: value)
    for name in ("state", "list", "update", "preview"):
        methods["images_" + name] = (
            getattr(app.images, name),
            lambda value, _params: value,
        )
    # Absent from the helper's methods: only the user starts a project over.
    methods["project_start_over"] = (
        app.translation.start_over,
        lambda value, _params: value,
    )
    methods["project_checkpoints"] = (
        app.translation.checkpoints,
        lambda value, _params: value,
    )
    methods["project_runs"] = (
        app.translation.runs,
        lambda value, _params: value,
    )
    for name, function in (
        ("export", app.exchange.export),
        ("preview", app.exchange.preview),
        ("import", app.exchange.apply),
    ):
        methods["project_translation_" + name] = (
            function,
            lambda value, _params: value,
        )
    methods["project_run_diagnostics"] = (
        app.guided.diagnostics,
        lambda value, _params: value,
    )
    for name, function in (
        ("lines_files", app.exchange.files),
        ("lines", app.exchange.rows),
        ("line", app.exchange.line),
        ("line_save", app.exchange.edit),
        ("lines_hand", app.line_tasks.hand),
        ("lines_copy", app.line_tasks.copy),
        ("lines_cancel", app.line_tasks.cancel),
    ):
        methods["project_" + name] = (function, lambda value, _params: value)
    # The helper's `lines`, by which the assistant translates them.
    methods["lines_task"] = (app.line_tasks.ask, lambda value, _params: value)
    methods["manual_load"] = (app.manual.load, lambda value, _params: value)
    methods["manual_example"] = (app.manual.example, lambda value, _params: value)
    methods["manual_estimate"] = (app.manual.estimate, lambda value, _params: value)
    methods["manual_gameupdate"] = (
        app.manual.gameupdate,
        lambda value, _params: value,
    )
    methods["project_checkpoint_changes"] = (
        app.translation.checkpoint_changes,
        lambda value, _params: value,
    )
    methods["project_checkpoint"] = (
        app.translation.checkpoint,
        lambda value, _params: value,
    )
    # The picture of a look, beside the problem the assistant reported with
    # the finished build; absent from the helper's methods too.
    methods["project_launch_picture"] = (
        app.translation.launch_picture,
        lambda value, _params: value,
    )
    # Absent from the helper's methods too: Release is the user's.
    for name, function in (
        ("form", app.translation.releases.save_form),
        ("destination", app.translation.releases.destination),
        ("preview", app.translation.releases.preview),
        ("build", app.translation.releases.build),
    ):
        methods["project_release_" + name] = (function, lambda value, _params: value)
    methods["translation_images"] = (
        app.translation_images,
        lambda value, _params: value,
    )
    methods["translation_movies"] = (
        app.translation_movies,
        lambda value, _params: value,
    )
    for name in ("state", "update", "action", "poster", "playable"):
        methods["movies_" + name] = (
            getattr(app.movies, name),
            lambda value, _params: value,
        )
    methods["translation_qa"] = (app.translation_qa, lambda value, _params: value)
    methods["translation_qa_check"] = (
        app.translation_qa_check,
        lambda value, _params: value,
    )
    methods["guided_qa_size"] = (app.text_qa.size, lambda value, _params: value)
    # Absent from the helper's methods: only the user starts QA over.
    methods["guided_qa_start_over"] = (
        app.text_qa.start_over,
        lambda value, _params: value,
    )
    methods["translation_playtest"] = (
        app.translation_playtest,
        lambda value, _params: value,
    )
    methods["guided_playtest_capture"] = (
        app.playtest.capture,
        lambda value, _params: value,
    )
    methods["images_action"] = (
        app.images_action,
        lambda value, _params: views.image_action(value),
    )
    for name in ("adopt", "start_over"):
        methods["images_" + name] = (
            getattr(app.images, name),
            lambda value, _params: value,
        )
        methods["plugins_" + name] = (
            getattr(app.plugins, name),
            lambda value, _params: value,
        )
    methods["plugins_action"] = (app.plugins_action, lambda value, _params: value)
    methods["plugins_state"] = (app.plugins.state, lambda value, _params: value)
    methods["plugins_capture"] = (app.plugins.capture, lambda value, _params: value)
    methods["plugins_task"] = (app.plugins_task, lambda value, _params: value)
    methods["plugins_apply"] = (app.plugins_apply, lambda value, _params: value)
    methods["plugins_continue"] = (
        app.plugins.continue_task,
        lambda value, _params: value,
    )
    for name in ("state", "save", "action"):
        methods["images_editor_" + name] = (
            getattr(app.image_editor, name),
            lambda value, _params: value,
        )
    for name in ("state", "preview", "start", "action"):
        methods["images_editor_translation_" + name] = (
            getattr(app.image_native, name),
            lambda value, _params: value,
        )
    return methods


def dispatcher(app, check=False):
    """Run methods by name; check validates both sides against the contracts."""
    methods = routes(app)
    if set(methods) != set(METHODS):
        raise RuntimeError("The application API does not match its contracts.")
    checks = None
    if check:
        # Validation needs pydantic, which normal runs never load.
        from dazedtl.api.contracts import validation as checks

    def run(name, params):
        # No request records a game's original files, which takes minutes on
        # a big game while every other request waits.
        token = game_write.requesting.set(True)
        try:
            return _run(name, params)
        finally:
            game_write.requesting.reset(token)

    def _run(name, params):
        handler, present = methods[name]
        app.prepare_model_pricing(name, params)
        # These provider lookups run without the engine context lock, so a slow
        # one cannot hold navigation behind a pending mutation. Price and host
        # lookups stay read-only; a connection check is the one that refreshes
        # the shared observations. An effort check may wait some seconds on
        # a local server loading its model.
        if name in {
            "connection_check",
            "connection_effort_check",
            "openrouter_hosts",
            "settings_model_defaults",
        }:
            return present(handler(**params), params)
        # Previews only read image files and run on the preview workers, which
        # must not enter the engine context: it redirects stdout process-wide.
        if name in CONCURRENT:
            return present(handler(**params), params)
        with (
            app.backend.context(),
            app.translation.engine.context(),
            app.reading(params),
        ):
            if app.closing:
                raise ValueError(
                    "The app is closing. Reopen it to resume saved project work."
                )
            value = present(handler(**params), params)
        if name in {
            "settings_save",
            "connection_save",
            "connection_select",
            "compare_use",
        }:
            app.resolve_batch_support(persist=True)
        return value

    def dispatch(name, params):
        if name not in methods:
            raise ValueError("Unknown project operation.")
        if checks:
            checks.check_request(name, params)
        value = run(name, params)
        if checks:
            checks.check_response(name, value)
        return value

    return dispatch


def assistant_dispatch(app, dispatch):
    """The project helper's requests; each Assistant-led one also notes that
    the user's assistant reached its project, whether or not it succeeds."""

    def run(name, params):
        request = assistant_request.set(True)
        try:
            return dispatch(name, params)
        finally:
            assistant_request.reset(request)
            if name.startswith("translation_") and not app.closing:
                app.translation.contacted(params.get("project_id"))

    return run


def reply_line(response):
    """A reply as the one line Electron reads it by.

    Its reader (node:readline) also ends a line at U+2028 and U+2029, which
    game text may hold and JSON leaves as they are, so both are written
    escaped: the same value, and a reply that arrives whole.
    """
    return (
        json.dumps(response, ensure_ascii=False)
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def serve(args, diagnostics):
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    app = Application(args.workspace, not args.offline, diagnostics.failure)
    dispatch = dispatcher(app, os.environ.get("DAZEDTL_CHECK_CONTRACTS") == "1")
    local = LocalAPI(
        app.workspace,
        PROTOCOL["version"],
        assistant_dispatch(app, dispatch),
        diagnostics.failure,
        app.explain,
    )
    # Electron matches replies by id, so previews may answer out of order
    # while the loop keeps reading; every other request still runs in turn.
    previews = ThreadPoolExecutor(PREVIEW_WORKERS, thread_name_prefix="preview")
    output = threading.Lock()
    hangs = Watchdog(
        REQUEST_STALL_SECONDS,
        lambda state, request, seconds, frame: diagnostics.hang(
            "backend." + state,
            seconds,
            diagnostics.stack(frame),
            operation=request[0],
            request_id=request[1],
        ),
    )

    def respond(response):
        line = reply_line(response)
        with output:
            print(line, file=RPC_OUTPUT, flush=True)

    def answer(request):
        try:
            if not isinstance(request, dict):
                request = {}
                raise ValueError("Application requests must be objects.")
            if request.get("version") != PROTOCOL["version"]:
                return {
                    "id": request.get("id"),
                    "version": PROTOCOL["version"],
                    "error": {
                        "code": "protocol",
                        "message": "The application and backend versions do not match. Restart after updating.",
                    },
                }
            name = request.get("method")
            if not isinstance(name, str) or name not in METHODS:
                raise ValueError("Unknown application operation.")
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("Application parameters must be an object.")
            return {
                "id": request.get("id"),
                "version": PROTOCOL["version"],
                "result": dispatch(name, params),
            }
        except Exception as exc:  # noqa: BLE001
            error = app.explain(
                exc, request.get("params") if isinstance(request, dict) else None
            )
            # Validation and missing-file messages reach the user as written;
            # only failures shown as a generic message need a diagnostic trail.
            if error["code"] in {"internal", "storage"}:
                name = request.get("method")
                operation = (
                    name if isinstance(name, str) and name in METHODS else "native"
                )
                diagnostics.failure(exc, operation, request.get("id"))
            return {
                "id": request.get("id"),
                "version": PROTOCOL["version"],
                "error": error,
            }

    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except ValueError as exc:
                diagnostics.failure(exc, "native", None)
                respond(
                    {
                        "id": None,
                        "version": PROTOCOL["version"],
                        "error": views.error(exc),
                    }
                )
                continue
            if (
                isinstance(request, dict)
                and request.get("method") in CONCURRENT
                and request.get("version") == PROTOCOL["version"]
            ):
                previews.submit(lambda request=request: respond(answer(request)))
            else:
                name = request.get("method") if isinstance(request, dict) else None
                hangs.busy(
                    (
                        name if isinstance(name, str) and name in METHODS else "native",
                        request.get("id") if isinstance(request, dict) else None,
                    )
                )
                try:
                    respond(answer(request))
                finally:
                    hangs.idle()
    finally:
        app.closing = True
        previews.shutdown(cancel_futures=True)
        app.guided.batch_monitor.close()
        local.close()
        app.translation.jobs.close()
        original_record.close()
        derived.close()
        app.images.close()
        app.movies.close()
        try:
            app.backend.close()
        finally:
            app.workspace_lock.close()


def main():
    # Requests arrive on standard input; children must not inherit that pipe.
    sys.stdin = private_stdin()
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--diagnostics-directory", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    directory = Path(args.diagnostics_directory or args.workspace / "diagnostics")
    diagnostics = Diagnostics(directory, root, ENGINE_ROOT)
    # Workers record their own stalls there.
    os.environ[FOLDER] = str(directory.resolve())
    try:
        if (
            platform.python_version()
            != (root / "scripts/python-version").read_text().strip()
        ):
            print("DAZEDTL_ERROR runtime_version", file=sys.stderr, flush=True)
            return 1
        # Off the way of the first request; nothing waits for it.
        threading.Thread(
            target=system.prune_bytecode, name="prune-bytecode", daemon=True
        ).start()
        serve(args, diagnostics)
        return 0
    except Exception as exc:  # noqa: BLE001
        diagnostics.failure(exc)
        code = getattr(exc, "code", "internal")
        if code not in {
            "workspace_newer",
            "workspace_locked",
            "workspace_invalid",
            "workspace_upgrade",
            "workspace_backup",
        }:
            code = "internal"
        print("DAZEDTL_ERROR " + code, file=sys.stderr, flush=True)
        return 1
    finally:
        diagnostics.close()


if __name__ == "__main__":
    sys.exit(main())
