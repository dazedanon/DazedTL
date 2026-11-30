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

No screen shows a look or its status: they are the assistant's to judge
(user, 2026-11-30: "the check is a tool"). The one thing a screen shows is
a problem with the finished build that the assistant reports and could not
fix (`report`), in its own words, beside the build, for the patch's files as
they were when it reported it (user, 2026-11-30: "Nothing unless a
problem"). It goes once those files change or the assistant takes it back,
and it holds nothing back.

The steps are kept in the project's records (RECORD), outside the game the
assistant works in, and signed as an approval is (approval), so no file an
assistant writes stands in for a look or a report.

Each step's look stands for what it looked at (`_basis`): the untouched game
for the version of the original game's files (originals.version), the canary
and the final step for the patch's files as they were, by the rule a built
ZIP stays current (release.stands), or for them as a game that rewrites some
of them whenever it runs left them. Once that changes, the finished build's
look and a problem reported with it stop standing; an early step's look keeps
showing what it saw at that point of the work, but answers nothing more.

A look is heavy, so it is made only when necessary (the user, 2026-11-28: "it
needs to be efficiently used"). The assistant asking again while what a look
saw is unchanged is answered from its record (`asked`) when a window drew and
stayed in it, and DazedTL starts at most LOOKS looks for a step while that is
unchanged, a forced look included. A look that could not look spends none,
even one that started a game whose window nothing showed, as behind a locked
screen (the coordinator's reading: a locked screen overnight must not spend
the limit).

A look that started the game and took no picture, as on a screen that showed
nothing of its window, ends in its own status ("started") with what the start
itself showed beside it (EVIDENCE), and is otherwise kept as one that could
not look: it counts as no look, replaces none in which a window drew, and
raises no notice. "Could not look" stays for a look that started nothing or
saw nothing of the start. Every status carries the start's evidence where its
look kept it; a record from before it was kept reads as it did.

The untouched game's look is kept for each way of looking, stamped with the
version of the original's files; a later look the same way waits at least as
long as it took and adds plain facts comparing the two (`_compared`), on
which no status depends. A look that tried a hidden way, a hidden display or
a hidden desktop, and the real screen (game_launch) keeps what each way
returned, counts as one look, and keeps each way's untouched look for that
way alone. What a hidden way alone saw, a blank picture or no window, which
may be that way's and not the game's, is not acted on until the real
screen shows the same (`HIDDEN_ONLY`), and while the real screen is still
locked or off its record answers the assistant's ask, since a new look would
see no more there and the second look is kept for the real screen.

A look runs only while the project is idle and gives way to anything the user
or the assistant starts (translation/jobs). A look that was stopped saw
nothing, so it is no status: the step keeps what it held, "Not looked" when
that is nothing, with a note of the stop and its reason (`stopped`), and the
stopped look counts as none and answers no ask. One asked for while other
work runs is not started and stops nothing (NOT_STARTED, LOOKING).
"""

import unicodedata
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from util.source_text import source_left

from dazedtl import system
from dazedtl.freshness import Digests
from dazedtl.storage import write_json

from . import approval, launch_check, originals, release
from .files import project_path, read_evidence, read_json

UNTOUCHED, CANARY, FINAL = STEPS = ("untouched", "canary", "final")
RECORD = "launch-steps.json"
VERSION = 1
# The longest problem the assistant reports for the screen to show.
PROBLEM_LENGTH = 600
# What a look says, one fact each.
STATUS = {
    "not-looked": "Not looked",
    "could-not-look": "Could not look",
    "started": "Started, no picture",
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
# The ones in which no picture was taken: nothing was started or seen of the
# start, or the game started and nothing showed or pictured its window. A
# look that ends in one counts as none and replaces none in which a window
# drew.
NO_PICTURE = ("could-not-look", "started")
# Why a look was stopped before it saw anything.
STOPPED = {
    "asked": "a stop was asked for in DazedTL",
    "yielded": "other work started in DazedTL, and a look gives way to it",
    "closed": "DazedTL closed",
}
# What a look asked for while it cannot start is told; it stops nothing.
NOT_STARTED = (
    "DazedTL did not look: other work is running in DazedTL, and a look "
    "starts only while nothing else does. That says nothing about the game. "
    "Leave that work running, and ask again once it has ended."
)
LOOKING = (
    "DazedTL did not look again: it is looking at this game now. Wait for "
    "that look to end, then ask again; its record answers when it can."
)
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
    "took",
    "print",
    "closed",
    "hidden",
    "tried",
    "start",
    "probes",
)
# What a look's start itself showed, picture or not, and whether a runtime
# hook's self-test answered on it (launch_check): facts beside every status.
EVIDENCE = ("start", "probes")
TEXTS = 12
TEXT_LENGTH = 200
# The most looks DazedTL starts for one step while what it looks at is
# unchanged: a look and one after a fix.
LOOKS, TIMES = 2, "twice"
# What starts the count of a step's looks again.
AGAIN = {
    UNTOUCHED: "An official update of the game",
    CANARY: "A change to the patch's files",
    FINAL: "A new build or any change to the patch's files",
}
NAMES = {
    UNTOUCHED: "the untouched game",
    CANARY: "the canary",
    FINAL: "the finished build",
}
# The records as polls read them, each while its file holds.
_records = Digests(limit=64)


# What a look's report on its way of looking asks of an assistant, in both
# methods' texts: a look tries a hidden way first where there is one.
HIDDEN_ONLY = (
    "Leave a blank picture or a missing window seen only on a hidden display "
    "or a hidden desktop alone until the real screen shows the same, and when "
    "DazedTL could look neither way, report the reason it gives for each."
)
# What a look that started the game and took no picture asks of an assistant,
# in both methods' texts: the start's own facts are all it saw.
STARTED_ONLY = (
    "When a look started the game and took no picture, its `start` and summary "
    "say what the start showed: whether the game's program came up, how long it "
    "ran, its window and how it ended. Report those facts as all it saw, and go "
    "on; a game that closed by itself is judged as one whose window drew and "
    "then closed."
)
# What a look's start is to a patch whose text a runtime hook looks up, in
# the texts that look at a build: the start its self-test answers on.
HOOK_START = (
    "Where the patch's runtime hook has a probe list written, a look's start is "
    "the start its self-test answers on: `probes` says whether it answered and "
    "for how many probes, and hook-probes --check judges the answers."
)


def told(run):
    """How an assistant tells the user of a problem with the finished build
    that it could not fix, given the helper's launch-check command *run*:
    the one text every look at the finished build ends with, in both
    methods, and the only way a look reaches the user's screen."""
    return (
        "The user sees nothing of a look unless you tell them: for a problem with "
        "the game you could not fix, or a look neither way could make when that "
        f'matters for the build, run {run} --step final --problem "<sentence>" '
        "with one plain sentence for the user saying what is wrong and what would "
        "fix it. DazedTL shows it beside the build, and it blocks nothing, until "
        f"the patch's files change; once it is fixed, run {run} --step final "
        '--problem "" to take it back.'
    )


def first_look(run):
    """How an assistant sees the untouched game run before any other work,
    given the helper's launch-check command *run*: the one text both
    methods' tasks give it, Assistant-led's starting prompt and Guided's
    setup task."""
    return (
        f"{run} --step untouched starts it as the user's double-click does, reads "
        "its window and closes it again; open the picture it saves and record the "
        "text you read in it with --looked. If it doesn't start or draw here, or "
        "DazedTL couldn't look, tell the user so plainly before any other work, "
        f"with what it says, and go on. {HIDDEN_ONLY} {STARTED_ONLY} A launch "
        "check reports a "
        "fact, which you judge, and never say more than it: nothing it reports "
        "holds back any work."
    )


def final_look(run, fix):
    """How an assistant looks at the finished build and reads the
    translation's words in its picture, given the helper's launch-check
    command *run* and what it may *fix*: the one text Assistant-led's
    starting prompt, Guided's Text QA final check and the task Release
    copies give it (section 7 of the screen checks plan)."""
    return (
        f"look at the finished build: {run} --step final with --text for each "
        "translated text its title screen shows. Open the picture it saves, look "
        "at it, and record with --looked each of those texts you read in it, or "
        "--looked with none when none is there; the window's title is reported "
        f"and shows none of them. Judge what it reports: {fix}. {HIDDEN_ONLY} "
        f"{STARTED_ONLY} {HOOK_START} Say in your report what it showed and what "
        f"you couldn't fix. {told(run)}"
    )


# What an assistant that may change the build does with a bad report.
FIX = "fix what is the build's and look again, and after the second look go on"


def final_section(command, proof):
    """The proof and the look at the finished build that end Guided's Text
    QA task on an engine whose task has no final check of its own
    (playtest.final_check has MV/MZ's), given the helper's launch-check
    *command* and screen-proof command *proof*: the screen-proof skill's
    proof (`screen_proof`) and the text of `final_look`, for an assistant
    that changes no game file."""
    return (
        "\n## Look at the finished build\n\n"
        f"Below, LAUNCH stands for `{command}`. Never ask the user to play the "
        "game or look at it. DazedTL starts the game in its folder as the "
        "player's double-click does and closes it again; nothing waits for it. "
        f"Once your review is saved, take {proof_point('prove')}, with `{proof}`, "
        "then "
        + final_look(
            "LAUNCH",
            "this task changes no game file, so tell the user plainly what of it "
            "is the build's and which DazedTL step changes that",
        )
        + "\n"
    )


# The screen-proof skill's four points (screen_proof.POINTS) as a step of
# either method names the one it takes; the skill says what each does.
POINTS = {
    "measure": "point 1, Measure",
    "check": "point 2, Check",
    "prove": "point 3, Prove",
    "change": "point 4, Critical change",
}


def proof_point(point):
    """The screen-proof skill's *point* as the step that takes it names it."""
    return f"screen proof's {POINTS[point]}"


# The one point that is no step of the work but follows a change to the
# game's screens, in both methods' words.
PROOF_CHANGE = (
    "Whenever a hook, loader, font or layout of the game changes, take "
    f"{proof_point('change')}, for the boxes the change touches."
)


def screen_proof(run, engine=None):
    """The screen-proof skill (game-translation's references/screen-proof.md)
    as both methods' texts give it before they name its points
    (`proof_point`), given the helper's screen-proof command *run*: for every
    engine in Assistant-led's starting prompt, where RPG Maker MV and MZ take
    DazedTL's own checks instead, and for VX Ace, Guided's one engine without
    them, in its tasks (plan section 5 of the screen proof plan). The skill
    says when each point runs and how; this says only where it is, and that
    a point it cannot take is a skip that holds nothing back (user,
    2026-11-30: "we should not block the user just because it is not
    checked")."""
    from util.len_translation import BUNDLED_SKILL

    skill = BUNDLED_SKILL / "references" / "screen-proof.md"
    text = (
        f'Screen proof, the skill in "{skill}", has the game\'s own engine '
        "measure and picture its text boxes in a copy of the game that "
        f"`{run}` makes, starts on a hidden display and deletes again. Read it "
        "before you take its first point; it says what each point does and how "
        "far it may go. It is a tool, not a gate: a point it cannot take is a "
        "skip, reported with the skill's `Not looked at` sentence."
    )
    if engine == "ACE":
        return text + " Its VX Ace section is an untested idea."
    return (
        text + " For RPG Maker MV and MZ, DazedTL's own checks take its points, "
        "the layout check (`playtest --layout`) and the release playtest, so take "
        "no screen proof there."
    )


def on_screen(engine, run):
    """How an assistant confirms an RPG Maker game's Line widths on screen,
    box by box, given its *engine* (MVMZ or ACE) and the helper's
    screen-proof command *run*: the one text both setup tasks and Guided's
    Line widths task give it (`{{ON_SCREEN}}` in project_setup.md and
    wrap_config.md). MV and MZ keep the app's layout check
    (playtest.layout_check); VX Ace, which it cannot play, takes the
    screen-proof skill's first point (`screen_proof`)."""
    if engine == "ACE":
        how = (
            "for VX Ace, which DazedTL's layout check cannot play, take "
            f"{proof_point('measure')}. {screen_proof(run, engine)}"
        )
    else:
        how = (
            "run the game without changing its files (a scratch copy or its "
            "script console can show test text), show a message whose widest "
            "line is exactly `width` characters and fills `messageRows` rows, the "
            "same under a face graphic at `faceWidth`, and a help or list text at "
            "`listWidth` in each window that shows one, and capture each. When "
            "the task gives the app's layout check command, use it: it shows and "
            "captures these texts in the game's own windows and lists every text "
            "box with its width. Otherwise an RPG Maker MZ game also runs in a "
            "browser served from its folder over local HTTP. A browser view "
            "without focus pauses the game, so set `SceneManager.isGameActive = "
            "() => true`, wait for the title scene and "
            "`DataManager.isDatabaseLoaded()` before `DataManager.setupNewGame()`, "
            "then step frames with `SceneManager.updateMain()` and call "
            "`Graphics._app.render()` before each capture."
        )
    return (
        "Confirm the result on screen for each text box the game draws text in, "
        "since one game can have several of different widths, such as a plugin's "
        f"help window narrower than the item screen's: {how} Set each width from "
        "the narrowest box its text goes in. Calculated geometry often differs "
        "from what the player sees, so correct any value whose text is clipped, "
        "squeezed or wrapped by the game, and confirm it again. When the game cannot be "
        "seen, keep the measured values and say what was not seen."
    )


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
    basis = _basis(source, step, paths)
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].setdefault(step, {})
    # Read before the game runs, which may write files of its own.
    earlier = _state(step, saved, source)
    counted = saved.get("looks", 0) if _stands(step, saved, source) else 0
    check = launch_check.run(
        source, executable, paths, stopped, progress, _waits(record, step, source)
    )
    # A game may rewrite some of the patch's files whenever it runs; the look
    # stands for them as it left them too.
    ran = basis if step == UNTOUCHED else _basis(source, step, paths)
    state = _seen(check)
    # A look that took no picture counts for nothing, so a locked screen
    # overnight spends none.
    looks = counted + (state not in NO_PICTURE)
    # A look that took no picture replaces none in which a window drew.
    kept = state in NO_PICTURE and earlier in DREW
    # This look ended, so an earlier look's stop is no longer the last word.
    noted = saved.pop("stopped", None)
    if kept:
        if noted:
            _save(workspace, project_id, record)
    else:
        picture = _keep_picture(source, step)
        version = basis["originals"] if step == UNTOUCHED else originals.version(source)
        record["steps"][step] = {
            **({"ways": saved["ways"]} if "ways" in saved else {}),
            "check": {key: check[key] for key in KEPT if key in check},
            "texts": list(texts) or saved.get("texts", []),
            "read": [],
            **({"picture": picture} if picture else {}),
            "basis": basis,
            **({"ran": ran} if ran != basis else {}),
            "looks": looks,
        }
        if step == UNTOUCHED:
            _keep_way(record["steps"][step], check, version)
        elif state not in NO_PICTURE:
            record["steps"][step]["compared"] = _compared(
                record["steps"].get(UNTOUCHED) or {}, check, version
            )
        _save(workspace, project_id, record)
    reply = _reply(step, record, source)
    if kept:
        missed = "could not look" if state == "could-not-look" else "took no picture"
        reply["next"] = (
            f"DazedTL {missed} this time, so the earlier look's status "
            f"stays. {reply['next']}"
        )
    elif ran != basis:
        reply["next"] = (
            "The game changed some of the patch's files as it ran, so this look "
            f"stands for them as it left them too. {reply['next']}"
        )
    # What this look's start showed, whatever status stays.
    shown = {**_unprinted(check), **reply}
    for key in EVIDENCE:
        shown.pop(key, None)
        if key in check:
            shown[key] = check[key]
    return shown


def _unprinted(check):
    """*check* as the helper prints it, without the pictures' prints, which
    are for the comparison alone."""
    shown = {key: value for key, value in check.items() if key != "print"}
    if "tried" in shown:
        shown["tried"] = [
            {key: value for key, value in entry.items() if key != "print"}
            for entry in shown["tried"]
        ]
    return shown


class Stopped(InterruptedError):
    """A look that was stopped; `result` is what its operation keeps in
    place of what it saw (`stopped`)."""

    def __init__(self, said):
        super().__init__(said["summary"])
        self.result = said


def stopped(workspace, project_id, step, why, closed=True):
    """Keeps that a look was stopped for *why*, one of STOPPED, and returns
    what its operation says in place of what it saw. A look at *step* leaves
    a note there and changes nothing else of it. *closed* is false when
    nobody saw the game it started close, as when its worker had to be
    ended."""
    summary = (
        f"This look was stopped before it saw anything: {STOPPED[why]}. "
        + (
            "The game it started was closed first."
            if closed
            else "The game it started may still be open."
        )
        + " That says nothing about the game, and it counts as no look."
    )
    if step in STEPS:
        record = deepcopy(_record(workspace, project_id))
        record["steps"].setdefault(step, {})["stopped"] = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "why": why,
            "summary": summary,
        }
        _save(workspace, project_id, record)
    return {
        **({"step": step} if step in STEPS else {}),
        "state": "not-looked",
        "status": STATUS["not-looked"],
        "summary": summary,
        "stopped": why,
    }


def asked(workspace, project_id, source, step, texts, executable, paths, again):
    """The answer to the assistant's ask for a look at *step* when it starts
    no game, else None: while what the step's look saw is unchanged, its
    record answers when a window drew and stayed in it, unless *again*
    forces a look, and whatever it holds once LOOKS looks were started.
    A blank picture or no window seen only on a hidden way answers too,
    unless *again*, while the real screen is still as locked or off as kept
    it from that look (`_held`). *texts* named anew replace the record's, to
    be read in its picture anew. A record from before looks were counted
    answers nothing."""
    record = deepcopy(_record(workspace, project_id))
    saved = record["steps"].get(step) or {}
    check = saved.get("check") or {}
    if type(saved.get("looks")) is not int or not _stands(step, saved, source):
        return None
    # The limit counts the step's looks whatever program they started.
    same = check.get("executable") == executable
    state = _state(step, saved, source)
    dark = _held(check, state) if same and not again else ""
    if same and state in DREW and not again:
        why = "unchanged"
    elif dark:
        why = "dark"
    elif saved["looks"] >= LOOKS:
        why = "limit"
    else:
        return None
    if texts and texts != saved.get("texts"):
        # Nobody looked for them yet, so the picture is read again.
        saved.update(texts=list(texts), read=[], looked=False)
        _save(workspace, project_id, record)
    reply = _reply(step, record, source)
    at = check.get("checked_at")
    if why == "unchanged":
        said = (
            f"DazedTL started nothing: {NAMES[step]}'s files are unchanged "
            f"since its last look, made at {at}, so this is that look's record. "
            "Look again with --again only when something the files don't show "
            f"changed, such as a game that was still loading. {reply['next']}"
        )
    elif why == "dark":
        said = (
            f"DazedTL started nothing: the last look at {NAMES[step]}, made at "
            f"{at}, saw this only on a {check['screen']}, and the real screen is still "
            f"{dark}, so a new look would see no more. Leave it alone, say so in "
            f"your report and go on; {_real_later(step, saved)}"
        )
    else:
        said = (
            f"DazedTL started nothing: it has started {NAMES[step]} {TIMES} "
            "while its files were unchanged, the most it starts, so this is the "
            f"record of the last look, made at {at}. {AGAIN[step]} starts the "
            "count again. Say in your report what it showed and what you could "
            f"not fix, and go on.{_tell(step)}"
        )
    return {
        **reply,
        "summary": check.get("summary", ""),
        "next": said,
        "recorded": {"at": at, "why": why},
    }


def _held(check, state):
    """Why the real screen still cannot be looked at, "locked" or "off", when
    *check* saw a blank picture or no window only on a hidden way, the real
    screen not tried for being so; else ""."""
    if (
        state not in ("blank", "no-window")
        or check.get("screen") not in launch_check.HIDDEN_WAYS
    ):
        return ""
    if not any(entry.get("dark") for entry in check.get("tried") or []):
        return ""
    # Read only here: it loads the picture library.
    from dazedtl import game_launch

    return game_launch.dark()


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


def report(workspace, project_id, source, text, paths):
    """Keeps the assistant's report of a problem with the finished build it
    could not fix, in its own *text*, for the patch's files *paths* as they
    are; an empty *text* takes it back. Returns what the screens show of it
    (`_problem`), None once taken back."""
    if not isinstance(text, str):
        raise ValueError("Say the problem in one plain sentence.")
    text = " ".join(text.split())
    if len(text) > PROBLEM_LENGTH:
        raise ValueError(f"Say the problem in at most {PROBLEM_LENGTH} characters.")
    record = deepcopy(_record(workspace, project_id))
    if text:
        record["problem"] = {
            "text": text,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "basis": release.basis(source, paths),
        }
    elif "problem" not in record:
        return None
    else:
        del record["problem"]
    _save(workspace, project_id, record)
    return _problem(record, source)


def _problem(record, source):
    """The problem the assistant reported with the finished build, as the
    screens show it, while the patch's files are as they were when it
    reported it; else None. Its picture is the finished build's look's,
    when that look kept one of what is there now."""
    given = record.get("problem")
    if not given:
        return None
    saved = _final(record)
    basis = given.get("basis") or {}
    stands = release.stands(basis, source)
    if not stands and basis in (saved.get("basis"), saved.get("ran")):
        # A game that rewrites some of the patch's files whenever it runs
        # left them so: the problem stands as the look made of them does.
        stands = _stands(FINAL, saved, source)
    if not stands:
        return None
    final = _view(FINAL, saved, source)
    return {"text": given["text"], "at": given["at"], "picture": final["picture"]}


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


def view(workspace, project_id, source):
    """Where the project's steps stand, for the helper: the early ones that
    were looked at, or whose look was stopped, and the final one; and the
    problem the assistant reported with the finished build, the one thing
    the screens show (`_problem`)."""
    record = _record(workspace, project_id)

    def shown(step):
        saved = record["steps"].get(step) or {}
        return step == FINAL or saved.get("check") or saved.get("stopped")

    return {
        "steps": [
            _view(step, record["steps"].get(step) or {}, source)
            for step in STEPS
            if shown(step)
        ],
        "problem": _problem(record, source),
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
    """The project's steps and the assistant's reported problem, which only a
    copy of it may change. A record this profile didn't sign for this
    project holds nothing; what a record of 2.76.0 kept of the user's
    answers and their notice is left out, as nothing reads it any more."""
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
        problem = receipt.get("problem")
        return {
            **{key: receipt[key] for key in nothing},
            **({"problem": problem} if _reported(problem) else {}),
        }

    return _records.remember(str(path), info, read)


def _reported(problem):
    """Whether *problem* is a report `report` kept."""
    return (
        isinstance(problem, dict)
        and isinstance(problem.get("text"), str)
        and isinstance(problem.get("at"), str)
        and isinstance(problem.get("basis"), dict)
    )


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
    if outcome == "cannot-look" and (check.get("start") or {}).get("ran"):
        # The game's program came up and no picture was taken; a check from
        # before the start's evidence was kept says nothing of it.
        return "started"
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


def _basis(source, step, paths):
    """What a look at *step* looks at, as `_stands` compares it later: the
    version of the original game's files for the untouched game, the
    patch's files *paths* and the checkpoint for the others."""
    if step == UNTOUCHED:
        return {"originals": originals.version(source)}
    return release.basis(source, paths)


def _stands(step, saved, source):
    """Whether what *saved*'s look looked at is still what is there now;
    None for a look from before the early steps kept it."""
    basis = saved.get("basis")
    if step == UNTOUCHED:
        if not isinstance(basis, dict) or "originals" not in basis:
            return None
        return basis["originals"] == originals.version(source)
    if step != FINAL and not isinstance(basis, dict):
        return None
    stands = release.stands(basis or {}, source)
    if not stands and isinstance(saved.get("ran"), dict):
        stands = release.stands(saved["ran"], source) or stands
    return stands


def _outdated(step, saved, source):
    """Whether the game's files changed since the finished build's look. An
    early step's look shows what it saw at its point of the work, the canary
    restored or the game updated since."""
    return (
        step == FINAL and bool(saved.get("check")) and not _stands(step, saved, source)
    )


def _waits(record, step, source):
    """The seconds the untouched game took to its picture on each way of
    looking, for the current version of its files, which a later look waits
    at least; none for the untouched game's own look."""
    if step == UNTOUCHED:
        return {}
    version = originals.version(source)
    ways = (record["steps"].get(UNTOUCHED) or {}).get("ways") or {}
    return {
        screen: way["took"]
        for screen, way in ways.items()
        if way.get("originals") == version and way.get("took")
    }


def _keep_way(saved, check, version):
    """Keeps the untouched game's look of a window on each way of looking it
    tried, stamped with the version of the original's files, for later looks
    that way to compare with."""
    for entry in check.get("tried") or [check]:
        if entry.get("outcome") != "seen" or not entry.get("screen"):
            continue
        saved.setdefault("ways", {})[entry["screen"]] = {
            "originals": version,
            "at": check.get("checked_at"),
            "window": entry.get("window") or {},
            "took": entry.get("took"),
            "print": entry.get("print"),
        }


def _compared(untouched, check, version):
    """Plain facts comparing *check* with the untouched game's look on its
    way, when one was made for this *version* of the original's files: its
    window's size, its seconds and whether the picture is the same."""
    screen = check.get("screen") or ""
    way = (untouched.get("ways") or {}).get(screen)
    if not way or way.get("originals") != version:
        return {
            "at": None,
            "facts": [
                (
                    "There is nothing to compare with: the untouched game was "
                    f"not looked at on the {screen or 'same screen'} as its "
                    "files are now."
                )
            ],
        }
    before, window = way["window"], check.get("window") or {}

    def size(window):
        return f"{window.get('width')} x {window.get('height')} pixels"

    def seconds(window):
        # Rounded half up, as the look's summary reads.
        count = int((window.get("seconds") or 0) + 0.5)
        return f"{count} second{'' if count == 1 else 's'}"

    if check["outcome"] != "seen" or not window:
        facts = [
            (
                f"The untouched game showed a window of {size(before)} after "
                f"{seconds(before)}; this look showed none."
            )
        ]
    else:
        from dazedtl import game_launch

        alike = game_launch.alike(check.get("print"), way.get("print"))
        facts = [
            f"Its window is {size(window)}, "
            + (
                "as the untouched game's was."
                if size(window) == size(before)
                else f"and the untouched game's was {size(before)}."
            ),
            (
                f"It showed its window after {seconds(window)}, and the "
                f"untouched game after {seconds(before)}."
            ),
            *(
                []
                if alike is None
                else [
                    "Its picture is the same as the untouched game's."
                    if alike
                    else "Its picture is not the same as the untouched game's."
                ]
            ),
        ]
    return {"at": way.get("at"), "facts": facts}


def _view(step, saved, source):
    outdated = _outdated(step, saved, source)
    state = _state(step, saved, source)
    # A look that says nothing of what is there now shows nothing of it.
    check = {} if state == "not-looked" else saved.get("check") or {}
    # A later look that was stopped changed nothing, and its note says so.
    noted = (saved.get("stopped") or {}).get("summary", "")
    if noted and saved.get("check"):
        noted = noted.replace("This look", "A later look", 1)
    return {
        "step": step,
        "state": state,
        "status": STATUS[state],
        "summary": " ".join(
            filter(None, [CHANGED if outdated else check.get("summary", ""), noted])
        ),
        "caption": _caption(saved) if check else "",
        "hidden": bool(check.get("hidden")),
        "checked_at": check.get("checked_at"),
        "executable": check.get("executable", ""),
        # A look from before the screen was kept says nothing of it, and one
        # that answered for every way names none.
        "where": [
            "the working folder",
            "this computer",
            *([check["screen"]] if check["screen"] else []),
        ]
        if "screen" in check
        else [],
        "picture": bool(check and saved.get("picture")),
        "texts": saved.get("texts", []),
        "unread": _unread(saved) if check else [],
        # What the start itself showed, and a runtime hook's self-test answers
        # on it; none for a look from before they were kept.
        **{key: check.get(key) for key in EVIDENCE},
    }


def _reply(step, record, source):
    """What the helper adds to a look, or to a reading of its picture."""
    saved = record["steps"].get(step) or {}
    row = _view(step, saved, source)
    return {
        **{key: row[key] for key in ("step", "state", "status", "where", "unread")},
        **{key: row[key] for key in EVIDENCE if row[key]},
        **(
            {"compared": saved["compared"]}
            if row["checked_at"] and "compared" in saved
            else {}
        ),
        "next": _next(step, saved, source),
    }


def _next(step, saved, source):
    """What the assistant does next for *step*: it judges what was seen, acts
    on what is the build's, and goes on."""
    state = _state(step, saved, source)
    check = saved.get("check") or {}
    run = f"launch-check --step {step}"
    unread = ", ".join(f"“{text}”" for text in _unread(saved))
    if state == "not-looked":
        return f"Nothing was seen of what is there now: run {run} again."
    if state == "could-not-look":
        return (
            "DazedTL could not look, for the reason the summary gives for each way "
            "it tried, which says nothing about the game. Say so in your report, "
            f"with each reason, and go on.{_tell(step)}"
        )
    said = ""
    if state == "started":
        said = (
            "DazedTL started the game and took no picture of it, for the reason "
            "the summary gives for each way it tried. Its `start` and the summary "
            "say what the start showed: whether the game's program came up, how "
            "long it ran, its window and how it ended."
        )
        if (check.get("start") or {}).get("ended") != "itself":
            return (
                f"{said} Say in your report that this is all the look saw, with "
                f"those facts, and go on.{_tell(step)}"
            )
        # A game that closed by itself is judged as one that drew and closed.
        said += " The game closed by itself, which may be the build's. "
    if state == "seen":
        return (
            f"Recorded. {unread} was not read: judge whether that screen should "
            f"show it, and go on.{_tell(step)}"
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
    way = check.get("screen")
    if state in ("blank", "no-window") and way in launch_check.HIDDEN_WAYS:
        return (
            f"DazedTL saw this only on a {way}, and the summary says why "
            "the real screen did not look: leave it alone, and don't tell the user "
            "it is the game's, until the real screen shows the same. Say so in your "
            f"report and go on; {_real_later(step, saved)}"
        )
    if step == UNTOUCHED:
        return (
            f"{said}The game was like this before anything was done to it. Look at "
            "what the summary says and any picture, tell the user plainly what you "
            "make of it before any other work, and go on."
        )
    return (
        f"{said}Judge what that means from the summary, any picture and what the "
        "untouched game did: the build, this computer, a launcher, a slow start, "
        "or a screen with no text. Fix what is the build's and look again; after "
        f"the second look, report what you could not fix and go on.{_tell(step)}"
    )


def _tell(step):
    """How the assistant tells the user of a problem it could not fix, after
    what a look at *step* asks of it: only the finished build's reaches the
    screen (`told`)."""
    return " " + told("launch-check") if step == FINAL else ""


def _real_later(step, saved):
    """When a look of the real screen comes, after one that saw only a
    hidden way: at the next ask once the real screen is on and unlocked,
    unless the step's looks are spent."""
    if saved.get("looks", 0) >= LOOKS:
        return (
            f"DazedTL has started {NAMES[step]} {TIMES} while its files were "
            f"unchanged, so {AGAIN[step][:1].lower()}{AGAIN[step][1:]} looks at "
            "the real screen too."
        )
    return (
        "ask again once the real screen is on and unlocked, and DazedTL looks "
        "there too."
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
