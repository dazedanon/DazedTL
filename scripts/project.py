#!/usr/bin/env python3
"""Operate one DazedTL project through the running app; no credentials are exported."""

import argparse
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dazedtl.translation.assistant_tasks import KINDS as TASKS
from dazedtl.translation.claims import POLICY as HAND_OUT
from dazedtl.translation.launch_gate import STEPS as LAUNCH_STEPS
from dazedtl.translation.len_steps import BRIEFED as PHASES
from dazedtl.translation.organize import EXAMPLE as UNITS_EXAMPLE
from dazedtl.translation.service import OPERATIONS


def call(workspace, method, params):
    path = Path(workspace).expanduser().resolve() / "agent-connection.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError(
            "Open DazedTL with this workspace before continuing the project."
        )
    connection = json.loads(path.read_text(encoding="utf-8"))
    protocol = json.loads(
        (
            Path(__file__).resolve().parents[1] / "backend/dazedtl/api/protocol.json"
        ).read_text(encoding="utf-8")
    )
    if (
        connection["version"] != protocol["version"]
        or type(connection.get("port")) is not int
        or not 1 <= connection["port"] <= 65535
    ):
        raise ValueError("Restart DazedTL and use its current project helper.")
    request = urllib.request.Request(
        "http://127.0.0.1:" + str(connection["port"]) + "/rpc",
        data=json.dumps(
            {"version": protocol["version"], "method": method, "params": params}
        ).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + connection["token"],
            "Content-Type": "application/json",
        },
        method="POST",
    )

    # Credentials for the local control endpoint must never pass through a proxy.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with client.open(request, timeout=120) as response:
            value = json.load(response)
    except (OSError, urllib.error.URLError) as exc:
        raise ValueError(
            "The local DazedTL request failed. The app may still be running: a network sandbox can block "
            "loopback (127.0.0.1). Use the assistant's normal permission flow for this helper, then retry "
            "the read-only state command. Reopen DazedTL with this workspace only if it remains unreachable "
            "with permitted access. Inspect saved state and runs before retrying any state-changing command; "
            "the previous action may have reached the app."
        ) from exc
    if not value.get("ok"):
        raise ValueError(value.get("error", "Project operation failed."))
    return value["value"]


def wait(workspace, params, run, minutes):
    """Checks a run until its state changes or the time is up, so an assistant
    waits in one command instead of polling turn by turn, including while an
    estimate waits for the user's approval in DazedTL. An Assistant only run
    waits while another model translates the lines it declined."""
    deadline = time.monotonic() + minutes * 60

    def state(run):
        return run["status"], run.get("declined_units", 0)

    started = state(run)
    # Most operations finish in seconds; long runs settle to one check
    # every 15 seconds.
    pause = 1
    while state(run) == started and (
        run["status"] in {"ready", "running", "waiting"} or run.get("declined_units", 0)
    ):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(pause, remaining))
        pause = min(pause * 2, 15)
        run = call(workspace, "translation_run", params)
    return run


def prepared(workspace, project_id, operation):
    """Waits while DazedTL compiles the run organize or compile started, then
    replies with the run, and organize's counts, as soon as it is saved; a
    refusal fails the command."""
    params = {"project_id": project_id, "run_id": operation["id"]}
    # A check costs the app next to nothing, so the reply follows the run.
    pause = 0.25
    while operation["status"] in {"ready", "running", "waiting"}:
        time.sleep(pause)
        pause = min(pause * 2, 1)
        operation = call(workspace, "translation_run", params)
    if operation["status"] != "complete":
        raise ValueError(operation["message"])
    result = operation["result"]
    run = call(workspace, "translation_run", {**params, "run_id": result["run"]})
    return {"run": run, "summary": result["summary"]} if "summary" in result else run


def awaiting_answers(workspace, params, minutes):
    """Waits while open QA questions wait for the user's answers in the app."""
    deadline = time.monotonic() + minutes * 60
    pause = 2
    status = {"project_id": params["project_id"], "step": "status"}
    while call(workspace, "translation_qa", status)["questions"]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(pause, remaining))
        pause = min(pause * 2, 15)


def settle_movies(workspace, params, result):
    """Waits while DazedTL works on movies: hearing or saving the stills of
    the movie a tool names, else reading and drawing the movies, then takes
    the step again, which saves its task or applies once that work is done."""
    tool = params["step"] in {"listen", "stills"}

    def busy(result):
        if tool:
            return result.get("running")
        work = result.get("work") or {}
        return work.get("running") or work.get("waiting") or result.get("drawing")

    waited = False
    while busy(result):
        time.sleep(2)
        waited = True
        result = call(
            workspace,
            "translation_movies",
            params if tool else {**params, "step": "status"},
        )
    if waited and not tool and params["step"] not in {"status", "scan"}:
        result = call(workspace, "translation_movies", params)
    return result


def settle_qa(workspace, params, result):
    """Waits for the QA step the app started; an apply, undo or apply again
    is its own checkpoint."""

    def finish(result):
        while (result.get("operation") or {}).get("status") == "running":
            time.sleep(2)
            result = call(workspace, "translation_qa", {**params, "step": "status"})
        return result

    if params["step"] not in {"prepare", "apply", "undo", "reapply"}:
        return result
    result = finish(result)
    if (result.get("operation") or {}).get("status") != "complete":
        raise ValueError(
            "The QA step did not finish: "
            + json.dumps(result.get("operation"), ensure_ascii=False)
        )
    return result


def wait_playtest(workspace, params, result, minutes):
    """Waits while the playtest plays, then returns its status with the
    report file."""
    deadline = time.monotonic() + minutes * 60
    status = {"project_id": params["project_id"], "step": "report"}

    def settle(result):
        while "running" in {
            (result.get("operation") or {}).get("status"),
            ((result.get("layout") or {}).get("operation") or {}).get("status"),
        }:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result, False
            time.sleep(min(10, remaining))
            result = call(workspace, "translation_playtest", status)
        return result, True

    result, settled = settle(result)
    return call(workspace, "translation_playtest", status) if settled else result


def launched(workspace, project_id, operation):
    """Waits while the launch check starts the game and reads its window,
    then replies with what it saw, or for a look that was stopped with why
    it saw nothing; a check that could not run fails the command."""
    params = {"project_id": project_id, "run_id": operation["id"]}
    while operation["status"] in {"ready", "running", "waiting"}:
        time.sleep(1)
        operation = call(workspace, "translation_run", params)
    if operation["status"] == "stopped" and operation["result"]:
        return operation["result"]
    if operation["status"] != "complete":
        raise ValueError(operation["message"])
    return operation["result"]


def wait_capture(workspace, params, result, minutes):
    """Waits while the game shows the shortened labels, then returns how each
    one shows on its screen."""
    deadline = time.monotonic() + minutes * 60
    status = {"project_id": params["project_id"]}
    while (result.get("operation") or {}).get("status") == "running":
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(5, remaining))
        result = call(workspace, "plugins_capture", status)
    return result


def lines_saved(workspace, params, translations):
    """Saves *translations* of the lines the user handed over, waiting
    while DazedTL writes each save into the game, then replies with what
    came of them and the next lines."""
    reply = {"saved": 0, "saves": [], "refused": []}
    left = dict(translations)
    for _round in range(100):
        result = call(
            workspace, "lines_task", {**params, "action": "save", "translations": left}
        )
        reply["saved"] += result.get("saved", 0)
        reply["refused"] += result.get("refused", [])
        left = {key: left[key] for key in result.get("later", []) if key in left}
        following = call(workspace, "lines_task", {**params, "action": "next"})
        while following.get("saving"):
            time.sleep(1)
            following = call(workspace, "lines_task", {**params, "action": "next"})
        if following.get("last_save"):
            reply["saves"].append(following.pop("last_save"))
        if not left:
            if reply["refused"]:
                following["next"] = (
                    "Fix each line under `refused` as its problem says and save it"
                    " again; then "
                    + following["next"][0].lower()
                    + following["next"][1:]
                )
            return {**reply, **following}
    raise ValueError("DazedTL kept these lines waiting; run lines again.")


def main():
    # Assistants read this through a pipe, which Windows encodes in the ANSI
    # code page; game names and text need UTF-8 however the helper is started.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--project", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("state")
    orchestrate = commands.add_parser(
        "orchestrate",
        help="Assistant-led: what comes next in the job, for the session its starting "
        "prompt is pasted into, with the one-line prompt of each worker to start",
    )
    orchestrate.add_argument(
        "--answer",
        metavar="TEXT",
        help="One line: the user's answer to what a phase's worker needed, which "
        "the phase's next brief carries",
    )
    finish = commands.add_parser(
        "finish",
        help="Assistant-led: a phase's last command, saying it is done, with "
        "--blocked what it needs from the user, or with --stopped why it can't go on",
    )
    finish.add_argument("--phase", choices=PHASES, required=True)
    finish.add_argument(
        "--worker",
        metavar="NAME",
        help="The worker finishing the phase it holds; without it, the session "
        "finishes a phase it does itself",
    )
    finish_end = finish.add_mutually_exclusive_group()
    finish_end.add_argument(
        "--blocked",
        metavar="NEED",
        help="One line: what the phase needs from the user to go on",
    )
    finish_end.add_argument(
        "--stopped",
        metavar="WHY",
        help="One line: why the phase's model won't or can't go on with the work, "
        "which no answer from the user settles",
    )
    task = commands.add_parser(
        "task",
        help="Guided, and Lines in every method: a copied task's text for the worker "
        "named or with --alone for "
        "this session itself, its end report with --finish, its holder freed with "
        "--release, or where it stands and what comes next",
    )
    task.add_argument("--kind", choices=TASKS, required=True)
    task_caller = task.add_mutually_exclusive_group()
    task_caller.add_argument("--worker", metavar="NAME")
    task_caller.add_argument(
        "--alone",
        metavar="WHY",
        help="One line: the user's words telling you to work alone, or why you can't "
        "start subagents",
    )
    task_step = task.add_mutually_exclusive_group()
    task_step.add_argument(
        "--finish",
        action="store_true",
        help="The task's last command: its worker, or this session working alone, "
        "says it is done, with --blocked what it needs from the user, or with "
        "--stopped why it can't go on",
    )
    task_step.add_argument(
        "--release",
        action="store_true",
        help="Free the task from the worker holding it",
    )
    task_step.add_argument(
        "--answer",
        metavar="TEXT",
        help="One line: the user's answer to what the task's worker needed, which "
        "its next worker's text carries",
    )
    task_end = task.add_mutually_exclusive_group()
    task_end.add_argument(
        "--blocked",
        metavar="NEED",
        help="With --finish: one line, what the task needs from the user to go on",
    )
    task_end.add_argument(
        "--stopped",
        metavar="WHY",
        help="With --finish: one line, why the task's model won't or can't go on "
        "with the work, which no answer from the user settles",
    )
    lines = commands.add_parser(
        "lines",
        help="The lines the user handed you on Lines: the next ones with their requests; "
        "with --save your translations saved as the user's edits, then the next ones; "
        "with --decline the lines you won't translate",
    )
    lines.add_argument("--worker", metavar="NAME")
    lines_step = lines.add_mutually_exclusive_group()
    lines_step.add_argument(
        "--save",
        metavar="FILE",
        type=Path,
        help="A JSON object mapping each line ID to its translation",
    )
    lines_step.add_argument("--decline", metavar="ID", nargs="+")
    lines.add_argument(
        "--reason",
        help="With --decline: one line, at most 300 characters, without game text",
    )
    images = commands.add_parser(
        "images",
        help="Read the selected project's indexed images, scoped handoffs and saved reports; "
        "an Assistant-led project's assistant runs its Images steps with one flag",
    )
    image_step = images.add_mutually_exclusive_group()
    for step, text in (
        ("status", "Where the Images steps stand and which comes next"),
        ("scan", "Index the game's images and wait for the scan to finish"),
        (
            "investigate",
            "Save the task that finds images with text, as a file to follow",
        ),
        (
            "translate",
            "Make editable copies of the listed images and save the task that translates them",
        ),
        ("apply", "Put the translated, reviewed images into the game"),
    ):
        image_step.add_argument(
            "--" + step,
            dest="image_step",
            action="store_const",
            const=step,
            help=text,
        )
    images.add_argument(
        "--root",
        metavar="FOLDER",
        help="With --scan: the game-relative folder you decoded the game's image archives into, "
        "which the Images steps then read and write",
    )
    movies = commands.add_parser(
        "movies",
        help="Movie subtitles: an Assistant-led project's steps, and for a Guided project's "
        "copied tasks too, --status, listening to a movie or saving its stills",
    )
    movie_step = movies.add_mutually_exclusive_group()
    for step, text in (
        (
            "status",
            "Where the movie steps stand, which comes next, and each movie's lines",
        ),
        ("scan", "List and read the game's movies, and wait until DazedTL has"),
        (
            "investigate",
            "Save the task that finds the movies with words, as a file to follow",
        ),
        (
            "translate",
            "Save the task that writes the chosen movies' timed lines and translation",
        ),
        (
            "apply",
            "Put the subtitles in the game, waiting while they are drawn into movies",
        ),
    ):
        movie_step.add_argument(
            "--" + step, dest="movie_step", action="store_const", const=step, help=text
        )
    movie_step.add_argument(
        "--listen",
        metavar="MOVIE",
        help="Print the lines a speech model on this computer hears in MOVIE, with their times; "
        "the first use downloads the model",
    )
    movie_step.add_argument(
        "--stills",
        metavar="MOVIE",
        help="Save still frames of MOVIE in a folder and print where",
    )
    movies.add_argument(
        "--every",
        type=float,
        metavar="SECONDS",
        help="With --stills: save a still every SECONDS (2 unless given)",
    )
    qa = commands.add_parser(
        "qa",
        help="Text QA: where it stands, preparing its task and applying finished "
        "findings through DazedTL, on RPG Maker each its own checkpoint and on other "
        "engines, whose units it reads, as correction receipts; --check runs its "
        "text-only rules over your translations",
    )
    qa_step = qa.add_mutually_exclusive_group()
    for step, text in (
        ("status", "Where QA stands and which step comes next"),
        ("report", "Where QA stands, with the saved findings file"),
        ("prepare", "Prepare or resume the QA task and wait for it"),
        (
            "apply",
            (
                "Apply every finished finding and each proposal the user chose as "
                "one reviewed text batch, or on an engine whose units Text QA reads, "
                "as correction receipts"
            ),
        ),
        (
            "checkpoint",
            (
                "Kept for older runs: each apply, undo or apply again is "
                "already its own checkpoint"
            ),
        ),
    ):
        qa_step.add_argument(
            "--" + step, dest="qa_step", action="store_const", const=step, help=text
        )
    qa_step.add_argument(
        "--check",
        action="store_true",
        help="For engines other than RPG Maker MV/MZ and VX Ace, or with the review "
        "off in Options: check the exported translations with Text QA's text-only "
        "rules, list each hit in the work folder and print the counts",
    )
    qa_step.add_argument(
        "--undo",
        nargs="+",
        metavar="FINDING",
        help="Put back the lines of these applied corrections",
    )
    qa_step.add_argument(
        "--apply-again",
        nargs="+",
        metavar="FINDING",
        help="Apply these undone corrections again",
    )
    qa_step.add_argument(
        "--choose",
        nargs=2,
        metavar=("QUESTION", "CHOICE"),
        help="Record the user's answer to an open question: keep or use",
    )
    qa.add_argument(
        "--wait",
        type=float,
        default=0,
        metavar="MINUTES",
        help="With --apply: wait up to MINUTES for the user's answers to open questions",
    )
    qa.add_argument(
        "--answers",
        type=Path,
        metavar="FILE",
        help="With --check: a JSON object of hit ID to a one-line reason the line is right",
    )
    qa.add_argument(
        "--since",
        metavar="VERSION",
        help=(
            "With --prepare, for RPG Maker: the text was checked before as of this "
            "version's update (or Git revision), so QA reviews only text changed "
            "since; it stays in effect for later QA of this game"
        ),
    )
    qa.add_argument(
        "--everything",
        action="store_true",
        help="With --prepare: review every line again, ignoring earlier reviews",
    )
    playtest = commands.add_parser(
        "playtest",
        help="The release playtest for RPG Maker MV/MZ: DazedTL checks the game's files and "
        "plays it in a hidden window, then reports crashes, Japanese on screen, text "
        "that doesn't fit and lost names or codes; only --fix writes into the game",
    )
    playtest_step = playtest.add_mutually_exclusive_group()
    playtest_step.add_argument(
        "--run", action="store_true", help="Play the game and write a new report"
    )
    playtest_step.add_argument(
        "--report", action="store_true", help="Where it stands, with the report file"
    )
    playtest_step.add_argument(
        "--fix",
        action="store_true",
        help="Play the game with the fixes file the status names in place of the game's "
        "fixes plugin, and write it into the game once nothing new breaks and something "
        "the last playtest found is gone, as a checkpoint of its own; Checkpoints undoes "
        "it in Guided",
    )
    playtest_step.add_argument(
        "--checkpoint",
        action="store_true",
        help="Kept for older runs: the fixes are already a checkpoint of their own",
    )
    playtest_step.add_argument(
        "--layout",
        type=Path,
        metavar="WIDTHS",
        help="Show English at the widths in a JSON file, such as "
        '{"width": 55, "faceWidth": 50, "listWidth": 70, "noteWidth": 70, "messageRows": 4}, '
        "in the game's message and help windows, then find every text box the game draws "
        "text in, each with its own width, and capture each; asked again while nothing "
        "changed it starts nothing, and it keeps its own report",
    )
    playtest.add_argument(
        "--stops",
        type=Path,
        help="With --run: a JSON file of places to visit after the standard tour, each "
        '{"title": ..., "do": "map"|"event"|"common-event"|"battle"|"scene"|"script", ...}; '
        "they replace the saved stops, which every later run visits, and [] clears them",
    )
    playtest.add_argument(
        "--wait",
        type=float,
        default=0,
        metavar="MINUTES",
        help="Wait up to MINUTES for a running playtest to finish",
    )
    plugins = commands.add_parser(
        "plugins",
        help="Read plugin work or continue the copied agent task after saving its report",
    )
    plugins_step = plugins.add_mutually_exclusive_group()
    plugins_step.add_argument(
        "--continue-request",
        help="Exact active request ID; checks the report and returns the next stage without publishing game files",
    )
    plugins_step.add_argument(
        "--task",
        action="store_true",
        help="Start or resume what is left of the Plugin files task and print its "
        "instructions, or say nothing is; the final check uses it for plugin text the "
        "playtest saw",
    )
    plugins_step.add_argument(
        "--apply",
        action="store_true",
        help="Apply the checked plugin files to the game, as the app's Apply to game does",
    )
    plugins_step.add_argument(
        "--capture",
        action="store_true",
        help="Play the game with the shortening request's working copies served in place "
        "of its files and capture each label's screen again; it writes nothing into the game",
    )
    plugins.add_argument(
        "--wait",
        type=float,
        default=0,
        metavar="MINUTES",
        help="With --capture: wait up to MINUTES for the capture to finish",
    )
    commands.add_parser("prepare")
    commands.add_parser(
        "backups", help="List local restore points and older profile backups"
    )
    commands.add_parser(
        "word-spacing",
        help="Print how to join a translation's words in RPG Maker plugin commands and note tags, and whether this game's font draws U+00A0",
    )
    window_title = commands.add_parser(
        "window-title",
        help="Print the exact window title to give the game before packaging: its English title, version and translator",
    )
    window_title.add_argument(
        "--title",
        help="The game's translated title, for engines whose title DazedTL can't read",
    )
    hook_probes = commands.add_parser(
        "hook-probes",
        help="For a patch carrying a BepInEx plugin: write each exported line as the game shows it, placeholders filled, for the plugin's self-test to answer; --check judges its answers and reports the lines that are not clean, which nothing waits for",
    )
    hook_probes.add_argument(
        "--check",
        action="store_true",
        help="Judge the self-test's answers to the current probe list",
    )
    hook_probes.add_argument(
        "--keep",
        help="With --check: the Japanese punctuation this game's English keeps on purpose, such as ＜＞, which its notes record",
    )
    launch_check = commands.add_parser(
        "launch-check",
        help="Start the game the way a double-click does on this computer, read its window's title and how much of its picture is drawn, and close it again; prints what it saw, with the picture saved in the game folder for you to look at. "
        "Asking again for a --step while what it looked at is unchanged starts nothing and prints the last look's record, which costs nothing, "
        "and DazedTL starts the game at most twice for a step until that changes. "
        "A look gives way to other work started in DazedTL and then prints Not looked with the reason, which counts as no look",
    )
    launch_check.add_argument(
        "--exe",
        help="The program the game's player starts, as a path inside the game folder, where DazedTL cannot tell which one it is",
    )
    launch_check.add_argument(
        "--step",
        choices=LAUNCH_STEPS,
        help="Check the game at one of the points of its work: untouched, before any other work; canary, the first "
        "translated text installed, before bulk translation; final, the finished build. It reports a fact and holds "
        "nothing back",
    )
    launch_check.add_argument(
        "--text",
        action="append",
        metavar="TEXT",
        help="With --step canary or final: a translated text the game shows once it is open, to look for in the "
        "picture; repeat for each. A later check of the step keeps the texts it had",
    )
    launch_check.add_argument(
        "--again",
        action="store_true",
        help="With --step: start the game although the step's record would answer, as when its picture caught a game still loading; "
        "it counts toward the step's two looks, which a new build, changed files or an official update of the game start again",
    )
    launch_check.add_argument(
        "--looked",
        action="extend",
        nargs="*",
        metavar="TEXT",
        help="With --step: start nothing, and record each text you read in the picture its last check saved, or none "
        "when you looked and read none",
    )
    launch_check.add_argument(
        "--problem",
        metavar="SENTENCE",
        help="With --step final: start nothing, and tell the user of a problem with the game you could not fix, in one "
        "plain sentence saying what is wrong and what would fix it. DazedTL shows it beside the build, blocking nothing, "
        'until the patch\'s files change; --problem "" takes it back once it is fixed',
    )
    launch_check.add_argument(
        "--report",
        action="store_true",
        help="Start nothing: print the last check, whether the patch's files are still the ones it saw, and where the steps stand",
    )
    screen_proof = commands.add_parser(
        "screen-proof",
        help="Prove the game's screens on a copy of it, started only on a hidden display or desktop, never the game itself: "
        "begin copies the game into DazedTL's workspace with the driver kept for it (--original: the recorded untouched game of "
        "this version); look starts a copy for a point and keeps what its driver wrote, each unique text box pictured once and "
        "at most 50 pictures for this version of the game; status reads the one record; save keeps a copy's driver files for "
        "later copies; notes reads or keeps an engine's recipe draft; end deletes the copies. A look is no launch-check look, "
        "and every refusal is a named skip, never a pass",
    )
    screen_proof.add_argument(
        "action", choices=("begin", "look", "status", "save", "notes", "end")
    )
    screen_proof.add_argument(
        "names",
        nargs="*",
        metavar="NAME",
        help="With save: the copy's files to keep, as paths inside it; with notes: the engine",
    )
    screen_proof.add_argument(
        "--original",
        action="store_true",
        help="With begin: copy the recorded untouched game of this version instead of the game as it is",
    )
    screen_proof.add_argument(
        "--exe",
        help="With begin: the program the game's player starts, as a path inside the game folder, where DazedTL cannot tell",
    )
    screen_proof.add_argument(
        "--copy",
        choices=("build", "original"),
        help="With look and save: which copy (build unless named)",
    )
    screen_proof.add_argument(
        "--point",
        choices=("measure", "check", "prove", "change"),
        help="With look: the point it is made for; a build gets measure 2, check 2, prove 6 and change 2 looks, and one "
        "measuring look while no look has measured it",
    )
    screen_proof.add_argument(
        "--until",
        metavar="FILE",
        help="With look: keep the game running, within 180 seconds, until the driver writes this file, a path inside the copy",
    )
    screen_proof.add_argument(
        "--driver",
        choices=("works", "skipped"),
        help="With status: keep that the driver works for this game, or with --why that it is set aside and why",
    )
    screen_proof.add_argument(
        "--saves",
        choices=("inside", "outside"),
        help="With status and --why: keep where the engine saves, as its section of the skill says; a copy that cannot get "
        "a home of its own is looked at only for an engine that saves inside its folder",
    )
    screen_proof.add_argument("--why", help="With --driver or --saves: one sentence")
    screen_proof.add_argument(
        "--save",
        type=Path,
        dest="draft",
        metavar="FILE",
        help="With notes: keep this file as the engine's recipe draft on this computer",
    )
    speakers = commands.add_parser(
        "speakers",
        help="Read speaker discovery results; --scan applies evidenced rules and runs the local parser without API calls",
    )
    speakers.add_argument("--scan", action="store_true")
    speakers.add_argument(
        "--fix-headers",
        action="store_true",
        help="Apply your review of the scan's likely header slips from .dazedtl/guided/header-review.json",
    )
    event_text = commands.add_parser(
        "event-text",
        help="Read the current Other event text investigation request and validated findings; --apply saves their recommendations as source choices",
    )
    event_text.add_argument("--apply", action="store_true")
    commands.add_parser(
        "context",
        help="Guided steps only: read verified context investigation results and current document revisions",
    )
    census_command = commands.add_parser(
        "census",
        help="Count the game's Japanese text from its original files, as the coverage organize --complete checks; inspect the returned run with run --wait",
    )
    census_command.add_argument(
        "--decoded",
        help="Game-relative folder your decoder wrote, for containers the census can't open",
    )
    commands.add_parser(
        "units-format",
        help="Print an example of the source units file organize reads",
    )
    commands.add_parser("plan-format")
    identify = commands.add_parser("identify")
    identify.add_argument("--engine", required=True)
    identify.add_argument("--evidence", required=True)
    legacy = commands.add_parser(
        "legacy", help="Recover the selected game's saved phased run"
    )
    legacy.add_argument(
        "--action", choices=("resume", "stop", "answer", "export"), required=True
    )
    # Answering declines a pending approval; only the user approves, in DazedTL.
    legacy.add_argument("--token", default="")
    operation = commands.add_parser(
        "operation",
        help="Start a saved engine/setup/delivery operation; inspect its ID with run",
    )
    operation.add_argument("action", choices=sorted(OPERATIONS))
    operation.epilog = "Arguments by operation: " + "; ".join(
        name + " (" + ", ".join(sorted(fields)) + ")"
        for name, (_label, fields) in OPERATIONS.items()
    )
    operation.add_argument(
        "--arguments",
        default="{}",
        help="JSON object; use --arguments-file for complex paths",
    )
    operation.add_argument("--arguments-file", type=Path)
    compile_plan = commands.add_parser("compile")
    compile_plan.add_argument("--input", required=True)
    organize = commands.add_parser(
        "organize",
        help="Group the extracted source units into requests and compile the run, which can take a few minutes on a big game; replies with counts only",
    )
    organize.add_argument("--input", required=True)
    organize.add_argument(
        "--complete",
        action="store_true",
        help="Only after auditing that the units cover every line in scope",
    )
    organize.add_argument(
        "--hand-out",
        choices=(HAND_OUT,),
        help="Hand an Assistant only run's requests to workers, each a subagent the "
        "session that organizes it starts; your prompt says when to give it",
    )
    organize.add_argument(
        "--resend-cold",
        action="store_true",
        help="Translate again the lines whose translation came from a request sent without the lines before it in its group, as organizes before DazedTL added that context sent them; a corrected or imported line keeps its translation, and later organizes keep the new ones",
    )
    for name in (
        "run",
        "brief",
        "next",
        "release",
        "stop",
        "start",
        "request",
        "results",
        "accept",
        "decline",
        "review",
        "attach-batch",
        "resolve-uncertain",
    ):
        child = commands.add_parser(
            name,
            help={
                "start": "Resume a run the user approved in DazedTL",
                "stop": "Stop a run, only when the user asks you to: a step that waits for a run goes on once it ends",
                "results": "Write the run's accepted translations by line ID to a file for injection; replies with counts only",
                "decline": "Assistant only: set aside a request you won't translate so another model can finish it",
                "brief": "Assistant-led: with --phase, a phase's steps for its worker; with --run, an Assistant "
                "only run's worker rules, what its requests share and its first request; under the worker's "
                "name, or with --alone for this session itself",
                "next": "Assistant only: the next request of a worker's run",
                "release": "Assistant-led: hand a request a worker holds back to the run at once, or with "
                "--phase free a phase from the worker holding it",
            }.get(name),
        )
        child.add_argument("--run", required=name not in {"brief", "release"})
        if name in {"brief", "release"}:
            child.add_argument("--phase", choices=PHASES)
        if name == "run":
            child.add_argument(
                "--wait",
                type=float,
                default=0,
                metavar="MINUTES",
                help="Wait up to MINUTES while the run keeps its state; returns as soon as it finishes or changes state",
            )
        if name == "stop":
            child.add_argument(
                "--cancel-provider",
                action="store_true",
                help="Request provider cancellation and retain completed results",
            )
        if name == "request":
            chosen = child.add_mutually_exclusive_group(required=True)
            chosen.add_argument("--index", type=int)
            chosen.add_argument(
                "--request-sha256",
                help="A request of this run, or an earlier one whose lines organize kept for it, as its progress export row names it",
            )
            child.add_argument("--output", type=Path)
        if name == "brief":
            caller = child.add_mutually_exclusive_group()
            caller.add_argument("--worker", metavar="NAME")
            caller.add_argument(
                "--alone",
                metavar="WHY",
                help="One line: the user's words telling you to work alone, or why you can't start subagents",
            )
            child.add_argument(
                "--helper",
                metavar="LABEL",
                help="With --run and --worker: the AI helper this worker runs on, when not the one of the session that started it",
            )
        if name == "next":
            child.add_argument("--worker", metavar="NAME", required=True)
        if name in {"accept", "decline"}:
            child.add_argument(
                "--worker",
                metavar="NAME",
                help="The worker saving or declining a request it holds",
            )
        if name == "accept":
            child.add_argument(
                "--next",
                action="store_true",
                dest="then_next",
                help="With --worker: print the worker's next request",
            )
        if name in {"accept", "decline", "review", "resolve-uncertain", "release"}:
            child.add_argument("--batch", required=name != "release")
        if name == "decline":
            child.add_argument(
                "--reason",
                required=True,
                help="One line, at most 300 characters, without game text",
            )
        if name == "accept":
            child.add_argument("--input", required=True)
        if name in {"review", "resolve-uncertain"}:
            child.add_argument("--request-sha256", required=True)
        if name == "resolve-uncertain":
            child.add_argument(
                "--retry-reviewed",
                action="store_true",
                help="Only after checking whether the previous Live request was billed",
            )
        if name == "attach-batch":
            child.add_argument("--index", type=int, required=True)
            child.add_argument("--provider-job", required=True)
    progress = commands.add_parser("progress")
    progress.add_argument("--input", required=True)
    feedback = commands.add_parser(
        "feedback",
        help="The tool feedback instruction, or with --input, the feedback saved",
    )
    feedback.add_argument("--input")
    args = parser.parse_args()
    try:
        if args.command == "units-format":
            result = UNITS_EXAMPLE
        elif args.command == "plan-format":
            result = {
                "version": 2,
                "complete": False,
                "inputs": [".dazedtl/len-method/work/source-units.json"],
                "batches": [
                    {
                        "id": "scene-01",
                        "sources": {"scene-01/line-1": "はい。"},
                        "speakers": {"scene-01/line-1": None},
                        "kinds": {"scene-01/line-1": "dialogue"},
                        "qa_notes": {},
                        "source_context": "",
                        "scene_context": "",
                        "constraints": {"scene-01/line-1": {"tokens": []}},
                    }
                ],
            }
        else:
            params = {"project_id": args.project}
            method = "translation_" + args.command.replace("-", "_")
            if args.command == "images":
                method = "images_state"
                if args.root and args.image_step != "scan":
                    parser.error("--root goes with --scan")
                if args.image_step:
                    method = "translation_images"
                    params["step"] = args.image_step
                if args.root:
                    params["root"] = args.root
            if args.command == "movies":
                if args.every is not None and not args.stills:
                    parser.error("--every goes with --stills")
                params["step"] = (
                    "listen"
                    if args.listen
                    else "stills"
                    if args.stills
                    else args.movie_step or "status"
                )
                if args.listen or args.stills:
                    params["movie"] = args.listen or args.stills
                if args.every is not None:
                    params["every"] = args.every
            if args.command == "window-title" and args.title is not None:
                params["title"] = args.title
            if args.command == "launch-check":
                looked = args.looked is not None
                told = args.problem is not None
                if sum((args.report, looked, told)) > 1:
                    parser.error("--report, --looked and --problem go one at a time")
                if (args.report or looked or told) and (
                    args.exe or args.text or args.again
                ):
                    parser.error(
                        "--exe, --text and --again start a check, which --report, "
                        "--looked and --problem do not"
                    )
                if told and args.step != "final":
                    parser.error("--problem goes with --step final")
                if args.again and not args.step:
                    parser.error("--again goes with --step")
                if args.report and args.step:
                    parser.error("--report prints every step")
                if (args.text or looked) and not args.step:
                    parser.error("--text and --looked go with --step")
                if args.report:
                    params["report"] = True
                else:
                    for key, value in (
                        ("executable", args.exe),
                        ("step", args.step),
                        ("texts", args.text),
                        ("looked", args.looked),
                        ("again", args.again or None),
                        ("problem", args.problem),
                    ):
                        if value is not None:
                            params[key] = value
            if args.command == "screen-proof":
                action = args.action
                allowed = {
                    "begin": {"--original", "--exe"},
                    "look": {"--copy", "--point", "--until"},
                    "status": {"--driver", "--saves", "--why"},
                    "save": {"--copy"},
                    "notes": {"--save"},
                    "end": set(),
                }[action]
                stray = [
                    name
                    for name, value in (
                        ("--original", args.original),
                        ("--exe", args.exe),
                        ("--copy", args.copy),
                        ("--point", args.point),
                        ("--until", args.until),
                        ("--driver", args.driver),
                        ("--saves", args.saves),
                        ("--why", args.why),
                        ("--save", args.draft),
                    )
                    if value not in (None, False) and name not in allowed
                ]
                if stray:
                    parser.error(
                        f"{' and '.join(stray)} "
                        + ("does" if len(stray) == 1 else "do")
                        + f" not go with {action}"
                    )
                if action == "look" and not args.point:
                    parser.error("look needs --point")
                if action == "save" and not args.names:
                    parser.error("save needs the copy's files to keep")
                if action == "notes" and len(args.names) != 1:
                    parser.error("notes needs the engine's name")
                if action not in {"save", "notes"} and args.names:
                    parser.error(f"{action} takes no names")
                if (args.driver == "skipped" or args.saves) and not args.why:
                    parser.error(
                        '--driver skipped and --saves need --why "<one sentence>"'
                    )
                if args.why and not (args.driver or args.saves):
                    parser.error("--why goes with --driver or --saves")
                params["step"] = action
                for key, value in (
                    ("original", args.original or None),
                    ("executable", args.exe),
                    ("copy", args.copy),
                    ("point", args.point),
                    ("until", args.until),
                    ("driver", args.driver),
                    ("saves", args.saves),
                    ("why", args.why),
                ):
                    if value is not None:
                        params[key] = value
                if action == "save":
                    params["files"] = args.names
                if action == "notes":
                    params["engine"] = args.names[0]
                    if args.draft is not None:
                        params["text"] = args.draft.read_text(encoding="utf-8-sig")
            if args.command == "hook-probes" and args.keep and not args.check:
                parser.error("--keep goes with --check")
            if args.command == "hook-probes" and args.check:
                params["check"] = True
                if args.keep:
                    params["keep"] = args.keep
            if args.command == "qa" and args.answers and not args.check:
                parser.error("--answers goes with --check")
            if args.command == "qa" and args.check:
                method = "translation_qa_check"
                if args.since or args.everything or args.wait:
                    parser.error(
                        "--since, --everything and --wait don't go with --check"
                    )
                if args.answers:
                    params["answers"] = json.loads(
                        args.answers.read_text(encoding="utf-8-sig")
                    )
            elif args.command == "qa":
                params["step"] = (
                    "undo"
                    if args.undo
                    else "reapply"
                    if args.apply_again
                    else "choose"
                    if args.choose
                    else args.qa_step or "status"
                )
                if args.undo or args.apply_again:
                    params["findings"] = args.undo or args.apply_again
                if args.choose:
                    params.update(question=args.choose[0], choice=args.choose[1])
                if (args.since or args.everything) and params["step"] != "prepare":
                    parser.error("--since and --everything go with --prepare")
                if args.since:
                    params["since"] = args.since
                if args.everything:
                    params["everything"] = True
                if params["step"] == "apply" and args.wait > 0:
                    awaiting_answers(args.workspace, params, args.wait)
            if args.command == "playtest":
                params["step"] = (
                    "run"
                    if args.run
                    else "fix"
                    if args.fix
                    else "checkpoint"
                    if args.checkpoint
                    else "report"
                    if args.report
                    else "layout"
                    if args.layout
                    else "status"
                )
                if args.layout:
                    params["widths"] = json.loads(
                        args.layout.read_text(encoding="utf-8-sig")
                    )
                if args.stops:
                    params["stops"] = json.loads(
                        args.stops.read_text(encoding="utf-8-sig")
                    )
            if args.command == "plugins":
                method = (
                    "plugins_continue"
                    if args.continue_request
                    else "plugins_capture"
                    if args.capture
                    else "plugins_task"
                    if args.task
                    else "plugins_apply"
                    if args.apply
                    else "plugins_state"
                )
                if args.continue_request:
                    params["request_id"] = args.continue_request
                if args.capture:
                    params["start"] = True
            # A run's ID; the playtest's --run is a flag instead.
            if isinstance(getattr(args, "run", None), str):
                params["run_id"] = args.run
            if args.command in {"compile", "organize", "progress", "accept"}:
                params["input_path"] = args.input
            if args.command == "feedback" and args.input is not None:
                params["input_path"] = args.input
            if args.command == "organize":
                params["complete"] = args.complete
                if args.resend_cold:
                    params["resend_cold"] = True
                if args.hand_out:
                    params["hand_out"] = args.hand_out
            if args.command in {"brief", "release"} and (args.run is None) == (
                args.phase is None
            ):
                parser.error(f"{args.command} needs --run or --phase")
            if args.command == "release":
                method = "translation_release_request"
                if args.phase:
                    if args.batch is not None:
                        parser.error("--batch goes with --run")
                    method = "translation_phase_release"
                    params["phase"] = args.phase
                elif args.batch is None:
                    parser.error("release --run needs --batch")
            if args.command == "brief":
                if args.phase:
                    method = "translation_phase_brief"
                    params["phase"] = args.phase
                    if args.helper is not None:
                        parser.error("--helper goes with --run")
                elif args.worker is None and args.alone is None:
                    parser.error("brief needs --worker NAME")
                if args.helper is not None and args.worker is None:
                    parser.error("--helper goes with --worker")
                for key in ("worker", "helper", "alone"):
                    if getattr(args, key) is not None:
                        params[key] = getattr(args, key)
            if args.command == "orchestrate" and args.answer is not None:
                params["answer"] = args.answer
            if args.command == "lines":
                method = "lines_task"
                if args.reason is not None and not args.decline:
                    parser.error("--reason goes with --decline")
                if args.worker is not None:
                    params["worker"] = args.worker
                if args.decline:
                    if args.reason is None:
                        parser.error("--decline needs --reason")
                    params.update(
                        action="decline", lines=args.decline, reason=args.reason
                    )
                else:
                    params["action"] = "next"
            if args.command == "task":
                method = "guided_task"
                for end in ("blocked", "stopped"):
                    if getattr(args, end) is not None and not args.finish:
                        parser.error(f"--{end} goes with --finish")
                if (args.release or args.answer is not None) and (
                    args.worker is not None or args.alone is not None
                ):
                    parser.error("--release and --answer are the orchestrator's own")
                if args.finish and args.alone is not None:
                    parser.error(
                        "finish a task you do alone with --finish and no --alone"
                    )
                params["kind"] = args.kind
                for key in ("worker", "alone", "blocked", "stopped", "answer"):
                    if getattr(args, key) is not None:
                        params[key] = getattr(args, key)
                for key in ("finish", "release"):
                    if getattr(args, key):
                        params[key] = True
            if args.command == "finish":
                method = "translation_phase_finish"
                params["phase"] = args.phase
                for key in ("worker", "blocked", "stopped"):
                    if getattr(args, key) is not None:
                        params[key] = getattr(args, key)
            if args.command == "next":
                params["worker"] = args.worker
            if args.command in {"accept", "decline"} and args.worker is not None:
                params["worker"] = args.worker
            if args.command == "accept" and args.then_next:
                if args.worker is None:
                    parser.error("--next goes with --worker")
                params["then_next"] = True
            if args.command in {
                "accept",
                "decline",
                "review",
                "resolve-uncertain",
                "release",
            } and not getattr(args, "phase", None):
                params["batch_id"] = args.batch
            if args.command == "decline":
                params["reason"] = args.reason
            if args.command in {"review", "resolve-uncertain"}:
                params["request_sha256"] = args.request_sha256
            if args.command == "resolve-uncertain":
                params["retry_reviewed"] = args.retry_reviewed
            if args.command == "request":
                if args.index is None:
                    params["request_sha256"] = args.request_sha256
                else:
                    params["index"] = args.index
            if args.command == "stop":
                params["cancel_provider"] = args.cancel_provider
            if args.command == "attach-batch":
                params.update(index=args.index, provider_job_id=args.provider_job)
            if args.command == "identify":
                params.update(engine=args.engine, evidence_file=args.evidence)
            if args.command == "event-text":
                method = "guided_event_text_request"
                params["apply"] = args.apply
            if args.command == "context":
                method = "guided_context_status"
            if args.command == "speakers":
                params["scan"] = args.scan
                if args.fix_headers:
                    params["fix_headers"] = True
            if args.command == "legacy":
                params.update(action=args.action, token=args.token, approved=False)
            if args.command == "census":
                method = "translation_operation"
                params.update(
                    action="census",
                    arguments={"decoded": args.decoded} if args.decoded else {},
                )
            if args.command == "operation":
                params.update(
                    action=args.action,
                    arguments=json.loads(
                        args.arguments_file.read_text(encoding="utf-8-sig")
                        if args.arguments_file
                        else args.arguments
                    ),
                )
            if args.command == "lines" and args.save is not None:
                translations = json.loads(args.save.read_text(encoding="utf-8-sig"))
                if not isinstance(translations, dict):
                    raise ValueError(
                        "Save a JSON object mapping each line ID to its translation."
                    )
                result = lines_saved(args.workspace, params, translations)
            else:
                result = call(args.workspace, method, params)
            if args.command == "lines" and args.save is None and not args.decline:
                while result.get("saving"):
                    time.sleep(1)
                    result = call(args.workspace, method, params)
            if args.command in {"compile", "organize"}:
                result = prepared(args.workspace, args.project, result)
            if args.command == "launch-check":
                if "operation" in result:
                    result = launched(args.workspace, args.project, result["operation"])
                elif "record" in result:
                    result = result["record"]
                elif args.looked is not None:
                    result = result["looked"]
            if args.command == "screen-proof":
                result = (
                    launched(args.workspace, args.project, result["operation"])
                    if "operation" in result
                    else result["answer"]
                )
            if args.command == "run" and args.wait > 0:
                result = wait(args.workspace, params, result, args.wait)
            if args.command == "qa" and not args.check:
                result = settle_qa(args.workspace, params, result)
            if args.command == "playtest" and args.wait > 0:
                result = wait_playtest(args.workspace, params, result, args.wait)
            if args.command == "plugins" and args.capture and args.wait > 0:
                result = wait_capture(args.workspace, params, result, args.wait)
            if args.command == "movies":
                result = settle_movies(args.workspace, params, result)
            if getattr(args, "image_step", None) == "scan":
                while result["scan"] == "running":
                    time.sleep(2)
                    result = call(
                        args.workspace,
                        method,
                        {"project_id": args.project, "step": "status"},
                    )
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        if getattr(args, "output", None):
            args.output.write_text(rendered + "\n", encoding="utf-8")
        else:
            print(rendered)
        return 0
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
