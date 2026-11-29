"""The launch check at the points of a project's work it is run for, and the
one fact each look ends in (STATUS).

Three steps, each the launch check (launch_check) run for its own point:

- `untouched`: the game as it came, before any other work.
- `canary`: the first translated text, installed as players will get it.
- `final`: the finished build, in the QA phase.

A look reports what was started, where, and what its window showed, and never
says that the game works or is broken: the assistant judges it. Nothing waits
for one, and a bad one refuses nothing (user, 2026-11-29). The window's title
is reported and is none of the words the assistant named; only what it read
in the picture is (`look`).

The user may override the finished build's status with their own words
(`answer`), which no helper command reaches.

The steps are kept in the project's records (RECORD), outside the game the
assistant works in, and signed as an approval is (approval), so no file an
assistant writes stands in for a look or an answer. The final step, looked at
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
# The user's override of the finished build's status, and its words.
ANSWERS = {
    "checked": "You checked it yourself",
    "without": "You went on without it",
}
# What a look says, one fact each.
STATUS = {
    "not-looked": "Not looked",
    "could-not-look": "Could not look",
    "did-not-start": "Did not start",
    "no-window": "No window",
    "blank": "Blank picture",
    "closed": "A window drew, then closed",
    "drew": "A window drew",
    "seen": "Translation seen",
    "not-shown": "Translation not shown",
}
# The ones in which a window drew and stayed, so its picture can be read.
DREW = ("drew", "seen", "not-shown")
CHANGED = "The game's files changed since the last look."
# What of a check each step keeps.
KEPT = (
    "outcome",
    "cause",
    "screen",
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
    the translated texts to look for, the last ones named when empty, and
    *paths* the patch's files. Returns the check with the step's status."""
    basis = release.basis(source, paths) if step == FINAL else None
    check = launch_check.run(source, executable, paths, stopped, progress)
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].setdefault(step, {})
    # A look that could not look replaces none in which a window drew.
    kept = _seen(check) == "could-not-look" and _state(step, saved, source) in DREW
    if not kept:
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
    reply = _reply(step, record, source)
    if kept:
        reply["next"] = (
            "DazedTL could not look this time, so the earlier look's status "
            f"stays. {reply['next']}"
        )
    return {**check, **reply}


def look(workspace, project_id, source, step, read):
    """Keeps the texts the assistant *read* in the picture of *step*'s last
    look, none when it could read none; refuses when there is no such picture
    of a window that drew and stayed."""
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].get(step) or {}
    state = _state(step, saved, source)
    if state == "not-looked":
        raise ValueError(
            f"There is no picture of {NAMES[step]} to read: run launch-check "
            f"--step {step} first and follow what it prints."
        )
    if state not in DREW:
        raise ValueError(
            f"The last look at {NAMES[step]} ended in “{STATUS[state]}”, so no "
            f"text is read of it. {_next(step, saved, source)}"
        )
    if step != UNTOUCHED and not saved["texts"]:
        raise ValueError(
            "No text was named to look for. Run launch-check "
            f"--step {step} --text with each translated text the game shows."
        )
    if not saved.get("picture") or _picture(source, step) != saved["picture"]:
        raise ValueError(
            "The picture that check saved is gone or changed. Run launch-check "
            f"--step {step} again."
        )
    new = _texts(read, "you read in the picture") if read else []
    saved["read"] = list(dict.fromkeys([*saved["read"], *new]))
    saved["looked"] = True
    _save(workspace, project_id, record)
    return _reply(step, record, source)


def answer(workspace, project_id, source, choice, paths):
    """Keeps the user's own override of the finished build's status, for the
    game's files *paths* as they are."""
    if choice not in ANSWERS:
        raise ValueError("Choose one of the launch check's answers.")
    record = deepcopy(_record(workspace, project_id))
    record["steps"].setdefault(FINAL, {})["answer"] = {
        "choice": choice,
        "by": "user",
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "basis": release.basis(source, paths),
    }
    _save(workspace, project_id, record)


def named(workspace, project_id, step, texts, pair):
    """*texts* as *step* takes them: the translated texts to look for in the
    running game, in the project's language *pair*. The assistant names them
    before it looks; a step looked at before keeps its own."""
    if step == UNTOUCHED:
        if texts:
            raise ValueError("The untouched game shows no translated text to name.")
        return []
    saved = _record(workspace, project_id)["steps"]
    if not texts and (saved.get(step) or {}).get("texts"):
        return []
    texts = _texts(texts, "the game shows once it is open")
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


def packaged(workspace, project_id, source):
    """What was seen of the build a patch holds, for the patch's own record:
    the look's fact, when it was made, and the user's override."""
    row = _view(FINAL, _final(_record(workspace, project_id)), source)
    return {
        "state": row["state"],
        "at": row["checked_at"],
        "answer": row["answer"],
    }


def delivered(launch):
    """What a patch's record says of its build, as `packaged` wrote it, in
    the words its row shows; None for a patch packaged before there was one."""
    if not launch:
        return None
    if "state" not in launch:
        # Records from before a look was a fact: a pass needed a drawn window
        # and may have come from its title alone, and "unseen" held anything
        # from no look to a bad one, so it says nothing.
        seen = launch.get("seen")
        status = STATUS["drew"] if seen == "passed" else ANSWERS.get(seen)
        return {"status": status, "at": launch.get("at")} if status else None
    given = launch.get("answer")
    return {
        "status": ANSWERS[given["choice"]] if given else STATUS[launch["state"]],
        "at": given["at"] if given else launch["at"],
    }


def view(workspace, project_id, source):
    """Where the project's steps stand, for the app and the helper: the early
    ones that were looked at and the final one."""
    record = _record(workspace, project_id)
    return {
        "steps": [
            _view(step, record["steps"].get(step) or {}, source)
            for step in STEPS
            if step == FINAL or (record["steps"].get(step) or {}).get("check")
        ]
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
            # Another check's record, signed for the same project.
            or "steps" not in receipt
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


def _seen(check):
    """The fact a *check* alone ends in, before anyone reads its picture."""
    outcome = check["outcome"]
    if outcome == "seen":
        if (check.get("picture") or {}).get("blank", True):
            return "blank"
        return "closed" if check.get("closed") else "drew"
    if outcome == "no-window":
        return "no-window"
    if outcome == "not-started" and check.get("cause") != "computer":
        # A check from before the cause was kept does not say which it was.
        return "did-not-start" if check.get("cause") else "not-looked"
    return "could-not-look"


def _state(step, saved, source):
    """The one of STATUS a step is at, for what is there now."""
    check = saved.get("check")
    if not check or _outdated(step, saved, source):
        return "not-looked"
    state = _seen(check)
    if state != "drew" or step == UNTOUCHED or not saved["texts"]:
        return state
    if not saved.get("looked", bool(saved["read"])):
        return state
    return "not-shown" if len(_unread(saved)) == len(saved["texts"]) else "seen"


def _outdated(step, saved, source):
    """Whether the game's files changed since the finished build's look."""
    return (
        step == FINAL
        and bool(saved.get("check"))
        and not release.stands(saved.get("basis") or {}, source)
    )


def _answered(saved, source):
    """Whether the user answered for the finished build as it is."""
    given = saved.get("answer")
    return bool(given) and bool(release.stands(given.get("basis") or {}, source))


def _view(step, saved, source):
    outdated = _outdated(step, saved, source)
    state = _state(step, saved, source)
    # A look that says nothing of what is there now shows nothing of it.
    check = {} if state == "not-looked" else saved.get("check") or {}
    given = saved.get("answer") if _answered(saved, source) else None
    return {
        "step": step,
        "state": state,
        "status": STATUS[state],
        "summary": CHANGED if outdated else check.get("summary", ""),
        "caption": _caption(saved) if check else "",
        "hidden": bool(check.get("hidden")),
        "checked_at": check.get("checked_at"),
        "executable": check.get("executable", ""),
        # A look from before the screen was kept says nothing of it.
        "where": ["the working folder", "this computer", check["screen"]]
        if check.get("screen")
        else [],
        "picture": bool(check and saved.get("picture")),
        "texts": saved.get("texts", []),
        "unread": _unread(saved) if check else [],
        "answer": {
            "status": ANSWERS[given["choice"]],
            **{key: given[key] for key in ("choice", "by", "at")},
        }
        if given
        else None,
    }


def _reply(step, record, source):
    """What the helper adds to a look, or to a reading of its picture."""
    saved = record["steps"].get(step) or {}
    row = _view(step, saved, source)
    return {
        **{key: row[key] for key in ("step", "state", "status", "where", "unread")},
        "next": _next(step, saved, source),
    }


def _next(step, saved, source):
    """What the assistant does next for *step*: it judges what was seen, acts
    on what is the build's, and goes on."""
    if step == FINAL and _answered(saved, source):
        words = ANSWERS[saved["answer"]["choice"]]
        return f"The user answered for this build in DazedTL, “{words}”, so go on."
    state = _state(step, saved, source)
    run = f"launch-check --step {step}"
    unread = ", ".join(f"“{text}”" for text in _unread(saved))
    if state == "not-looked":
        return f"Nothing was seen of what is there now: run {run} again."
    if state == "could-not-look":
        return (
            "DazedTL could not look, for the reason the summary gives, which says "
            "nothing about the game. Say so in your report and go on."
        )
    if state == "seen":
        return (
            f"Recorded. {unread} was not read: judge whether that screen should "
            "show it, and go on."
            if unread
            else "Recorded, so go on."
        )
    if state == "drew":
        read = (
            f"Open {capture_path(step)} in the game folder, look at it, and run "
            f"{run} --looked with each text you read in it"
        )
        if step == UNTOUCHED:
            return (
                f"{read}. If it shows an error message or anything but the game "
                "running, tell the user so plainly, and go on."
            )
        if not saved["texts"]:
            return f"Run {run} --text with each translated text the game shows."
        return (
            f"{read}, or --looked with none when none is there. The title is none "
            f"of them. Look for {unread}."
        )
    if step == UNTOUCHED:
        return (
            "The game was like this before anything was done to it. Look at what "
            "the summary says and any picture, tell the user plainly what you "
            "make of it before any other work, and go on."
        )
    return (
        "Judge what that means from the summary, any picture and what the "
        "untouched game did: the build, this computer, a launcher, a slow start, "
        "or a screen with no text. Fix what is the build's and look again; after "
        "the second look, report what you could not fix and go on."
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
    """The texts named for a look that what was read in its picture does not
    show. The window's title shows none: patches set it apart from the text."""
    shown = saved.get("read", [])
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
