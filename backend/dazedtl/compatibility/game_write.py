"""The one way DazedTL changes a game's own files.

Every write to a file of the game folder that Git tracks, which is all of it
but DazedTL's records under `.dazedtl/` (other than its glossary, settings and
skills), runs inside `write_game`, which holds the rules such writes share:

- It refuses while the game's Git checkout can't take the change
  (`checkout_issue`): a file written during a game update's stopped merge
  leaves Versions unable to cancel the update, and one written off the
  translation branch misses the translation's version.
- A VX Ace game reads Data, never the `ace_json` DazedTL edits, so the
  `ace_json` files a write touched are packed into Data once it succeeds,
  saving the packing receipt Release checks when the game has a Guided
  workspace. The game reads nothing else while an RGSS archive sits beside
  Game.exe, so a write that packs refuses before writing anything then. Data
  a checkpoint restore writes itself is DazedTL's own write only while
  packing its ace_json gives the same bytes ([guided](guided.py) `pack_ace`).
- Before the outermost write to a game whose Git is not set up, the game as
  it is then is recorded in its Git repository as the original game's files
  ([original_files](original_files.py)), unless a record is there already,
  so no write of DazedTL's changes a file whose original is not kept. A
  write whose `paths` are all files no record holds, such as guidance under
  `.dazedtl/`, records nothing, since recording a big game takes minutes; a
  write inside it records the game first unless it names such files too.
  For the same reason a write while the backend answers a request never
  records: it refuses until the [background record](original_record.py)
  is done, which it starts again after a stop or a failure. A write in an
  operation's worker records, waiting for a background record first.
  A file a game update's record keeps only the fingerprint of has its bytes
  kept in Git before a write that names it or `put`s it changes it.
- While DazedTL unpacks a game whose files came packed in its exe
  ([packed_game](packed_game.py)), a write to it waits in a worker and
  refuses in a request.
- The outermost write to a game whose Git is set up, but for a restore, also
  keeps an RPG Maker MV/MZ game's window title current
  ([window_title](../engine/util/window_title/__init__.py)), so its files
  join the same checkpoint.
- Once the outermost write to a game whose Git is set up succeeds, its change
  is one checkpoint commit on the translation branch
  ([checkpoint_commits](checkpoint_commits.py)), so every change DazedTL
  makes can be seen and undone in the game's history. It refuses before
  writing while the game's index lock is held, which would fail the
  checkpoint, and a write that wrote its files but made no checkpoint, as a
  failed checkpoint or pack leaves it, is committed under its own name by
  the next one.

Writers change files through the `GameWrite` it yields, or run an engine tool
inside it and name what the tool wrote with `wrote`, or have the write find
what it changed in a folder with `watch`. The suite's write check
(tests/game_writes.py) fails a test whose app code writes a game file
anywhere else.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from dazedtl.system import unlink, write_bytes
from dazedtl.translation.files import digest, project_path
from dazedtl.translation.git_status_cache import (
    RepositoryStatusCache,
    checkout_signature,
)

if TYPE_CHECKING:
    from util.version_update.git_workflow import Checkout

    from .checkpoint_commits import Checkpoint

# The game folders a gateway is writing to in this context.
writing = ContextVar("game_writes", default=frozenset())
# Those of them whose original files are not recorded, as the writes there
# named only files no record holds.
unrecorded = ContextVar("game_writes_unrecorded", default=frozenset())
# Set while the backend answers a request, whose writes never record a
# game's original files.
requesting = ContextVar("game_writes_requesting", default=False)
# Git's metadata alone decides whether a checkout can take a write, so while
# what a read of it reads is unchanged, as each checkpoint leaves it, a
# write's check costs a few file reads, not the three Git processes of a
# read, which Windows starts slowly.
_statuses = RepositoryStatusCache(stable=True, signer=checkout_signature)


class GameWrite:
    """The game files one write changes."""

    def __init__(self, root, packs=False, restores=False):
        self.root = Path(root).resolve()
        self.touched = []
        self.everything = False
        self.packs = packs
        self.restores = restores
        self.watched = {}
        # The checkpoint the write made, which an undo takes out; None when
        # it made none.
        self.checkpoint: str | None = None
        self._point: Checkpoint | None = None

    def put(self, relative, raw, mode=None):
        """Writes one game file whole, with `mode` when given, or takes it
        out for None. A file the write creates is readable by everyone, as
        the game's own files are."""
        from .original_files import keep_before_change

        target = project_path(self.root, relative, exists=False)
        keep_before_change(self.root, [relative])
        if raw is None:
            unlink(target, missing_ok=True)
        else:
            write_bytes(target, raw, 0o644 if mode is None else mode)
            if mode is not None:
                target.chmod(mode)
        self.wrote(relative)

    @property
    def parent(self):
        """The checkpoint the write started from, once the edits made
        outside DazedTL were saved, which an interrupted write goes back to;
        None for a game whose Git is not set up or a write inside another.
        Read it before writing."""
        if self._point is None or self._point.phase is not None:
            return None
        if self._point.start:
            return self._point.start
        from .checkpoint_commits import _git

        return _git(self.root, "rev-parse", "HEAD").stdout.strip()

    def wrote(self, *relative):
        """Names files a tool run inside the write changed itself."""
        self.touched.extend(relative)

    def watch(self, folder):
        """Names the files a tool run inside the write changes in `folder`,
        a game folder, itself, by their content before and after, for a tool
        that rewrites only some of them, such as a formatter. Only a write
        that packs needs their names; with the packing receipt, it also packs
        what the receipt finds changed since."""
        if self.packs:
            base = (self.root / folder).resolve()
            self.watched[base] = self._contents(base)

    def _contents(self, base):
        if not base.is_relative_to(self.root):
            raise ValueError(f"{base} is outside the game folder.")
        return {
            path.relative_to(self.root).as_posix(): digest(path.read_bytes())
            for path in sorted(base.rglob("*") if base.is_dir() else ())
            if path.is_file()
        }

    def _settle(self):
        for folder, before in self.watched.items():
            after = self._contents(folder)
            changed = after.keys() | before.keys()
            self.wrote(*(n for n in sorted(changed) if before.get(n) != after.get(n)))

    def repack(self):
        """Packs every export whose Data is out of date, as Pack outside
        edits does, rather than only what this write touched."""
        self.everything = True


def checkout(root) -> Checkout | None:
    """The read of the game's own repository when its Git is set up, which
    takes a checkpoint of each write, or None; the one writes check, which
    the Checkpoints tab reads too. Its commits may be older than the
    branches', as a checkpoint keeps it; it refuses a game whose settings it
    can't read or whose DazedTL folders are links."""
    # A game takes translation work only in a repository of its own; one
    # whose Git is not set up has no checkout to keep.
    from util.paths import game_git_set_up

    root = Path(root).resolve()
    if not game_git_set_up(root):
        return None
    status = _statuses.get(str(root), root, lambda: _read(root))
    return status if status is not None and status.configured else None


def _checkout(root) -> Checkout | None:
    """`checkout`, refusing while the checkout can't take the write."""
    from dazedtl.translation.operations import checkout_issue

    status = checkout(root)
    if status is not None and (issue := checkout_issue(vars(status))):
        raise ValueError(issue)
    return status


def _read(root):
    """The read of the game's repository, refusing a game whose settings it
    can't read or whose DazedTL folders are links, as a checkpoint would
    fail or write elsewhere after the write."""
    from util.len_translation import LenProject, _validate_project
    from util.version_update.git_workflow import read_checkout

    _validate_project(LenProject(root))
    status = read_checkout(root)
    if status is not None and status.configured:
        status.preserve_game_files  # noqa: B018
    return status


def _pack(native, folder, game, log):
    from util.ace import actions

    from dazedtl.translation.release import packing_target

    from .guided import pack_ace

    if game.everything:
        # Without a Guided workspace, which keeps the packing receipt, it
        # packs every export as it is.
        if folder is None:
            return actions.run(Path(native["source"]), "ace_pack", log)
        return pack_ace(native, folder, log)
    touched = [name for name in game.touched if name.startswith("ace_json/")]
    # The native files a restore of a checkpoint wrote itself.
    restored = [
        name
        for name in dict.fromkeys(game.touched)
        if game.restores
        and (
            name.casefold() == "game.ini"
            or PurePosixPath(name).parts[0].casefold() == "data"
        )
    ]
    # A write that watched its exports lets the packing receipt find what
    # changed even when it changed nothing itself, such as a format run
    # again after one stopped before its pack.
    if not touched and (folder is None or not (game.watched or restored)):
        return []
    if folder is None:
        # Without a Guided workspace, which keeps the packing receipt, a
        # write packs only what it touched.
        only = {packing_target(name) for name in touched}
        return actions.run(Path(native["source"]), "ace_pack", log, only=only)
    return pack_ace(native, folder, log, touched, restored)


@contextmanager
def write_game(
    root,
    folder=None,
    *,
    log=lambda _line: None,
    paths=None,
    pack=True,
    subject="The text",
    summary=None,
    stage=None,
    action=None,
    restores=False,
):
    """Checks, then yields the `GameWrite` for one write to the game at
    `root`, and packs it once the block succeeds; the outermost write to a
    game whose Git is set up then records its checkpoint.

    `folder` is the game's Guided workspace, which keeps the packing receipt;
    `paths` the files the write will change when known, so a write that packs
    none refuses no archive, one that changes only DazedTL's own records
    records no original files and another write's checkpoint leaves them to
    this one; `pack=False` leaves Data as it is, for writes outside
    `ace_json`, such as guidance and .gitignore, and tools that convert
    between Data and `ace_json`; `subject` names what was written when
    packing fails; `restores` marks a restore of a checkpoint's files. The
    checkpoint is named by `action`'s registry row, the action running the
    write, or else `summary` in `stage`.
    """
    from . import checkpoint_commits, original_files
    from .guided import ace_blocked

    root = Path(root).resolve()
    paths = None if paths is None else list(paths)
    outermost = str(root) not in writing.get()
    status = _checkout(root)
    # A folder that isn't there yet holds no original files to keep.
    first = (
        (outermost or str(root) in unrecorded.get())
        and status is None
        and root.is_dir()
    )
    keeps = paths is None or any(map(original_files.held, paths))
    if first and keeps:
        from dazedtl.projects import location

        if (
            requesting.get()
            and not original_files.recorded(root)
            and original_files.has_files(root)
        ):
            from . import original_record

            raise original_record.refusal(root)
        original_files.ensure_found(root, log)
        # The repository may be new; it names its project from now on.
        location.adopt(root)
    if outermost:
        from . import packed_game

        packed_game.wait(root, requesting.get(), log)
    if paths is not None:
        # A tool run inside the write may change them itself.
        original_files.keep_before_change(root, paths)
    # A VX Ace game's text DazedTL writes is always its ace_json.
    native = {"source": str(root), "data": str(root / "ace_json"), "engine": "ACE"}
    ace = pack and (root / "ace_json").is_dir()
    packs = ace and (
        paths is None or any(str(name).startswith("ace_json/") for name in paths)
    )
    if packs and (blocked := ace_blocked(root)):
        raise ValueError(blocked)
    change = checkpoint_commits.current(action, summary, stage)
    point = (
        checkpoint_commits.Checkpoint(root, paths, change, status, log)
        if outermost and status is not None
        else None
    )
    game = GameWrite(root, packs=ace, restores=restores)
    game._point = point
    token = writing.set(writing.get() | {str(root)})
    left = unrecorded.set(
        unrecorded.get() | {str(root)}
        if first and not keeps
        else unrecorded.get() - {str(root)}
    )
    # Once the block wrote its files, a write that makes no checkpoint leaves
    # its change for the next checkpoint to commit under its name.
    pending = None
    try:
        yield game
        pending = game.touched
        if point is not None and not restores:
            _window_title(root, game, status, log)
            _movie_subtitles(root, game, log)
        if ace:
            game._settle()
            _packed(native, folder, game, log, subject)
        if point is not None:
            game.checkpoint = point.record(change, game.touched)
        pending = None
    finally:
        unrecorded.reset(left)
        writing.reset(token)
        if point is not None:
            point.close(pending)


def _window_title(root, game, status, log):
    """Keeps an RPG Maker MV/MZ game's window title current in the write's
    checkpoint ([window_title](../engine/util/window_title/__init__.py)); a
    failure leaves the title for the next write and never fails this one."""
    from util import window_title

    try:
        window_title.sync(root, game.put, status, log)
    except (OSError, ValueError) as error:
        log(f"Window title not updated: {error}")


def _movie_subtitles(root, game, log):
    """Keeps a game that shows movie subtitles loading DazedTL's plugin for
    them ([movie_subtitles](../engine/util/movie_subtitles/__init__.py)); a
    failure leaves it for the next write and never fails this one."""
    from util import movie_subtitles

    try:
        movie_subtitles.sync(root, game.put, log)
    except (OSError, ValueError) as error:
        log(f"Movie subtitles not kept loading: {error}")


def _packed(native, folder, game, log, subject):
    try:
        _pack(native, folder, game, log)
    except InterruptedError:
        # A stop, which the log raises, stays a stop.
        raise
    except (OSError, ValueError, KeyError) as error:
        if game.everything:
            raise
        raise ValueError(
            f"{subject} is in ace_json, but the game's data could not be "
            f"updated: {error} Pack outside edits, in Release, tries again."
        ) from error
