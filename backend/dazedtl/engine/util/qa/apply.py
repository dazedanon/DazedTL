"""The user's decisions, correction maps, applying corrections to a game's
data, and the regression check after."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from util import system
from util.paths import guidance_text, unlink_with_retry
from util.qa.fitting import (
    APPROVED_NONBLOCKING_MECHANICAL_FLAGS,
    _flag_details,
    _message_record,
    _operation_writes,
    _written,
    introduced_flags,
    keep_corrected_texts,
    nameplate_problems,
    show_text_allowance,
)
from util.qa.ledger import REVIEWED_FILE
from util.qa.records import _changes, _set_pointer, typed_findings
from util.qa.schema import (
    CORRECTION_MAP_SCHEMA,
    REGRESSION_SCHEMA,
    _canonical_bytes,
    _sha256,
    _utc_now,
)
from util.qa.storage import (
    ANSWERS,
    ANSWERS_FILE,
    ANSWERS_SCHEMA,
    DECISIONS_FILE,
    DECISIONS_SCHEMA,
    _atomic_write_json,
    _decisions,
    _load_task,
    _read_json,
    _task_lock,
    answers,
    read_task,
    recorded_layout,
    task_rules,
)
from util.rpgmaker_qa_manifest import (
    build_manifest,
    document_inventory,
    resolve_pointer,
)
from util.rpgmaker_qa_verify import verify_manifest


def answer(task_dir: str | Path, question: str, choice: str) -> dict[str, str]:
    """Record the user's answer to one of a task's questions. A kept line is
    judged as it is, so the task's ledger is derived again with it."""
    root = Path(task_dir).expanduser().resolve()
    if choice not in ANSWERS:
        raise ValueError("Keep the current text, or use the reviewer's proposal.")
    # The lock would make a folder that is not there.
    read_task(root)
    with _task_lock(root):
        saved = {**answers(root), str(question): choice}
        _atomic_write_json(
            root / ANSWERS_FILE, {"schema": ANSWERS_SCHEMA, "answers": saved}
        )
        if (root / REVIEWED_FILE).is_file():
            unlink_with_retry(root / REVIEWED_FILE)
    return saved


def record_decision(
    task_dir: str | Path,
    key: str,
    choice: str,
    worker: str,
    source: str = "",
    translation: str = "",
) -> list[dict[str, Any]]:
    """Record a choice every reviewer follows, such as narration tense or a
    quoted label; with a source and translation it is also checked."""
    root = Path(task_dir).expanduser().resolve()
    key, choice = str(key).strip(), str(choice).strip()
    if not 0 < len(key) <= 120 or not 0 < len(choice) <= 500 or "\n" in key + choice:
        raise ValueError("A decision needs a one-line key and choice")
    if bool(source) != bool(translation):
        raise ValueError("A checked decision needs both its source and translation")
    with _task_lock(root):
        _load_task(root)
        path = root / DECISIONS_FILE
        document = (
            _read_json(path) if path.is_file()
            else {"schema": DECISIONS_SCHEMA, "decisions": []}
        )
        document["decisions"].append({
            "key": key,
            "choice": choice,
            "worker": str(worker or ""),
            "at": _utc_now(),
            **({"source": source, "translation": translation} if source else {}),
        })
        _atomic_write_json(path, document)
    return _decisions(root)


def read_decision(path: str | Path) -> dict[str, str]:
    """A decision written to a JSON file, {"key", "choice"} with an optional
    "source" and "translation", as `decide --file` takes it, so its text
    arrives whole: Windows PowerShell 5.1 drops the double quotes inside an
    argument it passes to a program. Its bytes read as a guidance file's do,
    so the UTF-16 that PowerShell's `>` writes reads too."""
    try:
        value = json.loads(guidance_text(system.read_bytes(Path(path).expanduser())))
    except (OSError, ValueError) as error:
        raise ValueError(f"The decision file can't be read: {error}") from error
    if (
        not isinstance(value, dict)
        or not {"key", "choice"} <= set(value) <= {"key", "choice", "source", "translation"}
        or not all(isinstance(text, str) for text in value.values())
    ):
        raise ValueError(
            'A decision file holds {"key": "...", "choice": "..."}, and may add '
            '"source" and "translation"'
        )
    return value


def correction_map(
    task_dir: str | Path,
    approved_finding_ids: Iterable[str],
    chosen_proposals: Iterable[str] = (),
    *,
    undo: bool = False,
) -> dict[str, Any]:
    """The checksummed operations that apply the approved findings, with the
    open questions whose proposal the user chose, or with `undo` put their
    lines back.

    It is built in memory for the app's apply, which runs it on disposable
    copies and publishes the result; no QA command writes the game itself.
    """
    # A finished task's findings apply under any rules version, since apply
    # checks them with the current rules.
    root, task, checkpoint = read_task(task_dir)
    if checkpoint["stage"] != "complete":
        raise ValueError("QA review must be complete before its findings are applied")
    findings_doc = typed_findings(_read_json(root / "findings.json"))
    approved = set(approved_finding_ids)
    selected = [item for item in findings_doc["findings"] if item["id"] in approved]
    if {item["id"] for item in selected} != approved:
        raise ValueError("One or more approved finding IDs do not exist")
    manifest_clusters = {
        cluster["representative"]: cluster
        for cluster in _read_json(root / "inventory.json")["clusters"]
    }
    questions = {
        row["id"]: row for row in findings_doc.get("uncertain_playtests") or []
    }
    for question_id in chosen_proposals:
        question = questions.get(question_id)
        if not question or not question.get("correction"):
            raise ValueError("A chosen proposal no longer exists")
        cluster = manifest_clusters[question_id]
        selected.append({
            "id": question_id,
            "source": question["source"],
            "current": question["current"],
            "correction": question["correction"],
            # What an apply before ⏎ read as a line break wrote
            # (records.typed_findings), which its undo also finds.
            **(
                {"saved_correction": question["saved_correction"]}
                if "saved_correction" in question
                else {}
            ),
            "target_identities": [
                identity for identity in cluster["identities"]
                if identity not in {
                    row["identity"] for row in findings_doc.get("not_reviewed") or []
                }
            ],
        })
    manifest = _read_json(root / "inventory.json")
    records = {record["identity"]: record for record in manifest["records"]}
    operations = []
    targets: dict[tuple[str, tuple[str, ...]], Any] = {}

    def first(file: str, pointers: tuple[str, ...], written: Any, name: str) -> bool:
        """Whether no earlier finding writes this place. Findings that agree
        on a place write it once, since the second would find what the first
        wrote, not the value it was approved against; ones that disagree are
        refused."""
        if (file, pointers) not in targets:
            targets[file, pointers] = written
            return True
        if targets[file, pointers] != written:
            raise ValueError(
                f"Approved findings propose conflicting corrections for {name}"
            )
        return False

    for finding in selected:
        if finding.get("kind") == "show-text":
            # Reviews of two lines of one message may each fix its header.
            if not first(
                finding["file"],
                (finding["pointer"],),
                finding["parameters"],
                f"{finding['file']}#{finding['pointer']}",
            ):
                continue
            operations.append({
                "finding_id": finding["id"],
                "kind": "show-text",
                "identity": finding["nameplate_identity"],
                "file": finding["file"],
                "pointer": finding["pointer"],
                "expected": finding["current_parameters"],
                "replacement": finding["parameters"],
                "allowed_flags": sorted(show_text_allowance(finding["parameters"][4])),
            })
            continue
        # A scene correction's lines apply and undo together as one finding.
        for change in _changes(finding):
            for identity in change["identities"]:
                record = records[identity]
                # A unit's English lives in its own result, by its ID.
                if not first(
                    record["file"],
                    tuple(record["live_pointers"]) or (identity,),
                    change["correction"],
                    identity,
                ):
                    continue
                # The replacement reads as it will once written, so undoing
                # it finds it there.
                replacement = _written(record, change["correction"], recorded_layout(task))
                # What an apply before ⏎ read as a line break wrote
                # (records.typed_findings), which its undo also finds.
                saved = (
                    _written(record, change["saved_correction"], recorded_layout(task))
                    if "saved_correction" in change
                    else None
                )
                message = len(record["live_pointers"]) > 1 and _message_record(record)
                operations.append({
                    "finding_id": finding["id"],
                    "identity": identity,
                    "file": record["file"],
                    "live_pointers": record["live_pointers"],
                    "live_transform": record["live_transform"],
                    "expected": record["live"],
                    "replacement": replacement,
                    "allowed_flags": list(finding.get("allowed_flags") or []),
                    **({"message": True} if message else {}),
                    **({"saved": saved} if saved not in {None, replacement} else {}),
                })
    if undo:
        # Each operation puts back the text it replaced.
        for operation in operations:
            operation["expected"], operation["replacement"] = (
                operation["replacement"], operation["expected"]
            )
            operation["allowed_flags"] = []
            if "saved" in operation:
                operation["also_expected"] = [operation.pop("saved")]
    for operation in operations:
        operation.pop("saved", None)
    document = {
        "schema": CORRECTION_MAP_SCHEMA,
        "created_at": _utc_now(),
        "manifest_sha256": task["manifest_sha256"],
        "approved_finding_ids": sorted(approved | set(chosen_proposals)),
        **({"mode": "undo"} if undo else {}),
        "operations": operations,
    }
    document["content_sha256"] = _sha256(_canonical_bytes(document))
    return document


def _split(line: dict, records: list[dict]) -> list[dict] | None:
    """The records *line*, a line a task read, is now kept as, or None. A
    writer reading speakers anew may keep a line QA read as one as several
    texts, such as ？？？ and its speech under one source: it is the same line
    while those texts' records cover its rows and their sources make its
    source."""
    rows = line["live_pointers"]
    parts = [record for record in records if set(record["live_pointers"]) <= set(rows)]
    source = line["identity"].rpartition("@")[2]
    same = (
        len(parts) > 1
        and [pointer for record in parts for pointer in record["live_pointers"]] == rows
        and f"{line['file']}#{parts[0]['source_pointer']}@{source}" == line["identity"]
        and _sha256("\n".join(record["source"] for record in parts)) == source
    )
    return parts if same else None


def _as_read(lines: dict[str, dict], records: list[dict]) -> dict[str, dict]:
    """*records* by identity, each line of *lines* a writer split (`_split`)
    read again as the one line it was, its texts joined as QA joins a
    line's rows."""
    found = {record["identity"]: record for record in records}
    for identity, line in lines.items():
        if identity in found or (parts := _split(line, records)) is None:
            continue
        for part in parts:
            found.pop(part["identity"], None)
        found[identity] = {
            **parts[0],
            "identity": identity,
            "live_pointers": line["live_pointers"],
            "source": "\n".join(part["source"] for part in parts),
            "source_sha256": line["source_sha256"],
            "live": "\n".join(part["live"] for part in parts),
        }
    return found


def carry(
    document: Any, game: Any, operations: list[dict]
) -> list[dict[str, Any]]:
    """Keeps in *document*, a data file about to be written over the game's
    copy *game*, in place, each Text QA correction *game* holds on a line
    *document* gives as Text QA corrected it; returns, for each line that
    kept one, what *document* held at each pointer the correction wrote. A
    writer's staged text, such as Assistant-led's, holds none of QA's
    corrections, which live only in the game's files.

    *operations* are the corrections QA's applies wrote into the file
    (correction_map), oldest first, each with its task's rules version as
    `rules`. A line keeps the latest of them that *game* holds
    while *document* gives it the same source, by QA's identity of a line,
    and a text one of its corrections replaced. Any other text there, such as
    a translation that changed since, is written as it is, and QA reads the
    game as changed, as after any other write; so does a line whose
    correction was undone, restored or replaced in the game since."""
    if game is None or not operations:
        return []
    lines: dict[tuple[str, ...], list[dict]] = {}
    for operation in operations:
        place = (
            (operation["pointer"],)
            if operation.get("kind") == "show-text"
            else tuple(operation["live_pointers"])
        )
        lines.setdefault(place, []).append(operation)
    # The lines *document* holds, by each rules version's reading, read before
    # anything is kept.
    records = {
        rules: document_inventory(
            copy.deepcopy(document), operations[0]["file"], "release", rules
        )[0]
        for rules in {int(operation["rules"]) for operation in operations}
    }
    identities = {
        rules: {record["identity"] for record in listed}
        for rules, listed in records.items()
    }

    def same_source(operation: dict) -> bool:
        # A header without a nameplate record is read by its parameters.
        if not operation.get("identity"):
            return operation.get("kind") == "show-text"
        if operation["identity"] in identities[int(operation["rules"])]:
            return True
        return _split(operation, records[int(operation["rules"])]) is not None

    def writes(target: Any, operation: dict, expected: Any):
        """What *operation* writes into *target* holding *expected*, or None
        when *target* holds another text there."""
        try:
            return _operation_writes(
                target, {**operation, "expected": expected, "also_expected": []}
            )
        except (ValueError, KeyError, IndexError, TypeError):
            return None

    kept: list[dict[str, Any]] = []
    for corrections in lines.values():
        corrections = [row for row in corrections if same_source(row)]
        held = next(
            (
                row
                for row in reversed(corrections)
                if writes(game, row, row["replacement"]) is not None
            ),
            None,
        )
        if held is None:
            continue
        tried: list[Any] = [held["replacement"]]
        for row in corrections:
            if row["expected"] in tried:
                continue
            tried.append(row["expected"])
            found = writes(document, held, row["expected"])
            if found is None:
                continue
            kept.append(
                {
                    pointer: copy.deepcopy(resolve_pointer(document, pointer))
                    for pointer, _replacement in found
                }
            )
            keep_corrected_texts(document, [held], int(held["rules"]))
            for pointer, replacement in found:
                _set_pointer(document, pointer, replacement)
            break
    return kept


def _has_suspicious_length_ratio(source: Any, live: Any) -> bool:
    source_text = str(source or "")
    live_text = str(live or "")
    if len(source_text) < 8 or not live_text:
        return False
    ratio = len(live_text) / len(source_text)
    return ratio < 0.35 or ratio > 3.0


def _validate_correction_map(
    correction_map: dict[str, Any], task: dict[str, Any]
) -> None:
    if correction_map.get("schema") != CORRECTION_MAP_SCHEMA:
        raise ValueError("Correction map has an unsupported schema")
    checksum_value = dict(correction_map)
    claimed_checksum = checksum_value.pop("content_sha256", "")
    if claimed_checksum != _sha256(_canonical_bytes(checksum_value)):
        raise ValueError("Correction map checksum does not match its contents")
    if correction_map.get("manifest_sha256") != task["manifest_sha256"]:
        raise ValueError("Correction map does not match this QA inventory")


def _dry_run_loaded_correction_map(
    root: Path,
    task: dict[str, Any],
    correction_map: dict[str, Any],
    report_name: str,
) -> dict[str, Any]:
    _validate_correction_map(correction_map, task)

    data_root = Path(task["data_root"]).resolve()
    inventory_records = {
        item["identity"]: item
        for item in _read_json(root / "inventory.json").get("records") or []
    }
    documents: dict[str, Any] = {}
    preview = []
    warnings = []
    pointer_targets: dict[tuple[str, str], str] = {}
    for operation in correction_map.get("operations") or []:
        filename = str(operation.get("file") or "")
        path = (data_root / filename).resolve()
        if data_root not in path.parents or not path.is_file() or path.is_symlink():
            raise ValueError(f"Unsafe correction target: {path}")
        if filename not in documents:
            documents[filename] = json.loads(path.read_text(encoding="utf-8-sig"))
        for pointer, replacement in _operation_writes(documents[filename], operation):
            target = (filename, pointer)
            previous = pointer_targets.get(target)
            overlapping = any(
                other_file == filename and (
                    other.startswith(pointer + "/") or pointer.startswith(other + "/")
                )
                for other_file, other in pointer_targets
            )
            if overlapping or previous is not None and previous != replacement:
                raise ValueError(f"Conflicting approved corrections target {filename}#{pointer}")
            pointer_targets[target] = replacement
        preview.append({
            "finding_id": operation["finding_id"],
            "identity": operation["identity"],
            "file": filename,
            "live_pointers": operation.get("live_pointers") or [operation["pointer"]],
            "expected": operation["expected"],
            "replacement": operation["replacement"],
        })
        if operation.get("kind") == "show-text":
            continue
        baseline = inventory_records.get(operation["identity"]) or {}
        baseline_flags = set(
            (baseline.get("mechanical") or {}).get("flags") or []
        )
        if (
            "suspicious-length-ratio" not in baseline_flags
            and _has_suspicious_length_ratio(
                baseline.get("source"), operation["replacement"]
            )
        ):
            warnings.append(
                "approved correction projects a non-blocking mechanical flag: "
                f"{operation['identity']} suspicious-length-ratio"
            )
    report = {
        "schema": "rpgmaker-qa-correction-dry-run-v1",
        "created_at": _utc_now(),
        "valid": True,
        "operation_count": len(preview),
        "file_count": len(documents),
        "warnings": warnings,
        "operations": preview,
    }
    _atomic_write_json(root / report_name, report)
    return report


def _render_json_like(raw: bytes, document: Any) -> bytes:
    """Render JSON using the file's existing BOM, indentation, and final newline."""
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    decoded = raw.decode("utf-8-sig")
    indent_match = re.search(r"\n([ \t]+)[\"\[\]{}]", decoded)
    indent: int | str | None
    if indent_match:
        token = indent_match.group(1)
        indent = token if "\t" in token else len(token)
    else:
        indent = None
    rendered = json.dumps(
        document,
        ensure_ascii=False,
        indent=indent,
        separators=(",", ":") if indent is None else None,
    )
    if decoded.endswith("\r\n"):
        rendered = rendered.replace("\n", "\r\n") + "\r\n"
    elif decoded.endswith("\n"):
        rendered += "\n"
    payload = rendered.encode("utf-8")
    return (b"\xef\xbb\xbf" + payload) if has_bom else payload


class RegressionError(ValueError):
    """An apply the post-apply regression rolled back: each failed
    correction's reason by its finding, and the errors that name none."""

    def __init__(self, failed: dict[str, str], general: list[str]) -> None:
        self.failed, self.general = failed, general
        super().__init__(self.describe({}))

    def describe(self, names: dict[str, str]) -> str:
        """The error naming each failed correction as *names* gives it, such
        as the sentence the user reads for it, or else by its finding."""
        reasons = [
            (f"\u201c{names[finding]}\u201d" if names.get(finding) else finding)
            + f" {reason}"
            for finding, reason in self.failed.items()
        ] + self.general
        return (
            "QA regression failed; all game-file changes were rolled back: "
            + "; ".join(reasons[:3])
            + (f"; and {len(reasons) - 3} more" if len(reasons) > 3 else "")
        )


def apply_loaded_correction_map(
    root: Path,
    task: dict[str, Any],
    correction_map: dict[str, Any],
    before: dict[str, Any],
    *,
    dry_run_name: str,
    regression_name: str,
) -> dict[str, Any]:
    """Apply one validated map atomically and roll back on regression failure,
    raising RegressionError."""
    _dry_run_loaded_correction_map(root, task, correction_map, dry_run_name)
    data_root = Path(task["data_root"]).resolve()
    by_file: dict[str, list[dict]] = defaultdict(list)
    for operation in correction_map["operations"]:
        by_file[operation["file"]].append(operation)
    originals: dict[Path, bytes] = {}
    rendered: dict[Path, bytes] = {}
    applied = 0
    for filename, operations in sorted(by_file.items()):
        path = (data_root / filename).resolve()
        if data_root not in path.parents or not path.is_file() or path.is_symlink():
            raise ValueError(f"Unsafe correction target: {path}")
        raw = path.read_bytes()
        originals[path] = raw
        document = json.loads(raw.decode("utf-8-sig"))
        keep_corrected_texts(document, operations, task_rules(task))
        for operation in operations:
            for pointer, replacement in _operation_writes(document, operation):
                _set_pointer(document, pointer, replacement)
            applied += 1
        rendered[path] = _render_json_like(raw, document)
    temporaries: dict[Path, Path] = {}
    replaced: list[Path] = []
    try:
        for path, raw in rendered.items():
            handle, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".qa.tmp", dir=path.parent
            )
            temporary = Path(temporary_name)
            with os.fdopen(handle, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            json.loads(temporary.read_text(encoding="utf-8-sig"))
            temporaries[path] = temporary
        for path, temporary in temporaries.items():
            system.replace(temporary, path)
            replaced.append(path)
    except Exception:
        for path in replaced:
            rollback = path.with_name(path.name + ".qa.rollback")
            rollback.write_bytes(originals[path])
            system.replace(rollback, path)
        raise
    finally:
        for temporary in temporaries.values():
            system.unlink(temporary, ignore_errors=True)
    regression = _regression_check_loaded(task, before, correction_map)
    if not regression["valid"]:
        for path, raw in originals.items():
            rollback = path.with_name(path.name + ".qa.rollback")
            rollback.write_bytes(raw)
            system.replace(rollback, path)
        regression["rolled_back"] = True
        _atomic_write_json(root / regression_name, regression)
        # The report is written to the app's disposable copy, so the reason
        # travels in the error.
        raise RegressionError(regression["failed"], regression["general"])
    regression["applied_operations"] = applied
    _atomic_write_json(root / regression_name, regression)
    return regression


def _regression_check_loaded(
    task: dict[str, Any],
    before: dict[str, Any],
    corrections: dict[str, Any] | None,
) -> dict[str, Any]:
    # Read as the task's inventory was, whichever rules version made it.
    rules = task_rules(task)
    after = build_manifest(task["data_root"], task["focus"], rules)
    validation = verify_manifest(task["data_root"], after, rules)
    before_records = {item["identity"]: item for item in before["records"]}
    # A line Assistant-led's writer split since the task read it is the line
    # it reviewed, so its corrections still apply and undo.
    after_records = _as_read(before_records, after["records"])
    errors = list(validation.get("errors") or [])
    warnings = []
    if set(before_records) != set(after_records):
        errors.append("source identity coverage changed after corrections")
    for identity in sorted(set(before_records) & set(after_records)):
        if before_records[identity]["source_sha256"] != after_records[identity]["source_sha256"]:
            errors.append(f"preserved source changed: {identity}")
    # The errors as the user reads them: a failed correction once by its
    # finding, however many lines it changes, and these as they are.
    general = list(errors)
    failed: dict[str, str] = {}
    if corrections is not None:
        for operation in corrections.get("operations") or []:
            header = operation.get("kind") == "show-text"
            if header and not operation["identity"]:
                # A header without a nameplate record, read against the name
                # it held when reviewed, which an undo puts back.
                reviewed = operation[
                    "replacement" if corrections.get("mode") == "undo" else "expected"
                ]
                for problem in nameplate_problems(
                    None, operation["replacement"][4], reviewed[4]
                ):
                    errors.append(
                        f"approved correction {problem}: {operation['finding_id']}"
                    )
                    failed.setdefault(operation["finding_id"], problem)
                continue
            record = after_records.get(operation["identity"])
            expected = operation["replacement"][4] if header else operation["replacement"]
            if record is None or record["live"] != expected:
                errors.append(f"approved correction is missing: {operation['identity']}")
                failed.setdefault(operation["finding_id"], "was not written")
                continue
            before_record = before_records.get(operation["identity"])
            if before_record is None:
                # Coverage changed, which is an error above.
                continue
            # The text QA reviewed, flagged by the current rules as the
            # correction is, whichever rules made its inventory.
            introduced = introduced_flags(
                record["source"], before_record["live"], record["live"],
                record.get("event_code"), operation.get("allowed_flags") or (),
            )
            warning_flags = sorted(introduced & APPROVED_NONBLOCKING_MECHANICAL_FLAGS)
            blocking_flags = sorted(introduced - APPROVED_NONBLOCKING_MECHANICAL_FLAGS)
            if warning_flags:
                warnings.append(
                    "approved correction introduced non-blocking mechanical flags: "
                    f"{operation['identity']} " + ", ".join(warning_flags)
                )
            if blocking_flags:
                details = _flag_details(blocking_flags, record["source"], record["live"])
                errors.append(
                    "approved correction introduced mechanical flags: "
                    f"{operation['identity']} " + details
                )
                failed.setdefault(operation["finding_id"], f"introduces {details}")
    return {
        "schema": REGRESSION_SCHEMA,
        "created_at": _utc_now(),
        "valid": not errors,
        "errors": errors,
        "failed": failed,
        "general": general,
        "warnings": warnings,
        "before_manifest_sha256": before["content_sha256"],
        "after_manifest_sha256": after["content_sha256"],
        "records_checked": len(after_records),
    }
