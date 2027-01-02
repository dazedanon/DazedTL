"""Len's pipeline in Assistant-led: the orchestrator's prompt and each
phase's brief.

The session a user pastes the starting prompt into is the orchestrator: it
runs the helper's `orchestrate`, starts the worker that names for each phase
and does none of a phase's work (phases). Every step of the pipeline is
written once, here, in the brief of the phase that does it, which the helper
prints to that phase's worker; the prompt holds only what is the
orchestrator's own: its role and loop, asking the user, the translation's
runs and approval, Text QA's review, and the helper's connection notes. A
rule every worker follows is written once too, in the rules printed with
every brief (WORKER_RULES).

A worker reads its brief and the sections of the skill and its references
the brief names (READING), never a whole file of either: the skill is some
27,000 characters and the RPG Maker reference 143,000, and every worker
reads what its brief sends it to.
"""

import json
from dataclasses import dataclass

from dazedtl.compatibility.translation import gameupdate_engine_names

from . import claims, launch_gate
from .census import HELP_SEGMENT
from .helper_command import LOOPBACK_NOTE, len_opening
from .playtest import LOOKS_STEP, game_fixes, layout_check
from .project import media, review_focus
from .result_checks import CHECK_STEP

# The phases a worker's brief covers, in the order orchestrate names them;
# translation and Text QA's review are the orchestrator's (phases.ORDER).
BRIEFED = (
    "preparation",
    "investigation",
    "extraction",
    "images",
    "injection",
    "checks",
    "patch",
)

# What a worker does when its model won't or can't go on with its work at
# all, which no answer from the user settles; Progress shows the stop with
# its reason, and the user's next copy of the prompt goes on (phases).
STOPPING = (
    "When your model won't or can't go on with the work at all, such as text"
    " it refuses to translate, finish all independent work first, then run it"
    ' with --stopped "<why, in one line, quoting no game text>" and end with'
    " that line: the orchestrator tells the user, who can switch the model."
)

# The progress report's phase each brief's work reports under
# (util.len_progress PHASES): the investigation is the start of
# extraction's, and the checks are the qa phase's, with Text QA's review.
PROGRESS = {
    "preparation": "preparation",
    "investigation": "extraction",
    "extraction": "extraction",
    "images": "images",
    "injection": "injection",
    "checks": "qa",
    "patch": "patch",
}

# What each phase's worker reads before its work: sections of the skill
# (SKILL.md) and its references by heading, each with the headings under
# it, and the parts of the detected engine's reference on a topic, since
# each engine's reference names its sections its own way. The investigation
# follows setup.md, which DazedTL writes for the game as that phase's own
# instructions.
READING = {
    "preparation": (
        (
            "SKILL.md",
            (
                "DazedTL shared integration",
                "Engine detection",
                "Commit messages never carry spoilers",
            ),
        ),
        (
            "references/project-lifecycle.md",
            (
                "1. Establish the source and local Git baseline",
                "2. Preserve work that can be resumed",
            ),
        ),
        (
            "references/playtesting-and-release.md",
            (
                "See the game run at three points",
                "Run a CANARY before a single line is translated",
            ),
        ),
    ),
    "investigation": (
        (
            "references/glossary-and-prompts.md",
            (
                "Which file owns which rule in DazedTL",
                "Voice notes grounded in dialogue",
                "Game bible research and the compact translation frame",
                "An entity nothing pins WILL drift, and gender is invented",
            ),
        ),
        (
            "references/project-lifecycle.md",
            ("3. Extract, investigate and establish guidance",),
        ),
    ),
    "extraction": (
        (
            "SKILL.md",
            ("Content is never a scope decision", "What counts as untranslated text"),
        ),
        (
            "references/direct-workflow.md",
            (
                "Establish the work units once",
                "Organize the extracted lines without rewriting them",
            ),
        ),
        ("references/review-decisions.md", ("Dispositions",)),
    ),
    "images": (),
    "injection": (
        ("SKILL.md", ("What counts as untranslated text",)),
        (
            "references/text-fitting.md",
            (
                "Treat each visible field as its own layout check",
                "Step 1 - measure the box, two independent ways",
                "Step 3 - order of operations",
                "Step 5 - what wrapping cannot fix",
                "Validation",
            ),
        ),
        ("references/project-lifecycle.md", ("5. Inject, validate and deliver",)),
        (
            "references/review-decisions.md",
            ("Preserve corrections across resume and reinjection",),
        ),
    ),
    "checks": (
        (
            "references/playtesting-and-release.md",
            (
                "See the game run at three points",
                "Scope native checks to changed behavior",
            ),
        ),
        (
            "references/review-decisions.md",
            ("Make remaining Japanese visible to the user",),
        ),
    ),
    "patch": (
        ("references/project-lifecycle.md", ("5. Inject, validate and deliver",)),
        ("references/playtesting-and-release.md", ("Release archives are DazedTL's",)),
    ),
}
# What the extraction of an official update's text reads besides.
UPDATE_READING = (
    (
        "references/version-updates.md",
        (
            "2. Identity: what survives re-ordering",
            "3. Classify every unit before spending a token",
        ),
    ),
)
# Every worker reports progress in this format.
PROGRESS_READING = (("references/progress-reporting.md", ("Report format",)),)
# The parts of the detected engine's reference each phase reads.
ENGINE_TOPICS = {
    "preparation": "how to tell its builds apart, its encryption or archives,"
    " preparing it and the delivery path the canary proves",
    "investigation": "speakers and names",
    "extraction": "where the game keeps its text, which codes and fields to"
    " extract or leave alone, its speakers and its control codes",
    "images": "images and archives",
    "injection": "control codes, writing the text back and fitting it",
    "checks": "testing the translated game and its runtime checks",
}

MODES = {
    "agent": "Assistant only (your workers translate every line; DazedTL makes no translation API calls)",
    "live": "Live API (DazedTL sends one request at a time through the user's API connection)",
    "batch": "API Batch (DazedTL submits provider Batch jobs through the user's API connection)",
}


@dataclass(frozen=True)
class Inputs:
    """What the prompt and every brief are built from: the helper's command
    for the project, the project's options with the mode its run takes, the
    skill's and setup.md's paths, the language pair and the version an
    applied official update brought, whose task it then is."""

    command: str
    game: str
    options: dict
    skill: str
    setup: str
    source: str
    target: str
    update: str | None = None
    # The newest translation run, when it must be organized again
    # (Translation.translation_facts).
    stale: dict | None = None
    # The units the user edited by hand that the game doesn't hold yet,
    # which injection writes in (unit_edits `briefed`).
    edits: list | None = None


def prompt(inputs):
    """The orchestrator's prompt, after the opening every task has."""
    command, selected = inputs.command, inputs.options
    if inputs.update is None:
        opening = "Translate this game and deliver a verified local patch using Len's maintained game-translation skills."
        investigation = (
            "Investigation: thorough. When orchestrate names it, you coordinate it yourself, as the brief it gives you says."
            if selected["thorough_investigation"]
            else "Investigation: standard."
        )
        update = ""
    else:
        opening = f"Official update {json.dumps(inputs.update, ensure_ascii=False)} is applied to this game. Translate the text it added or changed and deliver a verified local patch again using Len's maintained game-translation skills."
        investigation = "Investigation: done before this update."
        approval = (
            "Your workers translate those, as the translation rules below say."
            if selected["mode"] == "agent"
            else "DazedTL prices those in the selected mode, and only the user approves the estimate, with the button on DazedTL's Progress tab, as the translation rules below say."
        )
        update = f"""

Game update: preparation is done and the update keeps it, and so is the investigation, so orchestrate starts at extraction, whose worker extracts the updated game's text and organizes it: requests whose lines and context are unchanged keep their translations, so only new and changed requests are left. {approval}"""
    review = (
        """

Text QA's review is yours too, when orchestrate names it: you are the coordinator its task's README describes. For RPG Maker MV/MZ and VX Ace, text QA is DazedTL's own, and the project's Options choose what its review reads: run qa --prepare when qa --status names it, and follow the README of the task it names until qa reports the task complete, then run qa --apply --wait 60, which applies the findings through DazedTL as their own checkpoint. The user answers QA's open questions in DazedTL while apply waits. For other engines, Text QA's review reads the units your workers organized, with the English your run's export holds, and the project's Options choose what it reads: run qa --prepare and follow the README of the task it names until qa reports the task complete, then run qa --apply --wait 60, which saves the findings as correction receipts of your translation while the user answers QA's open questions in DazedTL. Leave the rest of what qa's next names, such as text it counts as untranslated, units outside its review to check, labels to shorten, corrections to write into the game or reporting the qa phase, to the workers orchestrate names next."""
        if review_focus(selected)
        else ""
    )
    return f"""{len_opening(inputs.source, inputs.target)}{opening}

You are this translation's orchestrator. DazedTL splits it into phases, and each phase is a worker's: a subagent you start, which asks the project helper for its phase's steps and ends with one line saying what it saved or what it needs from the user. Do none of a phase's work and read none of its steps yourself.

Game: {json.dumps(str(inputs.game), ensure_ascii=False)}
Selected execution mode: {MODES[selected["mode"]]}
Image translation: {"included" if selected["include_images"] else "excluded; report remaining baked text separately"}
{investigation}{update}

Run `{command} orchestrate`: its next says what comes next, and its start gives the one-line prompt of each worker to start. Start each as a subagent of its own and give it only its line from start, as written, changing nothing; start them to run beside each other only when start names more than one, and one after another when you can't run subagents at the same time. When a worker ends, tell the user what its last line says is for them, then run orchestrate again and do what it says, until it says the translation is delivered.

Work autonomously from start to finish. Ask the user only when the work cannot continue without them: approving API spending, a missing or failing API connection in an API mode, access that is denied, or a decision only the user can make that no source evidence settles. Never ask for routine confirmations, permission to continue, or checks you could make or record yourself. Finish all independent work before asking, and report only such a question as the progress blocker, with the exact answer you need as next_action. Report it with progress --input <project-relative report>, in the format of the skill's references/progress-reporting.md, its "Report format" section, keeping the phases that state's progress holds.

The user's assistant plan pays for this session, so keep it economical: what you read stays in this conversation for every later turn.

The user's instructions decide whether other agents take part: when the user tells you to work alone, or you can't start subagents at all, run the brief command a worker's line names, `brief --phase <phase>` or `brief --run <id>`, with --alone "<the user's words, or why you can't>" in place of --worker and its name, and do the work yourself as it prints, ending a phase with finish --phase <phase>.

Translation is yours to coordinate, and its workers translate:

Assistant only: you are this translation's orchestrator, and its requests go to workers, each a subagent you start: translate none of them yourself. When orchestrate names translation, and whenever a translation worker ends, run run --run <id>: its next says how many workers to start, and start gives each worker's one-line prompt, which you give that worker as written, changing nothing. Start them to run beside each other, or one after another when you can't run subagents at the same time, and do what run says next. Each worker translates and saves the requests DazedTL hands it, declines the ones it won't translate, and ends with one line saying how many it saved and declined. When only declined requests remain, don't report them as a blocker: Progress shows them to the user, who has them translated another way. Report next_action as waiting for the declined lines, finish all independent work, then wait with run --run <id> --wait <minutes> until they are saved. DazedTL makes no translation API calls in this mode unless the user approves one for declined lines.

Live API or API Batch: if no API connection is saved, finish all independent work first, then ask the user to add one in DazedTL's Settings. Inspect the run and its quote with run --run <id>; don't read requests merely to check them. Only the user approves spending, with the button on DazedTL's Progress tab, which starts the run; you can't start a run they haven't approved there. Tell them the estimate is ready there and report that as the progress blocker, naming the run's ID, which DazedTL lifts once they approve it; finish all independent work, then wait with run --run <id> --wait <minutes> until it starts. Each new organize or compile replaces the estimate waiting for approval, so prepare one only when its inputs or the API settings changed. DazedTL runs the job; while it works, the images worker orchestrate names beside it goes on. To wait, use run --run <id> --wait <minutes>, which returns when the run finishes or changes state, with a command timeout longer than the wait, instead of polling repeatedly. Resume saved jobs the user approved with start --run <id>. Reconcile uncertain submissions before any retry; use attach-batch only with the matching provider job ID. When a run ends with requests not saved, first resume it if its message says later batches were not submitted, then prepare a new remaining-work quote for those requests in the run's mode, also when they failed validation. Quote Live instead only when the connection cannot run Batch or the provider failed the Batch itself, and ask the user to approve it; never replace Batch with Live silently. Do not ask the user to return to the app or copy another prompt at routine phase boundaries.{review}

This project uses the new DazedTL app as its state and execution owner. Keep the app open. Use this helper for project operations instead of the legacy Len CLI commands named in historical references:

{command} orchestrate
{command} --help

{LOOPBACK_NOTE} If permission is denied or unavailable, report that restriction as the blocker.

After a connection failure, inspect state and the relevant run before retrying any state-changing command; a lost response does not prove the action failed. Never blindly repeat a paid submission or project operation. The helper prints structured JSON; never copy API keys or the local connection token into game files, prompts, or arguments. If the app remains unreachable with permitted access, save local work and resume with the same prompt once the app is available. The app does not run the coding assistant itself.

For official updates, use stage_update with the new official folder/version to record its files in the game's Git and create a working copy. A folder holding fewer than half of the game's files is staged as a patch, whose files are copied over the game while every file it leaves out stays; pass patch true or false to override that, and check the returned layout for the folder that lined up with the game. It applies shared preparation to MV/MZ; complete the relevant skill's decryption, conversion or other prerequisites for other engines in the returned copy. Preview that prepared original with version_preview, inspect its saved result, then version_apply with that preview_id. Preserve conflict recovery and continue/abort through the helper. After a completed update, version_handoff returns the task that finishes it.

Use backups to list backups saved before the original game's files were kept in Git, including older profile backups. operation restore_backup accepts backup_id and an absolute destination for a new folder outside the game; it verifies all restored bytes and never overwrites an existing folder.

Finish the local delivery. Stop early only for a question from the list above, recorded as the blocker with the exact next action; continue automatically across every routine phase. If you must stop before the patch is packaged for a reason no answer from the user can fix, give tool feedback then: run feedback and follow what it prints.

Additional project instructions:
{_instructions(selected)}
"""


def brief(inputs, phase, *, worker=None, alone=None, answer=None):
    """The steps of *phase* as the worker named *worker* reads them, or the
    pasted session that does the phase *alone* for the reason given, with
    the user's *answer* to the question the phase last stopped on; with
    neither, the thorough investigation the orchestrator coordinates
    itself. The opening every task has goes before it (task_opening)."""
    command, selected = inputs.command, inputs.options
    if worker is not None:
        who = (
            f"You are DazedTL worker {worker}, doing the {phase} phase of this game's"
            " translation with Len's maintained game-translation skills. The session"
            " that started you is the translation's orchestrator, which does none of a"
            " phase's work: do all of this phase's and none of another's, and start no"
            " workers or subagents of your own. You can't ask or tell the user anything"
            " yourself: where a step says to tell the user something, put it in your"
            " last line, which the orchestrator passes on."
        )
        finish = f"{command} finish --phase {phase} --worker {worker}"
    elif alone is not None:
        who = (
            f"You do the {phase} phase of this game's translation yourself, as you"
            f" told DazedTL: {alone} Where a step says to tell the user something,"
            " tell them yourself."
        )
        finish = f"{command} finish --phase {phase}"
    else:
        who = (
            "With Thorough investigation on, you, the orchestrator, coordinate this"
            " phase yourself: setup.md's Three-pass discovery starts its three"
            " discovery subagents, and you check and write the result yourself."
            " Start no other workers for it. Where a step says to tell the user"
            " something, tell them yourself."
        )
        finish = f"{command} finish --phase {phase}"
    texts = {
        "preparation": _preparation,
        "investigation": _investigation,
        "extraction": _extraction,
        "images": _images,
        "injection": _injection,
        "checks": _checks,
        "patch": _patch,
    }
    stopped = (
        f"\n\nThis phase stopped before on what it needed from the user: {answer['line']}"
        f" The user answered: {answer['answer']}"
        if answer and answer.get("answer")
        else ""
    )
    setup = (
        f"\nSetup instructions: {json.dumps(inputs.setup, ensure_ascii=False)}"
        if phase == "investigation"
        else ""
    )
    return f"""{len_opening(inputs.source, inputs.target)}{who}

Game: {json.dumps(str(inputs.game), ensure_ascii=False)}
Skill: {json.dumps(inputs.skill, ensure_ascii=False)}{setup}

{reading_text(phase, inputs.update)}

{WORKER_RULES}{stopped}

{texts[phase](inputs)}

{_ending(phase, finish, inputs.update, own=worker is None)}

Additional project instructions:
{_instructions(selected)}
"""


def reading(phase, update=None):
    """The sections *phase*'s worker reads, as (file, headings) with files
    relative to the skill's folder, besides setup.md for the investigation
    and its topic of the engine's reference (ENGINE_TOPICS)."""
    return (
        READING[phase]
        + (UPDATE_READING if update is not None and phase == "extraction" else ())
        + PROGRESS_READING
    )


def reading_text(phase, update=None):
    named = "; ".join(
        f"in {'the skill (SKILL.md)' if file == 'SKILL.md' else file}, "
        + ("its section " if len(headings) == 1 else "its sections ")
        + ", ".join(json.dumps(heading, ensure_ascii=False) for heading in headings)
        for file, headings in reading(phase, update)
    )
    engine = (
        f"; and in the detected engine's reference, which the skill's"
        f' "Engine detection" table names, only its sections on {ENGINE_TOPICS[phase]}'
        if phase in ENGINE_TOPICS
        else ""
    )
    setup = (
        "setup.md, which holds this phase's instructions, and "
        if phase == "investigation"
        else ""
    )
    return (
        "Read only what this phase needs, never the whole skill or a whole"
        f" reference: {setup}{named}{engine}. Paths are relative to the skill's"
        " folder, and a section runs to the next heading of its level."
    )


def _instructions(selected):
    return selected["instructions"].strip() or "(none)"


# What every phase's worker works by, printed with each brief.
WORKER_RULES = """Start by inspecting saved state, artifacts, existing Git branches and runs: the phases before yours saved the work you build on. Reuse valid work. When resuming, check the game files against Git and any saved hashes before trusting earlier notes, since a crash can undo a finished step such as a canary restore; restore and recheck anything changed, and record only checks whose output you saw. Do not re-submit in-flight work or regenerate reviewed translations merely because a session resumed.

Work autonomously through this phase. Never ask for routine confirmations, permission to continue, or checks you could make or record yourself. When any check needs something you cannot do, use the mechanical alternative, record the remaining check as pending in status.md and continue; neither is a look at the game.

The user's assistant plan pays for this work, so keep it economical. Prefer scripts and the helper over reading or pasting large files, and don't reread files already in context.

Retain engine-specific methodology and existing valid work. Use the shared glossary, game.md, quirks.md, custom skills, and registered reference games. Preserve uncertainty, speaker identities, scene boundaries, protected controls, and source-supported character voice.

Save your work's records and report progress after each saved milestone, before waits, and at least every ten minutes. Use progress --input <project-relative report> for the maintained Len progress format. Routine progress reporting is lightweight. DazedTL saves your changes to the game in its Git history itself, as checkpoints: each operation that writes the game, each progress report for the phase you were in and each run's end. Don't commit them yourself. Keep detailed evidence in status.md. Translation counts, source-checked review, images, injection, runtime QA and packaging are separate. Preserve intentional ambiguity in the translation; retain any unresolved blocker in status.md. Fingerprints are evidence, not counters to fabricate. For a correction, include the current result_sha256 as replaces_sha256 in the receipt and use accept again. It archives the previous result and invalidates affected review/QA; ordinary retries cannot overwrite accepted translations.

Use the helper your line names for project operations instead of the legacy Len CLI commands named in historical references; its --help lists its commands. After a connection failure, inspect state and the relevant run before retrying any state-changing command; a lost response does not prove the action failed. Never blindly repeat a project operation. The helper prints structured JSON; never copy API keys or the local connection token into game files, prompts, or arguments."""


def _ending(phase, finish, update, own=False):
    """How a phase reports progress and ends: its end report, which
    orchestrate reads; *own* is a phase the pasted session does itself, the
    thorough investigation or one it does alone."""
    progress = PROGRESS[phase]
    if update is not None and phase == "extraction":
        first = "Send your first progress report, with extraction active, right after your first state read and before any other work"
    elif phase == "preparation":
        first = "Send your first progress report, with preparation active, right after your first state read and before any other work"
    else:
        first = f"Report progress with {progress} active when you start"
    complete = {
        "investigation": "; the extraction phase marks it complete",
        "images": "; the app marks it complete from the Images steps",
        "injection": ", and translation complete once every line is translated; mark injection complete once its work is saved",
        "checks": ", and mark qa complete only as the steps above say",
    }.get(phase, f", and mark {progress} complete once its work is saved")
    if own:
        return (
            f"{first}{complete}.\n\nWhen this phase's work is saved, run `{finish}`,"
            " then go on with orchestrate. When the work cannot continue without the"
            " user, finish all independent work first, then ask them yourself."
        )
    return (
        f"{first}{complete}.\n\n"
        f"When this phase's work is saved, run `{finish}` as your last command and"
        " end with one line saying what you saved, quoting no game text. When the"
        " work cannot continue without the user, for approving API spending, a"
        " missing or failing API connection, access that is denied, or a decision"
        " only the user can make that no source evidence settles, finish all"
        ' independent work first, then run it with --blocked "<exactly what you'
        ' need from the user, in one line>" and end with that line: the'
        f" orchestrator asks the user. {STOPPING} When a reply tells you to stop,"
        " stop and end with one line."
    )


def _proof(inputs):
    """The screen-proof skill as the phases that take its points read it."""
    return f"""{launch_gate.screen_proof("screen-proof")} When resuming, read screen-proof status before taking any screen proof point again: its record holds what the points did, the driver's state and the pictures left."""


def _preparation(inputs):
    target = inputs.target
    untouched = launch_gate.first_look("launch-check")
    return f"""1. Before any other work, see the untouched game run: {untouched} Asking launch-check again for a step while what it looked at is unchanged starts nothing and answers from its record, so it costs nothing; --again looks anew, as when the picture caught the game still loading, and DazedTL starts the game at most twice for a step until a new build, changed files or an official update starts the count again. Nothing else counts as a look at the game: no simulated start, start of the engine or player without the game's own launcher, capture of your own or note in status.md. Skip it when resuming a game that already carries your changes; state's launch holds what each check saw. Identify the engine using identify --engine <name> --evidence <project-relative investigation report>. If state includes a legacyRun, recover it with legacy --action resume/export; only the user approves its submissions, in DazedTL. Preserve and review its exported results before importing matching receipts into the new request store.
2. Before modifying runtime game files yourself, run operation record_original and wait for its saved job to complete. DazedTL keeps the original game's files in the game's own Git repository, under refs/dazedtl/originals, and records them itself before its first write to the game. Do not create full workspace copies, timestamped checkpoint directories or ZIPs inside .dazedtl. Keep existing older backups in .dazedtl/backups; never manually edit or prune them. Investigate the engine and adapt Len's tools in .dazedtl/len-method/work. RPG Maker uses operation rpgmaker_prepare, which also installs or takes out GameUpdate, Forge and TL Inspector as the project's options choose. For VX Ace it first converts Data into ace_json, the files you translate and write, and sets an archive beside Game.exe aside in .dazedtl/ace, since the game reads nothing else while it is there. For {gameupdate_engine_names("and")}, run operation gameupdate, which installs GameUpdate so players can update the patch, or takes it out when the options leave it out; GameUpdate copies the patch over the game and takes out a WOLF game's Data.wolf, so ship WOLF data loose in Data, never a repacked Data.wolf. A WOLF game first takes operation wolf_prepare, before git_setup: it unpacks its archives, writes a Wolf Pro game's protected BasicData plain, and sets Data.wolf aside in .dazedtl/wolf, so the game loads the loose Data the original records. Other engines keep their native preparation and byte-preservation rules.
3. Prepare a complete runtime patch-file manifest and establish Git through operation git_setup with that manifest. DazedTL records the game version and source state the user gave on Options, so pass no version. Existing baselines and branches must be reused. Never place {target} on original. DazedTL records the prepared game's files in Git too, for source mappings. Then prove the delivery path with the skill's canary before bulk translation: write a few strings the game shows as soon as it is open, such as its title and title menu, through the real injection path, verify that they read back from the installed files and survive the engine's round trip, and while they are installed run launch-check --step canary with --text for each. Open the picture it saves and record with --looked each text you read in it, or --looked with none; the window's title is reported and shows none of them. Judge what it reports: fix a delivery that doesn't reach the game and look again; after the second look, tell the user what you couldn't fix or DazedTL couldn't look at, and go on. Then restore the game byte for byte, checked against hashes saved before the canary."""


def _investigation(inputs):
    if inputs.options["thorough_investigation"]:
        discovery = (
            "Investigation: thorough. Run setup.md's Three-pass discovery as written."
        )
    else:
        discovery = "Investigation: standard. setup.md describes One-pass discovery; follow it, and don't run the three blind passes some skill references describe."
    return f"""{discovery}

Complete the shared setup investigation. Keep glossary, context and voice guidance in their shared files; preserve user edits. Record what runtime substitutions stand for, such as \\N[1] or \\V[3] or the engine's equivalents, in game.md, which every request carries."""


def _extraction(inputs):
    source = inputs.source
    measure = launch_gate.proof_point("measure")
    update = (
        f"""Game update: preparation and the investigation were done before this update, and the update keeps them. Investigation: done before this update. Add to the glossary and game.md only what the new text needs. Run census again, since the scope is now the new version's text. Reuse your extractor and injector in .dazedtl/len-method/work, adapting them to anything the update changed, extract the updated game's units with current source mappings and run {claims.organize_command(complete=True)}: requests whose lines and context are unchanged keep their translations, so only new and changed requests are left. Positional offsets alone are not stable across releases. Of screen proof's points, this phase takes 1 only where the update changed a font or a layout.

"""
        if inputs.update is not None
        else ""
    )
    who = (
        "The requests go to translation workers the orchestrator starts, so"
        " translate none yourself."
        if inputs.options["mode"] == "agent"
        else "DazedTL sends the requests through the user's API connection once the"
        " user approves the estimate, so translate none yourself."
    )
    stale = (
        f"Run {inputs.stale['run']}, the newest translation run, was organized"
        f" {inputs.stale['why']}: organize your units again, as step 2 says, with"
        " the extractor you saved where it still covers the census; lines already"
        " translated keep their translation.\n\n"
        if inputs.stale
        else ""
    )
    return f"""{update}{stale}{_proof(inputs)}

1. Run census, which counts every piece of {source} text in the original game itself, and wait for its run. What it counts is the scope: every map, event, scene, database entry, script and plugin the game loads, including ones that look unused; it leaves out plugins the game's plugin list turns off or lists again. Never leave text out because of its content; scope is not yours to decide. If census lists archives it can't read, decode them with Len's tools into a folder in the game and run census --decoded <folder>. If it lists files of a type it doesn't know, look into each: decode one that holds text the same way, and leave one that holds none, such as pictures or sound. Then, before you write the extractor, take {measure}: its numbers are the widths the injection phase fits to, and the room it finds for a label or a name is the max_characters of its units below.
2. Write Len's extractor for this engine as code and save everything in scope as source units in the format units-format prints: one unit per message the player reads at once, with lines the engine stores separately, such as RPG Maker's consecutive 401 commands, joined by newlines; IDs your injector maps back, scene and group keys in play order, each line's kind, the speaker the engine's own evidence names (nameplates, face or speaker codes) or null, and literal protected tokens, each holding no {source} text since a translation can neither keep nor change it, such as \\n2 of a \\n2<Name> tag, and layout bounds; in an RPG Maker game also each unit's location, its data file and the JSON pointer of each of its lines, with care code for text the game reads as code, such as a plugin command's or a script's words, so the user's edits on Lines go straight into the game. Make each scene one whole event or conversation as the player plays it, such as an event page or a dialogue controller, never one of its blocks, and its group the file or area it plays in, since organize keeps a scene's lines together. Accept also refuses a line that changes its source's backslash control codes, such as \\C[2], or the scopes they open and close, listed in its unit or not, and one that changes a name in a code's argument, such as \\fn[...] or \\SE[...]; only a ruby may be translated or left out. Never inherit the previous speaker or infer identity or gender from speech style; unknown speakers are valid. Apart from requests you translate or review yourself, move game text only with scripts: never paste, retype, summarize or quote {source} or translated game text in your replies or in files you write by hand. Run {claims.organize_command()}, adding --complete once the units cover the census, as API estimates require. It groups the lines into requests, compiles the run and replies with counts; when it names text not extracted, fix the extractor from the locations in census-uncovered.json and organize again. Extract too the lines its coverage counts as unsent, Japanese punctuation with no letters such as 「……」 or ！？, which census-uncovered.json lists under unsent until units hold them; DazedTL writes them itself, without a request. Text players never see, such as file names, internal names, comments, script code and another language's translation table, can be set aside only by rules in .dazedtl/len-method/work/scope-rules.json: version 1, rules of kind, field and reason (asset_name, identifier, comment, script_code, not_displayed or other_language), each optionally limited to files matching a path pattern (file) or to exact runs (values), such as a script format's {source} command words. Dialogue, choices and names in formats DazedTL reads itself can't be set aside, nor can comment lines a game's plugins show players, such as RPG Maker choice help (field {HELP_SEGMENT}): extract each comment's lines as one unit and leave the marker line above them as the game wrote it, since the plugin finds them by it. The user may approve, or workers translate, a run the moment organize --complete compiles it: make every extractor change before then and never rewrite the units file after, since a run's changed lines are paid for again; if a later organize is refused as a run still has work in flight or not sent yet, run start --run <id> and wait with run --run <id> --wait <minutes> while the run saves what it sent, whatever changed since, then organize again. Each request carries up to 8 lines played just before it in its scene and group as context, never across a field table, so units need no scene or line notes.

{who}"""


def _images(inputs):
    """The images phase's work: the game's images with Text in images on,
    and its movies with Movie subtitles on (phases.scope)."""
    kinds = media(inputs.options)
    update = (
        "Game update: run "
        + " and ".join(f"{kind} --scan" for kind in kinds)
        + " first, since the new version may bring "
        + " or ".join(kinds)
        + " of its own and "
        + " and ".join(f"{kind} --status" for kind in kinds)
        + (" read" if len(kinds) > 1 else " reads")
        + " the last scan.\n\n"
        if inputs.update is not None
        else ""
    )
    return update + "\n\n".join(
        {"images": IMAGES, "movies": MOVIES}[kind] for kind in kinds
    )


IMAGES = """Images: translate them through DazedTL's Images steps rather than Len's manual image pipeline; images --status says which step comes next, and the steps resume where they stopped. images --scan indexes the game's images, decrypting encrypted ones. When images --status finds no folder of loose images because the game keeps them in archives, decode those archives with Len's tools into a folder in the game, the folder census --decoded reads if you decoded the text there too, and run images --scan --root <folder>; the other steps then read and write that folder. images --investigate saves a task file and the report path it expects: follow the task to find the images with text players read, then save the report. Your recommendations become the list. images --translate makes editable copies of the listed images and saves the translation task, which carries the image skill and the local inpainting tools; follow it and save its report. Change only the text and the pixels it covers. Report an image you can't or won't edit as skipped, with the reason; it stays out of the patch. images --apply puts the translated, reviewed images into the game, encrypted as the game expects, and its checkpoint takes the files it changed into the patch. If they went into a decoded folder the game doesn't read loose, pack only the applied images with Len's tools into a small patch archive the game loads over its own, such as KiriKiri's patch.xp3 (Len's image reference says how), and add it to the runtime manifest; rebuild the game's own archive only when the game loads no patch archive. Repeat until images --status reports done. The app records image progress from these steps, so leave image records out of your progress reports; images is a phase of its own. Keep each decoded image in its own format and name, since images --apply writes it back that way. Only if images --scan can't read the game's images even after you decode them, follow Len's image reference and report images in your progress records."""
MOVIES = """Movies: subtitle them through DazedTL's movie steps; movies --status says which step comes next, and the steps resume where they stopped. movies --scan lists and reads every movie in the game folder; a movie the game keeps in an archive lists once you decode that archive with Len's tools into a folder in the game and run movies --scan again. movies --investigate saves a task file and the report path it expects: follow the task to find the movies with words players need and to check whether the game can show subtitles itself, then save the report. The words you report choose the movies to subtitle. movies --translate saves the subtitle task, with the tools that save a movie's stills and hear its speech on this computer; follow it and save its report. Report a movie you can't subtitle as skipped, with the reason; it stays as it is. movies --apply puts the subtitles in the game, where the game shows them or drawn into a copy of each movie, waiting while they are drawn, and its checkpoint takes the files it changed into the patch. If a movie it changed is in a decoded folder the game doesn't read loose, pack it with Len's tools into a small patch archive the game loads over its own, such as KiriKiri's patch.xp3, and add it to the runtime manifest. When a movie step's reply holds setup, the game shows the subtitles through DazedTL's script, which sits loose in the game folder, and loads it only once your patch does what setup says; do that each time you build the patch. Repeat until movies --status reports done. The app records movie progress from these steps, so leave movie records out of your progress reports."""


def _injection(inputs):
    source, target = inputs.source, inputs.target
    from util.game_settings import ACE_WRAP_WIDTHS as stock

    ace_widths = (
        f"{stock['width']} characters, {stock['faceWidth']} beside a face and "
        f"{stock['messageRows']} rows, which DazedTL uses until you save widths"
    )
    # One paragraph of the steps, as the shared text is wrapped for
    # Guided's prompt.
    layout = " ".join(layout_check("playtest", target, "status.md").splitlines())
    return f"""{_proof(inputs)}

1. Check every accepted line mechanically with scripts: IDs, protected tokens, layout bounds and untranslated text. Review accepted requests with review only after actually checking them, and any qa_notes they carry, against the {source}; review the ones you are willing to read, record the rest as not reviewed in status.md, and go on.
2. Get the translations with results --run <id>, which writes them by line ID to a file, and inject from that file with scripts. For RPG Maker, first measure the game's message and help windows as text-fitting describes (width, faceWidth, listWidth, noteWidth, messageRows), then confirm the widths you find on screen. {layout} For VX Ace, which that check can't play, use the widths screen proof measured in the extraction phase, since its scripts often change the stock windows' {ace_widths}. Then write all five confirmed widths as JSON and save that file's project-relative path as widths with operation line_widths, which also fits text you wrote earlier to them, and put each message's lines in the commands that held its {source}, stage translated JSON and use operation write_rpgmaker with matching source, translated and output paths (or with backup_id, a commit of refs/dazedtl/originals or a backup from backups, naming the saved original the source path is read from). This preserves _original, refuses unsafe structural remapping and fits the text to the saved Line widths, laying each message out over its own commands, so don't wrap it yourself; shorten the text its result lists under misfits, which a window of fixed height cuts off, join the words of each plugin command or note tag it lists under split_commands as the helper's word-spacing describes, and write that file again. After an official source update, use rebase_rpgmaker with the current expected_original_commit when old metadata needs rebasing; it requires source bytes matching that exact original-branch file. Ordinary corrections keep their existing {source}. Other engines retain native source/injection sidecars, fit using the actual engine/renderer and use their own verified reconstruction tools; each of their injections reads the Japanese files operation baseline writes, with files, a project-relative JSON list of the files it writes, and destination, a new folder in .dazedtl/len-method/work. Record unresolved extraction explicitly. {launch_gate.PROOF_CHANGE}
3. On an engine Text QA reads by its units, its apply saves its findings as correction receipts of the translation, and this phase runs again for them: get the run's results again with results --run and write them into the game with your injector and a checkpoint, as qa's next step says.{_edited(inputs.edits)}"""


# The most edited lines an injection brief names.
EDITS_NAMED = 20


def _edited(edits):
    """The injection step for the lines the user edited by hand that the
    game doesn't hold yet, each a unit's ID and group; none without."""
    if not edits:
        return ""
    groups: dict[str, list[str]] = {}
    for unit in edits[:EDITS_NAMED]:
        groups.setdefault(unit["group"], []).append(f"`{unit['id']}`")
    named = "; ".join(f"{group}: {', '.join(ids)}" for group, ids in groups.items())
    more = len(edits) - EDITS_NAMED
    if more > 0:
        named += f"; and {more} more"
    return (
        f"\n4. The user edited {len(edits)} line{'s' if len(edits) != 1 else ''}"
        f" by hand on DazedTL's Lines page that the game doesn't hold yet ({named})."
        " results --run gives each its edited text: write it in with the rest,"
        " as given, keeping the line breaks it holds, and in a plugin command or"
        " script change only its words. Then check the game still starts."
    )


def _checks(inputs):
    source = inputs.source
    check, prove = (launch_gate.proof_point(point) for point in ("check", "prove"))
    finished = launch_gate.final_look("launch-check", launch_gate.FIX)
    fixes = game_fixes(
        "playtest",
        "DazedTL then saves the fixes in a checkpoint; every later checkpoint "
        "and the patch carry them.",
    )
    handed = (
        "Where a step below says to translate text through your extraction and"
        " injection steps, extract it as the extraction phase does and run"
        f" `{claims.organize_command(complete=True)}`, then finish: the"
        " orchestrator has it translated and written, and starts this phase"
        " again."
    )
    if review_focus(inputs.options):
        playtest_text = "leave `text-qa` problems, its findings in translated text, to text QA, which reviews them"
        qa = f"""Text QA's review is the orchestrator's, which coordinates its reviewers; the rest of QA's steps are this phase's. For RPG Maker MV/MZ and VX Ace, after injection and any playtest, run qa --prepare, then shorten the plugin labels qa lists as squeezed on the game's screens and translate the never-translated text it counts as untranslated through your extraction and injection steps, as its next step says. Then, while qa --status names a review or findings to apply, finish: the orchestrator reviews the task and applies its findings, and starts this phase again. For MV/MZ, once QA's findings are applied, run playtest --run --wait 20 again and fix what it finds the same way; text problems it counts as waiting go to QA's next round, which the orchestrator reviews, so finish and it starts this phase again to play again, as playtest's next step says. DazedTL keeps the qa phase open until the playtest settles; then report its problems and coverage. DazedTL shows QA's stage and counts on Progress from its task, so report the qa phase without QA counts. On other engines, before qa --prepare, also run Text QA's text-only checks. {CHECK_STEP} On RPG Maker, once QA's findings are applied, check the units qa --status lists as outside its review, as its next step says. Mark qa complete once QA's findings are applied, or nothing waits to be applied, and its other checks are done."""
    else:
        playtest_text = "correct `text-qa` problems, its findings in translated text, yourself with correction receipts and write them into the game again"
        qa = (
            "The project's Options turn Text QA's review off, so never run qa --prepare. For MV/MZ, run playtest --run --wait 20 again after your corrections and fix what it finds the same way. DazedTL keeps the qa phase open until the playtest settles; then report its problems and coverage. On every engine, run only Text QA's mechanical checks after injection and any playtest. "
            + CHECK_STEP
            + " Mark qa complete once they are done."
        )
    update = (
        "\n\nGame update: of screen proof's points, this phase takes 2 and 3 again."
        if inputs.update is not None
        else ""
    )
    return f"""{_proof(inputs)}{update}

{handed}

1. Inject and verify the actual installed game, then take {check}, before Text QA. Keep the runtime manifest complete: every file the patch changes or adds, which checkpoints take into the patch. Complete targeted structural, source/live and runtime QA, and record a check you can't make as pending, never as passed. For RPG Maker MV/MZ, the release playtest is DazedTL's too: after injection, run playtest --run --wait 20, which checks the game's files and plays it in a hidden window without writing to it, and read the report playtest --report names. {LOOKS_STEP} Each problem names its fix: translate `plugin-files` and `translate` problems, {source} a plugin or the game's data still holds, through your extraction and injection steps; {playtest_text}; and a `game` problem is {fixes} Run it again with --stops FILE for places its report lists as not reached when you know the event or map that leads there. Report anything still out of reach as a coverage gap; never ask the user to play.
2. {qa}
3. When the patch carries a BepInEx plugin, which looks the game's text up as it runs, run hook-probes after the last export, start the game once so the plugin's self-test answers, as a launch-check look that starts the game does, its report saying whether it answered, and run hook-probes --check. Fix every line it names in the plugin's store, start the game and check again, as after any change to the export or the plugin; state's probes holds what it found. Then go on, and say in your report what it found, each line you couldn't fix, and why when it couldn't be judged.
4. Once QA's corrections are in, take {prove}, and fix what it finds that is the translation's; once nothing changes the build anymore, {finished} Neither the playtest nor a runtime hook's probes stand in for it, nor it for them."""


def _patch(inputs):
    return f"""1. Use operation package for a local Git patch whatever the look or the probes reported; it needs organize --complete after the latest census, with every unit it accepted in your text export. Public publishing, uploads, remotes and pushes remain separate requests.
2. Tool feedback is the translation's last step: once the patch is packaged, run {inputs.command} feedback and follow what it prints."""
