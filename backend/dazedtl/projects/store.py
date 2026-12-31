"""Game identity and translation method, independent of the visible screen."""

import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from dazedtl.storage import WorkspaceError, read_versioned_json, write_json
from dazedtl.translation.files import read_json

# "translation" records a game whose method has not been chosen yet.
METHODS = {"guided", "len", "manual", "translation"}
# The methods a user chooses: Guided steps, Assistant-led and Manual.
CHOSEN = METHODS - {"translation"}
SCREENS = {
    "project",
    "translation",
    "guided",
    "manual",
    "lines",
    "compare",
    "settings",
    "guide",
}
SCHEMA_VERSION = 6
# What the engine detection names a folder it recognizes no game in
# (TranslationEngine.detect).
UNRECOGNIZED = "Investigation pending"


def upgrade_v1(value):
    if (
        not isinstance(value.get("projects"), list)
        or any(
            not isinstance(project, dict)
            or project.get("method") not in {"guided", "len"}
            for project in value["projects"]
        )
        or value.get("screen") not in {"overview", "guided", "settings"}
    ):
        raise ValueError("Invalid version-one project registry.")
    upgraded = deepcopy(value)
    if upgraded["screen"] == "guided":
        upgraded["screen"] = "translation"
    return upgraded


def upgrade_v2(value):
    if value.get("screen") not in {"overview", "translation", "settings"}:
        raise ValueError("Invalid version-two project registry.")
    return deepcopy(value)


def upgrade_v3(value):
    # Older clients cannot validate the expanded per-game Guided forms. Keep
    # registry identity/run links intact; form readers supply missing defaults.
    return deepcopy(value)


def upgrade_v4(value):
    # The Project page replaced Overview as the project's own page.
    upgraded = deepcopy(value)
    if upgraded.get("screen") == "overview":
        upgraded["screen"] = "project"
    return upgraded


def upgrade_v5(value):
    # Manual joined the methods; a registry naming it can't be read by an
    # app that doesn't know it, so it says it needs a newer one.
    return deepcopy(value)


UPGRADES = {
    1: upgrade_v1,
    2: upgrade_v2,
    3: upgrade_v3,
    4: upgrade_v4,
    5: upgrade_v5,
}


def validate(value):
    invalid = WorkspaceError(
        "workspace_invalid",
        "Saved project data is invalid. The file was left unchanged.",
    )
    if (
        not isinstance(value.get("projects"), list)
        or not isinstance(value.get("screen"), str)
        or value.get("screen") not in SCREENS
    ):
        raise invalid
    identities = set()
    for project in value["projects"]:
        if not isinstance(project, dict) or any(
            not isinstance(project.get(field), str) or not project[field]
            for field in ("id", "name", "source", "engine", "method", "phase")
        ):
            raise invalid
        if project["id"] in identities or project["method"] not in METHODS:
            raise invalid
        if (
            not isinstance(project.get("last_opened", ""), str)
            or not isinstance(project.get("backend_id", ""), str)
            or not isinstance(project.get("hidden", False), bool)
        ):
            raise invalid
        identities.add(project["id"])
    current = value.get("current_id")
    if not isinstance(current, str) or (current and current not in identities):
        raise invalid


def working_method(project, assistant_work):
    """The method a game translates in: the one chosen, else, for a game
    opened before the choice, the one it has work in: Guided steps with a
    Guided workspace, Assistant-led with *assistant_work*, or none yet
    ("translation"). The choice itself is never inferred."""
    if project["method"] in CHOSEN:
        return project["method"]
    if project.get("backend_id"):
        return "guided"
    return "len" if assistant_work else "translation"


def engine(project, detected):
    """The engine a project's record keeps once its folder is detected: a
    folder recognized as no game, such as one its game moved out of, keeps
    the engine it had."""
    if detected["engine"] == UNRECOGNIZED:
        return project["engine"]
    return detected["engine"]


def registered_at(projects, source):
    """The project registered at source: a visible one before one a move
    replaced and hid, then the one opened last."""
    found = [p for p in projects if p["source"] == str(source)]
    found.sort(key=lambda p: (not p.get("hidden"), p.get("last_opened", "")))
    return found[-1] if found else None


_saved = {}


def saved(workspace):
    """The projects workspace's registry lists, read without upgrading or
    locking it, for a process or store beside the app's registry, such as a
    run's worker; read again only once the file changes."""
    path = Path(workspace) / "projects.json"
    try:
        info = path.stat()
        # Each save replaces the file, which a new inode tells at once.
        key = (info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        return []
    kept = _saved.get(path)
    if kept and kept[0] == key:
        return kept[1]
    try:
        value = read_json(path)
        validate(value)
    except OSError, ValueError, UnicodeError:
        return []
    _saved[path] = (key, value["projects"])
    return value["projects"]


class Projects:
    def __init__(self, workspace):
        self.path = Path(workspace) / "projects.json"
        self.data = read_versioned_json(
            self.path,
            {
                "version": SCHEMA_VERSION,
                "current_id": "",
                "screen": "project",
                "projects": [],
            },
            UPGRADES,
            validate,
        )

    def save(self):
        self._commit(self.data)

    def _commit(self, data):
        validate(data)
        write_json(self.path, data)
        self.data = data

    @staticmethod
    def _get(data, project_id):
        project = next((p for p in data["projects"] if p["id"] == project_id), None)
        if not project:
            raise ValueError("Choose an available project.")
        return project

    def get(self, project_id):
        return self._get(self.data, project_id)

    @property
    def current(self):
        return self.get(self.data["current_id"]) if self.data["current_id"] else None

    def at(self, source, data=None):
        """The project registered at source (registered_at)."""
        return registered_at((data or self.data)["projects"], source)

    def open(self, detected, method="translation", identity=None):
        """Opens the game detected, as the project identity when given, else
        as the project registered at its folder or a new one; projects/location
        decides which project a folder is."""
        if method not in METHODS:
            raise ValueError("Choose a supported translation project.")
        source = str(Path(detected["source"]).resolve())
        data = deepcopy(self.data)
        project = self._get(data, identity) if identity else self.at(source, data)
        if not project:
            project = {
                "id": uuid.uuid4().hex,
                "name": Path(source).name,
                "source": source,
                "engine": detected["engine"],
                "method": method,
                "backend_id": "",
                "phase": "database",
            }
            data["projects"].append(project)
        # Reopening a game does not infer a different method from the screen.
        project["engine"] = engine(project, detected)
        return self._select(data, project)

    def move(self, project_id, detected, replaced=None):
        """Records that the project's game is now at the folder detected, and
        opens it there. A project replaced, one made for that folder before
        the move with no work of its own, is hidden, never deleted: its
        records keep their owner. The project keeps its name; a game moved
        into a folder inside its old one would otherwise take that folder's."""
        data = deepcopy(self.data)
        project = self._get(data, project_id)
        project["source"] = str(Path(detected["source"]).resolve())
        project["engine"] = engine(project, detected)
        if replaced:
            self._get(data, replaced)["hidden"] = True
        return self._select(data, project)

    def select(self, project_id):
        data = deepcopy(self.data)
        return self._select(data, self._get(data, project_id))

    def _select(self, data, project):
        project.pop("hidden", None)
        project["last_opened"] = datetime.now(UTC).isoformat()
        data["current_id"] = project["id"]
        data["screen"] = "project"
        self._commit(data)
        return project

    def remove(self, project_id):
        """Take a game off the recent list, closing it if it is open.

        Its record stays, hidden, so its runs keep their owner and its Batches
        are still collected; opening the game again brings it back. Older
        versions ignore the flag and list the game, so it needs no new format
        version.
        """
        data = deepcopy(self.data)
        self._get(data, project_id)["hidden"] = True
        if data["current_id"] == project_id:
            data["current_id"] = ""
            data["screen"] = "project"
        self._commit(data)

    def recognize(self, project_id, detected):
        """Records the engine detection now finds in a project's game
        (location `Locations.recognize`)."""
        data = deepcopy(self.data)
        self._get(data, project_id)["engine"] = detected
        self._commit(data)

    def choose_method(self, project_id, method):
        """Record the method chosen for a game; the other method's work stays."""
        if method not in CHOSEN:
            raise ValueError("Choose Guided steps, Assistant-led or Manual.")
        data = deepcopy(self.data)
        self._get(data, project_id)["method"] = method
        self._commit(data)

    def navigate(self, screen):
        if screen not in SCREENS:
            raise ValueError("That page is not available.")
        if (
            screen in {"translation", "guided", "manual", "lines", "compare"}
            and not self.current
        ):
            raise ValueError("Open a game project first.")
        data = deepcopy(self.data)
        data["screen"] = screen
        self._commit(data)

    def state(self):
        return {
            "project": self.current,
            "screen": self.data["screen"],
            "recent": sorted(
                (p for p in self.data["projects"] if not p.get("hidden")),
                key=lambda p: p.get("last_opened", ""),
                reverse=True,
            )[:8],
        }
