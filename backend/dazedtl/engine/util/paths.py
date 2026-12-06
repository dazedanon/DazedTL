"""Canonical project paths (repo root, data files, config)."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path, PurePosixPath

from util import system
from util.languages import JAPANESE, active_source

# Product identity (QSettings / desktop / window titles).
ORG_NAME = "DazedTranslations"
APP_NAME = "DazedTL"
LEGACY_APP_NAME = "DazedMTLTool"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
GLOSSARY_FILENAME = "glossary.txt"
GLOSSARY_OVERRIDE_ENV = "DAZED_GLOSSARY_PATH"
GLOSSARY_BASE_ENABLED_ENV = "DAZED_INCLUDE_GLOSSARY_BASE"
GAME_METADATA_RELATIVE = Path(".dazedtl")
GAME_GLOSSARY_RELATIVE = GAME_METADATA_RELATIVE / GLOSSARY_FILENAME
LEGACY_GAME_GLOSSARY_RELATIVE = Path(GLOSSARY_FILENAME)
GLOSSARY_BASE_PATH = DATA_DIR / "glossary_base.txt"
SKILLS_DIR = DATA_DIR / "skills"
HELP_DIR = DATA_DIR / "help"
# Runtime translation system skill (formerly data/prompt.txt).
PROMPT_PATH = SKILLS_DIR / "system.md"
LEGACY_PROMPT_PATH = DATA_DIR / "prompt.txt"
ENV_PATH = PROJECT_ROOT / ".env"
ICON_PATH = PROJECT_ROOT / "assets" / "icon.png"
TRANSLATION_CONTEXTS_PATH = DATA_DIR / "translation_contexts.json"
SFX_REFERENCE_PATH = DATA_DIR / "sfx_reference" / "j_ono.json"
_RUNTIME_DATA_PROFILE = ContextVar("dazedtl_runtime_data_profile", default=None)
_RUNTIME_DATA_FILES = ContextVar("dazedtl_runtime_data_files", default=None)


@contextmanager
def runtime_data_profile(profile):
    """Scope desktop overrides to one operation without changing Qt defaults."""
    token = _RUNTIME_DATA_PROFILE.set(Path(profile).resolve() if profile else None)
    try:
        yield
    finally:
        _RUNTIME_DATA_PROFILE.reset(token)


def runtime_profile() -> Path | None:
    """The desktop profile the running operation names, or a child process's
    environment selects; None outside the app."""
    selected = _RUNTIME_DATA_PROFILE.get() or os.getenv("DAZEDTL_DESKTOP_WORKSPACE")
    return Path(selected) if selected else None


@contextmanager
def runtime_data_files_pinned():
    """Locate each runtime file once while the block runs, such as a compile
    that reads the same files for every request."""
    token = _RUNTIME_DATA_FILES.set({})
    try:
        yield
    finally:
        _RUNTIME_DATA_FILES.reset(token)


@lru_cache(maxsize=8)
def _profile_root(selected: str) -> Path:
    # Windows resolves a path by opening it, which takes milliseconds, and a
    # compile asks for runtime files once per request.
    return Path(selected).resolve()


def runtime_data_file(default: Path, profile=None) -> Path:
    """Resolve an optional profile copy of a bundled file at read time.

    Frozen run files live outside DATA_DIR and are never redirected. Child
    processes may explicitly select a desktop profile through their environment.
    """
    default = Path(default)
    selected = profile or runtime_profile()
    if not selected:
        return default
    try:
        relative = default.relative_to(DATA_DIR)
    except ValueError:
        return default
    pinned = _RUNTIME_DATA_FILES.get()
    key = (str(selected), relative)
    if pinned is not None and key in pinned:
        return pinned[key]
    root = _profile_root(str(selected))
    candidate = root / "shared-data" / relative
    for part in (candidate, *candidate.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError("Shared instructions cannot use symbolic links.")
    if candidate.exists() and not candidate.is_file():
        raise ValueError("Shared instructions must be regular files.")
    found = candidate if candidate.is_file() else default
    if pinned is not None:
        pinned[key] = found
    return found
# Per-game API overlays. Root-level skills/ from older versions are migrated.
GAME_SKILLS_RELATIVE = GAME_METADATA_RELATIVE / "skills"
LEGACY_GAME_SKILLS_RELATIVE = Path("skills")
GAME_QUIRKS_RELATIVE = GAME_SKILLS_RELATIVE / "quirks.md"
LEGACY_QUIRKS_FILENAME = "translation_quirks.txt"
GAME_SKILL_RELATIVE = GAME_SKILLS_RELATIVE / "game.md"
LEGACY_GAME_SKILL_RELATIVE = GAME_SKILLS_RELATIVE / "translation.md"
# Built-in skill filenames under <game>/.dazedtl/skills/ (not custom overlays).
GAME_SKILL_RESERVED_NAMES = frozenset({"quirks.md", "game.md", "translation.md"})
# What every assistant working on the game reads first and keeps current, at
# the game's root, where assistants that follow agents.md find it themselves.
# It is the project's, like the glossary: Git keeps it, translation requests
# never carry it and players never download it.
GAME_NOTES_FILENAME = "AGENTS.md"
# The notes' name in any case as a .gitattributes and pathspec pattern
# (is_game_notes); Git on Windows lets them in under any case already.
GAME_NOTES_PATTERN = "".join(
    f"[{letter.lower()}{letter.upper()}]" if letter.isalpha() else letter
    for letter in GAME_NOTES_FILENAME
)

GAME_TOOL_GITIGNORE_BEGIN = "# BEGIN DazedTL portable translation settings"
GAME_TOOL_GITIGNORE_END = "# END DazedTL portable translation settings"
GAME_IMAGE_PATCH_GITIGNORE_COMMENT = "# DazedTL selected image patches"
LEGACY_GAME_TOOL_GITIGNORE_COMMENT = "# DazedTL image manager working files"
LEGACY_GAME_TOOL_GITIGNORE_RULE = "/.dazedtl/"
GAME_TOOL_GITIGNORE_BLOCK = "\n".join(
    (
        GAME_TOOL_GITIGNORE_BEGIN,
        "!/.dazedtl/",
        "/.dazedtl/*",
        "!/.dazedtl/glossary.txt",
        "!/.dazedtl/settings.json",
        "!/.dazedtl/skills/",
        "/.dazedtl/skills/*",
        # Any case, as Windows' Git and the skill loader read the extension.
        "!/.dazedtl/skills/*.[mM][dD]",
        "!/" + GAME_NOTES_FILENAME,
        GAME_TOOL_GITIGNORE_END,
    )
) + "\n"
# Assistant-led's blocks ignore the allowlist's files, its work with
# `/.dazedtl/**` and its patch with `/*`, so the allowlist comes after them.
LEN_WORK_GITIGNORE_BEGIN = "# BEGIN DazedTL Len project work"
LEN_WORK_GITIGNORE_END = "# END DazedTL Len project work"
LEN_PATCH_GITIGNORE_BEGIN = "# BEGIN DazedTL Len patch files"
LEN_PATCH_GITIGNORE_END = "# END DazedTL Len patch files"
# Replacing a Len block leaves the blank lines that surrounded it; one blank
# line, or none at the top, keeps each version's .gitignore identical.
_BLANK_LINES_BEFORE_LEN_BLOCK = re.compile(
    r"(?:\A|(?<=\n))(\r?\n)(?:\r?\n)*(?="
    + "|".join(map(re.escape, (LEN_WORK_GITIGNORE_BEGIN, LEN_PATCH_GITIGNORE_BEGIN)))
    + ")"
)
# The files describing a game's repository, which every commit of it holds.
GAME_REPOSITORY_METADATA = (".gitignore", ".gitattributes", "README.md")
# DazedTL's own files a game's Git history and remotes keep but players never
# download: the portable files, and a VX Ace game's ace_json, the text
# DazedTL edits and packs into Data, which the game never reads. `git
# archive`, which builds a patch's ZIP and the forges' downloads GameUpdate
# applies, leaves them out.
GAME_TOOL_FOLDERS = (GAME_METADATA_RELATIVE.as_posix(), "ace_json")
GAME_TOOL_EXPORT_IGNORED = (*GAME_TOOL_FOLDERS, GAME_NOTES_PATTERN)
# The repository's description files stay out of archives too, so a patch's
# ZIP carries only the game.
GAME_TOOL_ARCHIVE_EXCLUDES = (*GAME_TOOL_EXPORT_IGNORED, *GAME_REPOSITORY_METADATA)
GAME_TOOL_GITATTRIBUTES_RULES = tuple(
    f"/{path} export-ignore" for path in GAME_TOOL_EXPORT_IGNORED
)
# The rule that kept only the notes' exact name out, which the rule for any
# case replaces where it stands.
_LEGACY_NOTES_GITATTRIBUTES_RULE = f"/{GAME_NOTES_FILENAME} export-ignore"
GAME_TOOL_GITATTRIBUTES_COMMENT = (
    "# DazedTL's glossary, settings, skills and assistant notes, and VX Ace's"
    " ace_json, stay out of players' downloads.\n"
)
# Images applied into a folder an assistant decoded from the game's archives
# stay on the translation branch, so checkpoints restore them, but players
# get them only inside the archive the assistant packs again. An
# export-ignore rule DazedTL marks with its own attribute keeps the folder
# out of every download, and the patch's file lists read the rule back
# (decoded_image_files).
DECODED_IMAGES_ATTRIBUTE = "dazedtl-decoded-images"
DECODED_IMAGES_GITATTRIBUTES_COMMENT = (
    "# Images decoded from the game's archives reach players inside the"
    " archives.\n"
)

_ROOT_DATA_FILES = (
    "prompt.txt",
    "last_update_sha.txt",
)

GLOSSARY_BASE_SEPARATOR = (
    "# ── Base Glossary (auto-appended from glossary_base.txt — do not edit below) ──\n"
)
_EMPTY_GLOSSARY_PLACEHOLDER = "# Add character glossary entries here\n"


class GameProjectPathError(RuntimeError):
    """Raised when portable game files cannot be migrated without data loss."""


def migrate_root_data_files() -> None:
    """Move legacy root-level data files into data/ on first run."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for name in _ROOT_DATA_FILES:
        src = PROJECT_ROOT / name
        dst = DATA_DIR / name
        if src.is_file() and not dst.exists():
            system.rename(src, dst)


def migrate_prompt_to_skills() -> None:
    """Move legacy ``data/prompt.txt`` to ``data/skills/system.md`` when needed."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if PROMPT_PATH.is_file():
        return
    for legacy in (LEGACY_PROMPT_PATH, PROJECT_ROOT / "prompt.txt"):
        if legacy.is_file():
            system.rename(legacy, PROMPT_PATH)
            return


def without_gitignore_section(text: str, start: int, end: int) -> str:
    """`text` without the managed section from `start` to `end`, leaving the
    rules around it one blank line apart, as each section is written, so
    taking a section out and writing it back leaves the file as it was."""
    before, after = text[:start].rstrip("\r\n"), text[end:].lstrip("\r\n")
    if before and after:
        return before + "\n\n" + after
    return before + "\n" if before else after


def _space_len_blocks(value: str) -> str:
    return _BLANK_LINES_BEFORE_LEN_BLOCK.sub(
        lambda found: found[1] if found.start() else "", value
    )


def normalize_game_tool_gitignore_text(
    existing: str,
    *,
    path_label: str = ".gitignore",
) -> str:
    """Return content with one canonical managed block in its existing position,
    or below the Assistant-led blocks that would otherwise override it."""
    pieces: list[str] = []
    first_block_piece: int | None = None
    cursor = 0
    while True:
        start = existing.find(GAME_TOOL_GITIGNORE_BEGIN, cursor)
        stray_end = existing.find(GAME_TOOL_GITIGNORE_END, cursor)
        if start < 0:
            if stray_end >= 0:
                raise GameProjectPathError(
                    f"DazedTL's managed .gitignore block is incomplete in {path_label}"
                )
            pieces.append(existing[cursor:])
            break
        if 0 <= stray_end < start:
            raise GameProjectPathError(
                f"DazedTL's managed .gitignore block is incomplete in {path_label}"
            )
        end = existing.find(GAME_TOOL_GITIGNORE_END, start)
        if end < 0:
            raise GameProjectPathError(
                f"DazedTL's managed .gitignore block is incomplete in {path_label}"
            )
        nested_start = existing.find(
            GAME_TOOL_GITIGNORE_BEGIN,
            start + len(GAME_TOOL_GITIGNORE_BEGIN),
        )
        if 0 <= nested_start < end:
            raise GameProjectPathError(
                f"DazedTL's managed .gitignore block is incomplete in {path_label}"
            )
        pieces.append(existing[cursor:start])
        if first_block_piece is None:
            first_block_piece = len(pieces)
        cursor = end + len(GAME_TOOL_GITIGNORE_END)
        if cursor < len(existing) and existing[cursor] == "\r":
            cursor += 1
        if cursor < len(existing) and existing[cursor] == "\n":
            cursor += 1

    def without_legacy_rules(value: str) -> str:
        lines = value.splitlines(keepends=True)
        cleaned_lines: list[str] = []
        index = 0
        while index < len(lines):
            line = lines[index]
            rule = line.rstrip("\r\n")
            next_rule = (
                lines[index + 1].rstrip("\r\n")
                if index + 1 < len(lines)
                else None
            )
            if (
                rule == LEGACY_GAME_TOOL_GITIGNORE_COMMENT
                and next_rule == LEGACY_GAME_TOOL_GITIGNORE_RULE
            ):
                index += 2
                continue
            if rule == LEGACY_GAME_TOOL_GITIGNORE_RULE:
                index += 1
                continue
            cleaned_lines.append(line)
            index += 1
        return "".join(cleaned_lines)

    rest = "".join(pieces)
    if first_block_piece is not None:
        offset = len("".join(pieces[:first_block_piece]))
    else:
        image = rest.find(GAME_IMAGE_PATCH_GITIGNORE_COMMENT)
        offset = image if image >= 0 else len(rest)
    # Later rules win, so the allowlist moves below a block ignoring its files.
    for marker in (LEN_WORK_GITIGNORE_END, LEN_PATCH_GITIGNORE_END):
        found = rest.rfind(marker)
        if found >= offset:
            offset = rest.find("\n", found) + 1 or len(rest)
    before = _space_len_blocks(without_legacy_rules(rest[:offset])).rstrip("\r\n")
    after = _space_len_blocks(without_legacy_rules(rest[offset:])).strip("\r\n")
    normalized = f"{before}\n\n" if before else ""
    normalized += GAME_TOOL_GITIGNORE_BLOCK
    if after:
        normalized += f"\n{after}\n"
    return normalized


def game_git_set_up(game_root: str | Path) -> bool:
    """Whether the game's Git is set up: it has a repository whose current
    branch has a commit, as Git setup makes. One holding only DazedTL's record
    of the original files, the empty one a stopped record left, or one Git is
    still making, whose folder has no HEAD yet, has none: the record of the
    original files makes its own in the background, while requests read this.
    Until it is set up, the game's .gitignore leaves out DazedTL's rules and
    Len's work block, which serve that history, so saving guidance changes no
    file a record of the original files holds, and a write makes no
    checkpoint. Read from two files, for requests and polls."""
    git = Path(game_root) / ".git"
    if git.is_file():
        # It points at a repository elsewhere, which is set up.
        return True
    try:
        head = (git / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return False
    except OSError:
        # A repository whose HEAD can't be read is not one to take for none.
        return True
    if not head.startswith("ref: "):
        return True
    branch = head.removeprefix("ref: ").strip()
    if (git / branch).is_file():
        return True
    try:
        packed = (git / "packed-refs").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(line.endswith(" " + branch) for line in packed.splitlines())


def ensure_game_tool_gitignore(game_root: str | Path, *, baseline: bool = False) -> bool:
    """Allowlist portable translation settings while ignoring other tool state.

    The managed block replaces older ``/.dazedtl/`` rules. Its existing position
    is retained to avoid meaningless Git churn unless a block that would
    override it comes later; only portable glossary/settings/skills are exposed.
    A game whose Git is not set up takes them when it is: a ``baseline``
    installs them as it makes it.
    """
    root = Path(game_root).expanduser().resolve()
    if not root.is_dir():
        raise GameProjectPathError(f"Game folder does not exist: {root}")
    if not baseline and not game_git_set_up(root):
        return False
    path = root / ".gitignore"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise GameProjectPathError(f"Game .gitignore is not a regular file: {path}")
    try:
        existing = (
            path.read_text(encoding="utf-8", errors="surrogateescape")
            if path.is_file()
            else ""
        )
    except OSError as exc:
        raise GameProjectPathError(f"Could not read {path}: {exc}") from exc

    updated = normalize_game_tool_gitignore_text(existing, path_label=str(path))
    if updated == existing:
        return False

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".gitignore.dazedtl-", dir=root
    )
    temporary = Path(temporary_name)
    original_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    try:
        with os.fdopen(
            descriptor, "w", encoding="utf-8", errors="surrogateescape", newline="\n"
        ) as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, original_mode)
        system.replace(temporary, path)
    except Exception:
        system.unlink(temporary, ignore_errors=True)
        raise
    return True


def in_game(path: str, game_root: str | Path) -> str:
    """A saved path as a record that outlives a move of the game keeps it:
    relative to the game folder when it is in it, else as it is."""
    root, value = Path(game_root), Path(path)
    if path and value.is_absolute() and value.is_relative_to(root):
        return value.relative_to(root).as_posix()
    return path


def from_game(path: str, game_root: str | Path) -> str:
    """A path in_game kept, in the game folder where it is now."""
    return str(Path(game_root) / path) if path and not Path(path).is_absolute() else path


def is_portable_game_file(relative: str) -> bool:
    """Whether a game-relative path is a glossary, settings, skill or
    assistant notes file the managed .gitignore block leaves to Git."""
    parts = tuple(relative.split("/"))
    return parts in {
        (".dazedtl", GLOSSARY_FILENAME),
        (".dazedtl", "settings.json"),
    } or is_game_notes(relative) or (len(parts) == 3 and parts[:2] == (".dazedtl", "skills") and parts[2].casefold().endswith(".md"))


def portable_game_files(game_root: str | Path) -> list[str]:
    """The game's portable files that exist, as game-relative paths; a link is
    never followed out of the game."""
    root = Path(game_root)
    metadata = root / GAME_METADATA_RELATIVE
    skills = metadata / "skills"
    candidates = [
        metadata / GLOSSARY_FILENAME,
        metadata / "settings.json",
        *game_notes_files(root),
    ]
    if skills.is_dir() and not skills.is_symlink():
        candidates.extend(skills.iterdir())
    return sorted(
        relative
        for path in candidates
        if path.is_file()
        and not path.is_symlink()
        and is_portable_game_file(relative := path.relative_to(root).as_posix())
    )


def is_game_notes(relative: str) -> bool:
    """Whether a game-relative path is the assistant notes, in any case: a
    case-insensitive checkout, as on Windows, where Git sets
    `core.ignorecase`, takes `agents.md` for them, and the forges' archives,
    which match case, would ship it to players under exact-case rules."""
    return relative.casefold() == GAME_NOTES_FILENAME.casefold()


def game_notes_files(game_root: str | Path) -> list[Path]:
    """The game's assistant notes as its folder holds them: the entries at
    its root is_game_notes matches, which a case-sensitive file system, as
    on Linux, can hold more than one of."""
    try:
        return sorted(path for path in Path(game_root).iterdir() if is_game_notes(path.name))
    except OSError:
        return []


def is_project_file(relative: str) -> bool:
    """Whether a game-relative path is the project's own, never the original
    game's: a file under DazedTL's folder, or the assistant notes, even ones
    the game folder held before Set up, and anything in a folder an
    assistant gave their name. No record of the original game holds them, a
    game update leaves them as they are, and Go back and Start over leave
    the notes, whose edits by an assistant are a checkpoint of their own
    (checkpoint_commits `_saving`)."""
    first = relative.partition("/")[0]
    return first == GAME_METADATA_RELATIVE.as_posix() or is_game_notes(first)


# Folders where games and tools keep what they write while running: players'
# saves, logs, caches and crash reports. They count as such only where engines
# write them, in the game's folder or its content folder (MV's www, Ren'Py's
# game), since a game's own assets can use the same names, as MZ's
# img/newUi/save does.
LOCAL_STATE_FOLDERS = frozenset(
    {
        "save",
        "saves",
        "savedata",
        "save_data",
        "log",
        "logs",
        "cache",
        "caches",
        "crash",
        "crashes",
        "screenshots",
        "temp",
        "tmp",
    }
)
_CONTENT_FOLDERS = ("www", "game")


def local_state(relative: str) -> bool:
    """Whether a game-relative file or folder is something the game or a tool
    wrote while running, such as a player's save, rather than the game's own:
    a LOCAL_STATE_FOLDERS folder of the game's folder or content folder, or
    inside one, or a save file directly in the game's folder, as VX Ace keeps
    Save01.rvdata2."""
    parts = [part.casefold() for part in PurePosixPath(relative).parts]
    start = 1 if len(parts) > 1 and parts[0] in _CONTENT_FOLDERS else 0
    if len(parts) > start and parts[start] in LOCAL_STATE_FOLDERS:
        return True
    return len(parts) == 1 and parts[0].startswith("save")


def _any_case(name: str) -> str:
    return "".join(f"[{char}{char.upper()}]" if char.isalpha() else char for char in name)


# The same folders as .gitignore rules, in any case as local_state reads them.
LOCAL_STATE_GITIGNORE = tuple(
    f"/{_any_case(root)}{_any_case(folder)}/"
    for root in ("", *(folder + "/" for folder in _CONTENT_FOLDERS))
    for folder in sorted(LOCAL_STATE_FOLDERS)
)


def is_game_tool_file(relative: str) -> bool:
    """Whether a game-relative path is one of DazedTL's own files that players
    never download: the project's files, a VX Ace game's ace_json and the
    repository's description files."""
    if relative in GAME_REPOSITORY_METADATA or is_project_file(relative):
        return True
    folder, separator, _name = relative.partition("/")
    return bool(separator) and folder in GAME_TOOL_FOLDERS


def game_tool_gitattributes_text(existing: str) -> str:
    """Return a game's .gitattributes with the rules keeping DazedTL's own
    files out of archives, adding each once, the notes' rule for any case in
    place of the exact-case one that came before it."""
    existing = re.sub(
        rf"^{re.escape(_LEGACY_NOTES_GITATTRIBUTES_RULE)}(?=\r?$)",
        f"/{GAME_NOTES_PATTERN} export-ignore",
        existing,
        flags=re.MULTILINE,
    )
    present = {line.strip() for line in existing.splitlines()}
    missing = [rule for rule in GAME_TOOL_GITATTRIBUTES_RULES if rule not in present]
    if not missing:
        return existing
    if existing and not existing.endswith("\n"):
        existing += "\n"
    if len(missing) == len(GAME_TOOL_GITATTRIBUTES_RULES):
        existing += GAME_TOOL_GITATTRIBUTES_COMMENT
    return existing + "".join(rule + "\n" for rule in missing)


def _decoded_images_rule(folder: str) -> str:
    """The .gitattributes rule for the game-relative `folder`, its glob
    characters escaped and, holding a space or quote, quoted as Git reads
    such a pattern."""
    pattern = "/" + re.sub(r"([*?\[\\])", r"\\\1", folder)
    if re.search(r'[\s"]', pattern):
        pattern = '"' + pattern.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{pattern} export-ignore {DECODED_IMAGES_ATTRIBUTE}"


def decoded_images_gitattributes_text(existing: str, folder: str) -> str:
    """Return a game's .gitattributes with the rule keeping `folder`, images
    decoded from the game's archives, out of players' downloads, once."""
    rule = _decoded_images_rule(folder)
    if rule in {line.strip() for line in existing.splitlines()}:
        return existing
    if existing and not existing.endswith("\n"):
        existing += "\n"
    if DECODED_IMAGES_ATTRIBUTE not in existing:
        existing += DECODED_IMAGES_GITATTRIBUTES_COMMENT
    return existing + rule + "\n"


def _decoded_image_folders(attributes: str) -> list[str]:
    """The folders the rules decoded_images_gitattributes_text writes name."""
    folders = []
    for line in attributes.splitlines():
        line = line.strip()
        if line.startswith('"'):
            quoted = re.match(r'"((?:[^"\\]|\\.)*)"(.*)', line)
            if not quoted:
                continue
            pattern = re.sub(r"\\(.)", r"\1", quoted[1])
            attributes_named = quoted[2].split()
        else:
            pattern, *attributes_named = line.split() or [""]
        if (
            DECODED_IMAGES_ATTRIBUTE in attributes_named
            and "export-ignore" in attributes_named
            and pattern.startswith("/")
        ):
            folders.append(re.sub(r"\\(.)", r"\1", pattern[1:]))
    return folders


def decoded_image_files(game_root: str | Path, names: Iterable[str]) -> set[str]:
    """The game-relative `names` under a folder of images decoded from the
    game's archives that its .gitattributes keeps out of players' downloads:
    the translation branch keeps them, but no patch or game ZIP holds them."""
    names = set(names)
    attributes = Path(game_root) / ".gitattributes"
    if not names or attributes.is_symlink() or not attributes.is_file():
        return set()
    folders = _decoded_image_folders(
        attributes.read_text(encoding="utf-8", errors="surrogateescape")
    )
    return {
        name
        for name in names
        if any(name.startswith(folder + "/") for folder in folders)
    }


def game_metadata_dir(game_root: str | Path, *, create: bool = False) -> Path:
    """Return a normal ``.dazedtl`` directory without following a directory link."""
    root = Path(game_root).expanduser().resolve()
    if not root.is_dir():
        raise GameProjectPathError(f"Game folder does not exist: {root}")
    metadata = root / GAME_METADATA_RELATIVE
    if metadata.is_symlink() or (metadata.exists() and not metadata.is_dir()):
        raise GameProjectPathError(
            f"DazedTL metadata path is not a normal folder: {metadata}"
        )
    if create:
        metadata.mkdir(exist_ok=True)
    return metadata


# The platform layer's file rules, under the names engine code calls.
replace_with_retry = system.replace
unlink_with_retry = system.unlink
new_folder = system.new_folder
staging_folder = system.staging_folder


migrate_root_data_files()
migrate_prompt_to_skills()


def glossary_base_path() -> Path:
    """Return the shipped base glossary."""
    return runtime_data_file(GLOSSARY_BASE_PATH)


def glossary_base_text() -> str:
    """The shipped base glossary's terms, which a game's glossary adds below
    its own: for a Japanese source only, since they are Japanese honorifics
    and interface words."""
    if active_source() != JAPANESE:
        return ""
    base_path = glossary_base_path()
    return base_path.read_text(encoding="utf-8") if base_path.is_file() else ""


def _game_glossary_paths(
    game_root: str | Path | None,
) -> tuple[Path, Path, Path] | None:
    """Return the root, portable glossary, and legacy glossary paths."""
    if not game_root or not str(game_root).strip():
        return None
    root = Path(game_root).expanduser().resolve()
    if not root.is_dir():
        return (
            root,
            root / GAME_GLOSSARY_RELATIVE,
            root / LEGACY_GAME_GLOSSARY_RELATIVE,
        )
    game_metadata_dir(root)
    preferred = root / GAME_GLOSSARY_RELATIVE
    legacy = root / LEGACY_GAME_GLOSSARY_RELATIVE
    preferred_present = preferred.exists() or preferred.is_symlink()
    legacy_present = legacy.exists() or legacy.is_symlink()
    if preferred_present and (
        preferred.is_symlink() or not preferred.is_file()
    ):
        raise GameProjectPathError(
            f"Portable glossary path is not a regular file: {preferred}"
        )
    if legacy_present and (legacy.is_symlink() or not legacy.is_file()):
        raise GameProjectPathError(
            f"Legacy glossary path is not a regular file: {legacy}"
        )
    if (
        preferred_present
        and legacy_present
        and not _files_have_identical_content(preferred, legacy)
    ):
        raise GameProjectPathError(
            "Both the legacy and portable glossaries exist. DazedTL did not "
            f"overwrite either file:\n- {legacy}\n- {preferred}"
        )
    return root, preferred, legacy


def _files_have_identical_content(first: Path, second: Path) -> bool:
    """Compare regular files without trusting timestamps or cached metadata."""
    try:
        if first.stat().st_size != second.stat().st_size:
            return False
        with first.open("rb") as first_handle, second.open("rb") as second_handle:
            while True:
                first_chunk = first_handle.read(64 * 1024)
                second_chunk = second_handle.read(64 * 1024)
                if first_chunk != second_chunk:
                    return False
                if not first_chunk:
                    return True
    except OSError as exc:
        raise GameProjectPathError(
            f"Could not compare duplicate glossaries {first} and {second}: {exc}"
        ) from exc


def _remove_identical_legacy_glossary(preferred: Path, legacy: Path) -> None:
    """Remove a redundant root glossary, rechecking it immediately beforehand."""
    if not _files_have_identical_content(preferred, legacy):
        raise GameProjectPathError(
            "The legacy and portable glossaries changed while DazedTL was "
            f"preparing them. DazedTL did not overwrite either file:\n"
            f"- {legacy}\n- {preferred}"
        )
    try:
        system.unlink(legacy)
    except OSError as exc:
        raise GameProjectPathError(
            f"Could not remove redundant legacy glossary {legacy}: {exc}"
        ) from exc


def validate_game_glossary_migration(game_root: str | Path | None) -> None:
    """Validate a legacy glossary move without changing the selected game."""
    _game_glossary_paths(game_root)


def game_glossary_path(
    game_root: str | Path | None, *, migrate: bool = True
) -> Path | None:
    """Return the portable glossary path, optionally migrating the root file."""
    if not game_root or not str(game_root).strip():
        return None
    if not migrate:
        return Path(game_root).expanduser().resolve() / GAME_GLOSSARY_RELATIVE
    locations = _game_glossary_paths(game_root)
    if locations is None:
        return None
    root, preferred, legacy = locations
    if not root.is_dir():
        return preferred
    metadata = root / GAME_METADATA_RELATIVE
    preferred_present = preferred.exists() or preferred.is_symlink()
    legacy_present = legacy.exists() or legacy.is_symlink()
    ensure_game_tool_gitignore(root)
    if preferred_present and legacy_present:
        _remove_identical_legacy_glossary(preferred, legacy)
    elif legacy_present:
        metadata.mkdir(exist_ok=True)
        try:
            system.rename(legacy, preferred)
        except OSError as exc:
            raise GameProjectPathError(
                f"Could not move {legacy} to {preferred}: {exc}"
            ) from exc
    return preferred


def prepare_game_translation_context(
    game_root: str | Path, *, create_glossary: bool = True
) -> Path:
    """Prepare all portable guidance before translation workers are started.

    Logical conflicts are validated before the first rename. If a later rename
    fails, completed guidance moves are reversed so a game is not left partly
    migrated. The managed ``.gitignore`` block may remain after a rollback; it
    does not move or overwrite guidance content.
    """
    root = Path(game_root).expanduser().resolve()
    if not root.is_dir():
        raise GameProjectPathError(f"Game folder does not exist: {root}")

    # Import lazily: util.skills.system depends on this module's path constants.
    from util.skills.system import validate_game_skills_migration

    validate_game_glossary_migration(root)
    validate_game_skills_migration(root)
    ensure_game_tool_gitignore(root)

    game_metadata_dir(root, create=True)
    portable_glossary = root / GAME_GLOSSARY_RELATIVE
    legacy_glossary = root / LEGACY_GAME_GLOSSARY_RELATIVE
    portable_skills = root / GAME_SKILLS_RELATIVE
    legacy_skills = root / LEGACY_GAME_SKILLS_RELATIVE
    root_quirks = root / LEGACY_QUIRKS_FILENAME
    portable_quirks = root / GAME_QUIRKS_RELATIVE
    legacy_game_skill = root / LEGACY_GAME_SKILL_RELATIVE
    portable_game_skill = root / GAME_SKILL_RELATIVE
    completed_moves: list[tuple[Path, Path]] = []
    duplicate_glossary = (
        portable_glossary.is_file() and legacy_glossary.is_file()
    )

    def move(source: Path, destination: Path) -> None:
        if not (source.exists() or source.is_symlink()):
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        system.rename(source, destination)
        completed_moves.append((source, destination))

    try:
        if not duplicate_glossary:
            move(legacy_glossary, portable_glossary)
        move(legacy_skills, portable_skills)
        # ``translation.md`` now lives inside the portable directory whether
        # that directory was just moved or already existed.
        move(legacy_game_skill, portable_game_skill)
        move(root_quirks, portable_quirks)
        # Delete an identical duplicate only after every fallible guidance move
        # succeeds, so rollback never needs to recreate a user file.
        if duplicate_glossary:
            _remove_identical_legacy_glossary(
                portable_glossary, legacy_glossary
            )
        if create_glossary and not portable_glossary.is_file():
            return ensure_game_glossary(root)
        return portable_glossary
    except Exception as exc:
        rollback_failures: list[str] = []
        for source, destination in reversed(completed_moves):
            try:
                if destination.exists() and not source.exists():
                    source.parent.mkdir(parents=True, exist_ok=True)
                    system.rename(destination, source)
            except OSError as rollback_exc:
                rollback_failures.append(
                    f"{destination} -> {source}: {rollback_exc}"
                )
        if rollback_failures:
            raise GameProjectPathError(
                f"Could not prepare portable game guidance: {exc}\n"
                "Rollback also failed:\n- " + "\n- ".join(rollback_failures)
            ) from exc
        if isinstance(exc, GameProjectPathError):
            raise
        raise GameProjectPathError(
            f"Could not prepare portable game guidance: {exc}"
        ) from exc


def _seed_game_glossary_text() -> str:
    """Build an empty game glossary with the current shipped base."""
    return (
        _EMPTY_GLOSSARY_PLACEHOLDER + "\n" + GLOSSARY_BASE_SEPARATOR + glossary_base_text()
    )


def ensure_game_glossary(game_root: str | Path | None) -> Path:
    """Create the selected game's glossary and return its path."""
    path = game_glossary_path(game_root)
    if path is None:
        raise ValueError("No game folder is selected.")
    root = path.parents[1]
    if not root.is_dir():
        raise FileNotFoundError(f"Game folder not found: {root}")
    if path.is_file():
        return path

    game_metadata_dir(root, create=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".glossary-", suffix=".tmp", dir=path.parent, text=True
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(_seed_game_glossary_text())
            handle.flush()
            os.fsync(handle.fileno())
        system.replace(temporary, path)
    finally:
        system.unlink(temporary, ignore_errors=True)
    return path


def active_glossary_path(*, create: bool = True) -> Path | None:
    """Resolve the explicitly selected or active-game translation glossary."""

    override = (os.getenv(GLOSSARY_OVERRIDE_ENV) or "").strip()
    if override:
        # A manual selection is always an existing user-owned file. Never seed
        # or migrate its parent as though it were a Workflow game directory.
        return Path(override).expanduser().resolve()

    root = (os.getenv("DAZED_GAME_ROOT") or "").strip()
    if not root:
        return None
    return (
        ensure_game_glossary(root)
        if create
        else game_glossary_path(root, migrate=False)
    )


def guidance_text(raw: bytes) -> str:
    """A guidance file's bytes as every reader takes its text: UTF-16 with
    its byte order mark, as Windows PowerShell 5's Out-File and `>` write
    it, else UTF-8 with or without one, and each Windows or old Mac line end
    as a newline, as Notepad and older tools may save a file. Raises
    UnicodeDecodeError for other bytes, such as the ANSI code page
    Set-Content writes, which can't be told from them."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_guidance_file(path: str | Path) -> str:
    """A guidance file's whole text by :func:`guidance_text`'s rule: a
    skill's, the notes', or a glossary's with its shipped base included."""
    return guidance_text(system.read_bytes(path))


def split_glossary(text: str) -> tuple[str, str]:
    """A glossary's text, as :func:`guidance_text` reads it, as the game's
    own part and the shipped base part, which starts at the last
    :data:`GLOSSARY_BASE_SEPARATOR`, the one the save appended the base
    after, or is empty. A file a save once wrote with the base shown as the
    game's own keeps that copy in the game's part, where its editors show
    it and nothing typed after it is lost."""
    game, separator, base = text.rpartition(GLOSSARY_BASE_SEPARATOR)
    return (game, separator + base) if separator else (text, "")


def sent_glossary(text: str) -> str:
    """A game's whole glossary, as :func:`read_guidance_file` reads it, as
    a run sends it: as saved for a Japanese source, with the shipped base it
    was saved with, and with the base left out for another source, since its
    terms are Japanese (:func:`glossary_base_text`), though saves up to
    2.70.0 wrote it in."""
    if active_source() == JAPANESE:
        return text
    game, base = split_glossary(text)
    return game + GLOSSARY_BASE_SEPARATOR if base else text


def read_game_glossary(game_root: str | Path, *, create: bool = True) -> str:
    """Read one game's glossary, optionally previewing its seed without writing."""
    if create:
        path = game_glossary_path(game_root)
        locations = None
    else:
        locations = _game_glossary_paths(game_root)
        path = locations[1] if locations is not None else None
    if path is None:
        raise ValueError("No game folder is selected.")
    if path.is_file():
        return read_guidance_file(path)
    if not create:
        root, _preferred, legacy = locations
        if legacy.is_file() and not legacy.is_symlink():
            return read_guidance_file(legacy)
    if create:
        return read_guidance_file(ensure_game_glossary(game_root))
    root = path.parents[1]
    if not root.is_dir():
        raise FileNotFoundError(f"Game folder not found: {root}")
    return _seed_game_glossary_text()


def read_active_glossary() -> str:
    """Read the active game's glossary, falling back to shipped base terms."""
    path = active_glossary_path()
    if path and path.is_file():
        text = read_guidance_file(path)
        if (os.getenv(GLOSSARY_OVERRIDE_ENV) or "").strip():
            custom = split_glossary(text)[0].rstrip()
            include_base = (
                os.getenv(GLOSSARY_BASE_ENABLED_ENV, "true").strip().casefold()
                not in {"0", "false", "no", "off"}
            )
            if not include_base:
                return custom + ("\n" if custom else "")

            base = glossary_base_text()
            if not base:
                return custom + ("\n" if custom else "")
            prefix = custom + "\n\n" if custom else ""
            return prefix + GLOSSARY_BASE_SEPARATOR + base
        return sent_glossary(text)
    return glossary_base_text()
