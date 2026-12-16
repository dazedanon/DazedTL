"""Real Git journeys for correcting a game's recorded version label: the
commits that carry the label are reworded and nothing else of the history
changes, the checkpoints and saved records follow, each refusal leaves
everything as it was, a process ended at any write is finished or undone,
an earlier version stays as it is, and a published branch is only named."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

root, temporary = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / "backend/dazedtl/engine"))
sys.path.insert(0, str(root / "backend"))

from dazedtl import system
from dazedtl.compatibility import checkpoint_history, game_write, original_files
from dazedtl.compatibility.checkpoint_commits import for_action, running
from dazedtl.compatibility.game_write import write_game
from dazedtl.compatibility.translation import TranslationEngine
from dazedtl.translation import checkpoint_records, release
from dazedtl.translation.operations import execute, lifecycle
from dazedtl.translation.project import DEFAULTS
from util import window_title
from util.len_git import setup_git
from util.len_translation import LenProject
from util.version_update import GitWorkflowError, apply_official_update, version_history
from util.version_update import relabel as relabelling
from util.version_update.git_workflow import UNVERSIONED, read_repository

PROJECT = "0" * 32
os.environ[window_title.SETTING] = "DazedAnon"


def git(game, *arguments, check=True):
    return subprocess.run(
        ["git", "-C", str(game), *arguments],
        capture_output=True,
        text=True,
        check=check,
        encoding="utf-8",
    ).stdout


def game(name):
    """A game that states no version, set up as an assistant sets one up.
    Each is a copy of one setup, whose Git launches Windows starts slowly."""
    base = temporary / "base"
    if not base.exists():
        shutil.copytree(root / "tests/fixtures/mz-game", base)
        original_files.ensure_found(base)
        original_files.record(base, original_files.PREPARED, UNVERSIONED)
        setup_git(
            LenProject(base),
            version=UNVERSIONED,
            current_is_untranslated=True,
            manifest=[
                path.relative_to(base).as_posix() for path in base.glob("data/*.json")
            ],
        )
    folder = temporary / name
    shutil.copytree(base, folder)
    return folder


def copied(folder, name):
    """A copy of a game and of its project's records, under `name`."""
    copy = temporary / name
    system.remove_tree(copy, missing_ok=True)
    system.remove_tree(workspace_of(copy), missing_ok=True)
    shutil.copytree(folder, copy)
    shutil.copytree(workspace_of(folder), workspace_of(copy))
    return copy


def write(folder, name, raw, action="export_selected"):
    with running(for_action(action)), write_game(folder, paths=[name]) as written:
        written.put(name, raw)
    return git(folder, "rev-parse", "HEAD").strip()


def workspace_of(folder) -> Path:
    return temporary / (folder.name + "-workspace")


def records(folder, texts=None):
    """The game's project; `texts` is a Guided project's folder of text
    batches."""
    return checkpoint_records.Records(folder, workspace_of(folder), PROJECT, texts)


def shape(folder, ref):
    return git(
        folder, "log", "--format=%T%x00%an%x00%aI%x00%cn%x00%cI%x00%s", ref
    ).splitlines()


def refs(folder):
    return git(folder, "for-each-ref", "--format=%(refname) %(objectname)")


def files(folder):
    """Every saved record of the game and its project, as bytes."""
    workspace = workspace_of(folder)
    found = {
        path.relative_to(temporary).as_posix(): path.read_bytes()
        for base in (
            workspace,
            folder / ".dazedtl",
            folder / ".git/dazedtl/version-update",
        )
        for path in sorted(base.rglob("*"))
        if path.is_file() and path.suffix != ".lock"
    }
    return found


def refused(folder, version, *words):
    before = refs(folder), files(folder)
    try:
        checkpoint_records.relabel(records(folder), version)
    except GitWorkflowError as error:
        assert error.user_facing and all(word in str(error) for word in words), error
    else:
        raise AssertionError(f"{folder.name}: relabelled although {words}")
    assert (refs(folder), files(folder)) == before, folder.name


# A game whose files state no version, with the work of a translation after
# setup: DazedTL's checkpoints, a go back, an undo, and a commit of the
# user's own.
kept = game("kept")
first = write(kept, "data/Map001.json", b'{"line": 1}')
second = write(kept, "data/Map002.json", b'{"line": 2}')
third = write(kept, "data/Map001.json", b'{"line": 3}', "qa_apply")
checkpoint_history.go_back(kept, second)
(kept / "data/Items.json").write_bytes(b'{"own": true}')
# A file of the patch that names a commit is the game's, never a record.
tracked = kept / ".dazedtl/tracked.json"
tracked.parent.mkdir(exist_ok=True)
tracked.write_text(
    json.dumps({"commit": first, "game_version": UNVERSIONED}), encoding="utf-8"
)
git(kept, "add", "-f", "data/Items.json", ".dazedtl/tracked.json")
subprocess.run(
    [
        "git",
        "-C",
        str(kept),
        "-c",
        "user.name=Translator",
        "-c",
        "user.email=translator@example.invalid",
        "commit",
        "-q",
        "-m",
        "fix(text): a commit of the user's own",
    ],
    check=True,
    env={
        **os.environ,
        "GIT_AUTHOR_DATE": "2026-11-29T10:00:00+09:00",
        "GIT_COMMITTER_DATE": "2026-11-29T11:00:00-06:00",
    },
)
fourth = write(kept, "data/Map002.json", b'{"line": 4}')
tip = git(kept, "rev-parse", "HEAD").strip()
prepared = original_files.prepared_record(kept).commit

# The project's saved records, each naming a commit or the label as the app
# writes it: the lifecycle with a delivery, a census, a look's basis, a
# delivery's sidecar, Plugin files' receipts and a look's record in the
# game folder, and a saved run.
workspace = workspace_of(kept)
project = workspace / "translation/projects" / PROJECT
archive = workspace / "deliveries" / PROJECT / (tip + ".zip")
archive.parent.mkdir(parents=True)
archive.write_bytes(b"PK\x05\x06" + bytes(16) + b"(\x00" + tip.encode())
status = read_repository(kept)[0]
basis = release.basis(kept, ["data/Map001.json", "data/Map002.json"])
delivery = {
    "path": str(archive),
    "commit": tip,
    "game_version": UNVERSIONED,
    "stamp": release.stamp(archive),
    **basis,
}
system.write_json(
    project / "lifecycle.json",
    {
        "version": 1,
        "git": {
            "original_commit": status.original_commit,
            "translation_commit": git(kept, "rev-parse", first + "^").strip(),
            "original_version": UNVERSIONED,
            "translation_branch": "main",
        },
        "version_update": {"version": UNVERSIONED, "complete": True},
        "delivery": delivery,
    },
)
system.write_json(
    project / "census.json", {"id": "c1", "snapshot": prepared, "note": tip[:12]}
)
system.write_json(project / "launch-steps.json", {"steps": {"final": {"basis": basis}}})
system.write_json(
    archive.with_suffix(".json"),
    {"commit": tip, "game_version": UNVERSIONED, "files": []},
)
system.write_json(
    kept / ".dazedtl/plugin-work/state.json",
    {"receipts": [{"id": "r1", "commit": third}, {"id": "r2", "commit": fourth}]},
)
# A text batch's receipt, which its undo reads.
batch = workspace / "engine/workflows/native/text-publications/b1/receipt.json"
system.write_json(batch, {"state": "complete", "commit": third, "parent": second})
# A record escaped as json.dumps escapes by default, with a label of its own.
(kept / ".dazedtl/launch-check").mkdir()
(kept / ".dazedtl/launch-check/record.json").write_text(
    json.dumps({"checkpoint": tip, "game_version": UNVERSIONED, "title": "ゲーム"}),
    encoding="utf-8",
)
run = workspace / "translation/runs" / ("1" * 32)
run.mkdir(parents=True)
system.write_json(
    run / "job.json", {"result": {"commit": tip, "game_version": UNVERSIONED}}
)
system.write_json(
    run / "plan.json", {"arguments": {"commit": second, "version": UNVERSIONED}}
)
# The assistant's own work folder and a file the patch holds are not records.
notes = kept / ".dazedtl/len-method/work/git-setup-args.json"
notes.parent.mkdir(parents=True)
system.write_json(notes, {"version": UNVERSIONED, "translation_commit": tip})
# Nor is a copy of game files an older DazedTL backed up there.
backup = kept / ".dazedtl/backups/b1/data/Map001.json"
system.write_json(backup, {"commit": tip, "game_version": UNVERSIONED})
assert not git(kept, "status", "--porcelain"), git(kept, "status")
assert release.current(delivery, kept)

before = {ref: shape(kept, ref) for ref in ("main", "original", original_files.REF)}
timeline = checkpoint_history.timeline(kept)
assert [version["version"] for version in timeline["versions"]] == [UNVERSIONED]
untouched = {
    path: path.read_bytes()
    for path in (
        run / "job.json",
        run / "plan.json",
        notes,
        backup,
        archive,
        tracked,
    )
}
# The window title leaves the placeholder out, read fresh and through the
# read every write of the game reuses.
assert window_title.text(kept, "Cafe Quest") == "Cafe Quest | TL: DazedAnon"
assert (
    window_title.text(kept, "Cafe Quest", game_write.checkout(kept))
    == "Cafe Quest | TL: DazedAnon"
)
# A twin that is never relabelled, to compare what an undo and a go back do.
twin = copied(kept, "twin")

# A process ended at any write is settled by the next start: undone before
# the translation branch moved, finished after it, never between. A game
# with two records outside Git, one in its project and one in its folder.
start = game("start")
system.write_json(
    workspace_of(start) / "translation/projects" / PROJECT / "lifecycle.json",
    {"git": {"original_commit": git(start, "rev-parse", "original").strip()}},
)
system.write_json(
    start / ".dazedtl/launch-check/record.json",
    {"checkpoint": git(start, "rev-parse", "HEAD").strip()},
)
stops = copied(start, "stops")


class Ended(BaseException):
    """The process ending, which nothing catches."""


def settled(folder):
    """The refs and records, without what names when a relabel ran."""
    listing = refs(folder)
    saved = files(folder)
    done = next((name for name in saved if name.endswith("-relabelled.json")), None)
    if done:
        document = json.loads(saved.pop(done))
        for kept_ref in document["kept"]:
            listing = listing.replace(kept_ref.rsplit("/", 1)[0], "<kept>")
        saved[done] = json.dumps(
            {**document, "at": "", "kept": sorted(document["kept"].values())}
        )
    return listing, saved


def journal(folder):
    return next(
        (folder / ".git/dazedtl/version-update").glob("*-relabel.json")
    ).read_text(encoding="utf-8")


def ending_at(count, folder):
    """Relabels `folder`, ending the process before its write number
    `count`, of a ref, a commit, a record or its journal; whether it
    finished first."""
    writes = 0

    def counted(real, writing=lambda _arguments: True):
        def call(*arguments, **options):
            nonlocal writes
            if writing(arguments):
                writes += 1
                if writes == count:
                    raise Ended
            return real(*arguments, **options)

        return call

    def git_writes(arguments):
        return arguments[1] in {"update-ref", "hash-object"}

    with (
        patch.object(
            relabelling, "_run_git", counted(relabelling._run_git, git_writes)
        ),
        patch.object(
            relabelling, "_write_json_atomic", counted(relabelling._write_json_atomic)
        ),
        patch.object(relabelling.system, "unlink", counted(relabelling.system.unlink)),
        patch.object(
            checkpoint_records.system, "write_bytes", counted(system.write_bytes)
        ),
    ):
        try:
            checkpoint_records.relabel(records(folder), "1.00")
        except Ended:
            return False
    return True


old = settled(stops)
states, outcomes = [], []
for count in range(1, 30):
    done = ending_at(count, stops)
    if not done:
        # Ended before its journal was written, it changed nothing.
        outcome = "untouched"
        if checkpoint_records.unsettled(stops):
            outcome = checkpoint_records.settle(records(stops))
        outcomes.append(outcome)
    assert not checkpoint_records.unsettled(stops), count
    states.append(settled(stops))
    if done:
        break
    if outcome == "finished":
        # Start again from the game as it was.
        stops = copied(start, "stops")
    else:
        assert states[-1] == old, (count, outcomes)
# The whole relabel's state is the only other one a stop may leave.
new = states[-1]
assert done and new != old and not git(stops, "status", "--porcelain")
assert [state == new for state in states[:-1]] == [
    outcome == "finished" for outcome in outcomes
], outcomes
# Its writes in order: the new commits, the journal, the record of the
# original's assets, the two records, every ref but the branch, the branch,
# its lasting record, and the journal's removal.
assert outcomes == ["untouched"] * 2 + ["undone"] * 5 + ["finished"] * 2, outcomes
# Git moves several refs one by one, so a stop there can leave some moved:
# the journal still undoes them while the branch has not moved.
stops = copied(start, "stops")
assert not ending_at(6, stops)
git(
    stops,
    "update-ref",
    "refs/heads/original",
    json.loads(journal(stops))["refs"]["refs/heads/original"][1],
)
assert checkpoint_records.settle(records(stops)) == "undone"
assert settled(stops) == old
# A failure, unlike an ended process, is put back before it is raised.
with patch.object(
    checkpoint_records.system, "write_bytes", side_effect=OSError("disk full")
):
    try:
        checkpoint_records.relabel(records(stops), "1.00")
    except OSError:
        pass
    else:
        raise AssertionError("A record that could not be written was passed over")
assert settled(stops) == old and not checkpoint_records.unsettled(stops)

# The relabel itself.
result = checkpoint_records.relabel(records(kept, batch.parents[2]), "1.00")
assert result["changed"] and (result["previous"], result["version"]) == (
    UNVERSIONED,
    "1.00",
), result
assert not result["force_push"] and len(result["kept"]) == 3, result
moved = json.loads(
    next((kept / ".git/dazedtl/version-update").glob("*-relabelled.json")).read_text()
)["commits"]
# No branch and no record of the original files carries the old label, and
# only the label changed: trees, people, both dates and the order stay.
assert UNVERSIONED not in git(
    kept, "log", "--exclude=refs/dazedtl/relabelled/*", "--all", "--format=%B"
)
assert UNVERSIONED in git(kept, "log", "--all", "--format=%B"), (
    "the history as it was is kept"
)
for ref, lines in before.items():
    assert UNVERSIONED in "".join(lines), ref
    assert shape(kept, ref) == [line.replace(UNVERSIONED, "1.00") for line in lines], (
        ref
    )
assert "Translator" in "".join(
    before["main"]
) and "2026-11-29T10:00:00+09:00" in "".join(before["main"])
status = read_repository(kept)[0]
assert (status.original_version, status.translation_version) == ("1.00", "1.00"), status
assert status.worktree_clean and status.ready, status
assert [record.version for record in version_history(kept)] == ["1.00"]
assert git(kept, "rev-parse", result["kept"][-1]).strip() in moved
# The files are the same ones: nothing of the game was written.
assert git(kept, "rev-parse", "HEAD^{tree}") == git(kept, "rev-parse", tip + "^{tree}")
# The window title shows the version at once, by either read.
assert window_title.text(kept, "Cafe Quest") == "Cafe Quest v1.00 | TL: DazedAnon"
assert (
    window_title.text(kept, "Cafe Quest", game_write.checkout(kept))
    == "Cafe Quest v1.00 | TL: DazedAnon"
)


# The checkpoints are the same ones under one version, 1.00.
def renamed(value):
    text = json.dumps(value)
    for was, now in moved.items():
        text = text.replace(was, now)
    return json.loads(text.replace(UNVERSIONED, "1.00"))


after = checkpoint_history.timeline(kept)
assert after == renamed(timeline), "the checkpoints changed in more than ids and label"
assert [version["version"] for version in after["versions"]] == ["1.00"]
assert any(row["taken_out_by"] for row in after["versions"][0]["checkpoints"]), (
    "the go back names its target"
)
# The saved records follow, and only where they name a commit or the label.
state = json.loads((project / "lifecycle.json").read_text(encoding="utf-8"))
assert state["git"]["original_commit"] == status.original_commit, state["git"]
assert (
    state["git"]["original_version"] == "1.00"
    and state["version_update"]["version"] == "1.00"
)
assert state["delivery"]["commit"] == status.translation_commit == moved[tip]
assert state["delivery"]["game_version"] == "1.00" and state["delivery"]["path"] == str(
    archive
)
# The newest delivery is still the current one, and its checkpoint a live one.
assert release.current(state["delivery"], kept)
assert state["delivery"]["checkpoint"] == status.translation_commit
census = json.loads((project / "census.json").read_text(encoding="utf-8"))
assert census == {
    "id": "c1",
    "snapshot": original_files.prepared_record(kept).commit,
    "note": tip[:12],
}
assert census["snapshot"] != prepared
receipts = json.loads(
    (kept / ".dazedtl/plugin-work/state.json").read_text(encoding="utf-8")
)["receipts"]
assert [row["commit"] for row in receipts] == [moved[third], moved[fourth]]
assert json.loads(batch.read_text(encoding="utf-8")) == {
    "state": "complete",
    "commit": moved[third],
    "parent": moved[second],
}
look = json.loads(
    (kept / ".dazedtl/launch-check/record.json").read_text(encoding="utf-8")
)
assert look == {"checkpoint": moved[tip], "game_version": "1.00", "title": "ゲーム"}
assert json.loads(archive.with_suffix(".json").read_text())["commit"] == moved[tip]
for path, raw in untouched.items():
    assert path.read_bytes() == raw, path
# Each checkpoint undoes and is gone back to as before: the same files.
for folder, commit in ((kept, moved[fourth]), (twin, fourth)):
    checkpoint_records.undo(records(folder), commit)
for folder, commit in ((kept, moved[first]), (twin, first)):
    checkpoint_records.go_back(records(folder), commit)


def data(folder):
    return {
        path.name: path.read_bytes() for path in sorted((folder / "data").iterdir())
    }


assert data(kept) == data(twin) and data(kept)["Map001.json"] == b'{"line": 1}'
assert not git(kept, "status", "--porcelain")
# A second run of a finished relabel changes nothing.
again = refs(kept), files(kept)
assert not checkpoint_records.relabel(records(kept), "1.00")["changed"]
assert (refs(kept), files(kept)) == again

# Each refusal leaves the refs and records as they were and says what to do.
dirty = game("dirty")
(dirty / "data/Map001.json").write_bytes(b"{}")
refused(dirty, "1.00", "operation checkpoint", "then relabel")
pending = game("pending")
(pending / ".git/MERGE_HEAD").write_text(git(pending, "rev-parse", "HEAD"))
refused(pending, "1.00", "Git operation", "Finish or abort")
updating = game("updating")
assets = next((updating / ".git/dazedtl/version-update").glob("*-official-assets.json"))
system.write_json(assets.with_name(assets.name.replace("official", "pending")), {})
refused(updating, "1.00", "game update", "version_continue or version_abort")
elsewhere = game("elsewhere")
git(
    elsewhere,
    "worktree",
    "add",
    "-q",
    str(temporary / "elsewhere-original"),
    "original",
)
refused(elsewhere, "1.00", "another Git worktree", "Then relabel")
branched = game("branched")
git(branched, "checkout", "-q", "-b", "other")
refused(branched, "1.00", "translation branch", "Check out main")
unset = temporary / "unset"
shutil.copytree(root / "tests/fixtures/mz-game", unset)
git(unset, "init", "-q", "-b", "main")
refused(unset, "1.00", "operation git_setup")

# A game with an earlier recorded version and an update after it: only the
# current version is relabelled, and the earlier one's label is refused.
updated = game("updated")
write(updated, "data/Map001.json", b'{"line": 1}')
release_folder = temporary / "release"
shutil.copytree(root / "tests/fixtures/mz-game", release_folder)
(release_folder / "data/Map002.json").write_bytes(b'{"new": true}')
record = original_files.record(
    updated, original_files.PREPARED, "2.0-wrong", folder=release_folder, named=True
)
applied = apply_official_update(
    updated, release_folder, "2.0-wrong", prepared_record=record
)
write(updated, "data/Map001.json", b'{"line": 2}')
# The update's saved operations, which the Checkpoints tab reads: it offers a
# finished update again once its result names another version than Git
# does, and applying it again would record the old label over the new one.
runs = workspace_of(updated) / "translation/runs"


def saved(number, action, result, project=PROJECT):
    job = runs / (str(number) * 32) / "job.json"
    system.write_json(
        job,
        {
            "version": 1,
            "project_id": project,
            "kind": "operation",
            "action": action,
            "status": "complete",
            "result": result,
        },
    )
    return job


staged = saved(1, "stage_update", {"version": "2.0-wrong", "original": record})
update = saved(
    2,
    "version_apply",
    {
        "complete": True,
        "version": applied.version,
        "original_commit": applied.original_commit,
        "translation_commit": applied.translation_commit,
    },
)
# An undo's outcome shows beside the checkpoint it made, by its commit.
undone = saved(
    5,
    "checkpoint_undo",
    {"files": 1, "commit": git(updated, "rev-parse", "HEAD").strip()},
)
# Any other operation's result says what it made then, as another
# project's update does of its own game.
others = {
    job: job.read_bytes()
    for job in (
        saved(
            3, "package", {"commit": applied.translation_commit, "version": "2.0-wrong"}
        ),
        saved(4, "version_apply", {"version": "2.0-wrong"}, "f" * 32),
    )
}
assert [entry.version for entry in version_history(updated)] == [
    "2.0-wrong",
    UNVERSIONED,
]
earlier = {
    ref: git(updated, "rev-parse", ref).strip()
    for ref in ("original~1", "main~3", original_files.REF + "~1")
}
earlier_timeline = checkpoint_history.timeline(updated)
refused(updated, UNVERSIONED, "already the label of another version", "game update")
result = checkpoint_records.relabel(records(updated), "2.0")
assert result["changed"], result
assert [entry.version for entry in version_history(updated)] == ["2.0", UNVERSIONED]
now = read_repository(updated)[0]
done = json.loads(update.read_text(encoding="utf-8"))["result"]
assert done["version"] == now.original_version == "2.0", done
assert done["original_commit"] == now.original_commit, done
assert done["translation_commit"] != applied.translation_commit, done
assert json.loads(staged.read_text(encoding="utf-8"))["result"] == {
    "version": "2.0",
    "original": original_files.prepared_record(updated).commit,
}
assert json.loads(undone.read_text(encoding="utf-8"))["result"] == {
    "files": 1,
    "commit": now.translation_commit,
}
for job, raw in others.items():
    assert job.read_bytes() == raw, job
assert earlier == {ref: git(updated, "rev-parse", ref).strip() for ref in earlier}, (
    "an earlier version's commits changed"
)
later = checkpoint_history.timeline(updated)
assert [(v["version"], len(v["checkpoints"])) for v in later["versions"]] == [
    ("2.0" if v["version"] == "2.0-wrong" else v["version"], len(v["checkpoints"]))
    for v in earlier_timeline["versions"]
], later
assert later["versions"][1] == earlier_timeline["versions"][1], (
    "the earlier version's checkpoints changed"
)
# The update's commit names the record it was made from, under its new id.
named = original_files.prepared_record(updated)
assert named is not None and named.version == "2.0" and named.commit != record, named
assert "2.0-wrong" not in git(
    updated, "log", "--branches", original_files.REF, "--format=%B"
)

# A clone whose remote-tracking branches sit at the old commits: the result
# says a force-push is needed, and nothing is fetched or pushed.
remote = temporary / "remote.git"
published = game("published")
git(temporary, "init", "-q", "--bare", str(remote))
git(published, "remote", "add", "origin", str(remote))
git(published, "push", "-q", "origin", "main", "original")
git(published, "fetch", "-q", "origin")
git(published, "branch", "-q", "--set-upstream-to=origin/main", "main")
# A remote that can no longer be reached fails any command that would use it.
git(published, "remote", "set-url", "origin", str(temporary / "gone.git"))
there = refs(remote)
tracking = git(published, "for-each-ref", "refs/remotes")
# A game set up before its assets were recorded has no other record that
# changes with the relabel, and the read its writes reuse still sees it.
next(
    (published / ".git/dazedtl/version-update").glob("*-official-assets.json")
).unlink()
assert (
    window_title.text(published, "Cafe", game_write.checkout(published))
    == "Cafe | TL: DazedAnon"
)
# As the project helper's operation runs it, which saves the lifecycle too.
system.write_json(
    workspace_of(published) / "translation/projects" / PROJECT / "lifecycle.json",
    {
        "version": 1,
        "git": {"original_version": UNVERSIONED},
        "runtime_manifest": "m.json",
    },
)
result = execute(
    TranslationEngine(temporary / "profile"),
    workspace_of(published),
    {"project_id": PROJECT, "id": "b" * 32},
    {
        "source": str(published),
        "options": DEFAULTS,
        "action": "relabel_version",
        "arguments": {"version": "1.00"},
    },
    lambda: False,
)
assert lifecycle(workspace_of(published), PROJECT) == {
    "version": 1,
    "git": {"original_version": "1.00"},
    "runtime_manifest": "m.json",
}
assert (
    window_title.text(published, "Cafe", game_write.checkout(published))
    == "Cafe v1.00 | TL: DazedAnon"
)
assert result["force_push"] == ["origin/main", "origin/original"], result
assert (
    "force-push" in result["message"] and "Ask the user first" in result["message"]
), result
assert (
    refs(remote) == there and git(published, "for-each-ref", "refs/remotes") == tracking
)
assert (
    git(published, "rev-parse", "main").strip()
    != git(published, "rev-parse", "origin/main").strip()
)
