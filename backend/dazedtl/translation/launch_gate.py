"""The launch check at the points of a project's work it is run for: the game
has to be seen running on its user's computer before its patch is packaged,
or the user has to say in the app that the work goes on without it.

Three steps, each the launch check (launch_check) run for its own point:

- `untouched`: the game as it came, before any other work, so a game that
  does not start or draw here is known before anything is done to it.
- `canary`: the first translated text, installed as players will get it, so a
  delivery that does not reach the running game is known before the text is
  translated.
- `final`: the finished build, in the QA phase.

Only the patch waits, for the last (`package`), which is the one Progress
shows: the assistant tells the user what the first two saw, and they hold
nothing back, since translation never waits for a launch check (user,
2026-11-29).

A step passes only by what the check read off the game's own window: it
opened, stayed open and drew a picture, the assistant read that picture
(`look`), since an error message is drawn as well, and every translated text
it named beforehand shows in the window's title or in what it read. A check
that could not look, such as behind a locked screen, says nothing of the
game, so it replaces no pass. Only the user's own answer stands in for the
final check (`answer`), which no helper command reaches.

The steps are kept in the project's records (RECORD), outside the game the
assistant works in, and signed as an approval is (approval), so no file an
assistant writes stands in for a check or an answer. The final step, checked
or answered, stands for the game's files as they were, by the rule a built
ZIP stays current (release.stands).
"""

import unicodedata
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from util.source_text import source_left

from dazedtl import system
from dazedtl.freshness import Digests
from dazedtl.storage import write_json

from . import approval, launch_check, release
from .files import project_path, read_evidence, read_json

UNTOUCHED, CANARY, FINAL = STEPS = ("untouched", "canary", "final")
RECORD = "launch-steps.json"
VERSION = 1
# The user's answers: they looked at the running game, or go on without.
CHECKED, WITHOUT = CHOICES = ("checked", "without")
# What of a check each step keeps.
KEPT = (
    "outcome",
    "summary",
    "checked_at",
    "executable",
    "window",
    "picture",
    "closed",
    "hidden",
)
TEXTS = 12
TEXT_LENGTH = 200
NAMES = {
    UNTOUCHED: "the untouched game",
    CANARY: "the canary",
    FINAL: "the finished build",
}
# Why the patch waits, in the user's terms, by where the final check stands.
PACKAGE = {
    "missing": "The finished build hasn't been seen running on this computer.",
    "cannot-look": "DazedTL couldn't look at the finished build when it started it.",
    "failed": "The finished build didn't pass its launch check.",
    "look": "Nobody has looked at the finished build's picture yet.",
    "outdated": "The game's files changed since the finished build was seen running.",
}
# The records as polls read them, each while its file holds.
_records = Digests(limit=64)


def capture_path(step):
    """Where a step's picture is kept in the game folder, beside the last
    check's."""
    return f"{launch_check.FOLDER}/{step}.png"


def forget(workspace, project_id):
    """Drops what was seen and answered, as when the game goes back to its
    original."""
    system.unlink(_path(workspace, project_id), missing_ok=True)


def run(
    workspace,
    project_id,
    source,
    step,
    texts,
    executable,
    paths,
    stopped,
    progress,
):
    """Runs the launch check for *step* and keeps what it saw; *texts* are
    the translated texts it must show, the last ones named when empty, and
    *paths* the patch's files. Returns the check with where the step
    stands."""
    basis = release.basis(source, paths) if step == FINAL else None
    check = launch_check.run(source, executable, paths, stopped, progress)
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].setdefault(step, {})
    # A look at nothing takes no pass away.
    if not (
        check["outcome"] in {"cannot-look", "running"}
        and _state(step, saved, source) == "passed"
    ):
        picture = _keep_picture(source, step)
        record["steps"][step] = {
            **{key: saved[key] for key in ("answer",) if key in saved},
            "check": {key: check[key] for key in KEPT if key in check},
            "texts": list(texts) or saved.get("texts", []),
            "read": [],
            **({"picture": picture} if picture else {}),
            **({"basis": basis} if basis else {}),
        }
        _save(workspace, project_id, record)
    return {**check, **_reply(step, record, source)}


def look(workspace, project_id, source, step, read):
    """Keeps the texts the assistant *read* in the picture of *step*'s last
    check; refuses when there is no such picture to read."""
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].get(step) or {}
    state = _state(step, saved, source)
    if state not in {"look", "passed"}:
        raise ValueError(
            f"There is no picture of {NAMES[step]} to read: run launch-check "
            f"--step {step} first and follow what it prints."
        )
    if not saved.get("picture") or _picture(source, step) != saved["picture"]:
        raise ValueError(
            "The picture that check saved is gone or changed. Run launch-check "
            f"--step {step} again."
        )
    saved["read"] = list(
        dict.fromkeys([*saved["read"], *_texts(read, "you read in the picture")])
    )
    _save(workspace, project_id, record)
    return _reply(step, record, source)


def answer(workspace, project_id, source, choice, paths):
    """Keeps the user's own answer for the finished build, which stands in
    for its check, for the game's files *paths* as they are."""
    if choice not in CHOICES:
        raise ValueError("Choose one of the launch check's answers.")
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].setdefault(FINAL, {})
    if _stands(saved, source):
        raise ValueError("This launch check needs no answer anymore.")
    saved["answer"] = {
        "choice": choice,
        "by": "user",
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "basis": release.basis(source, paths),
    }
    _save(workspace, project_id, record)


def named(workspace, project_id, step, texts, pair):
    """*texts* as *step* takes them: the translated texts that must show in
    the running game, in the project's language *pair*. The assistant names
    them before it looks; a step checked before keeps its own."""
    if step == UNTOUCHED:
        if texts:
            raise ValueError("The untouched game shows no translated text to name.")
        return []
    saved = _record(workspace, project_id)["steps"]
    if not texts and (saved.get(step) or {}).get("texts"):
        return []
    texts = _texts(texts, "the game must show once it is open")
    before = _caption(saved.get(UNTOUCHED) or {})
    for text in texts:
        if source_left(text, "", pair["source"], pair["target"]):
            raise ValueError(
                f"“{text}” is not translated. Name text only the translation shows."
            )
        if before and _shows(before, text):
            raise ValueError(
                f"The untouched game's title already shows “{text}”. Name text "
                "only the translation shows."
            )
    return texts


def package(workspace, project_id, source):
    """Why the patch waits, as (the assistant's next step, the user's
    reason), or None."""
    saved = _final(_record(workspace, project_id))
    if _stands(saved, source):
        return None
    reason = PACKAGE[_state(FINAL, saved, source)]
    return (
        f"{reason[:-1]}: run launch-check --step final and follow what it prints.",
        reason,
    )


def packaged(workspace, project_id, source):
    """How the finished build a patch holds was seen, for the patch's own
    record: `passed`, the user's answer, or `unseen`, and when."""
    saved = _final(_record(workspace, project_id))
    if _state(FINAL, saved, source) == "passed":
        return {"seen": "passed", "at": saved["check"]["checked_at"]}
    if _answered(saved, source):
        return {"seen": saved["answer"]["choice"], "at": saved["answer"]["at"]}
    return {"seen": "unseen", "at": None}


def view(workspace, project_id, source):
    """Where the project's steps stand, for the app and the helper: the early
    ones that were checked and the final one, with why the patch waits, ""
    when it doesn't."""
    record = _record(workspace, project_id)
    steps = [
        _view(step, record["steps"].get(step) or {}, source)
        for step in STEPS
        if step == FINAL or (record["steps"].get(step) or {}).get("check")
    ]
    final = steps[-1]
    return {
        "steps": steps,
        "package": "" if final["stands"] else PACKAGE[final["state"]],
    }


def picture(workspace, project_id, source, step):
    """The picture of *step*'s last check, as a data URL."""
    import base64

    saved = _record(workspace, project_id)["steps"].get(step) or {}
    if not saved.get("picture") or _picture(source, step) != saved["picture"]:
        raise ValueError("That launch check's picture is gone or changed.")
    raw = system.read_bytes(project_path(source, capture_path(step)))
    return {"url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii")}


def _path(workspace, project_id):
    return Path(workspace) / "translation/projects" / project_id / RECORD


def _record(workspace, project_id):
    """The project's steps, which only a copy of it may change. A record this
    profile didn't sign for this project holds nothing."""
    path = _path(workspace, project_id)
    nothing = {"version": VERSION, "steps": {}}
    try:
        info = path.lstat()
    except FileNotFoundError:
        return nothing

    def read():
        try:
            receipt = approval.opened(workspace, read_json(path))
        except ValueError, OSError:
            receipt = None
        if (
            receipt is None
            or receipt.get("version") != VERSION
            or receipt.get("project_id") != project_id
        ):
            return nothing
        return {key: receipt[key] for key in nothing}

    return _records.remember(str(path), info, read)


def _save(workspace, project_id, record):
    write_json(
        _path(workspace, project_id),
        approval.sealed(workspace, {**record, "project_id": project_id}),
    )


def _final(record):
    return record["steps"].get(FINAL) or {}


def _state(step, saved, source):
    """Where a step's check stands: `missing`; `cannot-look`, when it read no
    window and says nothing of the game; `failed`; `look`, when the picture
    is still to be read; `outdated`, when the game's files changed since the
    finished build was checked; or `passed`."""
    check = saved.get("check")
    if not check:
        return "missing"
    if step == FINAL and not release.stands(saved.get("basis") or {}, source):
        return "outdated"
    if check["outcome"] in {"cannot-look", "running"}:
        return "cannot-look"
    if (
        check["outcome"] != "seen"
        or check.get("closed")
        or (check.get("picture") or {}).get("blank", True)
    ):
        return "failed"
    named = step == UNTOUCHED or saved["texts"]
    return "passed" if named and saved["read"] and not _unread(saved) else "look"


def _answered(saved, source):
    """Whether the user answered for the finished build as it is."""
    given = saved.get("answer")
    return bool(given) and bool(release.stands(given.get("basis") or {}, source))


def _stands(saved, source):
    """Whether the finished build's check or the user's answer stands."""
    return _state(FINAL, saved, source) == "passed" or _answered(saved, source)


def _view(step, saved, source):
    state = _state(step, saved, source)
    given = saved.get("answer") if _answered(saved, source) else None
    check = saved.get("check") or {}
    return {
        "step": step,
        "state": state,
        "stands": state == "passed" or bool(given),
        "summary": check.get("summary", ""),
        "caption": _caption(saved),
        "hidden": bool(check.get("hidden")),
        "checked_at": check.get("checked_at"),
        "picture": bool(saved.get("picture")),
        "texts": saved.get("texts", []),
        "unread": _unread(saved) if check else [],
        "answer": {key: given[key] for key in ("choice", "by", "at")}
        if given
        else None,
    }


def _reply(step, record, source):
    """What the helper adds to a check, or a look at its picture."""
    saved = record["steps"].get(step) or {}
    return {
        "step": step,
        "state": _state(step, saved, source),
        "unread": _unread(saved),
        "next": _next(step, saved, source),
    }


def _next(step, saved, source):
    """What the assistant does next for *step*. Only the finished build's
    check stops it; what an early one saw it tells the user and goes on."""
    if step == FINAL and _answered(saved, source):
        return "The user answered this launch check in DazedTL, so go on."
    state = _state(step, saved, source)
    run = f"launch-check --step {step}"
    if step == FINAL:
        otherwise = (
            "report this as the progress blocker, saying that Launch check on "
            "DazedTL's Progress tab is where the user checks again, says they "
            "checked it themselves or continues without it, then wait with "
            f"{run} --wait 60. Nothing you record stands in for their answer."
        )
    else:
        otherwise = (
            "tell the user so plainly, with what the summary says, and go on "
            "without waiting for an answer. It stays not passed."
        )
    if state == "passed":
        return "Passed, so go on."
    if state == "look":
        look = (
            f"Open {capture_path(step)} in the game folder, look at it, and run "
            f"{run} --looked with each text you read in it."
        )
        if step == UNTOUCHED:
            return (
                f"{look} If it shows an error message or anything but the game "
                f"running, record nothing: {otherwise}"
            )
        unread = ", ".join(f"“{text}”" for text in _unread(saved))
        missing = f" The title doesn't show {unread}." if unread else ""
        return (
            f"{look}{missing} Name only what the picture shows: if it doesn't show "
            "the translation, the delivery doesn't reach the game its player "
            f"starts, so fix it and check again. If you can't, {otherwise}"
        )
    if state == "cannot-look":
        return (
            "DazedTL could not look, which says nothing about the game. Do what "
            f"the summary says if you can and check again; otherwise {otherwise}"
        )
    if state == "failed":
        return (
            "The game doesn't run or draw as its player starts it here, before "
            f"anything was done to it: before any other work, {otherwise}"
            if step == UNTOUCHED
            else "What you installed doesn't run or show as its player starts it "
            f"here: fix it and check again. If you can't, {otherwise}"
        )
    if state == "outdated":
        return f"The game's files changed since this check: run {run} again."
    return f"Run {run}" + (
        "." if step == UNTOUCHED else " --text with each translated text it must show."
    )


def _texts(texts, what):
    """*texts* as given, refusing none, too many or too long."""
    if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
        texts = []
    texts = list(dict.fromkeys(" ".join(text.split()) for text in texts))
    if not texts or "" in texts:
        raise ValueError(f"Name the text {what}.")
    if len(texts) > TEXTS or any(len(text) > TEXT_LENGTH for text in texts):
        raise ValueError(
            f"Name at most {TEXTS} texts of at most {TEXT_LENGTH} characters."
        )
    return texts


def _plain(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _shows(shown, text):
    return _plain(text) in _plain(shown)


def _unread(saved):
    """The texts named for a check that neither its window's title nor what
    was read in its picture shows."""
    shown = [_caption(saved), *saved.get("read", [])]
    return [
        text
        for text in saved.get("texts", [])
        if not any(_shows(row, text) for row in shown)
    ]


def _caption(saved):
    return ((saved.get("check") or {}).get("window") or {}).get("caption", "")


def _keep_picture(source, step):
    """Copies the last check's picture as *step*'s own and returns its
    SHA-256; None, with the step's earlier one gone, when it took none."""
    kept = project_path(source, capture_path(step), exists=False)
    try:
        taken = project_path(source, launch_check.CAPTURE)
    except ValueError:
        system.unlink(kept, missing_ok=True)
        return None
    system.write_bytes(kept, system.read_bytes(taken))
    return _picture(source, step)


def _picture(source, step):
    try:
        return read_evidence(project_path(source, capture_path(step)))[1]
    except ValueError, OSError:
        return None
