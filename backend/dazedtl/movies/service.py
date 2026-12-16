"""Movie subtitles for one project: the movies a game plays, which of them
hold words players need, their timed lines and their translation, and
putting them in the game.

The steps are the Images steps' (Investigate, Choose, Translate, Apply):
an assistant's investigation finds the movies with words and checks
whether this game can show subtitles itself, the user chooses the movies,
an assistant's subtitle task writes each chosen movie's lines, and Apply
puts them in the game, shown by the game through DazedTL's add-on where the
game can (addon), else drawn into a copy of the movie (media.draw).

Long work never runs inside a request: reading movies, hearing them,
saving their stills and drawing copies run on one worker per project, which
writes only DazedTL's own folder in the game (WORK). Apply writes the game
inside a request, through the game-write gateway, from copies the worker
drew beforehand, so its checkpoint holds exactly what it changed.

A movie Apply drew into keeps its original in WORK/originals, from which
every later drawing starts and Restore puts it back.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from dazedtl import system
from dazedtl.languages import tag
from dazedtl.settings import language_pair
from dazedtl.storage import write_bytes, write_json
from dazedtl.translation.files import digest, project_path, read_json
from dazedtl.translation.helper_command import helper_command, task_opening

from . import addon, media, speech, subtitles, tools

WORK = ".dazedtl/movies"
VERSION = 1
ASSISTANT_STEPS = ("status", "scan", "investigate", "translate", "apply")
WORDS = ("speech", "printed", "both", "none")
SHOWN = ("game", "drawn")
# Folders no movie of the game's own sits in.
SKIPPED = {".git", ".dazedtl", "save", "saves", "locales", "swiftshader"}
# A reason or note stays one short line; a user's note a short paragraph.
REASON_LIMIT = 300
NOTE_LIMIT = 4000
STILL_EVERY = 2.0
REPORT_LIMIT = 8 * 1024 * 1024
# What the user hears when the game can show subtitles itself, or can't.
SHOWN_BY_GAME = (
    "The game shows the subtitles itself: DazedTL's add-on draws them over each movie, "
    "so the movie files stay as they are."
)
DRAWN_IN = "The subtitles are drawn into a copy of each movie, since this game can't show them itself."
GUIDED_STEPS = (
    "Only an Assistant-led project's assistant takes the movie steps itself. In Guided the user copies "
    "the movie tasks and applies the subtitles in the Images task's Movies view, and the helper gives "
    "its assistant --status, which reads the report you saved, --listen and --stills."
)
USER_CHOSE = (
    "The user chose the movies themselves, so DazedTL no longer reads this investigation's "
    "report. Don't investigate the movies again; movies --status names the next step."
)


def now():
    return datetime.now(UTC).isoformat()


def _line(value, label, limit=REASON_LIMIT):
    if not isinstance(value, str) or len(value) > limit or "\n" in value.strip():
        raise ValueError(f"{label} must be one line of at most {limit} characters.")
    return value.strip()


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _lines_digest(lines, shown):
    return digest({"shown": shown, "lines": lines})


def applied_files(root):
    """The game files that are the applied subtitles of the game at `root`,
    which its Release ships: each applied movie's subtitle file where the
    game shows them, else the movie drawn into, while the game still holds
    it as Apply left it. DazedTL's add-on is one of its own plugins there."""
    root = Path(root)
    path = project_path(root, WORK + "/state.json", exists=False)
    value = read_json(path) if path.is_file() else None
    if not isinstance(value, dict) or value.get("version") != VERSION:
        return []
    found = []
    for relative, entry in sorted((value.get("movies") or {}).items()):
        applied = entry.get("applied")
        if not applied:
            continue
        # A movie drawn into is no longer the one the game came with.
        drawn = applied.get("hash") != entry.get("original")
        name = relative if drawn else addon.subtitle_file(relative)
        file = project_path(root, name, exists=False)
        if not file.is_file():
            continue
        if drawn:
            # As _scan knows a movie unchanged, without reading it whole.
            stat = file.stat()
            if (entry.get("hash"), entry.get("size"), entry.get("mtime")) != (
                applied.get("hash"),
                stat.st_size,
                stat.st_mtime,
            ):
                continue
        found.append(name)
    return found


class Foreign(ValueError):
    """Movie work another project saved in this game folder, which this one
    uses only once the user chooses to (adopt)."""


class Worker:
    """One thread per project that runs its long movie work in turn."""

    def __init__(self):
        self.queue = deque()
        self.running = None
        self.errors = {}
        self.stop = threading.Event()
        self.thread = None
        self.lock = threading.Lock()

    def add(self, key, label, work):
        """Queues `work` under `key`, a text such as "draw:movies/op.webm",
        unless work under that key is already queued or running."""
        with self.lock:
            if key == (self.running or {}).get("key") or any(
                item["key"] == key for item in self.queue
            ):
                return
            self.queue.append({"key": key, "label": label, "work": work})
            self.errors.pop(key, None)
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(
                    target=self._run, daemon=True, name="movies"
                )
                self.thread.start()

    def failed(self, key):
        """Why the last work under `key` failed, taken once, or ""."""
        with self.lock:
            return self.errors.pop(key, "")

    def busy(self, key=None):
        with self.lock:
            items = ([self.running] if self.running else []) + list(self.queue)
            return any(key is None or item["key"] == key for item in items)

    def view(self):
        with self.lock:
            return {
                "running": (self.running or {}).get("label", ""),
                "waiting": [item["label"] for item in self.queue],
                "errors": dict(self.errors),
            }

    def _run(self):
        while not self.stop.is_set():
            with self.lock:
                if not self.queue:
                    self.running = None
                    return
                self.running = self.queue.popleft()
            try:
                self.running["work"]()
            except Exception as exc:  # noqa: BLE001 - reported to the user
                with self.lock:
                    self.errors[self.running["key"]] = str(exc) or type(exc).__name__
        with self.lock:
            self.running = None


class MovieService:
    def __init__(self, projects, translation, settings, backend):
        self.projects, self.translation, self.settings, self.backend = (
            projects,
            translation,
            settings,
            backend,
        )
        self.lock = threading.RLock()
        self.workers = {}

    def close(self):
        for worker in self.workers.values():
            worker.stop.set()

    # ------------------------------------------------------------ records

    def record(self, project_id):
        project = self.projects.get(project_id)
        root = Path(project["source"]).resolve(strict=True)
        if not root.is_dir() or root == root.parent:
            raise ValueError("The selected game folder is unavailable.")
        return project, root

    def _work(self, root, relative=""):
        return project_path(
            root, WORK + ("/" + relative if relative else ""), exists=False
        )

    def _load(self, project_id):
        _project, root = self.record(project_id)
        path = self._work(root, "state.json")
        value = read_json(path) if path.is_file() else None
        if not isinstance(value, dict) or value.get("version") != VERSION:
            value = None
        if value is not None and value.get("projectId") != project_id:
            raise Foreign(
                "Movie work in this game folder was saved by another project. "
                "Use this work keeps it for this project."
            )
        return value or {
            "version": VERSION,
            "projectId": project_id,
            "scanned": "",
            "movies": {},
            "method": None,
            "investigation": {"status": "idle"},
            "subtitling": {"status": "idle"},
        }

    def _save(self, project_id, value):
        _project, root = self.record(project_id)
        write_json(self._work(root, "state.json"), value)

    def _worker(self, project_id):
        worker = self.workers.get(project_id)
        if worker is None:
            worker = self.workers[project_id] = Worker()
        return worker

    def _engine(self, project_id):
        return self.record(project_id)[0].get("engine", "")

    def _prefix(self, project_id, root):
        return addon.web(root) if self._engine(project_id) in addon.ENGINES else None

    def _shown(self, project_id, root, value):
        """How this game shows its subtitles: the investigation's finding,
        else what its engine allows."""
        if value.get("method"):
            return value["method"]["shown"]
        return "game" if self._prefix(project_id, root) is not None else "drawn"

    def _language(self, root):
        pair = language_pair.pair(self.settings, root)
        return pair, (tag(pair["source"]) or "ja").split("-")[0]

    # ------------------------------------------------------------- scanning

    def _files(self, root):
        found = []
        for folder, names, files in os.walk(root):
            names[:] = sorted(name for name in names if name.casefold() not in SKIPPED)
            for name in sorted(files):
                path = Path(folder) / name
                if media.is_movie(path) and path.is_file() and not path.is_symlink():
                    found.append(path.relative_to(root).as_posix())
        return found

    def _scan(self, project_id):
        """Lists the game's movies and reads each new or changed one,
        keeping what was found of each unchanged one."""
        _project, root = self.record(project_id)
        with self.lock:
            known = self._load(project_id)["movies"]
        found = {}
        for relative in self._files(root):
            path = root / relative
            stat = path.stat()
            entry = dict(known.get(relative) or {})
            if (
                entry.get("size") == stat.st_size
                and entry.get("mtime") == stat.st_mtime
            ):
                found[relative] = entry
                continue
            current = _hash(path)
            applied = entry.get("applied") or {}
            if current not in {entry.get("original"), applied.get("hash")}:
                # A new movie, or one the game changed: read it again. One
                # ffmpeg can't read is left out, so the rest still list.
                try:
                    info = media.probe(path).view()
                except media.MediaError:
                    continue
                entry = {
                    **entry,
                    "original": current,
                    "info": info,
                    "applied": None,
                }
                if not entry.get("lines"):
                    entry.pop("lines", None)
            entry.update(size=stat.st_size, mtime=stat.st_mtime, hash=current)
            found[relative] = entry
        with self.lock:
            value = self._load(project_id)
            value["movies"] = {
                relative: {**(value["movies"].get(relative) or {}), **entry}
                for relative, entry in found.items()
            }
            value["scanned"] = now()
            self._save(project_id, value)
        for relative, entry in found.items():
            self._poster(root, relative, entry)

    def _poster(self, root, relative, entry):
        path = self._work(root, f"posters/{entry['original']}.jpg")
        if path.is_file():
            return
        original = self._source(root, entry, relative)
        if original is None:
            return
        at = min(max(entry["info"]["duration"] * 0.25, 0.0), 10.0)
        write_bytes(path, media.poster(original, at))

    def _source(self, root, entry, relative):
        """The movie as the game had it: its kept original once Apply drew
        into it, else the game's file while it is still that movie."""
        kept = self._work(root, f"originals/{entry['original']}")
        if kept.is_file():
            return kept
        path = root / relative
        if not path.is_file():
            raise ValueError(
                f"{relative} is no longer in the game; let DazedTL read the movies again."
            )
        return path

    # ---------------------------------------------------------------- views

    def _status(self, entry, shown):
        if entry.get("skipped"):
            return "skipped"
        lines = entry.get("lines")
        if not lines:
            return "not_started"
        applied = entry.get("applied") or {}
        if applied.get("digest") == _lines_digest(lines, shown):
            return "applied"
        return "ready"

    def _chosen(self, entry):
        if entry.get("chosen") is not None:
            return entry["chosen"]
        return entry.get("words") in {"speech", "printed", "both"}

    def state(self, project_id):
        _project, root = self.record(project_id)
        foreign = False
        with self.lock:
            try:
                value = self._load(project_id)
            except Foreign:
                # Shown as no work of this project's until the user uses it.
                foreign = True
                value = {
                    "scanned": "",
                    "movies": {},
                    "method": None,
                    "investigation": {"status": "idle"},
                    "subtitling": {"status": "idle"},
                }
        shown = self._shown(project_id, root, value)
        worker = self._worker(project_id)
        pair, _code = self._language(root)
        movies = []
        for relative, entry in sorted(value["movies"].items()):
            lines = entry.get("lines") or []
            movies.append(
                {
                    "path": relative,
                    "folder": PurePosixPath(relative).parent.as_posix(),
                    "info": entry.get("info"),
                    "words": entry.get("words"),
                    "reason": entry.get("reason", ""),
                    "recommended": entry.get("words") in {"speech", "printed", "both"},
                    "chosen": self._chosen(entry),
                    "status": self._status(entry, shown),
                    "skipped": entry.get("skipped", ""),
                    "lines": lines,
                    "heard": sum(1 for line in lines if line.get("heard")),
                    "note": entry.get("note", ""),
                    "poster": bool(entry.get("original"))
                    and self._work(root, f"posters/{entry['original']}.jpg").is_file(),
                    "drawing": worker.busy("draw:" + relative),
                }
            )
        chosen = [movie for movie in movies if movie["chosen"]]
        counts = {
            "movies": len(movies),
            "recommended": sum(movie["recommended"] for movie in movies),
            "chosen": len(chosen),
            "notStarted": sum(movie["status"] == "not_started" for movie in chosen),
            "ready": sum(movie["status"] == "ready" for movie in chosen),
            "applied": sum(movie["status"] == "applied" for movie in chosen),
            "skipped": sum(movie["status"] == "skipped" for movie in chosen),
            "noted": sum(bool(movie["note"].strip()) for movie in chosen),
        }
        return {
            "foreign": foreign,
            "scanned": value["scanned"],
            "movies": movies,
            "counts": counts,
            "shown": shown,
            "shownChecked": bool(value.get("method")),
            "shownReason": (value.get("method") or {}).get("reason", ""),
            "addon": self._prefix(project_id, root) is not None,
            "investigation": value["investigation"],
            "subtitling": value["subtitling"],
            "step": self._step(value, counts),
            "work": worker.view(),
            "languages": {"source": pair["source"], "target": pair["target"]},
            "speech": {
                "missing": bool(tools.missing("speech")),
                "size": tools.size("speech"),
            },
        }

    def _step(self, value, counts):
        if not value["scanned"]:
            return "scan"
        if not value["movies"]:
            # A game without movies needs nothing more.
            return "done"
        # Ticking movies before an investigation chooses them instead.
        ticked = any(entry.get("chosen") is True for entry in value["movies"].values())
        if value["investigation"]["status"] not in {"done", "stopped"} and not ticked:
            return "investigate"
        if value["subtitling"]["status"] == "idle" and counts["notStarted"]:
            return "choose"
        if value["subtitling"]["status"] == "waiting" or counts["notStarted"]:
            return "translate"
        if counts["ready"]:
            return "apply"
        return "done"

    def progress_units(self, project_id):
        """The movie steps as the records an Assistant-led progress report
        counts: each chosen movie counts until its subtitles are in the game,
        except one its subtitling skipped, and the list is complete once the
        movies to subtitle are chosen."""
        state = self.state(project_id)
        units = []
        for movie in state["movies"]:
            if not movie["chosen"] or movie["status"] == "skipped":
                continue
            unit = {"id": movie["path"], "source": movie["path"], "translation": None}
            if movie["status"] == "applied":
                unit.update(
                    translation="\n".join(
                        f"{line['start']}-{line['end']} {line['translation']}"
                        for line in movie["lines"]
                    ),
                    translated_from_sha256=hashlib.sha256(
                        movie["path"].encode("utf-8")
                    ).hexdigest(),
                )
            units.append(unit)
        return {
            "complete": state["step"] not in {"scan", "investigate"},
            "units": units,
        }

    # -------------------------------------------------------------- changes

    def update(self, project_id, changes):
        """The user's choices: which movies to subtitle, their revision notes
        and their edits to a line's translation."""
        if not isinstance(changes, dict):
            raise ValueError("Movie changes must be an object.")
        with self.lock:
            value = self._load(project_id)
            for relative, change in changes.items():
                entry = value["movies"].get(relative)
                if entry is None or not isinstance(change, dict):
                    raise ValueError(f"{relative} is not one of the game's movies.")
                if "chosen" in change:
                    if type(change["chosen"]) is not bool:
                        raise ValueError("A movie is chosen or not.")
                    entry["chosen"] = change["chosen"]
                if "note" in change:
                    if (
                        not isinstance(change["note"], str)
                        or len(change["note"]) > NOTE_LIMIT
                    ):
                        raise ValueError(
                            f"Keep a movie's note under {NOTE_LIMIT} characters."
                        )
                    entry["note"] = change["note"]
                if "translations" in change:
                    edits = change["translations"]
                    lines = [dict(line) for line in entry.get("lines") or []]
                    if not isinstance(edits, dict):
                        raise ValueError("Line edits must be an object.")
                    for index, text in edits.items():
                        if not str(index).isdigit() or int(index) >= len(lines):
                            raise ValueError(f"{relative} has no line {index}.")
                        lines[int(index)]["translation"] = text
                    entry["lines"] = [
                        line.view()
                        for line in subtitles.lines(
                            lines, (entry.get("info") or {}).get("duration")
                        )
                    ]
            self._save(project_id, value)
        self._draw_later(project_id)
        return self.state(project_id)

    # ---------------------------------------------------------------- tasks

    def action(self, project_id, action, options=None):
        options = options or {}
        if action == "scan":
            self._worker(project_id).add(
                "scan", "Reading the game's movies", lambda: self._scan(project_id)
            )
            return {"state": self.state(project_id)}
        if action == "pickup":
            self._pickup(project_id)
            return {"state": self.state(project_id)}
        if action == "choose_myself":
            with self.lock:
                value = self._load(project_id)
                value["investigation"] = {**value["investigation"], "status": "stopped"}
                self._save(project_id, value)
            return {"state": self.state(project_id)}
        if action in {"investigation_task", "subtitle_task"}:
            task = self._task(
                project_id,
                "investigation" if action == "investigation_task" else "subtitling",
            )
            return {"text": task["text"], "state": self.state(project_id)}
        if action == "apply":
            return {"result": self._apply(project_id), "state": self.state(project_id)}
        if action == "restore":
            return {
                "result": self._restore(project_id, options.get("movies")),
                "state": self.state(project_id),
            }
        if action == "adopt":
            _project, root = self.record(project_id)
            path = self._work(root, "state.json")
            value = read_json(path)
            value["projectId"] = project_id
            write_json(path, value)
            return {"state": self.state(project_id)}
        raise ValueError(f"Unknown movie action: {action}.")

    def _task(self, project_id, kind, own=False):
        """Saves a request for `kind`, investigation or subtitling, and its
        task text; the report it waits for goes where the text says."""
        self._pickup(project_id)
        _project, root = self.record(project_id)
        with self.lock:
            value = self._load(project_id)
            if not value["scanned"]:
                raise ValueError(
                    "DazedTL is still reading the game's movies; try again once it lists them."
                )
            movies = sorted(value["movies"])
            if kind == "subtitling":
                movies = [
                    relative
                    for relative in movies
                    if self._chosen(value["movies"][relative])
                    and (
                        not value["movies"][relative].get("lines")
                        or value["movies"][relative].get("note", "").strip()
                    )
                    and not value["movies"][relative].get("skipped")
                ]
            if not movies:
                raise ValueError(
                    "The game has no movies to investigate."
                    if kind == "investigation"
                    else "Every chosen movie has its lines; write a note in Compare for what to change."
                )
            request_id = uuid.uuid4().hex[:12]
            report = f"{WORK}/reports/{kind}-{request_id}.json"
            request = {
                "version": VERSION,
                "kind": kind,
                "id": request_id,
                "projectId": project_id,
                "movies": movies,
                "report": report,
                "created": now(),
            }
            write_json(self._work(root, f"requests/{request_id}.json"), request)
            # The assistant saves its report there.
            self._work(root, "reports").mkdir(parents=True, exist_ok=True)
            value[kind] = {"status": "waiting", "request": request_id, "report": report}
            self._save(project_id, value)
        text = (
            "" if own else task_opening(root, read_only=kind == "investigation")
        ) + self._text(project_id, root, value, request)
        path = self._work(root, f"requests/{request_id}.md")
        write_bytes(path, text.encode("utf-8"))
        return {"text": text, "path": path, "report": report}

    def _text(self, project_id, root, value, request):
        pair, _code = self._language(root)
        command = helper_command(self.translation.workspace, project_id, "movies")
        engine = self._engine(project_id)
        listed = "\n".join(
            f"- {relative} ({subtitles.stamp((value['movies'][relative].get('info') or {}).get('duration', 0))})"
            for relative in request["movies"]
        )
        source, target = pair["source"], pair["target"]
        if request["kind"] == "investigation":
            example = {
                "requestId": request["id"],
                "method": {"shown": "game", "reason": "one line on what you checked"},
                "movies": {
                    request["movies"][0]: {"words": "both", "reason": "one line"}
                },
                "complete": True,
            }
            check = (
                "This game is RPG Maker MV or MZ, so DazedTL can show subtitles over its movies with its own plugin, "
                "DazedTL_MovieSubtitles, which reads movies/<name>.vtt as the engine plays movies/<name>.webm or .mp4. "
                "Check that the game plays its movies through the engine's own player: search js/plugins.js and js/plugins "
                "for plugins that replace Graphics.playVideo, Graphics._playVideo, Video.play or the Play Movie command, "
                'or play movies in a window or element of their own. If it does, report shown "game"; if a plugin plays '
                'them its own way, report "drawn" with the plugin\'s name, and DazedTL draws the subtitles into copies instead.'
                if self._prefix(project_id, root) is not None
                else f"This game's engine ({engine or 'not known'}) has no add-on of DazedTL's that shows subtitles over its "
                'movies yet, so report shown "drawn": DazedTL draws the subtitles into a copy of each movie, in its own format.'
            )
            return (
                "# Movie subtitles: investigation\n\n"
                "Find which of this game's movies hold words players need, and check how the game can show subtitles. "
                "Don't change any game file.\n\n"
                f"Movies:\n{listed}\n\n"
                f"1. For each movie, save still frames with `{command} --stills <movie>` and look at them for printed "
                f"{source} text, such as lyrics, credits or a title. If it has sound, listen with `{command} --listen <movie>`, "
                "which prints the lines a speech model on this computer hears"
                + (
                    f" and downloads that model once ({tools.size('speech')})"
                    if tools.missing("speech")
                    else ""
                )
                + ". Treat what it hears as a draft: it invents words over music alone.\n"
                '2. Report each movie\'s words: "speech" for spoken or sung words, "printed" for printed text, "both", '
                'or "none" for a movie without words players need, such as a logo. Your words choose the movies to subtitle.\n'
                f"3. {check}\n\n"
                f"Save the report as JSON at {request['report']} in the game folder, then run `{command} --status`, "
                "which reads it and names any problem to fix:\n\n"
                + json.dumps(example, ensure_ascii=False, indent=2)
                + "\n"
            )
        notes = [
            f"- {relative}: {value['movies'][relative]['note'].strip()}"
            for relative in request["movies"]
            if value["movies"][relative].get("note", "").strip()
        ]
        example = {
            "requestId": request["id"],
            "movies": {
                request["movies"][0]: {
                    "lines": [
                        {
                            "start": 12.4,
                            "end": 16.2,
                            "source": "きらめく朝に 目を覚まして",
                            "translation": "Waking up to a sparkling morning",
                            "heard": False,
                        }
                    ]
                },
                "another/movie.mpg": {
                    "skipped": "why it can't be subtitled, in one line"
                },
            },
            "complete": True,
        }
        return (
            "# Movie subtitles: lines\n\n"
            f"Write the timed {source} lines of each movie below and their {target} translation. "
            "Don't change any game file: DazedTL puts the subtitles in the game.\n\n"
            f"Movies:\n{listed}\n\n"
            + (
                "The user asked for these changes; the report's lines for each replace its current lines, "
                f"which `{command} --status` lists:\n" + "\n".join(notes) + "\n\n"
                if notes
                else ""
            )
            + "1. Take each line's words from what the movie prints first, then from the game's files, such as a "
            f"lyrics or credits text, and only then from listening: `{command} --stills <movie> [--every <seconds>]` saves "
            f"still frames, and `{command} --listen <movie>` prints the lines a speech model on this computer hears, "
            "each with its start and end"
            + (
                f", downloading that model once ({tools.size('speech')})"
                if tools.missing("speech")
                else ""
            )
            + ". The model invents words over music alone, so drop lines nothing in the movie supports.\n"
            "2. Time each line to when its words are heard or shown, from its start to its end in seconds. Lines never "
            "overlap; each shows for at least 0.3 seconds and holds one or two rows.\n"
            f"3. Translate each line into {target} as the game's other text, with the project's glossary and context; "
            "keep a sung line short enough to read while it plays. Keep a song's title and credits as one line.\n"
            '4. Mark "heard": true on a line whose words came from listening alone, with nothing printed or in the '
            "game's files to check them against, so the user knows which lines to listen to.\n"
            "5. Report a movie you can't subtitle as skipped, with the reason in one line.\n\n"
            f"Save the report as JSON at {request['report']} in the game folder, then run `{command} --status`, which "
            "reads it and names any problem to fix:\n\n"
            + json.dumps(example, ensure_ascii=False, indent=2)
            + "\n"
        )

    def _pickup(self, project_id):
        """Reads the report a waiting task saved, once, keeping what passes
        and naming what doesn't in the task's errors."""
        _project, root = self.record(project_id)
        with self.lock:
            value = self._load(project_id)
            changed = False
            for kind in ("investigation", "subtitling"):
                task = value[kind]
                if task.get("status") not in {"waiting", "partial"}:
                    continue
                path = project_path(root, task["report"], exists=False)
                if not path.is_file():
                    continue
                stamp = path.stat().st_mtime_ns
                if task.get("read") == stamp:
                    continue
                task["read"] = stamp
                changed = True
                try:
                    report = read_json(path, limit=REPORT_LIMIT)
                    request = read_json(
                        self._work(root, f"requests/{task['request']}.json")
                    )
                    complete = self._accept(
                        project_id, root, value, kind, request, report
                    )
                    task.update(status="done" if complete else "partial", errors=[])
                except ValueError as exc:
                    task["errors"] = [str(exc)]
            if changed:
                self._save(project_id, value)
        if changed:
            self._draw_later(project_id)

    def _accept(self, project_id, root, value, kind, request, report):
        if not isinstance(report, dict) or report.get("requestId") != request["id"]:
            raise ValueError(
                f"The report must be an object with requestId {request['id']}."
            )
        found = report.get("movies")
        if not isinstance(found, dict):
            raise ValueError("The report's movies must be an object by movie path.")
        unknown = sorted(set(found) - set(request["movies"]))
        if unknown:
            raise ValueError(
                "The report names movies the task didn't list: "
                + ", ".join(unknown)
                + "."
            )
        complete = report.get("complete") is True
        if complete and set(found) != set(request["movies"]):
            missing = sorted(set(request["movies"]) - set(found))
            raise ValueError(
                "A complete report covers every listed movie; it lacks "
                + ", ".join(missing)
                + "."
            )
        changes = {}
        if kind == "investigation":
            method = report.get("method")
            if complete or method is not None:
                if not isinstance(method, dict) or method.get("shown") not in SHOWN:
                    raise ValueError(
                        'The report\'s method must say shown "game" or "drawn" with a reason.'
                    )
                if method["shown"] == "game" and self._prefix(project_id, root) is None:
                    raise ValueError(
                        "DazedTL can show subtitles over movies only in RPG Maker MV and MZ games so far; "
                        'report shown "drawn" for this game.'
                    )
                method = {
                    "shown": method["shown"],
                    "reason": _line(method.get("reason", ""), "The method's reason"),
                }
            for relative, item in found.items():
                if not isinstance(item, dict) or item.get("words") not in WORDS:
                    raise ValueError(
                        f"{relative}: words must be one of " + ", ".join(WORDS) + "."
                    )
                changes[relative] = {
                    "words": item["words"],
                    "reason": _line(item.get("reason", ""), f"{relative}'s reason"),
                }
            for relative, change in changes.items():
                value["movies"][relative].update(change)
            if method is not None:
                value["method"] = method
            return complete
        for relative, item in found.items():
            entry = value["movies"][relative]
            if not isinstance(item, dict) or ("lines" in item) == ("skipped" in item):
                raise ValueError(f"{relative}: give its lines or why it is skipped.")
            if "skipped" in item:
                changes[relative] = {
                    "skipped": _line(item["skipped"], f"{relative}'s skip reason"),
                    "lines": None,
                }
                continue
            try:
                lines = subtitles.lines(
                    item["lines"], (entry.get("info") or {}).get("duration")
                )
            except ValueError as exc:
                raise ValueError(f"{relative}: {exc}") from exc
            if not lines:
                raise ValueError(
                    f"{relative}: give at least one line, or report it skipped."
                )
            changes[relative] = {
                "lines": [line.view() for line in lines],
                "skipped": "",
                "note": "",
            }
        for relative, change in changes.items():
            value["movies"][relative].update(change)
        return complete

    # --------------------------------------------------- the assistant's tools

    def listen(self, project_id, relative):
        """The lines a speech model hears in a movie, saved by its original
        and kept, so hearing it again costs nothing."""
        _project, root = self.record(project_id)
        entry = self._entry(project_id, relative)
        path = self._work(
            root, f"heard/{entry['original']}-{tools.SPEECH_REVISION[:12]}.json"
        )
        if path.is_file():
            return {"movie": relative, "heard": read_json(path), "running": False}
        worker = self._worker(project_id)
        key = "listen:" + relative
        if not worker.busy(key) and (why := worker.failed(key)):
            raise ValueError(f"Listening to {relative} failed: {why}")
        source = self._source(root, entry, relative)
        _pair, code = self._language(root)
        worker.add(
            key,
            f"Listening to {relative}",
            lambda: write_json(
                path,
                speech.listen(
                    source, code, log=lambda _line: None, should_stop=worker.stop.is_set
                ),
            ),
        )
        return {"movie": relative, "running": True}

    def stills(self, project_id, relative, every=None):
        """Still frames of a movie every `every` seconds, in a folder the
        assistant reads."""
        every = STILL_EVERY if every is None else float(every)
        if not 0.2 <= every <= 60:
            raise ValueError("Save a still every 0.2 to 60 seconds.")
        _project, root = self.record(project_id)
        entry = self._entry(project_id, relative)
        folder = self._work(root, f"stills/{entry['original'][:16]}-{every:g}")
        frames = sorted(folder.glob("*.jpg")) if folder.is_dir() else []
        if frames:
            return {
                "movie": relative,
                "folder": folder.relative_to(root).as_posix(),
                "stills": [frame.name for frame in frames],
                "running": False,
            }
        worker = self._worker(project_id)
        key = f"stills:{every:g}:{relative}"
        if not worker.busy(key) and (why := worker.failed(key)):
            raise ValueError(f"Saving stills of {relative} failed: {why}")
        source = self._source(root, entry, relative)
        worker.add(
            key,
            f"Saving stills of {relative}",
            lambda: media.stills(source, folder, every),
        )
        return {"movie": relative, "running": True}

    def _entry(self, project_id, relative):
        with self.lock:
            entry = self._load(project_id)["movies"].get(relative)
        if entry is None or not entry.get("original"):
            raise ValueError(
                f"{relative} is not one of the game's movies; movies --status lists them."
            )
        return entry

    # ------------------------------------------------------------ drawing

    def _drawn(self, root, entry, shown):
        lines = entry.get("lines") or []
        key = _lines_digest(lines, shown)[:16]
        suffix = PurePosixPath(entry.get("path", "") or "x").suffix
        return self._work(root, f"drawn/{entry['original'][:16]}-{key}{suffix}")

    def _draw_later(self, project_id):
        """Queues a drawn copy of every chosen movie whose lines changed,
        when the game can't show subtitles itself."""
        _project, root = self.record(project_id)
        with self.lock:
            value = self._load(project_id)
        if self._shown(project_id, root, value) != "drawn":
            return
        worker = self._worker(project_id)
        for relative, entry in value["movies"].items():
            if not self._chosen(entry) or self._status(entry, "drawn") != "ready":
                continue
            target = self._drawn(root, {**entry, "path": relative}, "drawn")
            if target.is_file():
                continue
            lines = subtitles.lines(entry["lines"])
            info = media.Info(**entry["info"])
            source = self._source(root, entry, relative)

            def draw(source=source, lines=lines, target=target, info=info):
                scratch = self._work(root, f"scratch/{uuid.uuid4().hex[:8]}")
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    media.draw(source, lines, target, info, scratch)
                finally:
                    system.remove_tree(scratch, missing_ok=True)

            worker.add(
                "draw:" + relative, f"Drawing the subtitles into {relative}", draw
            )

    # -------------------------------------------------------------- applying

    def _apply(self, project_id):
        """Puts every chosen movie's ready subtitles in the game in one
        write, or names what keeps them out."""
        project, root = self.record(project_id)
        self._pickup(project_id)
        with self.lock:
            value = self._load(project_id)
        shown = self._shown(project_id, root, value)
        ready = {
            relative: entry
            for relative, entry in value["movies"].items()
            if self._chosen(entry) and self._status(entry, shown) == "ready"
        }
        if not ready:
            return {"applied": [], "waiting": []}
        files = {}
        if shown == "game":
            prefix = self._prefix(project_id, root)
            if prefix is None:
                raise ValueError(
                    "Only an RPG Maker MV or MZ game shows subtitles itself."
                )
            for relative, entry in ready.items():
                if not addon.shows(relative, prefix):
                    raise ValueError(
                        f"{relative} isn't in the game's movies folder, which the game shows subtitles for."
                    )
                files[addon.subtitle_file(relative)] = subtitles.webvtt(
                    subtitles.lines(entry["lines"])
                )
            files.update(addon.files(root, prefix, True))
        else:
            waiting = [
                relative
                for relative, entry in ready.items()
                if not self._drawn(root, {**entry, "path": relative}, shown).is_file()
            ]
            if waiting:
                # A drawing that failed says why once; the next Apply tries
                # it again.
                worker = self._worker(project_id)
                for relative in waiting:
                    if not worker.busy("draw:" + relative) and (
                        why := worker.failed("draw:" + relative)
                    ):
                        raise ValueError(
                            f"Drawing the subtitles into {relative} failed: {why}"
                        )
                self._draw_later(project_id)
                return {"applied": [], "waiting": waiting}
        with self.backend.game_write(
            root,
            project.get("backend_id"),
            paths=[*files, *(ready if shown == "drawn" else [])],
            summary="Apply movie subtitles",
            stage="Translate",
        ) as game:
            for relative, raw in files.items():
                game.put(
                    relative,
                    raw if isinstance(raw, bytes | None) else raw.encode("utf-8"),
                )
            if shown == "drawn":
                for relative, entry in ready.items():
                    self._keep_original(root, relative, entry)
                    self._place(
                        game,
                        root,
                        relative,
                        self._drawn(root, {**entry, "path": relative}, shown),
                    )
        with self.lock:
            value = self._load(project_id)
            for relative in ready:
                entry = value["movies"][relative]
                current = _hash(root / relative)
                entry["applied"] = {
                    "digest": _lines_digest(entry["lines"], shown),
                    "hash": current,
                    "at": now(),
                }
                stat = (root / relative).stat()
                entry.update(hash=current, size=stat.st_size, mtime=stat.st_mtime)
            self._save(project_id, value)
        return {"applied": sorted(ready), "waiting": []}

    def _keep_original(self, root, relative, entry):
        kept = self._work(root, f"originals/{entry['original']}")
        if kept.is_file():
            return
        path = root / relative
        if _hash(path) != entry["original"]:
            raise ValueError(
                f"{relative} changed since DazedTL read it; let it read the movies again."
            )
        kept.parent.mkdir(parents=True, exist_ok=True)
        part = kept.with_name(kept.name + ".part")
        shutil.copyfile(path, part)
        system.replace(part, kept)

    def _place(self, game, root, relative, copy):
        from dazedtl.compatibility.original_files import keep_before_change

        keep_before_change(root, [relative])
        target = project_path(root, relative)
        part = target.with_name(target.name + ".dazedtl-part")
        shutil.copyfile(copy, part)
        system.replace(part, target)
        game.wrote(relative)

    def _restore(self, project_id, movies=None):
        """Takes the subtitles of `movies`, or of every applied movie, out of
        the game: their subtitle files, or their original picture."""
        project, root = self.record(project_id)
        with self.lock:
            value = self._load(project_id)
        applied = {
            relative: entry
            for relative, entry in value["movies"].items()
            if entry.get("applied") and (movies is None or relative in movies)
        }
        if not applied:
            return {"restored": []}
        prefix = self._prefix(project_id, root)
        files = {}
        originals = {}
        for relative, entry in applied.items():
            kept = self._work(root, f"originals/{entry['original']}")
            if kept.is_file():
                originals[relative] = kept
            elif prefix is not None and addon.shows(relative, prefix):
                files[addon.subtitle_file(relative)] = None
        remaining = [
            relative
            for relative, entry in value["movies"].items()
            if entry.get("applied")
            and relative not in applied
            and relative not in originals
        ]
        if (
            prefix is not None
            and files
            and not any(addon.shows(name, prefix) for name in remaining)
        ):
            files.update(addon.files(root, prefix, False))
        with self.backend.game_write(
            root,
            project.get("backend_id"),
            paths=[*files, *originals],
            summary="Take movie subtitles out",
            stage="Translate",
        ) as game:
            for relative, raw in files.items():
                game.put(relative, raw)
            for relative, kept in originals.items():
                self._place(game, root, relative, kept)
        with self.lock:
            value = self._load(project_id)
            for relative in applied:
                entry = value["movies"][relative]
                entry["applied"] = None
                if (root / relative).is_file():
                    stat = (root / relative).stat()
                    entry.update(
                        hash=_hash(root / relative),
                        size=stat.st_size,
                        mtime=stat.st_mtime,
                    )
            self._save(project_id, value)
        return {"restored": sorted(applied)}

    # ----------------------------------------------------------- the helper

    def assistant(self, project_id, step, movie=None, every=None):
        """One movie step for a project's assistant, or its tools: listening
        to a movie or saving its stills. An Assistant-led project's own
        assistant takes every step; a Guided project's works from the tasks
        its user copies in Movies, so it has the tools and --status, which
        reads its report, while choosing the movies and applying stay the
        user's there."""
        if movie is not None:
            if step == "listen":
                return self.listen(project_id, movie)
            if step == "stills":
                return self.stills(project_id, movie, every)
            raise ValueError("Name a movie with --listen or --stills.")
        if step not in ASSISTANT_STEPS:
            raise ValueError("Choose a movie step: " + ", ".join(ASSISTANT_STEPS) + ".")
        if step != "status" and self.record(project_id)[0].get("method") != "len":
            raise ValueError(GUIDED_STEPS)
        task = None
        result = None
        state = self.state(project_id)
        if step == "scan" or not state["scanned"]:
            self.action(project_id, "scan")
        else:
            self._pickup(project_id)
            if step == "investigate" and state["investigation"]["status"] != "stopped":
                task = self._task(project_id, "investigation", own=True)
            elif step == "translate":
                task = self._task(project_id, "subtitling", own=True)
            elif step == "apply":
                result = self._apply(project_id)
        state = self.state(project_id)
        view = {
            "next": state["step"],
            "work": state["work"],
            "shown": state["shown"],
            "counts": state["counts"],
            "problems": [
                *(
                    [USER_CHOSE]
                    if step == "investigate"
                    and state["investigation"]["status"] == "stopped"
                    else []
                ),
                *state["investigation"].get("errors", []),
                *state["subtitling"].get("errors", []),
                *state["work"]["errors"].values(),
            ],
            "movies": [
                {
                    key: movie[key]
                    for key in (
                        "path",
                        "words",
                        "chosen",
                        "status",
                        "skipped",
                        "note",
                        "lines",
                    )
                }
                | {"length": subtitles.stamp((movie["info"] or {}).get("duration", 0))}
                for movie in state["movies"]
            ],
            "task": "",
            "report": "",
        }
        if task:
            view.update(task=str(task["path"]), report=task["report"])
        if result:
            view["applied"] = result["applied"]
            view["drawing"] = result["waiting"]
        return view

    # ------------------------------------------------------- the app's player

    def poster(self, project_id, movie):
        """A movie's poster frame as a JPEG data URL, or "" until DazedTL
        has read it."""
        import base64

        _project, root = self.record(project_id)
        entry = self._entry(project_id, movie)
        path = self._work(root, f"posters/{entry['original']}.jpg")
        if not path.is_file():
            return {"data": ""}
        return {
            "data": "data:image/jpeg;base64,"
            + base64.b64encode(path.read_bytes()).decode("ascii")
        }

    def playable(self, project_id, movie):
        """The file the app's player plays for a movie, as the game had it:
        the movie itself in a format the player reads, else a copy in one
        that the worker makes, "" until it has."""
        _project, root = self.record(project_id)
        entry = self._entry(project_id, movie)
        source = self._source(root, entry, movie)
        if (entry.get("info") or {}).get(
            "codec"
        ) in media.PLAYABLE and source.suffix.casefold() in {
            ".webm",
            ".mp4",
            ".m4v",
            ".mkv",
            ".mov",
        }:
            return {"path": str(source)}
        copy = self._work(root, f"previews/{entry['original']}.webm")
        if copy.is_file():
            return {"path": str(copy)}
        worker = self._worker(project_id)
        key = "preview:" + movie
        if not worker.busy(key) and (why := worker.failed(key)):
            raise ValueError(f"DazedTL can't play {movie}: {why}")
        copy.parent.mkdir(parents=True, exist_ok=True)
        worker.add(
            key,
            f"Making a copy of {movie} to play",
            lambda: media.preview(source, copy),
        )
        return {"path": ""}
