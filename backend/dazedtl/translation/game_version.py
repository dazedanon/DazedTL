"""The game's version as the user gives it on Assistant-led's Options before
the assistant starts, and how the assistant's Git setup records it.

The assistant prepares the game and its runtime patch manifest before Git
can record the untranslated baseline, so the user's answer waits here until
its operation git_setup runs. The user's word is the version, never the
assistant's guess: git_setup takes the version and the source state from
this record, and refuses to record a baseline without one."""

from pathlib import Path

from util.version_update.git_workflow import UNVERSIONED

from dazedtl.storage import write_json

from .files import RECORD_LIMIT, project_path, read_json
from .project import WORK

PATH = WORK + "/game-version.json"
# Long enough for any release label a store page shows.
LIMIT = 100


def read(root):
    """The version the user gave, with whether the game is untranslated and
    the matching original folder when it is not; None before they give it."""
    path = project_path(root, PATH, exists=False)
    if not path.is_file():
        return None
    try:
        value = read_json(path, limit=RECORD_LIMIT)
        return _checked(
            value.get("version"), value.get("untranslated"), value.get("original")
        )
    except ValueError, OSError, AttributeError:
        return None


def save(root, version, untranslated, original):
    """Saves the user's answer before the assistant records it."""
    value = _checked(version, untranslated, original, root)
    write_json(project_path(root, PATH, exists=False), value)
    return value


def missing(root, recorded):
    """Why the assistant can't start yet: no version given while Git has
    none *recorded*; "" once either has one."""
    if recorded or read(root):
        return ""
    return "Set the game version on Options before your assistant starts."


def setup_arguments(root, arguments, recorded):
    """The assistant's git_setup arguments with the user's answer in place.
    Once Git has *recorded* a version, that version stands, since a
    correction relabels Git and leaves the answer as first given; an older
    project's setup, which has no answer, runs again the same way."""
    asked = arguments.get("version")
    asked = asked.strip() if isinstance(asked, str) else ""
    if recorded:
        if asked and asked != recorded:
            raise ValueError(
                f"This game's version is recorded as {recorded}. Run operation git_setup without a version."
            )
        return {**arguments, "version": recorded}
    given = read(root)
    if given is None:
        raise ValueError(
            "The user has not set this game's version yet. Ask them to set it on the Translation page's Options, then run operation git_setup again."
        )
    if asked and asked != given["version"]:
        raise ValueError(
            f"The user set this game's version to {given['version']}. Run operation git_setup without a version, and DazedTL records theirs."
        )
    return {
        **arguments,
        "version": given["version"],
        "untranslated": given["untranslated"],
        "original": given["original"],
    }


def _checked(version, untranslated, original, root=None):
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Enter the game version.")
    version = version.strip()
    if len(version) > LIMIT or "\0" in version or "\n" in version:
        raise ValueError("Keep the game version to one short line.")
    if version == UNVERSIONED:
        raise ValueError(
            "Enter the version the game's store page or title screen shows, such as 1.00."
        )
    if type(untranslated) is not bool:
        raise ValueError("Choose whether the game already contains translations.")
    if untranslated:
        return {"version": version, "untranslated": True, "original": ""}
    if not isinstance(original, str) or not original.strip() or "\0" in original:
        raise ValueError("Choose the matching original folder.")
    if root is not None:
        folder = Path(original).expanduser()
        if not folder.is_dir():
            raise ValueError("The matching original folder does not exist.")
        if folder.resolve() == Path(root).resolve():
            raise ValueError(
                "Choose the untranslated original, not this translated game's folder."
            )
        original = str(folder.resolve())
    return {"version": version, "untranslated": False, "original": original}
