"""Read-only, project-owned process evidence and exact retained payloads."""

import json
import math
import re
import sqlite3
import threading
from collections import OrderedDict
from contextlib import closing
from functools import lru_cache
from itertools import chain
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dazedtl.freshness import Digests, signature, signature_settled
from dazedtl.translation.files import digest, live_path, read_json

# Provider Batch statuses after which a Batch takes no more work.
BATCH_ENDED = {"completed", "ended", "failed", "expired", "cancelled", "canceled"}
# The states a run's worker leaves it in for good; any other is still working.
RUN_ENDED = frozenset({"complete", "failed", "stopped", "interrupted", "canceled"})

# The engine's names pass translates the speakers of every file in one list and
# records its requests under this name (engine util/speakers.NAMES_FILE).
NAMES_FILE = "speakers"
# The version of the billed items a run's evidence ledger keeps in the `paid`
# column of its requests and Batch results (paid_record): version 1 holds the
# file that pays for the item, its input and output tokens, the billed usage
# it was priced from and its cost, priced in the worker as it counted it
# (engine util/translation record_paid). Ledgers of runs started before keep
# no items for what they paid then; their saved receipts stand for it.
PAID_USAGE = 1


# The last read of the most recently used evidence files, one entry per file
# that a change replaces: keyed by its stamp as well, every change to a large
# queue kept another full copy until newer reads pushed it out.
_FILES: OrderedDict[str, tuple[tuple, Any]] = OrderedDict()
_FILES_KEPT = 8
_FILES_LOCK = threading.Lock()


def _read_cached(path, stamp):
    """A JSON file read once per change; ``stamp`` is its ``file_stamp``."""
    with _FILES_LOCK:
        kept = _FILES.pop(path, None)
        if kept is not None and kept[0] == stamp:
            _FILES[path] = kept
            return kept[1]
    # The stale copy is already released, so a large file is not held twice.
    del kept
    value = _read(path)
    # A file younger than one clock tick may change without a new stamp.
    if signature_settled(stamp):
        with _FILES_LOCK:
            _FILES.pop(path, None)
            _FILES[path] = (stamp, value)
            while len(_FILES) > _FILES_KEPT:
                _FILES.popitem(last=False)
    return value


def _read(path):
    # A request queue grows with the game: about 26 KB per request, 107 MB
    # for a 970-map game.
    return read_json(path)


def saved(root, name):
    path = Path(root) / "log" / name
    if not path.exists():
        return {}
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Saved process evidence must stay inside the run workspace.")
    return _read_cached(str(path), file_stamp(path))


def evidence_root(root):
    path = Path(root) / "plan.json"
    if path.is_file():
        plan = _read_cached(str(path), file_stamp(path))
        if plan.get("batch_link"):
            from desktop.backend.batches import batch_root

            return batch_root(root, plan)
    return Path(root)


def ledger(root):
    path = Path(root) / "log/dazedtl-process.sqlite3"
    if not path.is_file():
        return None
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Saved process evidence cannot follow symbolic links.")
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)


def file_stamp(path):
    return signature(path.stat())


def ledger_stamp(root):
    path = Path(root) / "log/dazedtl-process.sqlite3"
    signatures: list[tuple | None] = [file_stamp(path)]
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.is_symlink():
            raise ValueError("Saved process evidence cannot follow symbolic links.")
        try:
            signatures.append(file_stamp(sidecar))
        except FileNotFoundError:
            signatures.append(None)
    return tuple(signatures)


_DIGESTS = Digests()


def _verified_digest(path):
    """A file's digest, read again only after it changed."""
    return _DIGESTS.file(path, Path(path).stat())


def consumed_files(root, *, allow_mismatches=False):
    """Prove local Batch completion without claiming per-request validation.

    Native cleanup may leave preparation-only ledger rows. Terminal provider
    history plus a bound completed-file receipt settles those old requests;
    a missing/changed output or native mismatch must keep its recovery guard.
    This does not exclude the file from later parsing or translate new text.
    allow_mismatches verifies retained partial output only for exact per-request
    reconciliation; it must never establish whole-file completion.
    """
    root = Path(root)
    history = saved(evidence_root(root), "batch_history.json").get("batches", [])
    if not history or not all(
        batch.get("status") == "consumed" and batch.get("api_status") in BATCH_ENDED
        for batch in history
    ):
        return frozenset()
    try:
        job_path = live_path(root, "job.json")
        plan_path = live_path(root, "plan.json")
        job = _read_cached(str(job_path), file_stamp(job_path))
        if (
            job.get("mode") != "batch"
            or job.get("status") != "complete"
            or job.get("plan_hash") != _verified_digest(plan_path)
        ):
            return frozenset()
        plan = _read_cached(str(plan_path), file_stamp(plan_path))
        if (
            plan.get("mode") != "batch"
            or plan.get("batch_link")
            or set(job.get("files", [])) != set(plan.get("selected", []))
        ):
            return frozenset()
        complete = set(job.get("completed", [])) & set(plan.get("selected", []))
        complete -= set(job.get("errors", {}))
        if not allow_mismatches:
            complete -= set(job.get("mismatches", {}))
        verified = set()
        for name in complete:
            path = live_path(root, "translated/" + name, exists=False)
            if path.is_file() and job.get("outputs", {}).get(name) == _verified_digest(
                path
            ):
                verified.add(name)
        return frozenset(verified)
    except OSError, ValueError, KeyError:
        return frozenset()


def ledger_records(root, filename=None):
    """The ledger's requests in order; `filename` reads only that file's,
    numbered among themselves."""
    path = Path(root) / "log/dazedtl-process.sqlite3"
    if not path.is_file():
        return None
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Saved process evidence cannot follow symbolic links.")
    history = saved(evidence_root(root), "batch_history.json").get("batches", [])
    consumed = bool(history) and all(
        batch.get("status") == "consumed" for batch in history
    )
    stamp = ledger_stamp(root)
    rows = _ledger_records(str(root), stamp, consumed, filename)
    if rows is None:
        return None
    # Recovered rejections number the whole ledger.
    if not consumed and filename is None:
        from .live_validation import reconcile

        rows = reconcile(root, rows, stamp)
    complete = consumed_files(root) if consumed else frozenset()
    return [
        {**row, "state": "saved"}
        if row["filename"] in complete
        and row["state"] in {"prepared", "uncertain", "received"}
        else row
        for row in rows
    ]


# Each run's ledger summary, one entry per run that is rebuilt when its ledger
# changes. Rows keep what request rows and summaries show; request and
# provider bodies stay in the ledger until an exact payload is read.
_LEDGERS = Digests(limit=8)
_FIELDS = (
    "id",
    "params",
    "state",
    "error",
    "usage",
    "sources",
    "filename",
    "response",
    "raw_response",
    "clarification_of",
    "retry_of",
    "kept_lines",
    "lines",
)


def ledger_pages(connection, fields, *, filename=None, ids=None, page=256):
    """The ledger's requests in id order with these columns, NULL where an
    older ledger lacks one: all, only ``filename``'s or only ``ids``. A page
    is read at a time, so the caller's work holds no read lock that would
    keep the run's worker from recording its requests."""
    names = {row[1] for row in connection.execute("PRAGMA table_info(requests)")}
    columns = ",".join(name if name in names else "NULL" for name in fields)
    if ids is not None:
        ids = sorted(ids)
        for start in range(0, len(ids), page):
            chunk = ids[start : start + page]
            yield from connection.execute(
                f"SELECT {columns} FROM requests WHERE id IN "
                f"({','.join('?' * len(chunk))}) ORDER BY id",
                chunk,
            ).fetchall()
        return
    last = None
    while True:
        rows = connection.execute(
            f"SELECT id,{columns} FROM requests WHERE "
            + ("1" if last is None else "id>?")
            + ("" if filename is None else " AND filename=?")
            + " ORDER BY id LIMIT ?",
            ([] if last is None else [last])
            + ([] if filename is None else [filename])
            + [page],
        ).fetchall()
        for row in rows:
            yield row[1:]
        if len(rows) < page:
            return
        last = rows[-1][0]


def _ledger_records(root, signature, consumed, filename=None):
    key = (root, consumed, filename)
    rows = _LEDGERS.get(key, signature)
    if rows is None:
        rows = _read_ledger(root, consumed, filename)
        if rows is not None:
            _LEDGERS.put(key, signature, rows)
    return rows


def _read_ledger(root, consumed, filename):
    from dazedtl.translation import derived
    from dazedtl.translation.refusals import RULES_VERSION, is_clarification, refused

    connection = ledger(root)
    if connection is None:
        return None
    with closing(connection):
        names = {row[1] for row in connection.execute("PRAGMA table_info(requests)")}
        if not names:
            return None  # A worker opens the file before creating its tables.
        if filename is not None and "filename" not in names:
            return []
        validated = {}
        if (
            consumed
            and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='validated_items'"
            ).fetchone()
        ):
            validated = {
                key: (source, json.loads(response))
                for key, source, response in connection.execute(
                    "SELECT identity,source,response FROM validated_items"
                )
            }
        # Refusal verdicts are kept beside the ledger, by the response and
        # its sources: reading every line of every response again took most
        # of a restart's read of a long run. Like the rows, they are read
        # again with the ledger instead of staying in memory.
        verdicts = derived.Store(Path(root) / "log" / derived.NAME)
        section, used = f"refusals/{RULES_VERSION}", set()
        # A page at a time: a long run's bodies are never all in memory.
        result, signatures = [], []
        for values in ledger_pages(connection, _FIELDS, filename=filename):
            entry: dict[str, Any] = dict(zip(_FIELDS, values))
            for key in (
                "params",
                "error",
                "usage",
                "sources",
                "response",
                "raw_response",
                "kept_lines",
                "lines",
            ):
                entry[key] = json.loads(entry[key]) if entry[key] is not None else None
            params = entry.pop("params")
            raw = entry.pop("raw_response")
            source = entry["source"] = source_values(params)
            keys = entry["sources"] or []
            # Older Batch workers cleared raw responses after consume. Recover
            # only exact native-validated source identities from this same
            # saved run. Never present this local translation as an original
            # provider body.
            if (
                consumed
                and entry["response"] is None
                and source
                and len(keys) == len(source)
                and all(
                    key in validated and validated[key][0] == text
                    for key, text in zip(keys, source.values())
                )
            ):
                entry.update(
                    state="validated",
                    response=[validated[key][1] for key in keys],
                    responseOrigin="validated",
                )
            elif consumed and entry["state"] == "prepared":
                entry["state"] = "uncertain"
            # Whether the provider's own body was saved; exact payloads read it.
            entry["raw"] = raw is not None
            if raw is None and entry["response"] is not None:
                entry.setdefault(
                    "responseOrigin",
                    "validated" if isinstance(entry["response"], list) else None,
                )
            # Older workers could accept a refusal that happened to fit the
            # schema. Flag the saved output without rewriting history or
            # claiming it was fixed.
            response = raw or entry["response"]
            if isinstance(response, list):
                response = {"text": json.dumps(response, ensure_ascii=False)}
            elif isinstance(response, dict) and "content" in response:
                response = {**response, "text": response["content"]}
            entry["provider_refusal"] = False
            if response is not None:
                verdict = digest(derived.key(response, source or {}).encode())
                used.add(verdict)
                entry["provider_refusal"] = verdicts.get(section, verdict)
                if not isinstance(entry["provider_refusal"], bool):
                    entry["provider_refusal"] = refused(response, source or {})
                    verdicts.put(section, verdict, entry["provider_refusal"])
            if entry["state"] != "rejected" and entry["provider_refusal"]:
                entry.update(
                    state="rejected",
                    error={
                        "message": "The provider declined this request. Review any previously saved output before applying it."
                    },
                )
            messages = params.get("messages") or []
            asks = bool(messages) and is_clarification(messages[-1])
            signatures.append(
                (
                    request_signature(entry, {**params, "messages": messages[:-1]})
                    if asks
                    else None,
                    request_signature(entry, params)
                    if entry["provider_refusal"]
                    else None,
                )
            )
            result.append(entry)
    if filename is None:
        verdicts.keep(section, used)
    verdicts.save()
    link_clarifications(result, signatures)
    link_retries(result)
    return result


def request_signature(row, params):
    return digest([row["filename"], row["sources"], params])


def link_clarifications(rows, signatures):
    """Link display attempts only; historical ambiguity never merges requests.

    ``signatures`` holds each row's request signatures: without its final
    message when the row asks for a clarification, and whole when the
    provider refused it, else None."""
    identities, originals, refusals = {}, {}, {}
    used = set()
    for index, row in enumerate(rows):
        parent_signature, own = signatures[index]
        if parent_signature is not None:
            if row.get("clarification_of") is not None:
                parent = identities.get(row["clarification_of"])
                candidates = (
                    [parent]
                    if parent is not None and refusals.get(parent) == parent_signature
                    else []
                )
            else:
                candidates = originals.get(parent_signature, [])
            if len(candidates) == 1 and candidates[0] not in used:
                row["clarificationOf"] = candidates[0]
                used.add(candidates[0])
        identities[row["id"]] = index
        if row["provider_refusal"] and "clarificationOf" not in row:
            refusals[index] = own
            originals.setdefault(own, []).append(index)


def link_retries(rows):
    """Link validation retries to the first attempt at the same lines.

    Runs record that attempt. Older runs only marked attempts that a later
    validated response replaced, so each of those leads the following attempts
    at its lines, through the one that replaced it. The link is presentation
    only: receipt indices, submission guards and billed usage stay with each
    attempt.
    """
    positions = {row["id"]: index for index, row in enumerate(rows)}

    def lines(row):
        return json.dumps(
            [row["filename"], row["sources"] or row["source"]],
            ensure_ascii=False,
            sort_keys=True,
        )

    replaced = {}
    for index, row in enumerate(rows):
        key = lines(row)
        first = positions.get(row["retry_of"], replaced.get(key))
        if (
            first is not None
            and first < index
            and lines(rows[first]) == key
            and "clarificationOf" not in row
        ):
            row["retryOf"] = first
        if (row["error"] or {}).get("code") == "replaced_response":
            replaced.setdefault(key, row.get("retryOf", index))
        else:
            replaced.pop(key, None)


def attempt_root(rows, index):
    """The first attempt of a request across clarifications and retries."""
    row = rows[index]
    parent = row.get("clarificationOf", row.get("retryOf"))
    return index if parent is None else attempt_root(rows, parent)


def queue(root):
    from .batch_evidence import ARCHIVE, joined, merge

    root = evidence_root(root)
    for name in ("batch_requests.json", "estimate_requests.json"):
        result = dict(saved(root, name))
        parts = Path(root) / "log" / (name + ".parts")
        if parts.exists():
            if parts.is_symlink() or not parts.is_dir():
                raise ValueError("Saved request fragments must be a regular directory.")
            for path in sorted(parts.iterdir()):
                # A fragment still being written is a temporary file, which
                # the engine's own reader skips too.
                if path.name.endswith(".tmp"):
                    continue
                if path.suffix != ".json" or path.is_symlink():
                    raise ValueError("Saved request fragments are invalid.")
                for key, value in _read_cached(str(path), file_stamp(path)).items():
                    # Another file's copy of a request joins its files, as
                    # the engine's own reader joins them.
                    kept = joined(result[key], value) if key in result else value
                    if kept is None:
                        raise ValueError(
                            "Saved request fragments conflict; no submission was made."
                        )
                    result[key] = kept
        if name == "batch_requests.json":
            result = merge(saved(root, ARCHIVE).get("requests", {}), result)
        if result:
            return result
    return {}


def batch_results(root):
    from .batch_evidence import ARCHIVE
    from .batch_refusals import effective_results

    root = evidence_root(root)
    current = saved(root, "batch_results.json")
    return effective_results(
        root, saved(root, ARCHIVE).get("results", {}), current.get("results", current)
    )


def batch_state(root):
    from .batch_evidence import ARCHIVE

    root = evidence_root(root)
    previous, current = (
        saved(root, ARCHIVE).get("state", {}),
        saved(root, "batch_state.json"),
    )
    manifests = {batch["id"]: batch for batch in previous.get("batches", [])}
    manifests.update({batch["id"]: batch for batch in current.get("batches", [])})
    return {**previous, **current, "batches": list(manifests.values())}


def clean_message(value, secret="", *, limit: int | None = 2000):
    text = str(value or "")
    if secret:
        text = text.replace(secret, "[credential removed]")
    text = re.sub(
        r"(?i)(Bearer\s+|api[_-]?key[=: ]+)[^\s,;]+", r"\1[credential removed]", text
    )
    text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[credential removed]", text)
    return text[:limit]


def source_values(params):
    """The lines a request translates by reply key, read from its JSON
    payload, or a PLaMo document's own (compatibility/plamo); None when it
    holds none."""
    from .plamo import sources

    lines = sources(params)
    if lines is not None:
        return lines
    for message in reversed(params.get("messages", [])):
        content = message.get("content", "")
        if isinstance(content, list):
            content = "\n".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )
        if not isinstance(content, str):
            continue
        for match in re.finditer(r"\{", content):
            try:
                value, _ = json.JSONDecoder().raw_decode(content[match.start() :])
                if (
                    isinstance(value, dict)
                    and value
                    and all(
                        re.fullmatch(r"Line\d+", key) and isinstance(text, str)
                        for key, text in value.items()
                    )
                ):
                    return value
            except ValueError:
                pass
    return None


def file_receipt(line, files):
    """Interpret the same per-file receipt used by Qt, never a total/estimate,
    as ``(file, figures)``, or None. Figures are its tokens, cost and
    seconds."""
    line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(line))
    match = re.match(
        r"^\s*(.+?):\s.*?\[Input:\s*(\d+)\].*?\[Output:\s*(\d+)\].*?\[Cost:\s*\$([\d,.]+)\].*?\[([\d.]+)s\]",
        line,
    )
    if not match or match[1].strip() not in files:
        return None
    try:
        cost, seconds = float(match[4].replace(",", "")), float(match[5])
        if not all(math.isfinite(value) and value >= 0 for value in (cost, seconds)):
            return None
        figures = {
            "input": int(match[2]),
            "output": int(match[3]),
            "cost": cost,
            "seconds": seconds,
        }
        return match[1].strip(), figures
    except ValueError:
        return None


def file_metric(line, files):
    receipt = file_receipt(line, files)
    return {receipt[0]: receipt[1]} if receipt else {}


def paid_record(file, figures):
    """A billed item as a run's evidence ledger keeps it (PAID_USAGE): the
    *file* that pays for it, with the *figures* the worker counted it with
    (engine util/translation record_paid)."""
    return json.dumps(
        {
            "version": PAID_USAGE,
            "file": file,
            "input": int(figures["input"]),
            "output": int(figures["output"]),
            "cost": float(figures["cost"]),
            "usage": figures["usage"],
        },
        ensure_ascii=False,
    )


def paid_receipts(root):
    """What the evidence ledger of the run in *root* counted for each file,
    and for its names passes under NAMES_FILE, as ``{"input", "output",
    "cost"}``: each billed item once, by the file that pays for it, a Live
    response's as it arrived and a Batch result's at its first read in the
    run, however the file ended."""
    if not _has_ledger(root):
        return {}
    return {
        name: dict(figures)
        for name, figures in _paid_receipts(str(root), ledger_stamp(root)).items()
    }


@lru_cache(maxsize=8)
def _paid_receipts(root, stamp):
    connection = ledger(root)
    if connection is None:
        return {}
    result: dict[str, dict[str, Any]] = {}
    with closing(connection):
        for table in ("requests", "batch_validation"):
            fields = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if "paid" not in fields:
                continue
            for name, tokens_in, tokens_out, cost in connection.execute(
                "SELECT json_extract(paid,'$.file'),"
                "SUM(json_extract(paid,'$.input')),"
                "SUM(json_extract(paid,'$.output')),"
                f"SUM(json_extract(paid,'$.cost')) FROM {table} "
                "WHERE paid IS NOT NULL AND json_extract(paid,'$.version')=? GROUP BY 1",
                (PAID_USAGE,),
            ):
                if not isinstance(name, str):
                    continue
                figures = result.setdefault(
                    name, {"input": 0, "output": 0, "cost": 0.0}
                )
                figures["input"] += int(tokens_in or 0)
                figures["output"] += int(tokens_out or 0)
                figures["cost"] += float(cost or 0)
    return result


def record_seconds(job, name, seconds):
    """Keep the seconds a run's attempts spent on one of its files, or on its
    names passes under NAMES_FILE, as its worker reported them (engine
    util/translation_task _record_seconds)."""
    if name in (*job.get("files", []), NAMES_FILE):
        job.setdefault("file_seconds", {})[name] = seconds


def saved_receipts(root, job):
    """The receipts the run in *root* saved before its evidence ledger counted
    paid usage, which are never rewritten: those its worker reported and,
    for a run without a ledger (settings/preferences GENERATION_PARAMETERS),
    those its log retained from before receipts were saved."""
    receipts = {}
    if job.get("mode") in {"translate", "offline"} and not _has_ledger(root):
        for line in job.get("log", []):
            receipts.update(file_metric(line, job.get("files", [])))
    return {**receipts, **job.get("file_metrics", {})}


def _has_ledger(root):
    return (Path(root) / "log/dazedtl-process.sqlite3").is_file()


def file_receipts(root, job):
    """Each file's receipt in the run in *root*, and its names passes' under
    NAMES_FILE, by the run's one rule (engine util/translation_task
    run_receipts): its saved receipts, what its evidence ledger counted and
    the seconds its attempts spent. A run without a ledger keeps its saved
    receipts."""
    from util.translation_task import run_receipts

    receipts = saved_receipts(root, job)
    if _has_ledger(root):
        receipts = run_receipts(
            receipts, paid_receipts(root), job.get("file_seconds", {})
        )
    files = {*job.get("files", []), NAMES_FILE}
    return {name: figures for name, figures in receipts.items() if name in files}


def file_metrics(root, job):
    """The cost and processing time shown for each file; the names pass is
    the run's, not a file's."""
    return {
        name: {"cost": figures.get("cost", 0), "seconds": figures.get("seconds", 0)}
        for name, figures in file_receipts(root, job).items()
        if name != NAMES_FILE
    }


@lru_cache(maxsize=32)
def _prepared_files(root, signature):
    connection = ledger(root)
    if connection is None:
        return None
    with closing(connection):
        columns = {row[1] for row in connection.execute("PRAGMA table_info(requests)")}
        if not {"filename", "sources"}.issubset(columns):
            return None
        rows = connection.execute(
            "SELECT DISTINCT filename, sources IS NOT NULL FROM requests"
        ).fetchall()
    return (
        frozenset(name for name, _ in rows) - {NAMES_FILE}
        if all(name and recorded for name, recorded in rows)
        else None
    )


def translatable_files(root):
    """Files in which an estimate found source text, including fully reused text.

    Without the list, or with text not bound to a file, no file is cleared.
    """
    if not (Path(root) / "log/dazedtl-process.sqlite3").is_file():
        return None
    return _translatable_files(str(root), ledger_stamp(root))


def nothing_to_translate(root, job):
    """A finished estimate found no source text in any of its files."""
    if (
        job.get("mode") != "estimate"
        or job.get("status") != "complete"
        or job.get("errors")
        or job.get("mismatches")
    ):
        return False
    try:
        found = translatable_files(root)
    except OSError, ValueError, sqlite3.Error:
        return False
    return found is not None and not found


@lru_cache(maxsize=256)
def _translatable_files(root, signature):
    connection = ledger(root)
    if connection is None:
        return None
    with closing(connection):
        if not connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='translatable_files'"
        ).fetchone():
            return None
        names = [
            name
            for (name,) in connection.execute("SELECT filename FROM translatable_files")
        ]
    return frozenset(names) if all(names) else None


def no_request_files(root, job, items):
    """Negative file evidence needs a finished, fully instrumented collection.

    Keep all builder file identities, including callers sharing a deduplicated
    request. A missing queue filename alone never proves that a file was skipped.
    """
    phase = str(job.get("phase", ""))
    if job.get("mode") != "batch":
        return []
    complete = phase.startswith("poll") or phase in {
        "collect_done",
        "submit",
        "consume",
        "done",
        "no_work",
    }
    if not complete and batch_state(root).get("status") not in {
        "submitted",
        "partially_submitted",
        "fetched",
    }:
        return []
    root = Path(root)
    plan_path, ledger_path = root / "plan.json", root / "log/dazedtl-process.sqlite3"
    if not plan_path.is_file() or plan_path.is_symlink() or not ledger_path.is_file():
        return []
    plan = _read_cached(str(plan_path), file_stamp(plan_path))
    from dazedtl.settings.preferences import GENERATION_PARAMETERS

    files = set(job.get("files", []))
    if (
        (plan.get("dazedtl_request_policy") or {}).get("generationParameters")
        != GENERATION_PARAMETERS
        or files != set(plan.get("selected", []))
        or any(
            name not in files
            for item in items
            if not item.get("names")
            for name in request_files(item)
        )
    ):
        return []
    prepared = _prepared_files(str(root), ledger_stamp(root))
    if prepared is None or not prepared.issubset(files):
        return []
    return sorted(
        files
        - prepared
        - {name for item in items for name in request_files(item)}
        - set(job.get("errors", {}))
    )


REQUEST_PAGE = 100


def file_lines(item):
    """Each file's lines in a saved request, in line order. A request
    gathering several files' lines, such as map display names, records the
    files of each line; a name two maps share is a line of both. A Batch
    request several files asked for alike holds lines of each of them."""
    files, lines = item.get("lineFiles"), len(item["source"])
    result = {}
    if isinstance(files, list) and len(files) == lines:
        for names in files:
            for name in names:
                result[name] = result.get(name, 0) + 1
    return result or dict.fromkeys(item.get("servedFiles") or [item["file"]], lines)


def request_files(row):
    """The files a request row's lines belong to, with each one's lines."""
    return row.get("files") or {row.get("file"): row.get("sourceItems", 0)}


def attempts(rows):
    """One row per source request, at its latest attempt.

    Clarifications and validation retries are attempts at the same lines, so
    each joins its first attempt's row while both belong to the same file.
    """
    result, owners = [], {}
    for row in rows:
        first = row.get("clarificationOf", row.get("retryOf"))
        parent = owners.get(first) if first is not None else None
        if parent is not None and parent["file"] == row["file"]:
            parent["indices"].append(row["index"])
            parent["state"] = row["state"]
            parent.pop("providerFinished", None)
            parent.pop("keptLines", None)
            if row.get("keptLines"):
                parent["keptLines"] = row["keptLines"]
            if row.get("providerFinished"):
                parent["providerFinished"] = True
            owners[row["index"]] = parent
            continue
        request = {
            "index": row["index"],
            "indices": [row["index"]],
            "state": row["state"],
            "file": row["file"],
            "sourceItems": row["sourceItems"],
        }
        if row.get("files"):
            request["files"] = row["files"]
        if row.get("providerFinished"):
            request["providerFinished"] = True
        if row.get("keptLines"):
            request["keptLines"] = row["keptLines"]
        result.append(request)
        owners[row["index"]] = request
    return result


def by_file(rows):
    """Each file's requests together, files in the order of their first one."""
    files = {}
    for row in rows:
        files.setdefault(row["file"] or "", []).append(row)
    return [row for group in files.values() for row in group]


def providers(root, requests, batches):
    """Provider receipts in display order, with the request indices they bind.

    Only a receipt's own request keys establish membership; counts and file
    names never assign a request to a Batch.
    """
    indices = {key: index for index, key in enumerate(requests)}
    result = [
        {
            "id": batch["id"],
            "indices": {
                indices[key]
                for key in (batch.get("custom_ids") or {}).values()
                if key in indices
            },
        }
        for batch in batches
    ]
    from .batch_refusals import records as clarification_records

    for record in clarification_records(evidence_root(root)) if batches else []:
        for batch in record["batches"]:
            if batch["id"]:
                result.append(
                    {
                        "id": batch["id"],
                        "clarification": True,
                        "original": record["original_id"],
                        "indices": {
                            indices[item["key"]]
                            for item in batch["items"]
                            if item["key"] in indices
                        },
                    }
                )
    return result


def request_groups(rows, receipts, mode):
    """The inspector's request groups: the Live names pass, each provider
    Batch with its clarifications, then requests never submitted and requests
    without a Batch receipt. Live runs have one group."""
    if mode != "batch":
        return [
            {
                "id": "requests",
                "label": "Requests",
                "batches": [],
                "rows": by_file(attempts(rows)),
            }
        ]
    originals = {row["id"]: row for row in receipts if not row.get("clarification")}
    owners = {
        row["id"]: originals.get(row.get("original"), row)
        if row.get("clarification") and row.get("original")
        else row
        for row in receipts
    }
    groups, assigned = [], set()
    # The names were translated before the Batch was prepared.
    names = [row for row in rows if row.get("names")]
    if names:
        groups.append(
            {
                "id": "names",
                "label": "Names and labels · Live",
                "batches": [],
                "rows": attempts(names),
            }
        )
        assigned.update(row["index"] for row in names)
    for number, owner in enumerate(
        {id(owner): owner for owner in owners.values()}.values(), 1
    ):
        children = [
            row for row in receipts if row is not owner and owners[row["id"]] is owner
        ]
        indices = owner["indices"].union(*(row["indices"] for row in children))
        included = [row for row in rows if row["index"] in indices]
        assigned.update(row["index"] for row in included)
        groups.append(
            {
                "id": owner["id"],
                "label": f"Batch {number}"
                + (" · Clarification" if owner.get("clarification") else ""),
                "batches": [owner["id"], *(row["id"] for row in children)],
                # Attempts keep the order of their first request.
                "rows": attempts(included),
            }
        )
    remaining = [row for row in rows if row["index"] not in assigned]
    for identity, label, kept in (
        ("unsent", "Not submitted", True),
        ("unlinked", "Requests without a batch receipt", False),
    ):
        chosen = [
            row for row in remaining if (row["state"] in {"queued", "prepared"}) == kept
        ]
        if chosen:
            groups.append(
                {
                    "id": identity,
                    "label": label,
                    "batches": [],
                    "rows": by_file(attempts(chosen)),
                }
            )
    return groups


def file_requests(requests, receipts):
    """Each file's requests at their latest attempts, for its list row: line
    amounts, states, the first request to inspect, and the provider Batches
    holding its submitted requests."""
    batches = {}
    for receipt in receipts:
        for index in receipt["indices"]:
            batches.setdefault(index, []).append(receipt["id"])
    files = {}
    for row in requests:
        for name, lines in request_files(row).items():
            if not name:
                continue
            entry = files.setdefault(
                name,
                {
                    "first": row["index"],
                    "requests": 0,
                    "lines": 0,
                    "done": 0,
                    "states": [],
                },
            )
            if row["state"] not in entry["states"]:
                entry["states"].append(row["state"])
            if row["state"] != "unused":
                entry["requests"] += 1
                entry["lines"] += lines
                if row["state"] in {"validated", "saved"}:
                    entry["done"] += lines
            if row["state"] == "submitted":
                submitted = {
                    "batches": batches.get(row["indices"][-1], []),
                    "finished": bool(row.get("providerFinished")),
                }
                if submitted not in entry.setdefault("submitted", []):
                    entry["submitted"].append(submitted)
    return files


def attention(requests):
    """The first request of each kind a reader may need: an uncertain
    submission, one still at the provider, and a failed or rejected one.
    Whether a request at the provider is unconfirmed depends on its run."""
    first = {}
    for row in requests:
        for kind, matches in (
            ("uncertain", row["state"] == "uncertain"),
            (
                "submitted",
                row["state"] == "submitted" and not row.get("providerFinished"),
            ),
            ("failed", row["state"] in {"failed", "rejected"}),
        ):
            if matches:
                first.setdefault(kind, row)
        if len(first) == 3:
            break
    return sorted(
        {row["index"]: row for row in first.values()}.values(),
        key=lambda row: row["index"],
    )


def queued_names(root, requests):
    """A Batch queue holds only the Batch's own requests, so the Live names
    pass before it is read from the ledger. Its requests number first, which
    keeps their numbers while collection adds to the queue."""
    return (ledger_records(root, NAMES_FILE) or []) if requests else []


def request_view(root, job):
    """A run's saved requests for display, read once for its observed
    summary and the inspector's request pages."""
    # Read the queue and ledger once: during collection the queue is many
    # fragments, and the summary reuses both.
    requests = queue(root)
    records = ledger_records(root) if not requests else None
    names = queued_names(root, requests)
    from .request_scope import requests as source_requests

    rows = []
    # What an ended Batch left of each line (line_record), which opening a
    # file reads without this queue.
    notes = None
    if job.get("mode") == "batch" and job.get("status") in RUN_ENDED:
        from .line_record import Notes

        notes = Notes(job)

    def add(items, ledger, offset=0):
        for item in items:
            if notes is not None:
                notes.add(item)
            lines = file_lines(item)
            row = {
                "index": item["index"] + offset,
                "state": item["state"],
                "file": next(iter(lines)),
                "sourceItems": len(item["source"]),
            }
            if len(lines) > 1:
                row["files"] = lines
            # Names count toward no file's lines or skipped-file evidence.
            if item["file"] == NAMES_FILE:
                row.update(file=None, names=True)
            if item.get("providerFinished"):
                row["providerFinished"] = True
            if item.get("keptLines"):
                row["keptLines"] = len(item["keptLines"])
            if ledger and item["index"] < len(ledger):
                for key in ("clarificationOf", "retryOf"):
                    if key in ledger[item["index"]]:
                        row[key] = ledger[item["index"]][key] + offset
            if (item.get("error") or {}).get("code") == "replaced_response":
                row["replaced"] = True
            rows.append(row)

    if names:
        add(source_requests(root, job, {}, names), names)
    add(source_requests(root, job, requests, records), records, len(names))
    batches = saved(evidence_root(root), "batch_history.json").get("batches", [])
    receipts = [
        {**receipt, "indices": {index + len(names) for index in receipt["indices"]}}
        for receipt in providers(root, requests, batches)
    ]
    latest = attempts(rows)
    groups = request_groups(rows, receipts, job.get("mode"))
    return {
        "queue": requests,
        "records": records,
        "rows": rows,
        "groups": groups,
        "files": file_requests(latest, receipts),
        "attention": attention(latest),
        "revision": digest(groups)[:16],
        "lines": notes.record() if notes is not None else None,
    }


def issue(row, unconfirmed=False):
    """Whether a request is one Inspect run's Review issues opens: a failed,
    rejected or uncertain one, and with *unconfirmed*, which the inspector
    decides for its run as it labels its requests, one still marked at the
    provider."""
    return row.get("state") in {"failed", "rejected", "uncertain"} or (
        unconfirmed
        and row.get("state") == "submitted"
        and not row.get("providerFinished")
    )


def request_page(view, group=None, index=None, unconfirmed=False):
    """One page of a request group: the group's page holding `index`, else
    the first page of `group` (a Batch or clarification ID), else of the
    first group. For Review issues, which steps through the issues (issue)
    in the order the groups list them: ``issues``, the page's own,
    ``nextIssue``, the first after the page, and ``firstIssue``, the first
    of all."""
    groups = view["groups"]

    def issues(rows):
        return (row["index"] for row in rows if issue(row, unconfirmed))

    every = chain.from_iterable(item["rows"] for item in groups)

    def named(row):
        return group in {row["id"], *row["batches"]}

    def holds(row):
        return any(index in request["indices"] for request in row["rows"])

    holding = [row for row in groups if holds(row)] if index is not None else []
    chosen = next(
        (row for row in holding if named(row)),
        holding[0]
        if holding
        else next((row for row in groups if named(row)), groups[0] if groups else None),
    )
    if chosen is None:
        return {
            "group": None,
            "rows": [],
            "offset": 0,
            "total": 0,
            "previous": None,
            "next": None,
            "issues": [],
            "nextIssue": None,
            "firstIssue": None,
        }
    rows = chosen["rows"]
    position = next(
        (number for number, row in enumerate(rows) if index in row["indices"]), 0
    )
    offset = position - position % REQUEST_PAGE
    page = rows[offset : offset + REQUEST_PAGE]
    later = chain(
        rows[offset + REQUEST_PAGE :],
        *(item["rows"] for item in groups[groups.index(chosen) + 1 :]),
    )
    return {
        "group": chosen["id"],
        "rows": page,
        "offset": offset,
        "total": len(rows),
        "previous": rows[offset - REQUEST_PAGE]["index"] if offset else None,
        "next": rows[offset + REQUEST_PAGE]["index"]
        if offset + REQUEST_PAGE < len(rows)
        else None,
        "issues": list(issues(page)),
        "nextIssue": next(issues(later), None),
        "firstIssue": next(issues(every), None),
    }


def _effort_refusal(root):
    """The one message the provider's refusal of a Guided run's thinking
    effort reads as (settings/effort rejection), with the test of an error
    by the refusal rule the run froze; None for a run that sends no effort."""
    from dazedtl.settings import effort

    plan_path = Path(root) / "plan.json"
    if not plan_path.is_file() or plan_path.is_symlink():
        return None
    plan = _read_cached(str(plan_path), file_stamp(plan_path))
    policy = plan.get("dazedtl_request_policy") or {}
    level, rule = policy.get("thinkingEffort"), policy.get("thinkingEffortRefusals")
    if level is None:
        return None
    message = effort.rejection(plan.get("settings", {}).get("model", ""), level)
    return message, lambda error: effort.rejected(error, level, rule)


def error_messages(root, errors):
    """A run's *errors* as its messages show them, each once: a refusal of
    the run's thinking effort as the one message that says so
    (settings/effort), so a Batch whose requests all failed this way reports
    it once, and a Batch request's stored provider error as it reads
    (provider_responses stored_reason)."""
    from .provider_responses import stored_reason

    refusal = _effort_refusal(root) if errors else None
    return list(
        dict.fromkeys(
            refusal[0] if refusal and refusal[1](error) else stored_reason(error)
            for error in errors
        )
    )


# How a Guided Batch the provider answered no request of ends without a
# reason from its provider.
NO_SUCCESSFUL_RESPONSES = (
    "No successful Batch responses. Use Translate for a fresh estimate of "
    "remaining work."
)


def empty_batch(root):
    """The one message a Guided Batch run ends with when its provider
    answered none of its requests (batch_control no_successful_results),
    whether its worker or the app's monitor ends it: a refusal of the run's
    thinking effort as the one message that says so, as a Live run stops,
    else the provider's reason when it ended every request with the same,
    else that none succeeded. None while some request succeeded, or
    when the run's records can't be read."""
    from .batch_control import no_successful_results
    from .provider_responses import provider_reason

    try:
        if not no_successful_results(root):
            return None
        batches = saved(evidence_root(root), "batch_history.json").get("batches", [])
        errors = [
            str(error.get("message") or "")
            for batch in batches
            for error in batch.get("provider_errors") or []
        ]
        refusal = _effort_refusal(root)
        if refusal is not None and any(refusal[1](error) for error in errors):
            return refusal[0]
        reasons = {provider_reason(error) for error in errors}
        sent = sum(len(batch.get("custom_ids") or {}) for batch in batches)
        if len(errors) == sent and len(reasons) == 1 and None not in reasons:
            return (
                f"The provider ended every request of the Batch with an error: "
                f"{reasons.pop()} Use Translate for a fresh estimate of remaining "
                "work."
            )
        return NO_SUCCESSFUL_RESPONSES
    except OSError, ValueError, TypeError, AttributeError:
        return None


def summary(root, job, view=None):
    if view is None:
        view = request_view(root, job)
    requests = view["queue"]
    batches = saved(evidence_root(root), "batch_history.json").get("batches", [])
    submitted = {
        key for batch in batches for key in batch.get("custom_ids", {}).values()
    }
    duplicate_submissions = sum(
        len(batch.get("custom_ids", {})) for batch in batches
    ) - len(submitted)
    results = batch_results(root)
    failed = sum(
        (batch.get("request_counts") or {}).get("errored") or 0 for batch in batches
    )
    errors = [
        clean_message(error.get("message"))
        for batch in batches
        for error in (batch.get("provider_errors") or [])
        if error.get("message")
    ]
    # Keep errors bound to a request out of run-wide diagnostics. The original
    # aggregate still drives existing outcome/guard calculations.
    run_errors = [
        clean_message(error.get("message"))
        for batch in batches
        for error in (batch.get("provider_errors") or [])
        if error.get("message")
        and (batch.get("custom_ids") or {}).get(error.get("custom_id")) not in requests
    ]
    received = len(results)
    prepared = len(requests)
    validated = None
    usage = None
    uncertain = 0
    records = view["records"]
    if records is not None:
        rows = [(row["state"], row["usage"], row["error"]) for row in records]
        prepared = len(rows)
        received = sum(
            state in {"received", "validated", "rejected"} for state, _, _ in rows
        )
        validated = sum(state == "validated" for state, _, _ in rows)
        failed = sum(state == "failed" for state, _, _ in rows)
        interrupted = job.get("status") in {
            "failed",
            "stopped",
            "interrupted",
            "canceled",
        }
        has_intent = "sources" in {row[1] for row in ledger_columns(root)}
        uncertain = sum(
            state in {"submitted", "uncertain"}
            or (interrupted and not has_intent and state == "prepared")
            for state, _, _ in rows
        )
        errors += [
            clean_message(
                error.get("message")
                or "Provider response unavailable; submission may be uncertain."
            )
            for _, _, error in rows
            if error and error.get("code") != "replaced_response"
        ]
        usages = [value for _, value, _ in rows if value]
        if usages:
            usage = {
                key: sum(value.get(key) or 0 for value in usages)
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
    elif batches:
        usages = [batch["usage"] for batch in batches if batch.get("usage") is not None]
        if usages:
            usage = {
                key: sum(value.get(key) or 0 for value in usages)
                for key in ("input_tokens", "output_tokens")
            }
    from .batch_refusals import records as clarification_records

    clarifications = clarification_records(evidence_root(root)) if batches else []
    for record in clarifications:
        for batch in record["batches"]:
            uncertain += batch["state"] == "sending"
            if batch.get("usage"):
                usage = {
                    key: (usage or {}).get(key, 0) + batch["usage"].get(key, 0)
                    for key in ("input_tokens", "output_tokens")
                }
    items = view["rows"]
    # A request's latest attempt decides whether it was rejected.
    latest = {request["indices"][-1] for request in attempts(items)}
    rejected_items = [
        row for row in items if row["state"] == "rejected" and row["index"] in latest
    ]
    rejected = len(rejected_items)
    unresolved = [row for row in rejected_items if not row.get("replaced")]
    rejected_files = {}
    for row in unresolved:
        for name in request_files(row):
            if name:
                rejected_files[name] = rejected_files.get(name, 0) + 1
    validation_files = set(job.get("mismatches", {})) | set(rejected_files)
    validation_issues = [
        {"file": name, "rejected": rejected_files.get(name)}
        for name in sorted(validation_files)
    ]
    if requests and any(
        row["state"] in {"validated", "saved", "rejected"} for row in items
    ):
        validated = sum(row["state"] in {"validated", "saved"} for row in items)
    uncertain = max(uncertain, sum(row["state"] == "uncertain" for row in items))
    polls = (
        {
            row["id"]: row
            for row in job.get("batch_detail", [])
            if isinstance(row, dict) and row.get("id")
        }
        if isinstance(job.get("batch_detail"), list)
        and str(job.get("phase", "")).startswith("poll")
        else {}
    )
    receipts = []
    for batch in batches:
        current = (
            polls.get(batch["id"], {})
            if batch.get("api_status") not in BATCH_ENDED
            else {}
        )
        status = current.get("api_status") or batch.get("api_status") or "unknown"
        counts = current.get("counts") or batch.get("request_counts") or {}
        cancellation = job.get("dazedtl_batch_cancellations", {}).get(batch["id"])
        if cancellation and status not in BATCH_ENDED:
            status = cancellation["status"]
            if status in BATCH_ENDED:
                counts = cancellation.get("counts") or {}
        receipts.append(
            {
                "id": batch["id"],
                "status": status,
                "provider": batch.get("provider"),
                "canCancel": batch.get("provider") != "openrouter",
                "total": len(batch["custom_ids"])
                if isinstance(batch.get("custom_ids"), dict)
                else None,
                "counts": counts,
            }
        )
    for record in clarifications:
        original = next(
            (batch for batch in batches if batch["id"] == record["original_id"]), {}
        )
        for batch in record["batches"]:
            if batch["id"]:
                receipts.append(
                    {
                        "id": batch["id"],
                        "status": batch.get("api_status", "validating"),
                        "canCancel": original.get("provider") != "openrouter",
                        "provider": original.get("provider"),
                        "total": len(batch["items"]),
                        "counts": batch.get("counts", {}),
                        "clarification": True,
                        "originalBatchId": record["original_id"],
                    }
                )
    billed = [batch.get("usage") or {} for batch in batches] + [
        batch.get("usage") or {}
        for record in clarifications
        for batch in record["batches"]
    ]
    billing = {
        key: sum(
            row[key]
            for row in billed
            if type(row.get(key)) in (int, float)
            and math.isfinite(row[key])
            and row[key] >= 0
        )
        for key in ("openrouter_cost", "upstream_inference_cost")
        if any(
            type(row.get(key)) in (int, float)
            and math.isfinite(row[key])
            and row[key] >= 0
            for row in billed
        )
    }
    return {
        "mode": job.get("mode"),
        "prepared": prepared,
        "resultsUnavailable": job.get("dazedtl_batch_results_error"),
        "billing": billing or None,
        "queueStopped": bool(job.get("dazedtl_batch_stopped")),
        "queueCanContinue": bool(
            job.get("dazedtl_batch_stopped")
            and job.get("status") in {"stopped", "interrupted", "failed"}
        ),
        "resultsCollected": batch_state(root).get("status") == "fetched",
        "sourceItems": sum(
            len(json.loads(entry["payload"])) for entry in requests.values()
        )
        if requests
        else None,
        "submittedItems": sum(
            len(json.loads(requests[key]["payload"]))
            for key in submitted
            if key in requests
        )
        if requests
        else None,
        "submitted": len(submitted)
        if batches or requests
        else sum(row["state"] != "prepared" for row in records)
        if records is not None
        else None,
        "remaining": max(0, len(requests) - len(submitted)) if requests else None,
        "received": received if requests or records is not None else None,
        "validated": validated,
        "validatedFiles": len(
            set(job.get("completed", []))
            - validation_files
            - set(job.get("errors", {}))
        ),
        "rejected": rejected,
        "validationIssues": validation_issues,
        "unused": sum(row["state"] == "unused" for row in items),
        "failed": failed,
        "batches": receipts,
        "noRequestFiles": no_request_files(root, job, items),
        "errors": error_messages(root, errors),
        "runErrors": error_messages(root, run_errors),
        "usage": usage,
        "fileMetrics": file_metrics(root, job),
        # Request rows stay out of observation; the inspector pages them.
        "files": view["files"],
        "groups": [
            {
                **{key: group[key] for key in ("id", "label", "batches")},
                "total": len(group["rows"]),
                "files": len(
                    {
                        name
                        for row in group["rows"]
                        for name in request_files(row)
                        if name
                    }
                ),
                "first": group["rows"][0]["index"] if group["rows"] else None,
            }
            for group in view["groups"]
        ],
        "attention": view["attention"],
        "requestRevision": view["revision"],
        "retryBlocked": bool(
            uncertain
            or any(row["state"] in {"submitted", "received"} for row in items)
            or not items
            and job.get("mode") == "translate"
            and job.get("status") in {"running", "waiting", "interrupted", "stopped"}
        ),
        "uncertain": uncertain,
        "duplicateSubmissions": duplicate_submissions,
        "nextAction": "Use Translate for remaining work with current settings. All saved requests and verified results remain in History.",
    }


# Provider request counts that end a request without a translation.
BATCH_FAILED = (("errored", "failed"), ("expired", "expired"), ("canceled", "canceled"))


def batch_waiting_message(batches):
    """The one line a submitted Batch run shows while it waits on the provider.

    `batches` are the run's Batch rows (`status`, `total`, provider `counts`).
    Every poll loop downloads results only once every Batch in the run has
    ended, so the line says so: until then the files stay untranslated and
    then fill in together."""
    # A clarification re-sends refused requests its original Batch already
    # counts, so only the run's own Batches are counted.
    batches = [row for row in batches if not row.get("clarification")]
    count = len(batches)
    finished = sum(1 for row in batches if row.get("status") in BATCH_ENDED)
    counts = [row.get("counts") or {} for row in batches]

    def requests(key):
        return sum(
            value for row in counts if type(value := row.get(key)) is int and value > 0
        )

    failed = {label: requests(key) for key, label in BATCH_FAILED}
    done = requests("succeeded") + sum(failed.values())
    totals = [row.get("total") for row in batches]
    sent = (
        sum(totals)
        if totals and all(type(total) is int for total in totals)
        else done + requests("processing")
    )
    lost = ", ".join(f"{number} {label}" for label, number in failed.items() if number)
    if count and finished == count:
        ended = (
            "The Batch has finished"
            if count == 1
            else f"{'Both' if count == 2 else f'All {count}'} Batches have finished"
        )
        outcome = f"; of {sent} requests, {lost}" if lost and sent else ""
        return f"{ended}{outcome}. Downloading the results; the files fill in next."
    progress = []
    if sent and any(counts):
        progress.append(
            f"{done} of {sent} requests done" + (f" ({lost})" if lost else "")
        )
    if count > 1:
        progress.append(f"{finished} of {count} Batches finished")
    which = "every Batch finishes" if count > 1 else "the Batch finishes"
    return (
        "Waiting for the provider"
        + (": " + ", ".join(progress) if progress else "")
        + f". Files fill in when {which}."
    )


def phase_feedback(job):
    """Current phase wins over an earlier scan's status and file progress."""
    approval = job.get("approval") or {}
    if job.get("status") == "waiting" and approval.get("kind") == "batch":
        return {
            "message": "Batch requests are ready. Review the cost before submitting.",
            "progress": None,
        }
    if job.get("status") == "waiting" and approval.get("kind") == "speakers":
        return {
            "message": "Speaker check finished. Review unresolved names before translating them.",
            "progress": None,
        }
    if job.get("mode") == "translate":
        process = job.get("process") or {}
        requests = sum(group["total"] for group in process.get("groups") or [])
        if job.get("status") == "complete":
            message = (
                "Translation finished. Review rejected responses before applying the saved output."
                if process.get("validationIssues")
                else "Translation finished. Saved output is ready for review."
            )
            return {
                "phase": "done",
                "message": message,
                "progress": None,
                "itemProgress": None,
            }
        if job.get("status") == "running" and requests:
            # Live requests never finish at the provider without a response,
            # so attention names the first one still waiting there.
            message = (
                "Waiting for the provider response."
                if any(
                    row["state"] == "submitted" for row in process.get("attention", [])
                )
                else "Processing translation responses and saving progress."
            )
            # Keep the worker's current filename for per-file activity. Its
            # native command totals are not translation request percentages.
            return {"phase": "translate", "message": message}
    if job.get("mode") != "batch" or job.get("status") not in {
        "running",
        "waiting",
        "stopped",
        "interrupted",
    }:
        return {}
    phase = str(job.get("phase", ""))
    if phase == "poll_capacity":
        return {
            "message": "Waiting for available Batch token capacity.",
            "progress": None,
        }
    if phase.startswith("poll"):
        batches = (job.get("process") or {}).get("batches", [])
        # The original Batch has ended, so its counts would read as finished.
        if any(
            row.get("clarification") and row.get("status") not in BATCH_ENDED
            for row in batches
        ):
            return {
                "message": "Waiting for the Batch clarification of refused requests.",
                "progress": None,
            }
        return {"message": batch_waiting_message(batches), "progress": None}
    if phase in {"collect", "collect_done", "submit"}:
        return {"message": "Preparing Batch requests locally."}
    if phase == "consume":
        return {
            "message": "Validating received Batch results and saving translated files."
        }
    return {}


def ledger_columns(root):
    connection = ledger(root)
    if connection is None:
        return []
    with closing(connection):
        return connection.execute("PRAGMA table_info(requests)").fetchall()


def token_usage(value):
    """Expose only recorded, finite token counts; missing usage is not zero."""
    if not isinstance(value, dict):
        return None
    aliases = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens"}
    result = {}
    for key in (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "thinking_tokens",
    ):
        count = value.get(key, value.get(aliases.get(key)))
        # bool is an int subclass but never a token count.
        if (
            isinstance(count, (int, float))
            and not isinstance(count, bool)
            and math.isfinite(count)
            and count >= 0
        ):
            result[key] = count
    return result or None


def batch_payload(index, total, entry, custom_id, params, response, state, error=None):
    from util.batch_providers import _openai_batch_body

    provider = entry.get("provider", "openai")
    params = _openai_batch_body(provider, params) if provider != "anthropic" else params
    exact = (
        {
            "custom_id": custom_id,
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": params,
        }
        if provider != "anthropic"
        else {"custom_id": custom_id, "params": params}
    )
    routing = params.get("provider")
    # A Batch names no host or one exclusive host; Live routing preferences,
    # such as require_parameters, belong to an ordinary chat completion.
    if provider == "openrouter" and (
        routing is None or (isinstance(routing, dict) and "only" in routing)
    ):
        from .openrouter_batch import envelope

        params = dict(params)
        params.pop("provider", None)
        exact = envelope(
            params.get("model"), [{"custom_id": custom_id, "body": params}], routing
        )
    return {
        "index": index,
        "total": total,
        "state": state,
        "response": response,
        "error": error,
        "source": json.loads(entry["payload"]),
        "context": entry.get("request_context"),
        "parameters": {
            key: value
            for key, value in params.items()
            if key not in {"messages", "system"}
        },
        "messages": params.get("messages"),
        "system": params.get("system"),
        "exact": exact,
        "usage": token_usage(response),
    }


def kept_lines(lines):
    """The lines a kept response left in their original text, from the
    {line number: reason} the engine's keep_original_lines names."""
    return [
        {"line": f"Line{number}", "reason": reason}
        for number, reason in sorted(lines.items(), key=lambda item: int(item[0]))
    ]


def live_payload(row, index, total):
    params = row["params"]
    return {
        "index": index,
        "total": total,
        "state": row["state"],
        "source": source_values(params),
        "context": None,
        "parameters": {
            key: value
            for key, value in params.items()
            if key not in {"messages", "system"}
        },
        "messages": params.get("messages"),
        "system": params.get("system"),
        "exact": params,
        "error": row["error"],
        "usage": token_usage(row["usage"]),
        "response": row["raw_response"]
        if row["raw_response"] is not None
        else row["response"],
        "translations": row["response"] if row["state"] == "validated" else None,
        "keptLines": kept_lines(row["kept_lines"])
        if row.get("kept_lines") and row["state"] == "validated"
        else None,
        "responseOrigin": row.get("responseOrigin")
        if row["raw_response"] is None or row.get("responseOrigin") == "log"
        else None,
    }


def payload(root, index, job=None, prepared=False):
    """One saved request with its responses. The run's job decides states
    such as an unconfirmed submission, as in the request rows. Prepared
    numbers only the queue, as its submission review counts it, without the
    Live names pass before a Batch."""
    if type(index) is not int or index < 0:
        raise ValueError("Choose a valid request index.")
    return Payloads(root, job, prepared).get(index)


class Payloads:
    """A run's saved requests as payload reads each, reading what they share,
    such as the run's request rows and Batch history, once: reading every
    request costs about what reading one does."""

    def __init__(self, root, job=None, prepared=False):
        self.root = root
        self.job = job or {}
        self.requests = queue(root)
        if prepared and not self.requests:
            raise ValueError("This run kept no prepared requests to preview.")
        self.names = [] if prepared else queued_names(root, self.requests)
        self.keys = list(self.requests)
        self.ledger = None
        if self.requests:
            self.total = len(self.names) + len(self.requests)
        else:
            self.ledger = ledger_records(root)
            if self.ledger is None:
                raise ValueError(
                    "Exact payloads were not recorded for this older Live run."
                )
            self.total = len(self.ledger)
        self._shared = None

    def shared(self):
        if self._shared is None:
            from .batch_refusals import records as clarification_records
            from .request_scope import requests as source_requests

            history = saved(evidence_root(self.root), "batch_history.json").get(
                "batches", []
            )
            custom_ids, errors = {}, {}
            for batch in history:
                for custom, value in batch.get("custom_ids", {}).items():
                    custom_ids.setdefault(value, custom)
                for error in batch.get("provider_errors") or []:
                    errors.setdefault(error.get("custom_id"), error)
            self._shared = SimpleNamespace(
                rows={
                    row["index"]: row for row in source_requests(self.root, self.job)
                },
                history=history,
                custom_ids=custom_ids,
                errors=errors,
                clarifications=clarification_records(
                    evidence_root(self.root), details=True
                ),
            )
        return self._shared

    def get(self, index):
        if index < len(self.names):
            return ledger_payload(self.root, self.names, index, self.total)
        if not self.requests:
            return ledger_payload(self.root, self.ledger, index, self.total)
        position = index - len(self.names)
        if position >= len(self.keys):
            raise ValueError("This request is no longer available.")
        key = self.keys[position]
        entry = self.requests[key]
        shared = self.shared()
        row = shared.rows[position]
        history = shared.history
        custom_id = shared.custom_ids.get(key)
        error = shared.errors.get(custom_id) if custom_id is not None else None
        if error is not None:
            from .provider_responses import stored_reason

            # The provider's reason as the run's messages read it, not the
            # Python text of its error object.
            error = {**error, "message": stored_reason(error.get("message"))}
        value = batch_payload(
            index,
            self.total,
            entry,
            custom_id,
            entry["params"],
            row["response"],
            row["state"],
            row.get("error") or error,
        )
        unused = row.get("unused")
        if unused:
            # Link only the requests whose validated responses the file uses.
            unused = {
                **unused,
                "appliedRequests": [
                    number + len(self.names)
                    for number in unused["appliedRequests"]
                    if number in shared.rows
                    and shared.rows[number]["state"] in {"validated", "saved"}
                ],
            }
        value["unused"] = unused
        value["keptLines"] = row.get("keptLines")
        from dazedtl.translation.refusals import MESSAGE, refused

        attempts, responses = [], []
        for record in shared.clarifications:
            matching = [
                (batch, item)
                for batch in record["batches"]
                for item in batch["items"]
                if item["key"] == key
            ]
            if not matching:
                continue
            # Native consume deliberately blanks refusals. Inspect the retained
            # provider receipts, including older runs, without changing acceptance.
            if key in record["original_responses"]:
                original = record["original_responses"][key]
                declined = refused(original, json.loads(entry["payload"]))
                original_id = next(
                    (
                        custom
                        for batch in history
                        if batch.get("id") == record["original_id"]
                        for custom, value in batch.get("custom_ids", {}).items()
                        if value == key
                    ),
                    None,
                )
                detail = batch_payload(
                    index,
                    self.total,
                    entry,
                    original_id,
                    entry["params"],
                    original,
                    "rejected" if declined else "received",
                    {"message": MESSAGE} if declined else None,
                )
                responses.append(
                    {
                        "kind": "original",
                        "batchId": record["original_id"],
                        "response": original,
                        "payload": detail,
                    }
                )
            for batch, item in matching:
                attempts.append(item)
                response = batch.get("responses", {}).get(key)
                state = (
                    row["state"]
                    if response is not None
                    else {
                        "pending": "queued",
                        "sending": "uncertain",
                        "submitted": "submitted",
                    }.get(batch["state"], "failed")
                )
                error = row.get("error") if response is not None else None
                detail = batch_payload(
                    index,
                    self.total,
                    entry,
                    item["custom_id"],
                    item["params"],
                    response,
                    state,
                    error,
                )
                responses.append(
                    {
                        "kind": "clarification",
                        "batchId": batch["id"],
                        "response": response,
                        "payload": detail,
                    }
                )
        if attempts:
            value["exact"] = {"original": value["exact"], "clarifications": attempts}
        value["responseAttempts"] = responses
        return value


def ledger_bodies(root, rows):
    """These ledger rows with the request and provider bodies the ledger
    summary leaves out. A body recovered from the run log stays."""
    bodies = {}
    try:
        connection = ledger(root)
        if connection is not None:
            with closing(connection):
                for key, params, response, filename in ledger_pages(
                    connection,
                    ("id", "params", "raw_response", "filename"),
                    ids=[row["id"] for row in rows],
                ):
                    bodies[key] = (
                        json.loads(params),
                        json.loads(response) if response is not None else None,
                        filename,
                    )
    except sqlite3.Error as error:
        raise ValueError("The saved request could not be read.") from error
    result = []
    for row in rows:
        params, raw, filename = bodies.get(row["id"], (None, None, None))
        # A run started over in the same folder numbers its requests anew.
        if (
            params is None
            or filename != row["filename"]
            or source_values(params) != row["source"]
        ):
            raise ValueError("This request is no longer available.")
        result.append({"params": params, "raw_response": raw, **row})
    return result


def ledger_payload(root, rows, index, total):
    """A saved Live request with every attempt at its lines."""
    if index >= len(rows):
        raise ValueError("This request is no longer available.")
    parent = attempt_root(rows, index)
    group = [
        number
        for number in range(parent, len(rows))
        if attempt_root(rows, number) == parent
    ]
    full = dict(zip(group, ledger_bodies(root, [rows[number] for number in group])))
    value = live_payload(full[index], index, total)
    if len(group) > 1:
        value["responseAttempts"] = []
        for number in group:
            detail = live_payload(full[number], number, total)
            value["responseAttempts"].append(
                {
                    "kind": "original"
                    if number == parent
                    else "clarification"
                    if "clarificationOf" in rows[number]
                    else "retry",
                    "response": detail["response"],
                    "payload": detail,
                }
            )
    return value


def provider_details(root, resolve_connection):
    from util import batch_providers

    rows = []
    for batch in saved(evidence_root(root), "batch_history.json").get("batches", []):
        binding = resolve_connection(batch)
        # The SDK client type depends on the recorded provider.
        client: Any = batch_providers.get_client(
            batch["provider"],
            api_key=binding["secret"] or "not-needed",
            api_url=binding["endpoint"],
            max_retries=0,
        )
        if batch["provider"] == "openrouter":
            client.receipt_root = Path(evidence_root(root))
        if hasattr(client, "with_options"):
            options: dict[str, Any] = (
                {"organization": binding["organization"] or None}
                if batch["provider"] in {"openai", "gemini"}
                else {}
            )
            client = client.with_options(timeout=20, max_retries=0, **options)
        try:
            current = batch_providers.retrieve_batch(
                batch["provider"], batch["id"], client=client
            )
            errors = current.get("errors") or []
            if current.get("error_file_id"):
                text = batch_providers._download_file_text(
                    batch["provider"], current["error_file_id"], client=client
                )
                errors = []
                for line in text.splitlines():
                    value = json.loads(line)
                    if value.get("custom_id") not in batch.get("custom_ids", {}):
                        continue
                    error = (
                        value.get("error")
                        or value.get("response", {}).get("body", {}).get("error")
                        or {}
                    )
                    errors.append({**error, "custom_id": value.get("custom_id")})
            secret = binding["secret"]
            rows.append(
                {
                    "id": batch["id"],
                    "status": current["api_status"],
                    "counts": current.get("counts") or {},
                    "errors": [
                        {
                            key: clean_message(error.get(key), secret)
                            for key in ("custom_id", "code", "param", "message")
                        }
                        for error in errors[:100]
                    ],
                }
            )
        finally:
            close = getattr(client, "close", None)
            if close:
                close()
    return {"batches": rows}
