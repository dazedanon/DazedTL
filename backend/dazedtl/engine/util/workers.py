"""The rules of workers that share out a piece of work: who a worker is and
the AI helper it runs on, the run it starts with its brief and ends at its
budget, when a piece its holder stopped answering for goes to the next
worker, which helpers may take a piece one of them declined, and whether
the work went one piece at a time.

Text QA's reviewers (util.qa) and an Assistant only run's translators
(dazedtl.translation.hand_out) hold their pieces by these rules, each in a
record of its own: a map of each worker's record by name, and on each piece
its holder, `assigned_to` since `assigned_at`, and the helpers that declined
it, `declined_helpers`. A worker is any session that names itself; this
module never knows what the pieces hold.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

# Workers on one AI helper share its boundaries, so what one of them declined
# goes only to workers on another helper; a worker names its helper when it
# runs on a different one than the session that started it.
DEFAULT_HELPER = "default"

# A piece whose worker has not been seen this long, or three times a typical
# piece's time when longer, has stalled; the next idle worker takes it.
STALL_MINIMUM_SECONDS = 20 * 60
# Workers seen this recently are active, and pieces held in this much of the
# latest work measure how many were worked on at once.
ACTIVE_WORKER_SECONDS = 30 * 60

# The latest work went one piece at a time while others waited when it held
# this many pieces and fewer than this many were held at once.
ONE_AT_A_TIME_BUNDLES = 3
ONE_AT_A_TIME_BELOW = 1.5


def now() -> str:
    """The time a worker's record and a piece keep, as ISO text in UTC."""
    return datetime.now(UTC).isoformat()


def register(workers: dict[str, dict[str, Any]], worker: str, helper: str | None) -> str:
    """Record *worker* as seen in *workers* and return its helper, which it
    keeps: a name names one worker on one helper."""
    record = workers.setdefault(worker, {})
    named = " ".join(str(helper or "").split()).casefold()
    if len(named) > 60:
        raise ValueError("A helper name is one short line")
    if named and record.get("helper", named) != named:
        raise ValueError(
            f"{worker} runs on the {record['helper']} helper; give a worker on "
            "another helper a name of its own"
        )
    record["helper"] = record.get("helper") or named or DEFAULT_HELPER
    record["last_seen"] = now()
    return record["helper"]


def helper_of(workers: dict[str, dict[str, Any]], worker: str) -> str:
    """The helper *worker* runs on."""
    return str((workers.get(worker) or {}).get("helper") or DEFAULT_HELPER)


def start_run(workers: dict[str, dict[str, Any]], worker: str) -> None:
    """Start the registered *worker*'s run, as its brief does."""
    workers[worker]["run_started"] = now()


def run_spent(
    record: dict[str, Any], finished: Iterable[tuple[str, float]], budget: float
) -> float | None:
    """What the current run of the worker whose record is *record* finished,
    once that reaches *budget*: the amounts of its pieces finished since its
    brief started it, each given as (when, amount). None while the run is
    under budget or no brief started one."""
    started = str(record.get("run_started") or "")
    if not started:
        return None
    spent = sum(amount for when, amount in finished if str(when or "") >= started)
    return spent if spent >= budget else None


def stall_after(durations: list[float]) -> float:
    """How long a held piece waits for its worker, given the seconds the
    pieces finished so far took."""
    typical = statistics.median(durations) if durations else 0.0
    return max(STALL_MINIMUM_SECONDS, 3 * typical)


def stalled(
    row: dict[str, Any], workers: dict[str, dict[str, Any]], after: float
) -> bool:
    """Whether the held piece *row*'s worker has not been seen for *after*
    seconds (stall_after) since it took the piece."""
    if not row.get("assigned_at"):
        return False
    seen = workers.get(row.get("assigned_to") or "", {})
    last = max(
        datetime.fromisoformat(row["assigned_at"]),
        datetime.fromisoformat(seen.get("last_seen") or row["assigned_at"]),
    )
    return (datetime.now(UTC) - last).total_seconds() > after


def may_take(row: dict[str, Any], helper: str) -> bool:
    """Whether a worker on *helper* may take the piece *row*: no worker on
    that helper declined it."""
    return helper not in (row.get("declined_helpers") or [])


def declined(
    row: dict[str, Any], worker: str, helper: str, why: dict[str, Any]
) -> dict[str, Any]:
    """The decline fields of a piece *worker* on *helper* declined, *why*
    being its own record of that decline, after those the piece *row* holds."""
    return {
        "declined_by": sorted({*(row.get("declined_by") or []), worker}),
        "declined_helpers": sorted({*(row.get("declined_helpers") or []), helper}),
        "declines": [
            *(row.get("declines") or []),
            {"worker": worker, "helper": helper, **why},
        ],
    }


def active(workers: dict[str, dict[str, Any]], at: datetime) -> list[str]:
    """The workers seen recently enough at *at* to count as at work."""
    return sorted(
        name
        for name, record in workers.items()
        if record.get("last_seen")
        and (at - datetime.fromisoformat(record["last_seen"])).total_seconds()
        <= ACTIVE_WORKER_SECONDS
    )


def pace(spans: list[tuple[datetime, datetime]]) -> tuple[float, int]:
    """How many pieces the latest work held at once, on average, and how
    many pieces that work held, from each piece's (taken, finished or now)
    span.

    Workers are counted by the pieces they held, not the names they used:
    one session taking turns under two names works one piece at a time.
    The window ends at the latest span's end, so a pause leaves the pace as
    the work last went; idle time between pieces inside it slows the pace,
    as it slows the work.
    """
    if not spans:
        return 0.0, 0
    latest = max(end for _start, end in spans)
    recent = [
        span for span in spans
        if span[1] > latest - timedelta(seconds=ACTIVE_WORKER_SECONDS)
    ]
    start = max(
        latest - timedelta(seconds=ACTIVE_WORKER_SECONDS),
        min(begin for begin, _end in recent),
    )
    window = (latest - start).total_seconds()
    working = sum((end - max(begin, start)).total_seconds() for begin, end in recent)
    return (working / window if window > 0 else 1.0), len(recent)


def one_at_a_time(waiting: bool, at_once: float, held: int) -> bool:
    """Whether pieces *waiting* waited while the latest work, which held
    *held* pieces *at_once* on average (pace), went one at a time: start the
    workers that are missing."""
    return bool(
        waiting and held >= ONE_AT_A_TIME_BUNDLES and at_once < ONE_AT_A_TIME_BELOW
    )
