#!/usr/bin/env python3
"""Prepare and coordinate local AI-helper RPG Maker translation QA."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Standalone helpers use the same bundled runtime and shared resources as the app.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from dazedtl.compatibility.runtime import activate
activate()

from util import rpgmaker_qa  # noqa: E402
from util.rpgmaker_qa_manifest import FOCUSES  # noqa: E402


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare")
    prepare.add_argument("--game-root", required=True, type=Path)
    prepare.add_argument("--data", required=True, type=Path)
    prepare.add_argument("--focus", required=True, choices=sorted(FOCUSES))
    prepare.add_argument("--output-root", required=True, type=Path)
    prepare.add_argument(
        "--no-interface",
        action="store_true",
        help="Skip capturing the game's interface screens.",
    )
    prepare.add_argument(
        "--since",
        help="A version this game was updated to, or a Git revision, whose earlier "
        "text was checked before; QA reviews only text changed since.",
    )
    prepare.add_argument(
        "--everything", action="store_true", help="Review every line, ignoring earlier reviews."
    )

    skip_declined = "Report declined bundles no other helper took as not reviewed."
    for name in ("status", "advance", "finalize"):
        command = sub.add_parser(name)
        command.add_argument("--task", required=True, type=Path)
        if name in {"advance", "finalize"}:
            command.add_argument("--skip-declined", action="store_true", help=skip_declined)
    rebuild = sub.add_parser("rebuild-deep")
    rebuild.add_argument("--task", required=True, type=Path)
    rebuild.add_argument("--output-root", type=Path)
    decide = sub.add_parser(
        "decide", help="Record a choice every reviewer follows, such as narration tense."
    )
    decide.add_argument("--task", required=True, type=Path)
    decide.add_argument("--worker", required=True)
    decide.add_argument("--key", default="")
    decide.add_argument("--choice", default="")
    decide.add_argument("--source", default="")
    decide.add_argument("--translation", default="")
    decide.add_argument(
        "--file",
        type=Path,
        help='The decision as a JSON file, {"key", "choice", "source", "translation"}, '
        "instead of the other options, for text with quotes.",
    )
    decisions = sub.add_parser("decisions", help="Print the recorded decisions.")
    decisions.add_argument("--task", required=True, type=Path)
    observe = sub.add_parser(
        "observe", help="Send a line to deep review with a concrete reason."
    )
    observe.add_argument("--task", required=True, type=Path)
    observe.add_argument("--worker", required=True)
    observe.add_argument("--identity", required=True)
    observe.add_argument("--category", required=True, action="append")
    observe.add_argument("--note", required=True)
    next_cmd = sub.add_parser("next", help="Claim a bundle and print it for review.")
    next_cmd.add_argument("--task", required=True, type=Path)
    next_cmd.add_argument("--worker", required=True)
    next_cmd.add_argument(
        "--bundle", help="Claim this waiting bundle, such as one another helper declined."
    )
    helper = "The AI helper this worker runs on, when it is not the coordinator's."
    next_cmd.add_argument("--helper", help=helper)
    next_cmd.add_argument(
        "--skip-declined",
        action="store_true",
        help=skip_declined + " Applies when a stage is otherwise reviewed.",
    )
    show = sub.add_parser("show", help="Print a bundle compactly for review.")
    show.add_argument("--task", required=True, type=Path)
    show.add_argument("--bundle", required=True)
    brief = sub.add_parser(
        "brief", help="Print one reviewer role's fixed brief, or a worker's for every role."
    )
    brief.add_argument("--task", required=True, type=Path)
    brief.add_argument("--role", required=True, choices=rpgmaker_qa.QA_ROLES)
    brief.add_argument("--worker", default="", help="The worker whose run this starts.")
    context = sub.add_parser(
        "context", help="Print read-only game text around an identity or command list."
    )
    context.add_argument("--task", required=True, type=Path)
    context.add_argument("--at", required=True)
    context.add_argument("--radius", type=int, default=12)
    context.add_argument(
        "--worker", default="", help="Also show declined scenes your assigned bundle prints."
    )
    accept = sub.add_parser("accept", help="Submit a result.")
    accept.add_argument("--task", required=True, type=Path)
    accept.add_argument("--result", required=True, type=Path)
    accept.add_argument("--worker", default="", help="The worker that reviewed it.")
    accept.add_argument(
        "--next", action="store_true", help="Then claim and print the next bundle."
    )
    release = sub.add_parser("release")
    release.add_argument("--task", required=True, type=Path)
    release.add_argument("--bundle", required=True)
    decline = sub.add_parser(
        "decline", help="Decline items of a bundle no other worker holds."
    )
    decline.add_argument("--task", required=True, type=Path)
    decline.add_argument("--worker", required=True)
    decline.add_argument("--helper", help=helper)
    decline.add_argument("--bundle", required=True)
    decline.add_argument(
        "--item",
        action="append",
        required=True,
        help="An item, lint proposal, sweep candidate or motif variant ID.",
    )
    decline.add_argument(
        "--reason",
        action="append",
        required=True,
        help="One line without game text, one for each --item in order.",
    )

    args = parser.parse_args()
    try:
        with _reading(args):
            return run(parser, args)
    except (ValueError, OSError) as exc:
        # A refusal is for the reviewer to act on, not a traceback to read.
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _reading(args: argparse.Namespace):
    """Reads text in the language pair of the game the command works on, as
    the app reads it (dazedtl.languages), so a reviewer's work tells a
    Chinese translation's hanzi from Japanese left."""
    from contextlib import nullcontext

    from dazedtl.languages import reading_game
    from util.qa.storage import task_json

    try:
        game = (
            args.game_root
            if args.command == "prepare"
            else task_json(args.task)["game_root"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        # The command reports a task it can't read itself.
        return nullcontext()
    return reading_game(game)


def run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    # Work on a task QA replaced since goes to the task that replaced it; a
    # rebuild reads an older task on purpose.
    if args.command not in {"prepare", "rebuild-deep"}:
        rpgmaker_qa.require_current(args.task)
    if args.command == "prepare":
        task, state = rpgmaker_qa.prepare_task(
            args.game_root, args.data, args.focus, args.output_root,
            interface=not args.no_interface,
            progress=lambda message: print(message, file=sys.stderr, flush=True),
            since=args.since,
            earlier=not args.everything,
        )
        _print({"task": str(task), "status": state})
    elif args.command == "status":
        _print(rpgmaker_qa.status(args.task))
    elif args.command == "next":
        print(rpgmaker_qa.claim(
            args.task,
            args.worker,
            args.bundle,
            helper=args.helper,
            skip_declined=args.skip_declined,
        ), end="")
    elif args.command == "accept":
        print(rpgmaker_qa.accept_text(
            args.task, args.result, worker=args.worker, then_next=args.next
        ), end="")
    elif args.command == "release":
        _print(rpgmaker_qa.release_bundle(args.task, args.bundle))
    elif args.command == "decline":
        if len(args.item) != len(args.reason):
            parser.error("Give each --item its own --reason")
        _print(rpgmaker_qa.decline_items(
            args.task,
            args.worker,
            args.bundle,
            [
                {"id": item, "reason": reason}
                for item, reason in zip(args.item, args.reason)
            ],
            helper=args.helper,
        ))
    elif args.command == "advance":
        _print(rpgmaker_qa.advance(args.task, args.skip_declined))
    elif args.command == "show":
        print(rpgmaker_qa.render_bundle(args.task, args.bundle), end="")
    elif args.command == "brief":
        print(rpgmaker_qa.brief(args.task, args.role, args.worker))
    elif args.command == "context":
        print(rpgmaker_qa.context_view(args.task, args.at, args.radius, args.worker))
    elif args.command == "rebuild-deep":
        task, state = rpgmaker_qa.rebuild_deep_from_screen(
            args.task, args.output_root
        )
        _print({"task": str(task), "status": state})
    elif args.command == "decide":
        given = {
            "key": args.key,
            "choice": args.choice,
            "source": args.source,
            "translation": args.translation,
        }
        if args.file and any(given.values()):
            parser.error("--file holds the whole decision; give no other decision option")
        if not args.file and not (args.key and args.choice):
            parser.error("decide needs --key and --choice, or --file")
        decision = rpgmaker_qa.read_decision(args.file) if args.file else given
        _print(rpgmaker_qa.record_decision(args.task, worker=args.worker, **decision))
    elif args.command == "decisions":
        _print(rpgmaker_qa._decisions(Path(args.task).expanduser().resolve()))
    elif args.command == "observe":
        _print(rpgmaker_qa.record_observation(
            args.task, args.worker, args.identity, args.category, args.note
        ))
    elif args.command == "finalize":
        _print(rpgmaker_qa.finalize(args.task, args.skip_declined))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
