"""Discard only app-created, unapproved preparation; retain all paid evidence."""

import sqlite3

from dazedtl import system

from .process_view import evidence_root, ledger_records, queue, saved


def temporary(job):
    return (
        job.get("dazedtl_preapproval") is True
        and not job.get("dazedtl_approved")
        and not job.get("dazedtl_submission_intent")
    )


def discardable(job, root):
    # Authorization is the primary guard. Retained provider evidence is an
    # independent backstop against deleting an inconsistent or older record.
    return temporary(job) and sent_nothing(job, root)


def sent_nothing(job, root):
    """Whether the run in *root* sent its provider nothing: no Batch create
    that may have reached it, and no request it recorded past prepared or
    queued. A Live run records each request before sending it, so one that
    recorded none sent none: the estimate requests its plan reserves are
    what it may still send (request_scope.requests). Unreadable evidence
    may hide a send."""
    from .request_scope import requests

    try:
        evidence = evidence_root(root)
        state = saved(evidence, "batch_state.json")
        if (
            state.get("batches")
            or state.get("status")
            in {
                "submitting",
                "submitted",
                "partially_submitted",
                "submission_uncertain",
                "fetched",
            }
            or saved(evidence, "batch_history.json").get("batches")
            or saved(evidence, "batch_results.json")
        ):
            return False
        queued = queue(root)
        records = None if queued else ledger_records(root)
        if not queued and not records:
            return True
        return all(
            row["state"] in {"prepared", "queued"}
            for row in requests(root, job, queued, records)
        )
    except OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error:
        return False


def discard(job, root):
    if not discardable(job, root):
        raise ValueError("This run may contain approved work. Keep it for recovery.")
    if root.is_symlink() or root.parent.is_symlink() or root.parent.parent.is_symlink():
        raise ValueError("Temporary preparation must stay inside its run folder.")
    system.remove_tree(root)
