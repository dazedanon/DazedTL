"""Why a line is not translated: the one rule every method's Lines asks.

A line that is not translated says why in one sentence, with the next step
where the user has one. The answer is a fact about the line, never a state
of it or a count of work: failed, refused and declined lines all read not
translated, and only the opened file's summary sums them by reason.

Each method finds what became of a line in its own records and names it
here as a `Reason`: Guided in its runs' line record
(compatibility/line_record, read by guided_reasons), Assistant-led and
Manual in their runs' request states (unit_reasons), and every method in
what the user handed their assistant from Lines (line_tasks), which comes
before what any run left. A run that recorded no
line of its own, as every Guided run before the line-names policy, knows
only what became of a file's requests, so its reason speaks of the file
(`whole`) and never claims the line was the one left.
"""

from __future__ import annotations

import re
from typing import NamedTuple

# What became of a line, the most telling first: a row of several texts, or
# a file's last run that left several outcomes, says the first of these.
# Handed to the user's assistant from Lines, and declined there by it.
HANDED = "handed"
PASSED = "passed"
UNSURE = "unsure"
REFUSED = "refused"
DECLINED = "declined"
UNKEPT = "unkept"
FAILED = "failed"
ERRORED = "errored"
STOPPED = "stopped"
WORKING = "working"
# Translated, yet read as left, so every run sends it again, as a line whose
# game code keeps Japanese around its reply (translation/file_lines `code`).
RESENT = "resent"
LEFT = "left"
UNSENT = "unsent"
KINDS = (
    HANDED,
    UNSURE,
    REFUSED,
    DECLINED,
    PASSED,
    UNKEPT,
    FAILED,
    ERRORED,
    STOPPED,
    WORKING,
    RESENT,
    LEFT,
    UNSENT,
)


class Reason(NamedTuple):
    """One of KINDS, with what the provider, the check or the rule said
    (`detail`) where the kind quotes it, or for UNSURE where the user
    settles it in a method that has no Review resume, and whether it is
    known only of the line's file (`whole`)."""

    kind: str
    detail: str = ""
    whole: bool = False


NOT_SENT = Reason(UNSENT)


def at_provider(reason: Reason | None) -> bool:
    """Whether a line whose reason is *reason* is held by a request the
    provider may still answer, whose reply would replace any translation
    the line is given meanwhile: one of a run still at work, or of uncertain
    outcome."""
    return reason is not None and reason.kind in {WORKING, UNSURE}


# Each kind's sentence, then the one for a reason known only of the file,
# and the words the opened file's summary counts each by.
_SENTENCES = {
    HANDED: ("Waiting for your assistant.", None),
    PASSED: ("Your assistant declined it{detail}.", None),
    UNSENT: ("Not sent yet. Translate sends it.", None),
    WORKING: ("The run is still working on it.", None),
    STOPPED: (
        "The run was stopped before this line came back. Resume or Translate sends it.",
        "This file's last run was stopped before it finished. Resume or Translate sends this line.",
    ),
    FAILED: (
        "The provider failed{detail}. Translate sends it again.",
        "The provider failed on part of this file in its last run{detail}. Translate sends it again.",
    ),
    # A run that ended a file with an error of its own, not the provider's.
    ERRORED: (
        "The last run failed on this file{detail}. Translate sends this line again.",
        None,
    ),
    UNKEPT: (
        "The reply was not kept{detail}. Translate sends it again.",
        "A reply for part of this file was not kept in its last run{detail}. Translate sends it again.",
    ),
    REFUSED: (
        "The model refused it. Another model can translate it.",
        "The model refused part of this file in its last run. Another model can translate it.",
    ),
    DECLINED: ("Your assistant declined it. Another model can translate it.", None),
    UNSURE: (
        "Not sure it was sent: the request may have been billed. {settles} settles it.",
        "Not sure part of this file was sent in its last run: a request may have been billed. {settles} settles it.",
    ),
    RESENT: ("Translate sends this line again on every run{detail}.", None),
    LEFT: ("Left as it is{detail}.", None),
}
_LABELS = {
    HANDED: ("with your assistant", None),
    PASSED: ("declined by your assistant", None),
    UNSENT: ("not sent yet", None),
    WORKING: ("in a run now", None),
    STOPPED: ("stopped", "after a stopped run"),
    FAILED: ("provider failed", "after a provider failure"),
    ERRORED: ("after the file failed", None),
    UNKEPT: ("not kept", "after a reply not kept"),
    REFUSED: ("refused", "after a refusal"),
    DECLINED: ("declined", None),
    UNSURE: ("not sure", "after a request not sure sent"),
    RESENT: ("sent again every run", None),
    LEFT: ("left as they are", None),
}
# A provider's error can be a page of JSON; a row quotes its opening, whole
# sentences of it where it has them.
_DETAIL = 160


def _quoted(detail):
    text = re.sub(r"\s+", " ", str(detail or "")).strip()
    if len(text) > _DETAIL:
        opening = text[:_DETAIL]
        end = max(opening.rfind(mark) for mark in (". ", "! ", "? "))
        text = opening[:end] if end > 0 else opening[:-1].rstrip() + "…"
    text = text.rstrip(".:;, ")
    return f": {text}" if text else ""


def sentence(reason: Reason) -> str:
    """The reason in one sentence, as a line's row says it."""
    plain, whole = _SENTENCES[reason.kind]
    said = (whole if reason.whole and whole else plain).format(
        detail=_quoted(reason.detail),
        settles=reason.detail or "Review resume on Translate",
    )
    # A detail cut short ends the sentence itself.
    return said.replace("….", "…")


def first(reasons) -> Reason:
    """The most telling of several reasons (KINDS), a line's own before one
    known only of its file; NOT_SENT of none."""
    return min(
        reasons,
        key=lambda reason: (KINDS.index(reason.kind), reason.whole),
        default=NOT_SENT,
    )


def summary(reasons) -> str | None:
    """What an opened file's header says of its lines that are not
    translated: how many, and how many by each reason, the most telling
    first; None of none."""
    counts: dict[tuple[int, bool], int] = {}
    for reason in reasons:
        whole = reason.whole and _LABELS[reason.kind][1] is not None
        key = (KINDS.index(reason.kind), whole)
        counts[key] = counts.get(key, 0) + 1
    total = sum(counts.values())
    if not total:
        return None
    left = f"{total:,} {'line' if total == 1 else 'lines'} left"
    labels = [
        (_LABELS[KINDS[index]][1 if whole else 0], whole, count)
        for (index, whole), count in sorted(counts.items())
    ]
    if len(labels) == 1:
        label, whole, _count = labels[0]
        return f"{left} {label}" if whole else f"{left}: {label}"
    return f"{left}: " + ", ".join(
        f"{count:,} {label}" for label, _whole, count in labels
    )
