"""Pace and status: how fast workers review, when a bundle stalls, what a
waiting bundle waits for, the task's status, and its reports."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from util import workers
from util.qa.bundles import _check_counts
from util.qa.interface import interface_capture
from util.qa.schema import FINISHED_STATUSES, REVIEW_STAGES, WORKER_KINDS
from util.qa.storage import (
    _atomic_write_json,
    _decisions,
    _read_json,
    _task_lock,
    read_task,
    rules_changed,
)
from util.rpgmaker_qa_preflight import (
    REASON as NOT_TRANSLATED_REASON,
)
from util.rpgmaker_qa_preflight import (
    kept_digest,
    read_sources,
    with_kept,
)

# Seconds one review target takes, by stage, until the task has measured it.
DEFAULT_SECONDS_PER_ITEM = {"screen": 5.0, "deep": 60.0, "sweep": 4.0, "editorial": 30.0}
# Workers QA runs at once, which status shares between the worker kinds.
WORKERS = 4


def _reviewed_seconds(rows: list[dict[str, Any]]) -> list[tuple[float, int]]:
    """Each accepted bundle's review time and target count."""
    return [
        (
            (
                datetime.fromisoformat(row["accepted_at"])
                - datetime.fromisoformat(row["assigned_at"])
            ).total_seconds(),
            int(row["item_count"]),
        )
        for row in rows
        if row["status"] == "accepted"
        and row.get("assigned_at")
        and row.get("accepted_at")
        and int(row["item_count"])
    ]


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return (
        ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    )


def _seconds_per_item(checkpoint: dict[str, Any], stage: str) -> float:
    timed = _reviewed_seconds(checkpoint.get(stage, {}).get("bundles", []))
    if not timed:
        return DEFAULT_SECONDS_PER_ITEM[stage]
    return _median([seconds / count for seconds, count in timed])


def _stall_after(checkpoint: dict[str, Any], stage: str) -> float:
    timed = _reviewed_seconds(checkpoint.get(stage, {}).get("bundles", []))
    return workers.stall_after([seconds for seconds, _count in timed])


def _stalled(checkpoint: dict[str, Any], stage: str, row: dict[str, Any]) -> bool:
    return row["status"] == "assigned" and workers.stalled(
        row, checkpoint.get("workers") or {}, _stall_after(checkpoint, stage)
    )


class Reviewer(NamedTuple):
    """A worker as next sees it: its name, its helper and its kind, "" for a
    worker that gave none and reviews any bundle."""

    name: str
    helper: str
    kind: str = ""


def reviewer(checkpoint: dict[str, Any], name: str) -> Reviewer:
    """The worker *name* as its record in *checkpoint* has it."""
    known = checkpoint.get("workers") or {}
    return Reviewer(
        name, workers.helper_of(known, name), str((known.get(name) or {}).get("kind") or "")
    )


def bundle_kind(stage: str, row: dict[str, Any]) -> str:
    """The kind of worker that reviews the bundle *row* of *stage*: a
    screening worker screens lines, and a review worker checks other
    reviewers' screens and reviews every later stage."""
    return "screening" if stage == "screen" and not row.get("check_of") else "review"


def refusal(stage: str, row: dict[str, Any], worker: Reviewer) -> str:
    """Why *worker* may not review the bundle *row* of *stage*, or "" when it
    may: it is of the bundle's kind or of none, no worker on its helper
    declined the bundle, and it wrote none of the bundle's corrections and
    screened none of the lines it checks."""
    bundle = row["id"]
    kind = bundle_kind(stage, row)
    if worker.kind not in ("", kind):
        return (
            f"{worker.name} is a {worker.kind} worker, and {bundle} is for a {kind} "
            "worker"
        )
    if not workers.may_take(row, worker.helper):
        return (
            f"{worker.name} runs on the {worker.helper} helper, which declined "
            f"{bundle}; only a worker on another helper can claim it"
        )
    if worker.name in (row.get("authors") or []):
        return (
            f"{worker.name} wrote corrections in {bundle}; an independent "
            "reviewer must confirm them"
        )
    if worker.name in (row.get("independent_of") or []):
        return (
            f"{worker.name} screened the lines {bundle} checks; an independent "
            "reviewer must check them"
        )
    return ""


def may_claim(stage: str, row: dict[str, Any], worker: Reviewer) -> bool:
    """Whether *worker* may review the bundle *row* of *stage* (refusal)."""
    return not refusal(stage, row, worker)


def handed_out(stage: str) -> list[str]:
    """The stages whose bundles next hands out while QA is at *stage*: deep
    bundles open while screening continues."""
    if stage == "screen":
        return ["screen", "deep"]
    return [stage] if stage in REVIEW_STAGES else []


class Waiting(NamedTuple):
    """What the unfinished bundles of some stages wait for, by bundle ID."""

    in_review: list[str]
    # Bundles a reviewer that ran may claim with next; of those, the ones
    # only some reviewers of their kind may claim, and those reviewers.
    claimable: list[str]
    limited: list[str]
    claimers: list[str]
    # Bundles only a reviewer under a name of its own may claim.
    new_name: list[str]
    # Declined bundles, which wait for a reviewer on another helper.
    declined: list[str]
    # Bundles of a kind no reviewer that ran is of.
    unstaffed: list[str]
    # The kind of worker each unfinished bundle is for (bundle_kind), and
    # whether workers gave kinds, so that what a bundle waits for names it.
    kinds: dict[str, str]
    by_kind: bool


def _kinded(checkpoint: dict[str, Any]) -> bool:
    """Whether a worker gave a kind."""
    return any(
        record.get("kind") for record in (checkpoint.get("workers") or {}).values()
    )


def _reviewers(checkpoint: dict[str, Any]) -> list[Reviewer]:
    """Each worker that held a bundle or gave a kind; before any did, a
    fresh worker on the default helper."""
    names = {
        str(row.get(key) or "")
        for stage in REVIEW_STAGES
        for row in (checkpoint.get(stage) or {}).get("bundles", [])
        for key in ("assigned_to", "reassigned_from")
    } | {
        name for name, record in (checkpoint.get("workers") or {}).items()
        if record.get("kind")
    }
    return [reviewer(checkpoint, name) for name in sorted(names - {""})] or [
        Reviewer("", workers.DEFAULT_HELPER)
    ]


def waiting(checkpoint: dict[str, Any], stages: list[str]) -> Waiting:
    """What each unfinished bundle of *stages* waits for: its reviewer, any
    reviewer that ran and may claim it, a reviewer under a new name, once
    declined a reviewer on another helper, or a worker of its kind when none
    ran. A bundle whose reviewer stalled waits as an unclaimed one does."""
    reviewers = _reviewers(checkpoint)
    found = Waiting([], [], [], [], [], [], [], {}, _kinded(checkpoint))
    claimers: set[str] = set()
    for stage in stages:
        for row in (checkpoint.get(stage) or {}).get("bundles", []):
            if row["status"] in FINISHED_STATUSES:
                continue
            kind = found.kinds[row["id"]] = bundle_kind(stage, row)
            takers = {worker for worker in reviewers if worker.kind in ("", kind)}
            if row["status"] == "assigned" and not _stalled(checkpoint, stage, row):
                found.in_review.append(row["id"])
            elif row["status"] == "pending" and row.get("declined_by"):
                found.declined.append(row["id"])
            elif not takers:
                found.unstaffed.append(row["id"])
            elif may := {
                worker.name for worker in takers if may_claim(stage, row, worker)
            }:
                found.claimable.append(row["id"])
                if may != {worker.name for worker in takers}:
                    found.limited.append(row["id"])
                    claimers |= may
            else:
                found.new_name.append(row["id"])
    found.claimers.extend(sorted(claimers))
    return found


def _ids(ids: list[str]) -> str:
    shown = ", ".join(ids[:5])
    return shown + (f" and {len(ids) - 5} more" if len(ids) > 5 else "")


def _bundles(count: int) -> str:
    return f"{count} bundle" + ("" if count == 1 else "s")


def _by_whom(found: Waiting, ids: list[str]) -> list[tuple[str, list[str]]]:
    """*ids* by who they wait for: a reviewer, or once workers gave kinds, a
    worker of each bundle's kind."""
    groups: dict[str, list[str]] = {}
    for bundle in ids:
        who = f"{found.kinds[bundle]} worker" if found.by_kind else "reviewer"
        groups.setdefault(who, []).append(bundle)
    return list(groups.items())


def holds(
    checkpoint: dict[str, Any], stages: list[str], skip_declined: bool = False
) -> str:
    """What holds the unfinished bundles of *stages*, as one sentence that
    names them and what a coordinator or worker does next, or "" when none
    does. With *skip_declined*, declined bundles hold nothing: they are set
    aside once the rest is reviewed."""
    found = waiting(checkpoint, stages)
    declined = [] if skip_declined else found.declined
    parts = []
    if found.in_review:
        parts.append(f"{len(found.in_review)} in review ({_ids(found.in_review)})")
    anyone = [bundle for bundle in found.claimable if bundle not in found.limited]
    for who, ids in _by_whom(found, anyone):
        parts.append(f"{len(ids)} that any {who} may claim with next ({_ids(ids)})")
    if found.limited:
        claimers = found.claimers
        who = " or ".join(claimers) if len(claimers) <= 3 else "some reviewers that ran"
        parts.append(
            f"{len(found.limited)} that only {who} may claim with next "
            f"({_ids(found.limited)})"
        )
    for who, ids in _by_whom(found, found.new_name):
        parts.append(
            f"{len(ids)} for a {who} under a new name ({_ids(ids)}), since each "
            f"{who} so far wrote corrections in it or screened the lines it "
            "checks: start one with a name of its own"
        )
    for who, ids in _by_whom(found, found.unstaffed):
        parts.append(
            f"{len(ids)} for a {who} ({_ids(ids)}), and no {who} has started: "
            "start one"
        )
    for who, ids in _by_whom(found, declined):
        parts.append(
            f"{len(ids)} declined, for a {who} on another helper ({_ids(ids)}): "
            f"such a {who} claims each with next --bundle ID --helper NAME, or "
            "--skip-declined reports them as not reviewed"
        )
    if not parts:
        return ""
    held = {
        *found.in_review, *found.claimable, *found.new_name, *found.unstaffed,
        *declined,
    }
    named = [
        stage for stage in stages
        if any(
            row["id"] in held
            for row in (checkpoint.get(stage) or {}).get("bundles", [])
        )
    ]
    where = (
        f"the {named[0]} stage waits" if len(named) == 1
        else f"the {' and '.join(named)} stages wait"
    )
    return f"{where} for {_bundles(len(held))}: " + "; ".join(parts)


def _pace(checkpoint: dict[str, Any], now: datetime) -> tuple[float, int]:
    """How many bundles QA reviewed at once in its latest work, on average,
    and how many bundles that work held (util.workers pace)."""
    spans = []
    for stage in REVIEW_STAGES:
        for row in (checkpoint.get(stage) or {}).get("bundles", []):
            if not row.get("assigned_at"):
                continue
            if row["status"] == "accepted" and row.get("accepted_at"):
                end = datetime.fromisoformat(row["accepted_at"])
            elif row["status"] == "assigned" and not _stalled(checkpoint, stage, row):
                end = now
            else:
                continue
            spans.append((datetime.fromisoformat(row["assigned_at"]), end))
    return workers.pace(spans)


class _Work(NamedTuple):
    """The review left: its targets by stage, the seconds one worker takes
    for them, and those seconds by the kind of worker that reviews them."""

    remaining: dict[str, int]
    seconds: float
    kinds: dict[str, float]


def _work_left(checkpoint: dict[str, Any]) -> _Work:
    remaining = {}
    checks_left = 0
    for stage in REVIEW_STAGES:
        state = checkpoint.get(stage) or {}
        total = int(state.get("total_items", 0))
        if stage == "deep":
            total = max(total, int(state.get("projected_items", 0)))
        set_aside = sum(
            row["item_count"] for row in state.get("bundles", [])
            if row["status"] == "set-aside"
        )
        remaining[stage] = max(0, total - int(state.get("accepted_items", 0)) - set_aside)
        if stage == "screen":
            # Checks still to open, and the targets of those open. An accepted
            # check is done, even for lines its reviewer declined and so
            # compared none of.
            checks = _check_counts(state)
            checks_left = checks["projected"] - checks["total"] + sum(
                int(row["item_count"]) for row in state.get("bundles", [])
                if row.get("check_of") and row["status"] != "accepted"
            )
            remaining[stage] += checks_left
    rates = {stage: _seconds_per_item(checkpoint, stage) for stage in REVIEW_STAGES}
    screening = (remaining["screen"] - checks_left) * rates["screen"]
    return _Work(
        remaining,
        sum(remaining[stage] * rates[stage] for stage in REVIEW_STAGES),
        {
            "screening": screening,
            "review": checks_left * rates["screen"] + sum(
                remaining[stage] * rates[stage] for stage in REVIEW_STAGES[1:]
            ),
        },
    )


def _staffing(seconds: dict[str, float], waits: Iterable[str] = ()) -> dict[str, int]:
    """How many of QA's workers to run of each kind: in proportion to the
    *seconds* of work left of each, and at least one of a kind with work
    left or bundles that *waits* for it."""
    busy = {kind for kind in WORKER_KINDS if seconds[kind] > 0} | set(waits)
    if len(busy) < len(WORKER_KINDS):
        return {kind: WORKERS if kind in busy else 0 for kind in WORKER_KINDS}
    total = sum(seconds.values())
    screening = round(WORKERS * seconds["screening"] / total) if total else 1
    screening = min(WORKERS - 1, max(1, screening))
    return {"screening": screening, "review": WORKERS - screening}


def _estimate(checkpoint: dict[str, Any], work: _Work | None = None) -> dict[str, Any]:
    """The work left by stage and the engine's estimate of its time."""
    now = datetime.now(UTC)
    active = workers.active(checkpoint.get("workers") or {}, now)
    work = work or _work_left(checkpoint)
    measured = any(
        _reviewed_seconds((checkpoint.get(stage) or {}).get("bundles", []))
        for stage in REVIEW_STAGES
    )
    at_once, recent = _pace(checkpoint, now)
    eta = work.seconds / (at_once or 1)
    if _kinded(checkpoint):
        # Nor does a kind's work go faster than the workers at work that may
        # take it, or before any is, those status starts; the pace already
        # slows all of it for a helper that runs one worker at a time.
        known = checkpoint.get("workers") or {}
        staffed = _staffing(work.kinds)
        for kind, seconds in work.kinds.items():
            takers = sum(known[name].get("kind", "") in ("", kind) for name in active)
            if seconds:
                eta = max(eta, seconds / (takers or staffed[kind]))
    waiting = any(
        row["status"] == "pending" and not row.get("declined_by")
        for stage in REVIEW_STAGES
        for row in (checkpoint.get(stage) or {}).get("bundles", [])
    )
    return {
        "remaining": work.remaining,
        "workers": active,
        "in_review_at_once": round(at_once, 1),
        # Bundles waited while reviewers took them one after another.
        "one_at_a_time": workers.one_at_a_time(waiting, at_once, recent),
        "eta_seconds": round(eta) if measured else None,
    }


def _kinds(work: _Work, found: Waiting) -> dict[str, dict[str, int]]:
    """How many of QA's workers to run of each kind, and the bundles for
    each kind that a worker of it that ran may claim with next now."""
    staffed = _staffing(
        work.kinds,
        {found.kinds[bundle] for bundle in (
            *found.claimable, *found.new_name, *found.unstaffed
        )},
    )
    return {
        kind: {
            "workers": staffed[kind],
            "claimable": sum(found.kinds[bundle] == kind for bundle in found.claimable),
        }
        for kind in WORKER_KINDS
    }


def _stage_metrics(stage: dict[str, Any], *, active: bool) -> dict[str, Any]:
    # A split bundle's items are in the bundles made from it.
    bundles = [row for row in stage["bundles"] if row["status"] != "split"]
    assigned = [row for row in bundles if row["status"] == "assigned"]
    accepted = [row for row in bundles if row["status"] == "accepted"]
    starts = [
        datetime.fromisoformat(row["assigned_at"])
        for row in bundles if row.get("assigned_at")
    ]
    elapsed_seconds = 0.0
    if starts:
        if active:
            end = datetime.now(UTC)
        else:
            accepted_times = [
                datetime.fromisoformat(row["accepted_at"])
                for row in accepted if row.get("accepted_at")
            ]
            end = max(accepted_times) if accepted_times else min(starts)
        elapsed_seconds = max(0.0, (end - min(starts)).total_seconds())
    accepted_items = int(stage["accepted_items"])
    items_per_minute = (
        accepted_items / elapsed_seconds * 60 if elapsed_seconds > 0 else 0.0
    )
    remaining = max(0, int(stage["total_items"]) - accepted_items)
    eta_seconds = remaining / (items_per_minute / 60) if items_per_minute else None
    return {
        "bundles_accepted": len(accepted),
        "bundles_assigned": len(assigned),
        "bundles_pending": sum(row["status"] == "pending" for row in bundles),
        "bundles_set_aside": sum(row["status"] == "set-aside" for row in bundles),
        "bundles_total": len(bundles),
        "assigned_workers": sorted({
            str(row.get("assigned_to") or "") for row in assigned
            if str(row.get("assigned_to") or "")
        }),
        "elapsed_seconds": round(elapsed_seconds, 1),
        "items_per_minute": round(items_per_minute, 1),
        "eta_seconds": round(eta_seconds, 1) if eta_seconds is not None else None,
    }


def status(task_dir: str | Path) -> dict[str, Any]:
    # A task an update made unusable still reports where it stood.
    root, task, checkpoint = read_task(task_dir)
    screen = checkpoint["screen"]
    deep = checkpoint["deep"]
    handed = handed_out(checkpoint["stage"])
    found = waiting(checkpoint, handed)
    work = _work_left(checkpoint)
    return {
        "task": str(root),
        "focus": task["focus"],
        "rules_changed": rules_changed(task, checkpoint),
        "stage": checkpoint["stage"],
        # A deep round after sweep or editorial, for observations made since
        # deep review: the stage it left and how many observations opened it.
        **(
            {"follow_up": deep["follow_up"]}
            if checkpoint["stage"] == "deep" and deep.get("follow_up")
            else {}
        ),
        "mechanical": {
            "checked": task["counts"]["records"],
            "total": task["counts"]["records"],
            "unresolved": task["counts"]["unresolved"],
        },
        "not_translated": _not_translated(root),
        # Lines earlier QA reviewed, unchanged since, which this task reads
        # only as context.
        **(
            {"reviewed_before": task["reviewed_before"]}
            if task.get("reviewed_before") else {}
        ),
        **(
            {"interface": captured["summary"]}
            if (captured := interface_capture(root))
            else {}
        ),
        "screen": {
            "accepted": screen["accepted_items"],
            "total": screen["total_items"],
            "exceptions": len(screen.get("exception_ids") or []),
            "motif_families": {
                "accepted": int(screen.get("motif_accepted", 0)),
                "total": int(screen.get("motif_total", 0)),
            },
            # The main speakers read across scenes, each in a voice item,
            # and the lines those items hold.
            "voice": screen.get("voice") or {"items": 0, "lines": 0, "speakers": []},
            "lint": {
                "accepted": int(screen.get("lint_accepted", 0)),
                "total": int(screen.get("lint_total", 0)),
                "declined": _declined_lint(screen),
            },
            # Second screens add no coverage, so they are counted apart.
            "checks": _check_counts(screen),
            **_stage_metrics(screen, active=checkpoint["stage"] == "screen"),
        },
        "deep": {
            "accepted": deep["accepted_items"],
            "total": deep["total_items"],
            "projected": deep.get("projected_items", deep["total_items"]),
            **_stage_metrics(deep, active=checkpoint["stage"] == "deep"),
        },
        "sweep": {
            "accepted": checkpoint.get("sweep", {}).get("accepted_items", 0),
            "total": checkpoint.get("sweep", {}).get("total_items", 0),
            **_stage_metrics(
                checkpoint.get("sweep") or {
                    "bundles": [], "accepted_items": 0, "total_items": 0,
                },
                active=checkpoint["stage"] == "sweep",
            ),
        },
        "editorial": {
            "accepted": checkpoint.get("editorial", {}).get("accepted_items", 0),
            "total": checkpoint.get("editorial", {}).get("total_items", 0),
            "round": checkpoint.get("editorial", {}).get("round", 0),
            **_stage_metrics(
                checkpoint.get("editorial") or {
                    "bundles": [], "accepted_items": 0, "total_items": 0,
                },
                active=checkpoint["stage"] == "editorial",
            ),
        },
        "decisions": len(_decisions(root)),
        "observations": len(checkpoint.get("observations") or []),
        "estimate": _estimate(checkpoint, work),
        # Bundles a reviewer that ran may claim with next now, how many
        # workers to run of each kind with what each may claim, and what every
        # unfinished bundle next hands out waits for.
        "claimable": len(found.claimable),
        "kinds": _kinds(work, found),
        "waiting": holds(checkpoint, handed),
        "declined": _declined_counts(checkpoint),
        "findings_file": checkpoint.get("findings_file") or "",
    }


# Each task's never-translated counts and the plugin decisions they follow,
# kept while its preflight.json is unchanged: the app reads them every poll.
_REPORTS: dict[Path, tuple[tuple[int, int, int], dict[str, Any]]] = {}


def _report_summary(root: Path) -> dict[str, Any]:
    path = root / "preflight.json"
    try:
        stat = path.stat()
    except FileNotFoundError:
        # A task from before the preflight.
        return {"total": 0, "may_show": 0, "kept_sha256": None}
    signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    cached = _REPORTS.get(path)
    if cached and cached[0] == signature:
        return cached[1]
    report = _read_json(path)
    summary = {**_counted(report), "kept_sha256": report.get("kept_sha256")}
    _REPORTS[path] = (signature, summary)
    return summary


def _counted(report: dict[str, Any]) -> dict[str, int]:
    """A report's never-translated text, and what players may see of it; one
    from before reach was read counts it all as what players may see."""
    total = sum(report["counts"].values())
    return {"total": total, "may_show": report.get("may_show", total)}


def _not_translated(root: Path) -> dict[str, int]:
    """Japanese never translated, which QA did not review: all of it, and
    what players may see, as the task's preflight.json reports it now."""
    summary = _report_summary(root)
    return {"total": summary["total"], "may_show": summary["may_show"]}


def _not_translated_report(report: dict[str, Any]) -> dict[str, Any]:
    """Never a passing count: Japanese no reviewer read, by file and plugin,
    with whether players can reach it; preflight.json lists its text."""
    return {
        "reason": NOT_TRANSLATED_REASON,
        **_counted(report),
        "sources": [
            {key: value for key, value in source.items() if key != "texts"}
            for source in read_sources(report)
        ],
    }


def _write_report(root: Path, report: dict[str, Any]) -> None:
    """Saves the never-translated report a task holds now, its findings' copy
    first; the caller holds the task's lock."""
    path = root / "preflight.json"
    if path.is_file() and _read_json(path) == report:
        return
    findings = root / "findings.json"
    if findings.is_file():
        document = _read_json(findings)
        document["not_translated"] = _not_translated_report(report)
        if "coverage" in document:
            document["coverage"]["not_translated"] = _counted(report)
        _atomic_write_json(findings, document)
    _atomic_write_json(path, report)


def refresh_kept(task_dir: str | Path, kept: Iterable[dict[str, Any]]) -> None:
    """Has a task's never-translated report follow the plugin task's
    decisions, which change without changing the game's files, from the
    plugin settings the report recorded.

    Polls call it, so it costs a file check while the decisions are those
    the report followed, and leaves the work to a later call while another
    process holds the task. A report from before it recorded the settings
    waits for the task to be prepared again.
    """
    root = Path(task_dir).expanduser().resolve()
    kept = list(kept)
    recorded = _report_summary(root)["kept_sha256"]
    if recorded is None or recorded == kept_digest(kept):
        return
    with _task_lock(root, wait=False) as locked:
        if not locked:
            return
        report = with_kept(_read_json(root / "preflight.json"), kept)
        if report is None:
            return
        try:
            _write_report(root, report)
        except OSError:
            # Windows can't replace a file another program is reading; a
            # later poll writes it.
            pass


def _declined_lint(screen: dict[str, Any]) -> int:
    """Lint proposals declined and not reviewed since, which lint review no
    longer waits for."""
    if int(screen.get("lint_accepted", 0)) >= int(screen.get("lint_total", 0)):
        return 0
    return sum(
        item["target_count"]
        for row in screen["bundles"]
        if row.get("declined_by")
        and row["status"] in {"pending", "assigned", "set-aside"}
        for item in _read_json(Path(row["path"]))["items"]
        if item.get("kind") == "lint-family"
    )


def _declined_counts(checkpoint: dict[str, Any]) -> dict[str, int]:
    rows = [
        row for stage in REVIEW_STAGES
        for row in checkpoint.get(stage, {}).get("bundles", [])
        if row.get("declined_by")
    ]
    return {
        "waiting": sum(
            row["item_count"] for row in rows
            if row["status"] in {"pending", "assigned"}
        ),
        "set_aside": sum(
            row["item_count"] for row in rows if row["status"] == "set-aside"
        ),
    }
