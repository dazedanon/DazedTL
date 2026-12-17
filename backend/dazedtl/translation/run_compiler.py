"""Compiles a translation run in an operation worker.

Grouping a big game's units, then compiling, pricing and saving thousands of
requests takes tens of seconds. The app only checks drafts, ownership and the
settings the run freezes, and starts this worker, so the interface and the
project helper, which share its one dispatch, keep their answers meanwhile.
"""

import os
from pathlib import Path, PurePosixPath

from dazedtl import system
from dazedtl.compatibility.batch_window import CHUNK_POLICY as BATCH_CHUNKS
from dazedtl.compatibility.batch_window import RUN_POLICY as BATCH_WINDOW
from dazedtl.settings.execution import worker_secret
from dazedtl.settings.language_pair import run_source
from dazedtl.storage import write_json

from . import (
    census,
    claims,
    name_codes,
    organize,
    progress_report,
    skill_users,
    unit_results,
)
from .compilation import batch_sources, compile_requests
from .files import evidence, project_path, read_json, verify_evidence
from .jobs import RunStore, now
from .operations import (
    CENSUS_NAMES,
    census_path,
    census_stale,
    counted_census,
    lifecycle,
    names_census,
    require_run_baseline,
)
from .project import MANUAL, WORK, ProjectWorkspace, scope
from .requests import plan_input, quote
from .results import QUOTES, Results
from .runner import SHARED_PAYLOADS, askers

# Operations the app starts with the settings a run freezes; the helper's
# operation command can't start them.
ACTIONS = frozenset({"organize", "compile"})
SCOPE_RULES = WORK + "/work/scope-rules.json"
CENSUS_UNCOVERED = WORK + "/work/census-uncovered.json"


def coverage_path(workspace, project_id):
    return Path(workspace) / "translation/projects" / project_id / "coverage.json"


def inventory_path(workspace, project_id):
    return Path(workspace) / "translation/projects" / project_id / "inventory.json"


def require_coverage(scope):
    """Complete means the tool saw every Japanese run the game holds
    extracted or set aside by a rule; the assistant's word is not enough."""
    if scope is None:
        raise ValueError(
            "Run census first: --complete needs the tool's own count of the game's Japanese text."
        )
    if scope["stale"]:
        raise ValueError(
            "The census no longer counts the game as it is: the game was updated, or this DazedTL counts more of its text. Run census again."
        )
    if scope["needs_dump"]:
        raise ValueError(
            "The census can't read "
            + ", ".join(scope["needs_dump"][:5])
            + ". Decode it with Len's tools into a folder in the game, then run census --decoded <folder>."
        )
    if scope["untraced"] > max(50, scope["unit_runs"] // 4):
        raise ValueError(
            f"The census never saw {scope['untraced']:,} of your units' Japanese runs, so it can't read where this game keeps its text. Decode it with Len's tools and run census --decoded <folder>."
        )
    if scope["uncovered"]:
        fields = "; ".join(
            f"{row['kind']} {row['field']}: {row['runs']:,}"
            for row in scope["uncovered_fields"][:8]
        )
        raise ValueError(
            f"{scope['uncovered']:,} Japanese runs in the game are not extracted ({fields}). Extract them, or set aside text the player never sees with a rule in "
            + SCOPE_RULES
            + "; "
            + CENSUS_UNCOVERED
            + " lists each location."
        )


def require_whole_messages(messages):
    """Units hold whole messages: requests carry a fixed number of units, so
    a unit per stored line multiplies requests and cuts sentences apart."""
    if messages and messages[0] * 2 > messages[1]:
        raise ValueError(
            f"Your units split {messages[0]:,} of {messages[1]:,} checked RPG Maker messages into a unit per line. "
            "Save each message, a run of consecutive 401 or 405 lines, as one unit with its lines joined by newlines, "
            "then organize again; a unit per line multiplies requests and cuts sentences apart."
        )


def scope_rules(root, value):
    """The assistant's scope rules the game holds, checked against its
    census *value*."""
    rules_file = project_path(root, SCOPE_RULES, exists=False)
    return census.rules_input(
        read_json(rules_file) if rules_file.exists() else None,
        census.fields(value),
        census.files(value),
        census.counted_language(value),
    )


def scope_coverage(engine, workspace, project_id, root, units):
    """How the census is covered by these units, the glossary and the
    scope rules, saved for Progress, with the RPG Maker messages the
    units split line by line; None before a census. The uncovered runs
    go to a file by location, so the extractor can be fixed."""
    path = census_path(workspace, project_id)
    if not path.exists():
        system.unlink(coverage_path(workspace, project_id), missing_ok=True)
        return None, None
    value = read_json(path)
    rules = scope_rules(root, value)
    sources = [unit["source"] for unit in units]
    report, uncovered = census.coverage(
        value, sources, engine.glossary_terms(root), rules
    )
    unsent, unsent_left = census.unsent(value, sources, rules)
    report.update(
        unsent=unsent,
        stale=bool(census_stale(workspace, project_id, root)),
        source="assistant_dump" if value["decoded"] else "tool",
        needs_dump=[] if value["decoded"] else value["needs_dump"],
        unreadable=len(value["unreadable"]),
        uncovered_fields=census.summary(uncovered),
    )
    write_json(
        project_path(root, CENSUS_UNCOVERED, exists=False),
        {
            "uncovered": uncovered,
            "unsent": unsent_left,
            "unreadable": value["unreadable"],
        },
    )
    write_json(
        coverage_path(workspace, project_id),
        {
            **report,
            **(counted_census(workspace, project_id) or {}),
            "checked_at": now(),
        },
    )
    return report, census.split_messages(value, sources)


def saved_coverage(workspace, project_id, root, state=None):
    """The last coverage organize found, for Progress: stale once a later
    census replaced the one it was counted against, or the census no longer
    counts the game's current version, as after a game update. Coverage an
    earlier DazedTL saved names no census, so it reads as replaced once the
    census file is newer than it."""
    path = coverage_path(workspace, project_id)
    try:
        value = read_json(path)
        counted = os.stat(path).st_mtime_ns
    except ValueError, OSError:
        return None
    named = {key: value.pop(key) for key in CENSUS_NAMES if key in value}
    if not value.get("stale"):
        same = names_census(workspace, project_id, named)
        if same is not None:
            replaced = not same
        else:
            try:
                replaced = (
                    os.stat(census_path(workspace, project_id)).st_mtime_ns > counted
                )
            except FileNotFoundError:
                replaced = True
        value["stale"] = replaced or bool(
            census_stale(workspace, project_id, root, state)
        )
    return value


# The game's guidance files, which a run binds beside its lines, and the
# folder whose Markdown files are guidance too.
GUIDANCE = (
    ".dazedtl/glossary.txt",
    ".dazedtl/reference-games.json",
    ".dazedtl/skills/game.md",
    ".dazedtl/skills/quirks.md",
)
SKILLS = ".dazedtl/skills"


def guidance(relative):
    """Whether a game-relative path names guidance, whether or not the file
    is there now."""
    path = PurePosixPath(relative)
    return relative in GUIDANCE or (str(path.parent) == SKILLS and path.suffix == ".md")


def guidance_inputs(source):
    root = Path(source)
    result = []
    for relative in GUIDANCE:
        path = project_path(root, relative, exists=False)
        if path.is_file():
            result.append(relative)
    folder = root / SKILLS
    if folder.is_dir():
        result.extend(
            path.relative_to(root).as_posix()
            for path in folder.glob("*.md")
            if path.relative_to(root).as_posix() not in result
        )
    return result


def verify_lines(engine, plan):
    """Refuses a run's plan whose lines the game no longer holds as it was
    organized from: its bound files and original bindings, but for its
    guidance and the plan it was organized from, since guidance may change
    after translating while the lines the IDs name may not."""
    sources = {
        path: value
        for path, value in plan["evidence"].items()
        if not guidance(path) and path != plan["input_path"]
    }
    try:
        if sources:
            verify_evidence(plan["source"], sources)
        engine.verify_bindings(plan["source"], plan["original_bindings"])
    except ValueError:
        raise ValueError(
            "The extracted lines changed since this run was organized. Organize them again; unchanged requests keep their translations."
        ) from None


def claude_inputs(engine, workspace, cfg, requests):
    """Anthropic bills by Claude's tokenizer, so its quote counts with it
    when the endpoint answers; None keeps the approximate count."""
    if cfg["protocol"] != "anthropic" or not requests:
        return None
    try:
        secret = worker_secret(workspace, cfg)
    except ValueError:
        return None
    return engine.claude_input_tokens(requests, cfg, secret)


def claude_cache(engine, cfg, requests, counted):
    """What Claude's cached instructions cost, for its quote's range; None
    for other providers."""
    if cfg["protocol"] != "anthropic" or not requests:
        return None
    return engine.claude_cache(requests, cfg, counted)


def priced(engine, workspace, cfg, requests, claude_count=True):
    """The quote of compiled requests an API run's review shows: their input
    counted by Claude when its endpoint answers, unless ``claude_count`` is
    off, as on an offline launch, and the cache its Batch price reads,
    Claude's cached instructions or OpenAI's prompt cache."""
    counted = claude_inputs(engine, workspace, cfg, requests) if claude_count else None
    provider = engine.batch_supported(cfg)
    return quote(
        requests,
        cfg,
        provider,
        engine.token_count,
        counted.total if counted else None,
        claude_cache(engine, cfg, requests, counted),
        engine.openai_cache(requests) if provider == "openai" else None,
    )


def prepare(engine, workspace, job, plan, progress):
    """Runs an organize or compile operation; its result names the new run."""
    if plan["action"] == "organize":
        return _organize(engine, workspace, job, plan, progress)
    input_path = plan["arguments"].get("input_path")
    reused = converted = None
    if plan.get("finishes"):
        # A run of declined requests compiles the plan the assistant's run
        # did, with the lines that run's organize left out.
        _declined, declined_plan = RunStore(workspace).load(
            plan["finishes"], job["project_id"]
        )
        input_path = declined_plan["input_path"]
        reused = declined_plan.get("reused")
        converted = declined_plan.get("converted")
    return {
        "run": compile_run(
            engine,
            workspace,
            job,
            plan,
            input_path,
            progress,
            reused=reused,
            converted=converted,
        )
    }


def _organize(engine, workspace, job, plan, progress):
    """Groups the lines Len's extractor saved into a source plan, so the
    assistant never reads or rewrites the game's text to group it, then
    compiles the run. The result carries counts only."""
    project_id, root = job["project_id"], Path(plan["source"])
    input_path, complete = (
        plan["arguments"]["input_path"],
        plan["arguments"]["complete"],
    )
    frozen = plan["compile"]
    # The units' bytes as read, which the compiled run must still find.
    read = evidence(root, [input_path])
    units = organize.units_input(read_json(ProjectWorkspace(root).artifact(input_path)))
    organize.require_keepable_tokens(
        units, run_source(frozen["configuration"]), frozen["configuration"]["language"]
    )
    coverage = None
    if frozen.get("method") != MANUAL:
        # A Manual project's own extractor decides its scope.
        progress("Checking the units against the census")
        coverage, messages = scope_coverage(engine, workspace, project_id, root, units)
        require_whole_messages(messages)
    if complete and frozen.get("method") != MANUAL:
        require_coverage(coverage)
        write_json(
            inventory_path(workspace, project_id),
            {**(counted_census(workspace, project_id) or {}), "units": len(units)},
        )
    reused = None
    left = units
    listing = {}
    if frozen.get("reuse") == unit_results.POLICY:
        # Lines an earlier request translated keep their translation, so only
        # the others are packed and quoted.
        progress("Finding the lines already translated")
        cfg = frozen["configuration"]
        listing = Results(root).listing()
        found = unit_results.entries(RunStore(workspace), project_id, root, listing)
        answered = unit_results.current(
            root, units, run_source(cfg), cfg["language"], found, listing
        )
        if frozen.get("resend") == unit_results.COLD:
            # Lines a request sent without the lines before them are packed
            # again, so they are translated with them; corrected lines keep
            # their correction.
            progress("Finding the lines translated without the lines before them")
            for identity in unit_results.cold(
                RunStore(workspace),
                project_id,
                root,
                units,
                answered,
                run_source(cfg),
                cfg["language"],
                frozen.get(QUOTES, True),
            ):
                del answered[identity]
        left = [unit for unit in units if unit["id"] not in answered]
        if answered:
            reused = unit_results.record(units, answered, found)
    converted = None
    if frozen.get("unsent") == organize.UNSENT:
        # Lines with no source letters are written without a request, as
        # Guided writes them.
        converted = organize.unsent(
            left,
            run_source(frozen["configuration"]),
            frozen["configuration"]["language"],
            frozen.get(QUOTES, True),
        )
        left = [unit for unit in left if unit["id"] not in converted]
    packed, translated = left, None
    if frozen.get("neighbours") == organize.NEIGHBOURS:
        # A partly translated scene's other lines are packed among its
        # translated ones, and their requests quote those just before them,
        # as the game gets them.
        packed = [unit for unit in units if unit["id"] not in (converted or {})]
        translated = dict.fromkeys(reused["units"] if reused else ())
        if reused:
            translated.update(
                (row["source_id"], row.get("translation"))
                for row in Results(root).reused_units(
                    reused,
                    organize.neighbours(packed, translated),
                    listing,
                    frozen.get(QUOTES, True),
                )
            )
    progress(f"Grouping {len(left):,} lines into requests")
    value, preceding = organize.layout(
        packed,
        input_path,
        complete,
        frozen["lines"],
        frozen["characters"],
        frozen.get("shared"),
        translated,
        # Each request quotes the lines it follows in its group; an organize
        # frozen without the policy quotes only a split scene's own.
        lead_in=frozen.get("lead_in") == organize.LEAD_IN,
    )
    relative = organize.plan_path(value)
    path = project_path(root, relative, exists=False)
    if not path.exists() or read_json(path) != value:
        write_json(path, value)
    summary = organize.summary(units, value)
    if reused:
        summary["translated"] = len(reused["units"])
    if converted:
        summary["converted"] = len(converted)
    if coverage is not None:
        summary["coverage"] = coverage
    run = compile_run(
        engine,
        workspace,
        job,
        plan,
        relative,
        progress,
        read,
        reused=reused,
        converted=converted,
        # A Live run's requests carry the translation delivered for the
        # earlier lines they quote; an API run keeps them in any mode, since
        # a waiting run may be priced again for Live.
        preceding=preceding
        if frozen.get("delivered") == organize.DELIVERED
        and frozen["configuration"]["mode"] != "agent"
        else None,
        # An Assistant only run handed to workers keeps what its claims
        # need, and the lines each request quotes, whose saved English a
        # worker reads with it.
        handed=claims.planned(frozen, units, value, preceding),
    )
    return {"run": run, "summary": summary}


def compile_run(
    engine,
    workspace,
    job,
    plan,
    input_path,
    progress,
    read=None,
    reused=None,
    converted=None,
    preceding=None,
    handed=None,
):
    """Compiles the source plan into a new run and returns its ID. A run that
    finishes another run's declined requests quotes only what has no saved
    translation yet. ``read`` holds the hashes of input files read earlier,
    which must not have changed since, ``reused`` the units organize
    left out of the plan with an earlier translation (unit_results.record),
    which the run's results and export read back, and ``converted`` those
    it writes itself (organize.unsent), which its export writes, and
    ``preceding`` the earlier lines each request quotes (organize.layout),
    whose delivered translation its Live run sends with it
    (organize.DELIVERED), and ``handed`` what a run whose requests go to
    workers keeps (claims.planned).

    A new run replaces an older run's claims (claims.organized)."""
    project_id, root, selected = (
        job["project_id"],
        Path(plan["source"]),
        plan["options"],
    )
    frozen = plan["compile"]
    cfg = frozen["configuration"]
    finishes = plan.get("finishes")
    method = {"method": frozen["method"]} if frozen.get("method") else {}
    require_run_baseline(
        engine, root, {**method, "options": selected}, lifecycle(workspace, project_id)
    )
    # Every line a plan of organize's holds may have a translation already.
    raw = plan_input(
        read_json(ProjectWorkspace(root).artifact(input_path)),
        allow_empty=bool(reused or converted),
    )
    if cfg["mode"] != "agent" and not raw["complete"] and not finishes:
        raise ValueError(
            "API cost review requires the complete independently audited request corpus."
        )
    # Declined lines keep the Assistant only run's larger requests, so
    # their translations land where that run reads them.
    if (
        not finishes
        and cfg["entries_per_request"]
        and any(
            len(batch["sources"]) > cfg["entries_per_request"]
            for batch in raw["batches"]
        )
    ):
        raise ValueError(
            "A batch exceeds the configured entries per request. Split at a coherent boundary with source context, or adjust the model setting."
        )
    inputs = list(dict.fromkeys([input_path, *raw["inputs"], *guidance_inputs(root)]))
    for path in inputs:
        project_path(root, path, exists=False)
    bindings = engine.source_bindings(root, raw["inputs"])
    before = evidence(root, [path for path in inputs if path not in bindings])
    if read and any(
        before.get(path, sha256) != sha256 for path, sha256 in read.items()
    ):
        raise ValueError(
            "The units file changed while DazedTL organized it. Organize it again."
        )
    progress(f"Compiling {len(raw['batches']):,} requests")
    requests, compiler = compile_requests(
        engine,
        root,
        selected,
        raw,
        cfg["language"],
        skill_users.notes(workspace, project_id, root, cfg, batch_sources(raw)),
        name_codes.variables(
            engine, workspace, project_id, root, cfg, batch_sources(raw)
        ),
    )
    verify_evidence(root, before)
    engine.verify_bindings(root, bindings)
    store = RunStore(workspace)
    store.overlapping(project_id, requests)
    limits = None
    if cfg["mode"] != "agent":
        # A Batch runner counts each request's tokens when it packs them.
        limits = engine.batch_limits(cfg) if frozen["batch"] else None
        for index, request in enumerate(requests, 1):
            progress(f"Building provider requests: {index:,} of {len(requests):,}")
            request["params"] = engine.payload(request, cfg)
    results = Results(root)
    pending = [row for row in requests if not results.get(row)]
    estimate = shared = None
    if cfg["mode"] != "agent":
        # A request whose payload an earlier one sends is answered by it.
        shared = askers(pending)
        pending = [row for row in pending if row["id"] not in shared]
        progress(f"Estimating the cost of {len(pending):,} requests")
        estimate = priced(engine, workspace, cfg, pending)
    progress("Saving the run")
    value = {
        "version": 1,
        "kind": "translation",
        "source": str(root),
        "options": selected,
        "scope_sha256": scope(selected),
        "configuration": cfg,
        "requests": requests,
        "complete": raw["complete"],
        "evidence": before,
        "original_bindings": bindings,
        "compiler": compiler,
        "input_path": input_path,
        "batch_limits": limits,
        QUOTES: frozen.get(QUOTES, True),
        **method,
    }
    if limits:
        # Its chunks wait for room in the provider's Batch window, each a
        # quarter of the allowance, several in flight.
        value.update(batch_window=BATCH_WINDOW, batch_chunks=BATCH_CHUNKS)
    if shared is not None:
        value.update(shared_payloads=SHARED_PAYLOADS, askers=shared)
    if preceding is not None:
        value.update(delivered=organize.DELIVERED, preceding=preceding)
    if reused:
        value["reused"] = reused
    if converted:
        value["converted"] = converted
    if finishes:
        value.update(label="Declined requests", finishes=finishes)
    if handed:
        value.update(handed)
    run = store.create(project_id, value, estimate)
    claims.organized(workspace, project_id, run)
    progress_report.refresh(workspace, project_id, engine, value)
    return run["id"]
