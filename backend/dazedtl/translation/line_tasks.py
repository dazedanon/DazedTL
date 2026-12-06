"""Lines the user hands to their coding assistant from the Lines page, in
every method, and the one assistant task that carries them.

The user hands a line from its editor, or every line the list shows as not
translated, and each hand-over copies the task `lines` of the assistant
task registry (assistant_tasks): the orchestrator's few lines, whose worker
asks the project helper's `lines` for the next lines to translate. Lines
handed while others wait join them, so one paste covers them all.

A line waits while its row reads as it did when it was handed (`_shown`):
once the assistant saves it, the user edits it or a run translates it, it
no longer does, and a task whose every line stopped waiting is done. A line
the assistant declines says so on its row while it reads the same. What a
line says on its row and what a file's header sums come from here
(`overlay`), before what any run left of it (left_reason).

The assistant reads the lines in the request an Assistant only run hands
its assistant, compiled by the same compiler (compilation) against a
private copy of the game's guidance, so it holds the base rules, Game
context, Style & quirks, skills, the glossary entries the lines use, their
speakers and kinds and the lines before each stretch of them, with the
English those have now (accepted results and hand edits) where a Live run
sends it. Assistant-led and Manual lines are their method's units; a Guided
line's texts become units of its file's page or scene, so the lines before
it are those a Guided run sends with a later part of its page.

Each translation is saved as the user's own edit through Lines' save
(exchange `edit_lines`), checked as that save checks it with the name codes
the request showed as names put back, so every later run and Text QA keep
it: a Guided file's lines go into the game as one checkpoint, as do an
Assistant-led game's lines DazedTL can write itself; the others wait for
the assistant's injection, and a Manual game's are saved for its export.

The record is kept in the workspace beside the task's text, by project,
and names its method's lines (exchange): a line set of another method, as
after Change method, finds none of them.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from util import workers

from dazedtl import system

from . import claims, left_reason
from .files import RECORD_LIMIT, read_json
from .helper_command import helper_command, task_opening

KIND = "lines"
# A row's note while its translation waits for the assistant, and once the
# assistant declined to translate it again.
WAITING_NOTE = "Waiting for your assistant"
DECLINED_NOTE = "Your assistant declined it"
# The most lines one reply of the helper's `lines` hands out: they share
# its guidance, and one save of them is one checkpoint.
BATCH = 60
# What every request of a reply shares, printed once, as an Assistant only
# run's brief prints it (claims), and digests that only bind a request.
GUIDANCE = (
    "schema",
    "system",
    "request_instructions",
    "reference_translations",
    "target_language",
    "qa_notes",
)
_UNPRINTED = {"context_sha256", "request_sha256", "actor_names"}
# A line before a stretch that holds no translation yet, in the English
# quoted beside the lines before it.
NOT_YET = "(not translated yet)"


def _folder(workspace, project_id):
    return Path(workspace) / "assistant-tasks" / project_id


def record_path(workspace, project_id):
    """The record of the project's handed lines, which the task's copy
    names as the result it expects (assistant_tasks `expects`), so each
    save shows in the observed state."""
    return _folder(workspace, project_id) / "lines.json"


def done_path(workspace, project_id):
    """Written once no handed line waits, which the task's copy names as
    the result it saves last (assistant_tasks `finish`)."""
    return _folder(workspace, project_id) / "lines.done"


def method_of(lines):
    """The method whose line set *lines* is (exchange): "guided", or a
    unit line set's own."""
    return getattr(lines, "method", "guided")


def read(workspace, project_id, method):
    """The record of the project's handed lines in *method*: {"task": the
    current task's start, "lines": [entry]}, each entry a line's `file`,
    `id`, how its row read when handed (`shown`), the `task` it joined and,
    once declined, the assistant's one-line `declined`, and while a save of
    them writes the game, its tool operation (`saving`). A record of another
    method, or none, has no lines."""
    path = record_path(workspace, project_id)
    empty = {"task": "", "lines": []}
    try:
        value = read_json(path, limit=RECORD_LIMIT) if path.is_file() else None
    except OSError, ValueError:
        return empty
    if (
        not isinstance(value, dict)
        or value.get("version") != 1
        or value.get("method") != method
        or not isinstance(value.get("lines"), list)
    ):
        return empty
    lines = [
        entry
        for entry in value["lines"]
        if isinstance(entry, dict)
        and isinstance(entry.get("file"), str)
        and isinstance(entry.get("id"), str)
        and isinstance(entry.get("shown"), list)
    ]
    saving = value.get("saving")
    return {
        "task": str(value.get("task") or ""),
        "lines": lines,
        **({"saving": saving} if isinstance(saving, dict) else {}),
    }


def write(workspace, project_id, method, record):
    system.write_json(
        record_path(workspace, project_id),
        {
            "version": 1,
            "method": method,
            "task": record["task"],
            "lines": record["lines"],
            **({"saving": record["saving"]} if record.get("saving") else {}),
        },
    )


def finished(workspace, project_id):
    """Says the task is done: no handed line waits."""
    system.write_text(done_path(workspace, project_id), workers.now() + "\n")


def _shown(row):
    """How a row reads: its translation and its name box's, as Lines shows
    them."""
    return [row.get("translation"), (row.get("name") or {}).get("translation")]


def standing(entry, row):
    """Where the handed line *entry* stands against its row as read now
    (None for a line gone from its file): "waiting", "declined", or "done"
    once its row reads otherwise than when it was handed or its assistant
    saved it back unchanged (`kept`)."""
    if entry.get("kept") or row is None or _shown(row) != entry["shown"]:
        return "done"
    return "declined" if entry.get("declined") else "waiting"


def cause(row, reason):
    """Why the line a row of Lines shows can't go to the assistant, given
    why it is not translated (left_reason): "code" for game code that Other
    event text translates, "locked" for a line Lines can't edit, "provider"
    while a run holds it at the provider; None for one that can."""
    from . import hand_edits

    if row.get("family"):
        return "code"
    if hand_edits.locked(row):
        return "locked"
    if left_reason.at_provider(reason):
        return "provider"
    return None


def handable(row, reason):
    """Whether the line a row of Lines shows, as `overlay` gives it, can be
    handed to the assistant: it doesn't wait for it already, and nothing
    keeps it out (`cause`)."""
    return not row.get("waiting") and cause(row, reason) is None


def entry(row, task):
    """A record entry for the row *row* handed in the task *task*."""
    return {"file": row["file"], "id": row["id"], "shown": _shown(row), "task": task}


def overlay(workspace, project_id, method, name, rows, reasons):
    """The rows of the file *name* and why each is not translated
    (left_reason, None for a translated one) with what the handed lines
    say: a waiting line is marked `waiting`, one that is not translated
    says it waits for the assistant, a declined one that it was declined,
    and a translated one says either beside its translation (`note`)."""
    record = read(workspace, project_id, method)
    mine = {entry["id"]: entry for entry in record["lines"] if entry["file"] == name}
    if not mine:
        return rows, reasons
    rows, reasons = list(rows), list(reasons)
    for index, row in enumerate(rows):
        found = mine.get(row["id"])
        if found is None:
            continue
        state = standing(found, row)
        if state == "done":
            continue
        if state == "waiting":
            rows[index] = {**row, "waiting": True}
        if reasons[index] is None and row.get("translation") is not None:
            note = WAITING_NOTE if state == "waiting" else DECLINED_NOTE
            rows[index] = {
                **rows[index],
                "note": " · ".join(filter(None, [row.get("note"), note])),
            }
        else:
            reasons[index] = (
                left_reason.Reason(left_reason.HANDED)
                if state == "waiting"
                else left_reason.Reason(left_reason.PASSED, found["declined"])
            )
    return rows, reasons


def _row_states(lines, record):
    """Each entry of *record* with its row's standing, read once per file:
    [(entry, standing)] in the record's order; a file Lines no longer lists
    leaves its lines done."""
    rows: dict[str, dict] = {}
    found = []
    for item in record["lines"]:
        name = item["file"]
        if name not in rows:
            try:
                rows[name] = {row["id"]: row for row in lines.rows(name)}
            except ValueError:
                rows[name] = {}
        row = rows[name].get(item["id"])
        state = standing(item, row)
        found.append((item, state))
    return found


def current(workspace, project_id, lines):
    """What the panel on Lines says of the task while a handed line waits:
    {"lines": the task's lines, "saved": how many of them are in, "files":
    their files in Lines' order}; None once none waits, which also says the
    task is done (`finished`) for its copy."""
    method = method_of(lines)
    record = read(workspace, project_id, method)
    mine = [
        (item, state)
        for item, state in _row_states(lines, record)
        if item["task"] == record["task"]
    ]
    if not any(state == "waiting" for _item, state in mine):
        if mine and not _ended(workspace, project_id):
            finished(workspace, project_id)
        return None
    named = {item["file"] for item, _state in mine}
    return {
        "lines": len(mine),
        "saved": sum(state == "done" for _item, state in mine),
        "files": [name for name in lines.names() if name in named],
    }


def _ended(workspace, project_id):
    """Whether the task was said done after its record last changed."""
    try:
        return (
            done_path(workspace, project_id).stat().st_mtime
            >= record_path(workspace, project_id).stat().st_mtime
        )
    except OSError:
        return False


def _guided_units(lines, name):
    """A Guided file's texts as the request compiler's units, in play
    order: each line's texts in its page or scene, a name box not
    translated yet as interface text and a message as the dialogue of the
    speaker its name box or nameplate names, as the game holds it, or
    narration without one;
    with each text's English now, and each line's texts by line ID, each
    with whether it is the line's name box or nameplate."""
    from .guided_lines import grouped

    units, _boxes = lines.editing(name)
    found, english, parts = [], {}, {}
    for members in grouped(units):
        texts = [unit for unit in members if not unit["names"]] or members
        scene, role = members[0]["where"]
        spoken = members[0]["line"] in ("message", "scroll")
        named = " ".join(unit["source"] for unit in members if unit not in texts)
        speaker = " ".join((named or str(role or "")).split()) or None
        place = " ".join(str(scene or "").split()) or name
        parts[texts[0]["id"]] = [(unit["id"], unit not in texts) for unit in members]
        for unit in members:
            english[unit["id"]] = unit["translation"]
            if unit not in texts and unit["translation"] is not None:
                # Its text's speaker already names it.
                continue
            kind = (
                "ui"
                if unit not in texts or not spoken
                else "dialogue"
                if speaker
                else "narration"
            )
            found.append(
                {
                    "id": unit["id"],
                    "group": f"{name}#{place}",
                    "scene": place,
                    "source": unit["source"],
                    "kind": kind,
                    "speaker": speaker if kind == "dialogue" else None,
                    "field": None,
                    "constraints": {},
                }
            )
    return found, english, parts


def _unit_units(lines, name):
    """An Assistant-led or Manual group's units, their English now, and
    each line's one text."""
    units = lines.groups.groups[name]
    english = lines.groups.of(name)
    return (
        list(units),
        {unit["id"]: english.get(unit["id"]) for unit in units},
        {unit["id"]: [(unit["id"], False)] for unit in units},
    )


def _laid_out(units, english, chosen, input_path):
    """The source plan of the *chosen* units, one request for each stretch
    of them that follows another in a scene, so each quotes the lines just
    before it (organize `layout`), and the units each request quotes."""
    from util.request_packing import SHARED_LINES

    from . import organize

    stretches: list[list[dict]] = []
    last = None
    for unit in units:
        if unit["id"] not in chosen:
            last = None
            continue
        if last is not None and (last["group"], last["scene"]) == (
            unit["group"],
            unit["scene"],
        ):
            stretches[-1].append(unit)
        else:
            stretches.append([unit])
        last = unit
    batches, preceding = [], {}
    for stretch in stretches:
        held = {unit["id"] for unit in stretch}
        group = [unit for unit in units if unit["group"] == stretch[0]["group"]]
        value, quoted = organize.layout(
            group,
            input_path,
            True,
            organize.AGENT_LINES,
            organize.AGENT_CHARACTERS,
            SHARED_LINES,
            {
                unit["id"]: english.get(unit["id"])
                for unit in group
                if unit["id"] not in held
            },
            True,
        )
        batches += value["batches"]
        preceding.update(quoted)
    return {
        "version": 2,
        "complete": True,
        "inputs": [input_path],
        "batches": batches,
    }, preceding


class LineTasks:
    """The lines handed to a project's assistant from Lines: the user's
    hand-over, copy and cancel, and the assistant's helper `lines`, over
    the projects' line sets (*exchange*) and the assistant task registry
    (*tasks*)."""

    def __init__(self, exchange, tasks):
        self.exchange, self.tasks = exchange, tasks
        self.workspace = exchange.translation.workspace
        self.lock = threading.RLock()

    def _lines(self, project_id):
        found = self.exchange._found(project_id)
        if isinstance(found[-1], str):
            raise ValueError("This game has no lines yet.")
        return found

    # The user's side.

    def hand(self, project_id, lines):
        """Hands the *lines*, each a Lines `file` and `line`, to the
        assistant and copies the task: {"text": what the copy hands out,
        "handed": how many joined, "left": why the others didn't, ""}.
        Lines a run holds at the provider, game code and lines Lines can't
        edit stay out (`cause`); none handed refuses with why."""
        with self.lock:
            chosen = lines
            _record, root, _pair, lines = self._lines(project_id)
            method = method_of(lines)
            record = read(self.workspace, project_id, method)
            states = _row_states(lines, record)
            if not any(
                state == "waiting" and item["task"] == record["task"]
                for item, state in states
            ):
                # A new task: what the last one left done goes.
                record = {
                    "task": workers.now(),
                    "lines": [item for item, state in states if state == "declined"],
                }
            wanted: dict[str, list[str]] = {}
            for item in chosen:
                if not isinstance(item, dict) or not all(
                    isinstance(item.get(key), str) for key in ("file", "line")
                ):
                    raise ValueError("Choose lines on Lines.")
                wanted.setdefault(item["file"], []).append(item["line"])
            handed, why = [], {}
            for name, identities in wanted.items():
                try:
                    rows = lines.rows(name)
                except ValueError:
                    why.setdefault("gone", 0)
                    why["gone"] += len(identities)
                    continue
                reasons = dict(
                    zip((row["id"] for row in rows), lines.reasons(name), strict=True)
                )
                by_id = {row["id"]: row for row in rows}
                for identity in dict.fromkeys(identities):
                    row = by_id.get(identity)
                    kept = "gone" if row is None else cause(row, reasons.get(identity))
                    if kept:
                        why[kept] = why.get(kept, 0) + 1
                        continue
                    handed.append(entry(row, record["task"]))
            if not handed:
                raise ValueError(
                    "None of these lines can go to your assistant: " + _left(why)
                )
            keys = {(item["file"], item["id"]) for item in handed}
            record["lines"] = [
                item
                for item in record["lines"]
                if (item["file"], item["id"]) not in keys
            ] + handed
            write(self.workspace, project_id, method, record)
            text = self._copy(project_id, root)
        return {
            "text": text,
            "handed": len(handed),
            "left": _left(why) if why else "",
        }

    def copy(self, project_id):
        """The task copied again while its lines wait: {"text"}."""
        with self.lock:
            _record, root, _pair, lines = self._lines(project_id)
            if current(self.workspace, project_id, lines) is None:
                raise ValueError("No line waits for your assistant.")
            return {"text": self._copy(project_id, root)}

    def cancel(self, project_id):
        """Takes back the handed lines not saved yet; the task is done."""
        with self.lock:
            _record, _root, _pair, lines = self._lines(project_id)
            method = method_of(lines)
            record = read(self.workspace, project_id, method)
            record["lines"] = [
                item for item, state in _row_states(lines, record) if state != "waiting"
            ]
            write(self.workspace, project_id, method, record)
            finished(self.workspace, project_id)
        return {"cancelled": True}

    def _copy(self, project_id, root):
        """Records the user's copy of the task (assistant_tasks): its text
        is the worker's brief, and the copy hands out the orchestrator's
        lines."""
        command = helper_command(self.workspace, project_id)
        return self.tasks.copied(
            project_id,
            {
                "kind": KIND,
                "requestId": "",
                "expects": [record_path(self.workspace, project_id)],
                "finish": done_path(self.workspace, project_id),
            },
            task_opening(root, read_only=True) + _brief(command),
            by_user=True,
        )

    # The assistant's side.

    def ask(
        self,
        project_id,
        action,
        worker=None,
        translations=None,
        lines=None,
        reason=None,
    ):
        """The helper's `lines`: with "next", the next lines for the
        assistant with their requests; "save" saves *translations*, by the
        ID of each text a request gave, as the user's edits; "decline" sets
        the *lines* it won't translate aside with its one-line *reason*.
        A worker a newer copy of the task released is told to stop."""
        if worker is not None:
            claims.one_line(worker, "Give your worker name")
            if self.tasks.released(project_id, KIND, worker):
                raise ValueError(
                    "You were released: the user copied this task again, and the"
                    " session it went to translates these lines. Stop now and end"
                    " with one line saying the user copied the task again."
                )
        with self.lock:
            if action == "next":
                return self._next(project_id, worker)
            if action == "save":
                return self._save(project_id, worker, translations)
            if action == "decline":
                return self._decline(project_id, worker, lines, reason)
        raise ValueError("Ask for the next lines, save or decline.")

    def _command(self, project_id, worker):
        command = helper_command(self.workspace, project_id)
        return command, (f" --worker {worker}" if worker else "")

    def _next(self, project_id, worker):
        command, named = self._command(project_id, worker)
        _record, root, _pair, lines = self._lines(project_id)
        method = method_of(lines)
        record = read(self.workspace, project_id, method)
        said = self._saving(record)
        if said == "saving":
            return {
                "saving": True,
                "next": f"DazedTL is still saving your last lines: run `{command}"
                f" lines{named}` again in a few seconds.",
            }
        if said:
            write(self.workspace, project_id, method, record)
        waiting = [
            item for item, state in _row_states(lines, record) if state == "waiting"
        ]
        if not waiting:
            finished(self.workspace, project_id)
            return {
                **({"last_save": said} if said else {}),
                "left": 0,
                "next": "No line waits for you: every line handed over is saved,"
                " declined or taken back. Run"
                f" `{command} task --kind {KIND}{named} --finish` as your last command,"
                " then end with your report: how many lines you saved and declined"
                " and anything the user should check, quoting no game text."
                + _unwritten(lines),
            }
        name = waiting[0]["file"]
        mine = [item for item in waiting if item["file"] == name][:BATCH]
        requests, asked = self._requests(project_id, root, lines, name, mine)
        # What a save of these texts needs: the line each is a text of and
        # the codes its request showed as names.
        for item in mine:
            item["asked"] = asked[item["id"]]
        write(self.workspace, project_id, method, record)
        receipt = (
            _folder(self.workspace, project_id)
            / "receipts"
            / f"{worker or 'alone'}.json"
        )
        receipt.parent.mkdir(parents=True, exist_ok=True)
        return {
            **({"last_save": said} if said else {}),
            "file": name,
            "lines": len(mine),
            "left": len(waiting) - len(mine),
            "guidance": {
                key: requests[0][0]["context"][key]
                for key in GUIDANCE
                if key in requests[0][0]["context"]
            },
            "requests": [_printed(request, quoted) for request, quoted in requests],
            "next": f"Translate every line of every request above, keeping each"
            " ID, its codes and its layout, with the guidance and each request's"
            " context. Write one JSON object mapping each line ID to its"
            f" translation to {_shown_path(receipt)} and run `{command}"
            f" lines{named} --save {_shown_path(receipt)}`, which saves them into"
            " the game as the user's own edits and prints the next lines. For a"
            f" line you won't translate, run `{command} lines{named} --decline <ID>"
            ' --reason "<one line without game text>"` instead.',
        }

    def _saving(self, record):
        """Where the last save's tool operation stands: "saving" while it
        runs, else what came of it, once, which leaves the record; "" for
        none."""
        saving = record.get("saving")
        if not saving:
            return ""
        operations = self.exchange.guided.backend.operations
        job = operations.jobs.get(saving["operation"])
        if job is not None and job["status"] == "running":
            return "saving"
        record.pop("saving", None)
        count = len(saving["lines"])
        lines = f"{count} {'line' if count == 1 else 'lines'}"
        if job is None or job["status"] != "complete":
            return (
                f"Saving {lines} of {saving['file']} failed:"
                f" {(job or {}).get('message') or 'DazedTL closed during the save.'}"
                " They still wait: translate them again when they come back, or"
                " stop and report this if it happens again."
            )
        return f"Saved {lines} of {saving['file']}."

    def _requests(self, project_id, root, lines, name, mine):
        """The requests for the waiting lines *mine* of the file *name*,
        each with the units it quotes before it, and for each line the
        texts it asks for, by line ID, each with the name codes its request
        showed as names."""
        from .requests import shown_sources

        if method_of(lines) == "guided":
            units, english, parts = _guided_units(lines, name)
        else:
            units, english, parts = _unit_units(lines, name)
        asked: dict[str, dict[str, Any]] = {}
        chosen = set()
        for item in mine:
            # A name box already translated stays as it is.
            wanted = [
                identity
                for identity, named in parts.get(item["id"], [])
                if not named or english.get(identity) is None
            ]
            asked[item["id"]] = {identity: {} for identity in wanted}
            chosen.update(wanted)
        raw, preceding = _laid_out(units, english, chosen, name)
        compiled = self._compiled(project_id, root, raw)
        owner = {identity: line for line, texts in asked.items() for identity in texts}
        requests = []
        for request in compiled:
            shown = request.get("context", {}).get("actor_names", {})
            for identity, source in request["sources"].items():
                if identity in shown:
                    asked[owner[identity]][identity] = {
                        **shown[identity],
                        "source": source,
                    }
            quoted = [english.get(unit) for unit in preceding.get(request["id"], [])]
            requests.append(({**request, "shown": shown_sources(request)}, quoted))
        return requests, asked

    def _compiled(self, project_id, root, raw):
        """The requests of the source plan *raw*, compiled as an Assistant
        only run's against a private copy of the game's guidance."""
        from util.paths import runtime_data_profile

        from dazedtl.compatibility import compare_units
        from dazedtl.languages import reading_game

        from . import name_codes, skill_users
        from .compilation import batch_sources, compile_requests
        from .requests import plan_input

        translation = self.exchange.translation
        _record, project = translation.project(project_id)
        cfg, _batch = translation.api_configuration("agent", root)
        options = {**project.read()["options"], "mode": "agent"}
        engine, workspace = translation.engine, translation.workspace
        raw = plan_input(raw)
        sources = batch_sources(raw)
        parent = _folder(workspace, project_id)
        parent.mkdir(parents=True, exist_ok=True)
        with (
            runtime_data_profile(engine.profile),
            reading_game(str(root)),
            system.staging_folder(parent, "requests-") as scratch,
        ):
            game = compare_units.stage(root, scratch / "game", {})
            requests, _version = compile_requests(
                engine,
                game,
                options,
                raw,
                cfg["language"],
                skill_users.notes(workspace, project_id, str(root), cfg, sources),
                name_codes.variables(
                    engine, workspace, project_id, str(root), cfg, sources
                ),
                staged=True,
            )
        return requests

    def _save(self, project_id, worker, translations):
        command, named = self._command(project_id, worker)
        if not isinstance(translations, dict) or not all(
            isinstance(key, str) and isinstance(text, str)
            for key, text in translations.items()
        ):
            raise ValueError(
                "Save a JSON object mapping each line ID to its translation."
            )
        _record, _root, _pair, lines = self._lines(project_id)
        method = method_of(lines)
        record = read(self.workspace, project_id, method)
        if self._saving(record) == "saving":
            return {
                "saving": True,
                "later": sorted(translations),
                "next": f"DazedTL is still saving your last lines: run `{command}"
                f" lines{named}` until it says they are saved, then save these.",
            }
        states = {
            (item["file"], item["id"]): state
            for item, state in _row_states(lines, record)
        }
        owner = {
            identity: item
            for item in record["lines"]
            for identity in (item.get("asked") or {})
        }
        refused: dict[str, str] = {}
        by_file: dict[str, dict[str, dict[str, str]]] = {}
        for identity, text in translations.items():
            item = owner.get(identity)
            if item is None:
                refused[identity] = "No line waiting for you has this ID."
                continue
            if states.get((item["file"], item["id"])) != "waiting":
                refused[identity] = (
                    "This line no longer waits for you: it was saved, declined,"
                    " taken back or changed in DazedTL since."
                )
                continue
            by_file.setdefault(item["file"], {}).setdefault(item["id"], {})[
                identity
            ] = _restored(identity, text, item["asked"][identity])
        saved, later, operation = [], [], None
        for name, edits in by_file.items():
            if operation is not None:
                # One save writes the game once: the next file's lines wait
                # for it.
                later += [identity for texts in edits.values() for identity in texts]
                continue
            missing = {
                line: [
                    identity
                    for identity in _item(record, name, line)["asked"]
                    if identity not in texts
                ]
                for line, texts in edits.items()
            }
            for line, gaps in missing.items():
                if gaps:
                    for identity in edits.pop(line):
                        refused[identity] = (
                            "Give every text this line asks for in one save: "
                            + ", ".join(gaps)
                            + " too."
                        )
            if not edits:
                continue
            try:
                outcome = self.exchange.edit_lines(project_id, name, edits)
            except ValueError as failure:
                for texts in edits.values():
                    for identity in texts:
                        refused[identity] = str(failure)
                continue
            for line, why in outcome["refused"].items():
                for identity in edits[line]:
                    refused[identity] = _refusal(why, identity)
            for line in outcome["unchanged"]:
                _item(record, name, line)["kept"] = True
            saved += outcome["saved"] + outcome["unchanged"]
            if outcome["operation"]:
                operation = outcome["operation"]
                record["saving"] = {
                    "operation": outcome["operation"],
                    "file": name,
                    "lines": [
                        line
                        for line in edits
                        if line not in outcome["refused"]
                        and line not in outcome["unchanged"]
                        and line not in outcome["saved"]
                    ],
                }
        for item in record["lines"]:
            if item["id"] in saved:
                item["saved"] = workers.now()
        write(self.workspace, project_id, method, record)
        reply: dict[str, Any] = {
            "saved": len(saved),
            "saving": bool(operation),
            "refused": [
                {"id": identity, "problem": problem}
                for identity, problem in refused.items()
            ],
            "later": later,
        }
        reply["next"] = (
            f"Run `{command} lines{named}` for what came of this save and the next"
            " lines."
            + (
                " Fix each refused line as its problem says and save it again."
                if refused
                else ""
            )
            + (
                " Save the lines under `later` again once this save is done."
                if later
                else ""
            )
        )
        return reply

    def _decline(self, project_id, worker, chosen, reason):
        command, named = self._command(project_id, worker)
        reason = claims.one_line(reason, "Give your reason without game text")
        if not isinstance(chosen, list) or not chosen:
            raise ValueError("Name the lines you won't translate.")
        _record, _root, _pair, lines = self._lines(project_id)
        method = method_of(lines)
        record = read(self.workspace, project_id, method)
        states = {id(item): state for item, state in _row_states(lines, record)}
        owner = {
            identity: item
            for item in record["lines"]
            for identity in [item["id"], *(item.get("asked") or {})]
        }
        declined = []
        for identity in chosen:
            item = owner.get(identity)
            if item is None or states.get(id(item)) != "waiting":
                raise ValueError(f"{identity} doesn't wait for you.")
            item["declined"] = reason
            declined.append(item["id"])
        write(self.workspace, project_id, method, record)
        return {
            "declined": len(set(declined)),
            "next": f"Run `{command} lines{named}` for the next lines.",
        }


def _unwritten(lines):
    """What the end report says of an Assistant-led game's saved lines
    DazedTL can't write into the game itself (unit_edits `waiting`)."""
    from . import unit_edits

    if method_of(lines) != unit_edits.LEN:
        return ""
    late = len(unit_edits.waiting(lines))
    if not late:
        return ""
    some = f"{late} saved {'line waits' if late == 1 else 'lines wait'}"
    return (
        f" Say too that {some} for the game's assistant to write into the game:"
        " Copy prompt to resume, above the list on Lines, has it do so."
    )


def _item(record, name, line):
    return next(
        item for item in record["lines"] if item["file"] == name and item["id"] == line
    )


def _restored(identity, text, shown):
    """*text* with the name codes its request showed as names put back
    (requests `restored`), as accept puts them back: *shown* is what the
    request showed of the line's `source`, if anything."""
    from .requests import restored

    if not shown:
        return text
    sources = {identity: shown.get("source", "")}
    value = restored(
        {"sources": sources, "context": {"actor_names": {identity: shown}}},
        {identity: text},
    )
    return value[identity]


def _refusal(why, identity):
    """A save's refusal of a line, in words for the assistant."""
    problem = why["problem"]
    if why.get("missing") and (why.get("part") in (None, identity)):
        problem += " It must keep: " + " ".join(why["missing"]) + "."
    return problem


def _printed(request, quoted):
    """A request as the assistant reads it: its lines as the model reads
    them, each line's bounds, its own context and the English now of the
    lines it quotes before it, where any has one (prompt_pair
    `delivered_block`)."""
    from util.prompt_pair import delivered_block

    from .requests import shown_constraints, source_language, target_language

    context = request["context"]
    return {
        "id": request["id"],
        "sources": request["shown"],
        "constraints": shown_constraints(request),
        "context": {
            key: value
            for key, value in context.items()
            if key not in GUIDANCE and key not in _UNPRINTED
        },
        **(
            {
                "delivered": delivered_block(
                    [text if text else NOT_YET for text in quoted],
                    source_language(context),
                    target_language(context),
                )
            }
            if any(quoted)
            else {}
        ),
    }


def _shown_path(path):
    return system.shell_argument(str(path))


def _left(why):
    """Why lines stayed out of a hand-over, in words."""
    words = {
        "provider": "a run is still working on it",
        "code": "it is game code that Other event text translates",
        "locked": "Lines can't edit it yet",
        "gone": "it is no longer in its file",
    }
    said = []
    for cause, count in why.items():
        lines = f"{count} {'line' if count == 1 else 'lines'}"
        said.append(f"{lines}: {words[cause]}")
    return "; ".join(said) + "."


def _brief(command):
    """The worker's text of the task: what it does, and the helper's
    `lines` that hands it the lines."""
    return (
        "## Lines for your assistant\n\n"
        "The user handed you lines of this game from DazedTL's Lines page to"
        " translate. DazedTL gives them to you in the request it hands an"
        " assistant translating the game: the base rules, the game's context, Style"
        " & quirks and skills, the glossary entries the lines use, each line's"
        " speaker and kind, and the lines before them with the English they have"
        " now. Read all of it and translate each line as that request says.\n\n"
        f"Run `{command} lines --worker <your worker name>` for the first lines."
        " Each reply holds `guidance`, which its requests share, and `requests`,"
        " each with its lines by ID in `sources`, their `constraints` and its own"
        " `context`; `delivered` holds the English now of the lines quoted before"
        " them. Its `next` says how to save your translations: DazedTL checks each"
        " line as it checks the user's own edit, such as that it keeps every code"
        " its source has, saves it as the user's edit and puts it into the game,"
        " and the reply names any line it refused and why. Keep going with `next`"
        " until it says no line waits.\n\n"
        "Translate only the lines DazedTL hands you, and change nothing else in the"
        " game: DazedTL writes every line you save. Decline a line you won't"
        " translate instead of softening, shortening or leaving it out.\n"
    )
