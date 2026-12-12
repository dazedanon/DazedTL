"""Small readers of task records: a manifest's record maps, JSON pointers,
checkpoint bundle rows and workers, and the changes a finding makes."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from util import rpgmaker_blocks as blocks
from util import rpgmaker_qa_lint as lint
from util import workers
from util.qa.schema import (
    REVIEW_STAGES,
    QAResultError,
    _sha256,
    read_breaks,
)
from util.qa.storage import _read_json


def _record_maps(manifest: dict[str, Any]) -> tuple[dict[str, dict], dict[str, dict]]:
    records = {record["identity"]: record for record in manifest["records"]}
    clusters = {cluster["representative"]: cluster for cluster in manifest["clusters"]}
    return records, clusters


def _result_declines(result: dict[str, Any]) -> set[str]:
    """The items and units an accepted result declined."""
    return {entry["id"] for entry in result.get("declined") or []}


def _helper_of(checkpoint: dict[str, Any], worker: str) -> str:
    return workers.helper_of(checkpoint.get("workers") or {}, worker)


def _register_worker(
    checkpoint: dict[str, Any], worker: str, helper: str | None, kind: str = ""
) -> str:
    """Record the worker as seen and return its helper, which it keeps
    (util.workers register), with the counts acceptance keeps of its
    bundles and their time. A *kind* it gives, one of WORKER_KINDS, it
    keeps too."""
    found = checkpoint.setdefault("workers", {})
    record = found.setdefault(worker, {"bundles": 0, "seconds": 0.0})
    if kind:
        if record.get("kind", kind) != kind:
            raise ValueError(
                f"{worker} is a {record['kind']} worker; give a {kind} worker a "
                "name of its own"
            )
        record["kind"] = kind
    return workers.register(found, worker, helper)


def _split_notice(row: dict[str, Any]) -> str:
    return f"{row['id']} was split when a worker declined some of its items; " + (
        f"review {row['remainder']} instead" if row.get("remainder")
        else "every item was declined"
    )


def _bundle_row(checkpoint: dict, bundle_id: str) -> tuple[str, dict]:
    for stage in REVIEW_STAGES:
        for row in checkpoint.get(stage, {}).get("bundles", []):
            if row["id"] == bundle_id:
                return stage, row
    raise QAResultError(f"Unknown bundle id {bundle_id!r}")


# Screen items whose lines are review targets of their own: a scene's, and
# one speaker's lines from across the game (util/qa/voice).
LINE_TARGETS = frozenset({"scene", "voice"})


def _item_targets(item: dict[str, Any]) -> set[str]:
    """The screen target and context IDs one bundle item holds."""
    if item.get("kind") in LINE_TARGETS:
        return {
            line.get("id") or line["context_id"]
            for line in item["lines"]
            if "id" in line or "context_id" in line
        }
    return {item["id"]}


def _decode_pointer(pointer: str) -> list[str]:
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise ValueError(f"Invalid JSON pointer {pointer!r}")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _resolve_parts(value: Any, parts: Iterable[str]) -> Any:
    current = value
    for part in parts:
        if isinstance(current, list):
            current = current[int(part)]
        else:
            current = current[part]
    return current


def _show_text_header(
    record: dict[str, Any], data_root: str | Path, records: dict[str, dict]
) -> tuple[str, list, str]:
    """The Show Text header that owns a message record, as the game holds it:
    its parameters' pointer, the parameters, and its nameplate record's
    identity, empty for a header without a name of its own."""
    parts = _decode_pointer(record["source_pointer"])
    list_index = len(parts) - 1 - parts[::-1].index("list")
    try:
        document = json.loads(
            (Path(data_root) / record["file"]).read_text(encoding="utf-8-sig")
        )
        commands = _resolve_parts(document, parts[: list_index + 1])
        owner = int(parts[list_index + 1])
        if commands[owner].get("code") == 401:
            owner = blocks.show_text(commands, owner)
        header = commands[owner] if owner is not None else {}
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as error:
        # The game's file changed or can't be read since QA was prepared.
        raise QAResultError(f"The game no longer holds this message: {error}") from error
    parameters = header.get("parameters")
    if header.get("code") != 101 or not isinstance(parameters, list) or len(parameters) < 5:
        raise QAResultError("No Show Text header owns this message")
    pointer = "/" + "/".join(
        part.replace("~", "~0").replace("/", "~1")
        for part in [*parts[: list_index + 1], str(owner), "parameters"]
    )
    nameplate = next((
        other["identity"] for other in records.values()
        if other["file"] == record["file"]
        and other["source_pointer"].startswith(pointer.rsplit("/", 1)[0] + "/_original")
    ), "")
    return pointer, parameters, nameplate


def show_text_fix(review: dict[str, Any]) -> dict[str, Any] | None:
    """A deep review's Show Text header fix, with the message occurrence whose
    header it fixes as its `identity`, or None when it fixes no header. A fix
    beside a correction names the occurrence itself; one alone may name it as
    the review's one `apply_identities` entry instead, as every fix did before
    a review could carry both."""
    fix = review.get("source_fix")
    if not isinstance(fix, dict) or fix.get("kind") != "show-text":
        return None
    targets = review.get("apply_identities") or [""]
    return {**fix, "identity": fix.get("identity") or targets[0]}


def header_label(face_name: str, face_index: int, name: str) -> str:
    """A Show Text header as the user and reviewers read it: its name and face."""
    face = f"{face_name} {face_index}" if face_name else "no face"
    return f"{name or '(no name)'} · {face}"


def _latest_deep_reviews(
    checkpoint: dict[str, Any],
) -> dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Each cluster's latest accepted deep review, with its item and row; a
    later review saw everything the earlier one did."""
    latest = {}
    for row in checkpoint["deep"]["bundles"]:
        if row["status"] != "accepted":
            continue
        items = {item["id"]: item for item in _read_json(Path(row["path"]))["items"]}
        for review in _read_json(Path(row["result_path"]))["reviews"]:
            if review["disposition"] != "declined":
                latest[review["id"]] = (review, items[review["id"]], row)
    return latest


def lint_proposal_id(family: str, cluster_id: str) -> str:
    """The ID of one reviewed lint family's fix of one line."""
    return "lint-" + _sha256(f"{family}\0{cluster_id}")[:16]


def shown_lint(hint: dict[str, Any] | None, cluster_id: str) -> dict[str, str]:
    """The reviewed fixes a line's or deep item's `lint` shows, by family,
    each with the proposal ID its family's item gives it, by which a reviewer
    of the line may reject it; automatic families need no reviewer."""
    return {
        family: lint_proposal_id(family, cluster_id)
        for family in (hint or {}).get("families") or []
        if family not in lint.AUTOMATIC
    }


def _lint_rejections(checkpoint: dict[str, Any]) -> set[str]:
    """The lint proposals reviewers rejected, which no line gets: in their
    family's review, on a line a screen result read (shown_lint), or in a
    deep review of the line. A rejection stands for good, so a later deep
    review of the line, which replaces an earlier one, no longer lists it."""
    rejected: set[str] = set()
    for stage in ("screen", "deep"):
        for row in checkpoint.get(stage, {}).get("bundles", []):
            if row["status"] != "accepted":
                continue
            result = _read_json(Path(row["result_path"]))
            if stage == "deep":
                rejected |= {
                    entry["id"]
                    for review in result["reviews"]
                    for entry in review.get("lint_rejections") or []
                }
                continue
            # Declined proposals were not judged.
            declines = _result_declines(result)
            for review in result.get("lint_reviews") or []:
                rejected |= set(review["rejected"]) - declines
            rejected |= {entry["id"] for entry in result.get("lint_rejections") or []}
    return rejected


def _changes(finding: dict[str, Any]) -> list[dict[str, Any]]:
    """The text a finding changes, line by line: a scene correction's lines,
    or one correction of every line it targets."""
    if finding.get("kind") == "scene":
        return finding["lines"]
    return [{
        "source": finding["source"],
        "current": finding["current"],
        "correction": finding["correction"],
        "identities": finding["target_identities"],
        **(
            {"saved_correction": finding["saved_correction"]}
            if "saved_correction" in finding
            else {}
        ),
    }]


def typed_findings(document: dict[str, Any]) -> dict[str, Any]:
    """A findings document with each correction and proposal as the game
    gets it (schema.read_breaks): a ⏎ a reviewer wrote is a line break, as
    their result now reads at accept, so a task finished before then applies
    and shows its corrections so too. A correction it reads otherwise keeps
    what was saved as `saved_correction`, which an apply before then wrote
    into the game, so its undo finds either."""

    def typed(change: dict[str, Any]) -> dict[str, Any]:
        saved = change.get("correction")
        if not isinstance(saved, str):
            return change
        held = (change.get("source"), change.get("current"))
        correction = read_breaks(saved, *held)
        if correction == saved:
            return change
        change = {**change, "correction": correction, "saved_correction": saved}
        shown = change.get("shown")
        if isinstance(shown, dict) and isinstance(shown.get("correction"), str):
            change["shown"] = {
                **shown,
                "correction": read_breaks(shown["correction"], *held),
            }
        return change

    findings = []
    for finding in document.get("findings") or []:
        if finding.get("kind") == "scene":
            finding = {**finding, "lines": [typed(line) for line in finding["lines"]]}
        elif finding.get("kind") != "show-text":
            finding = typed(finding)
        findings.append(finding)
    typed_document = {**document, "findings": findings}
    if "uncertain_playtests" in document:
        typed_document["uncertain_playtests"] = [
            typed(row) for row in document["uncertain_playtests"] or []
        ]
    return typed_document


def _finding_families(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    members_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in findings:
        if finding["family_key"]:
            members_by_key[finding["family_key"]].append(finding)
    families = []
    for family_key, members in sorted(members_by_key.items()):
        if len(members) < 2:
            continue
        families.append({
            "id": f"QAF-{len(families) + 1:04d}",
            "family_key": family_key,
            "severity": min(
                (item["severity"] for item in members),
                key={"critical": 0, "high": 1, "medium": 2}.__getitem__,
            ),
            "categories": sorted({item["category"] for item in members}),
            "finding_ids": [item["id"] for item in members],
            "affected_occurrences": sum(
                len(item["target_identities"]) for item in members
            ),
        })
    return families


def _set_pointer(document: Any, pointer: str, value: str) -> None:
    parts = _decode_pointer(pointer)
    if not parts:
        raise ValueError("Refusing to replace an entire JSON document")
    parent = _resolve_parts(document, parts[:-1])
    key = parts[-1]
    if isinstance(parent, list):
        parent[int(key)] = value
    else:
        parent[key] = value
