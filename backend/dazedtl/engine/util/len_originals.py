"""Preserve Workflow-compatible source metadata before Len writes MV/MZ JSON.

The input must be a matching untranslated baseline, or the previous game document
with its originals intact. This deliberately refuses topology changes: adapters
that insert/reorder commands must carry explicit source bindings themselves.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re

from util import rpgmaker_blocks as blocks
from util.rpgmaker_locale import write_locale
from util.rpgmaker_qa_manifest import SCALAR_PARAMETER

_FIELDS = {
    "name", "nickname", "profile", "description", "note", "displayName",
    "message1", "message2", "message3", "message4", "gameTitle", "currencyUnit",
}
_SYSTEM_FIELDS = _FIELDS | {
    "terms", "armorTypes", "skillTypes", "equipTypes", "elements", "weaponTypes",
    "switches", "variables", "locale",
}
# A command's rows that one translation covers: text blocks' rows (see
# rpgmaker_blocks.run, and owned for a message's or scrolling text's) and a
# script's lines.
_RUNS = {**blocks.ROW_CODES, 355: 655}
# How Assistant-led's writer reads the texts of the messages and scrolling
# text it writes, which no engine settings read: a speaker in any form the
# engine reads is a text of its own, as the game's rows lay it out
# (rpgmaker_blocks EVERY_SPEAKER). Each text keeps its own source by it
# (preserve_texts) and is fitted on its own by it (fit_written).
READING = blocks.EVERY_SPEAKER


def _merge(kept, added):
    """Fill absent leaves, retaining every previously recorded source."""
    if added is None:
        return copy.deepcopy(kept)
    if kept is None or (isinstance(kept, str) and not kept.strip()):
        return copy.deepcopy(added)
    if isinstance(kept, dict) and isinstance(added, dict):
        result = copy.deepcopy(kept)
        for key, value in added.items():
            result[key] = _merge(result.get(key), value)
        return result
    if isinstance(kept, list) and isinstance(added, list) and len(kept) == len(added):
        return [_merge(a, b) for a, b in zip(kept, added)]
    if isinstance(kept, str) and isinstance(added, str):
        return kept
    raise ValueError("Incompatible _original shape; use an adapter with explicit source bindings.")


def _changed(before, after):
    if isinstance(before, str):
        return before if before.strip() and before != after else None
    if not isinstance(before, (list, dict)):
        return None
    items = enumerate(before) if isinstance(before, list) else before.items()
    result = {}
    for key, value in items:
        if key == "_original":
            continue
        if isinstance(value, (str, dict, list)):
            changed = _changed(value, after[key])
            if changed is not None:
                result[str(key)] = changed
    return result or None


def _align(before, after, path=""):
    """Check positional bindings before attaching any source to a live field."""
    if type(before) is not type(after):
        raise ValueError(f"JSON shape changed at {path or '/'}; explicit source bindings required.")
    if isinstance(before, dict):
        if before.keys() - blocks.NOTES != after.keys() - blocks.NOTES:
            raise ValueError(f"JSON fields changed at {path or '/'}; explicit source bindings required.")
        for key in before.keys() - blocks.NOTES:
            if key in {"id", "code", "indent"} and before[key] != after[key]:
                raise ValueError(f"JSON identity changed at {path}/{key}.")
            _align(before[key], after[key], f"{path}/{key}")
    elif isinstance(before, list):
        if len(before) != len(after):
            raise ValueError(f"JSON array length changed at {path or '/'}; explicit source bindings required.")
        for index, (old, new) in enumerate(zip(before, after)):
            _align(old, new, f"{path}/{index}")


def _inherit(before, after):
    """Restore missing metadata and reject edits to authoritative originals."""
    if blocks.is_command_list(before):
        _resplit(before, after)
    if isinstance(before, dict):
        if "_original" in after and after["_original"] != before.get("_original"):
            raise ValueError("Staged _original differs from the trusted source. Keep source metadata unchanged.")
        # In one order, so writing a file again gives the same bytes.
        for key in sorted(blocks.NOTES & before.keys()):
            after[key] = copy.deepcopy(before[key])
        for key in before.keys() - blocks.NOTES:
            _inherit(before[key], after[key])
    elif isinstance(before, list):
        for old, new in zip(before, after):
            _inherit(old, new)


def _resplit(before: list, after: list) -> None:
    """Leave out the sources *after*, a staged copy, keeps on a message's or
    scrolling text's rows where the trusted list *before* keeps the same
    Japanese split otherwise into the texts it holds, which a write since
    kept apart (preserve_texts), such as a copy staged from a game written
    while one source covered several texts: _inherit restores the trusted
    ones, and Japanese changed in them is still refused."""
    for block in blocks.blocks(before):
        if block.kind not in (blocks.MESSAGE, blocks.SCROLL):
            continue
        theirs, staged = (
            [commands[at]["_original"] for at in block.rows if "_original" in commands[at]]
            for commands in (before, after)
        )
        if (
            theirs != staged
            and all(isinstance(value, str) for value in theirs + staged)
            and "\n".join(theirs) == "\n".join(staged)
        ):
            for at in block.rows:
                for note in blocks.NOTES:
                    after[at].pop(note, None)


def _remember(owner, original):
    if original is not None:
        owner["_original"] = _merge(owner.get("_original"), original)


def _command(before, after):
    code = blocks.code(before)
    old, new = before["parameters"], after["parameters"]
    if old == new:
        return
    if code == 101:
        index = 4 if len(old) > 4 else 0 if 0 < len(old) < 4 else None
        if index is not None:
            _remember(after, _changed(old[index], new[index]))
    elif code == 102:
        choices = [_changed(a, b) for a, b in zip(old[0], new[0])]
        if any(value is not None for value in choices):
            _remember(after, choices)
    elif code == 122:
        if old[4] != new[4] and isinstance(old[4], str):
            # QA maps legacy code-122 originals to the quoted inner string.
            # Stricter than util/rpgmaker_code_text's 122 reader on purpose.
            pattern = r"\s*(['\"`])((?:\\[^\r\n]|(?!\1)[^\\\r\n])*)\1\s*"
            source = re.fullmatch(pattern, old[4])
            live = re.fullmatch(pattern, new[4])
            if not source or not live:
                raise ValueError("Code 122 requires a single quoted literal; use an explicit source adapter.")
            _remember(after, _changed(source.group(2), live.group(2)))
    elif code in SCALAR_PARAMETER or code in {401, 405}:
        index = SCALAR_PARAMETER.get(code, 0)
        _remember(after, _changed(old[index], new[index]))
    elif code in {111, 357}:
        changed = _changed(old, new)
        if changed:
            existing = after.get("_original")
            if code == 357 and isinstance(existing, dict) and "parameters" not in existing:
                # Preserve the legacy argument-keyed representation.
                if changed.keys() - {"3"}:
                    raise ValueError("Legacy code 357 originals only bind argument fields.")
                _remember(after, changed["3"])
            else:
                _remember(after, {"parameters": changed})
    elif code != 402 and _changed(old, new):
        raise ValueError(f"Unsupported translated event code {code}; use an explicit source adapter.")
    # 402 labels mirror the choices already preserved on 102.


def _walk(before, after, *, system=False):
    if isinstance(before, list):
        index = 0
        while index < len(before):
            item = before[index]
            code = blocks.code(item)
            if code in _RUNS:
                if code in blocks.MESSAGE_ROWS:
                    # The rows one source covers: the game's own after a
                    # translation, past the rows its writer recorded it covers
                    # or left untranslated after it, keep sources of their own.
                    rows = blocks.owned(before, index)
                else:
                    rows = (index, *blocks.run(before, index, _RUNS[code]))
                end = rows[-1] + 1
                old = [row["parameters"][0] for row in before[index:end]]
                new = [row["parameters"][0] for row in after[index:end]]
                if old != new:
                    original = "\n".join(old)
                    _remember(after[index], original if original.strip() else None)
                    if "_original" in after[index] and (
                        code == 408
                        or (code in blocks.MESSAGE_ROWS and "_original" not in item)
                    ):
                        # Comment rows record the rows they own, as translation
                        # does, and so do a message's or scrolling text's rows
                        # never translated, which it lays one source over. A
                        # translation written again keeps its record as it is,
                        # since its rows may have been read by their shape
                        # (rpgmaker_blocks ROWS).
                        blocks.record_rows(after[index], len(rows))
                index = end
            else:
                _walk(item, after[index])
                index += 1
    elif isinstance(before, dict):
        if "code" in before and "parameters" in before:
            _command(before, after)
            return
        for key, value in before.items():
            if key == "_original":
                continue
            if key in (_SYSTEM_FIELDS if system else _FIELDS):
                changed = _changed(value, after[key]) if isinstance(value, (str, list, dict)) else None
                if changed is not None:
                    _remember(after, {key: changed})
            elif isinstance(value, (list, dict)):
                _walk(value, after[key])
            elif isinstance(value, str) and value != after[key]:
                raise ValueError(f"Unsupported translated field {key!r}; use an explicit source adapter.")
    elif isinstance(before, str) and before != after:
        raise ValueError("Unsupported translated string array; use an explicit source adapter.")


def preserve_texts(source, translated, *, filename: str, language=None):
    """preserve_originals, with each text of every message and scrolling text
    keeping its own source, as Assistant-led's writer writes them: one source
    laid over several texts, such as a name on a row of its own and its
    speech, is split into the texts the writer reads (READING), as a
    translation file import and a run keep them (rpgmaker_blocks
    `keep_texts`). Data written before keeps its shape until written again,
    and every reader still reads its texts (rpgmaker_blocks `sent_texts`)."""
    result = preserve_originals(
        source, translated, filename=filename, language=language
    )
    blocks.keep_document_texts(result, READING)
    return result


def preserve_originals(source, translated, *, filename: str, language=None):
    """Return an annotated copy; neither input is mutated, even on refusal.

    Only use with MV/MZ data JSON whose array ordering has been retained. Numbers
    may change for layout, but IDs, command codes/indents and all shapes must match.
    Existing grouped-source boundaries remain authoritative during corrections.
    A System.json gets the locale for *language*, the run's target when None
    (util.rpgmaker_locale.write_locale), and keeps the game's own under
    ``_original``.
    """
    _align(source, translated)
    result = copy.deepcopy(translated)
    _inherit(source, result)
    write_locale(result, filename, language, source)
    _walk(source, result, system=filename == "System.json")
    return result


def keep_sources(before, after, *, filename: str) -> None:
    """Records in *after*, in place, the source of each value it changes
    from *before*, a copy of the same file, as preserve_originals records a
    write's, and nothing else: a hand edit written straight into a game's
    file (dazedtl.translation.unit_edits) keeps the Japanese it replaces, so
    every reader still finds the line by it. A value with a source recorded
    keeps it. Raises ValueError where a change can't keep its source, such
    as a script value that isn't one quoted string."""
    _align(before, after)
    _walk(before, after, system=filename == "System.json")


def write_messages(source, document, language) -> None:
    """Writes the full stops and spacing of each message and scrolling text
    *document* translates over *source* as Guided writes them for *language*,
    or the run's target when None (rpgmaker_rewrap.Layout), by
    rpgmaker_blocks.written_rows, in place: each part of *document*'s blocks
    on its own, the codes in front of its first row kept, as Guided writes
    each text it sends. Rows left as the source has them stay as they
    are."""
    from util.languages import active_target

    language = language or active_target()
    for path, commands in blocks.command_lists(document):
        theirs = source
        for key in path:
            theirs = theirs[key]
        for block in blocks.blocks(commands):
            if block.kind not in (blocks.MESSAGE, blocks.SCROLL):
                continue
            for part in block.parts:
                old = [blocks.text(theirs[at]) for at in part.rows]
                new = [blocks.text(commands[at]) for at in part.rows]
                if old == new:
                    continue
                for at, before, after, text in zip(
                    part.rows, old, new, blocks.written_rows(new, language), strict=True
                ):
                    if after != before:
                        commands[at]["parameters"][0] = text


# The text a write lists that still does not fit its window.
LISTED_MISFITS = 20


def fit_written(document, filename: str, layout) -> dict:
    """Fit a document about to be written to the game's Line widths, in
    place, and say what changed and what still does not fit. Commands are
    never added or removed, so later writes still line up with the source.
    Its text may have been fitted to other widths, such as a staged copy
    taken before the widths changed, so it is fitted as resized (see
    util.rpgmaker_rewrap.fit_document). Each text the writer reads
    (READING), such as a nameplate and its speech, is fitted on its own,
    including in a message written before each text kept its own source."""
    from util.rpgmaker_rewrap import fit_document

    report = fit_document(document, filename, layout, resized=True, reading=READING)
    return {
        "fitted": len(report.changes),
        "misfits": report.misfits[:LISTED_MISFITS],
        "misfit_count": len(report.misfits),
    }


def write_rpgmaker_json(
    source: Path, translated: Path, output: Path, layout=None, corrections=(), edits=()
) -> dict:
    """Validate staged text and atomically write one file with preserved sources.

    Each text of a message or scrolling text keeps its own source
    (preserve_texts) and gets the full stops and spacing Guided writes
    (write_messages), and System.json the locale Guided's Apply writes
    (preserve_originals), for the language *layout* names. With *layout*, the
    game's Line widths (util.rpgmaker_rewrap.Layout), the text is fitted to
    them as it is written (see fit_written). The Text QA *corrections* of
    the file that the game holds stay on the lines the staged text gives as
    QA corrected them (util/qa/apply `carry`), counted as `text_qa_kept`. Plugin
    commands and note tags whose translation splits on spaces into more
    arguments than their source are listed beside the misfits
    (util.word_spacing.split_changes)."""
    from util.hand_edits import hold
    from util.len_translation import _write_atomic
    from util.qa.apply import carry
    from util.word_spacing import LISTED, split_changes

    if output.suffix.lower() != ".json":
        raise ValueError("This writer supports MV/MZ data JSON only; native/binary formats need source sidecars.")
    if translated.resolve() in {source.resolve(), output.resolve()}:
        raise ValueError("Use a separate staged translation file; source and output may be the same game file.")
    if output.is_symlink():
        raise ValueError(f"Refusing to replace a symlink: {output}")
    previous_bytes = output.read_bytes() if output.exists() else None
    source_doc = json.loads(source.read_bytes().decode("utf-8-sig"))
    staged_bytes = translated.read_bytes()
    staged_doc = json.loads(staged_bytes.decode("utf-8-sig"))
    if previous_bytes is not None:
        previous = json.loads(previous_bytes.decode("utf-8-sig"))
        _align(previous, source_doc)
        # Existing game metadata is authoritative, including when staging starts
        # from a clean Japanese baseline rather than the previous translated file.
        _inherit(previous, source_doc)
    language = layout.target if layout is not None else None
    # Written into the staged text first, so the write keeps the sources
    # they replace, and again once it is spaced and fitted.
    held = hold(staged_doc, list(edits), output.name, layout)
    result = preserve_texts(
        source_doc, staged_doc, filename=output.name, language=language
    )
    write_messages(source_doc, result, language)
    fit = fit_written(result, output.name, layout) if layout is not None else {}
    kept = (
        len(
            carry(
                result,
                json.loads(previous_bytes.decode("utf-8-sig")),
                list(corrections),
            )
        )
        if corrections and previous_bytes is not None
        else 0
    )
    hold(result, list(edits), output.name, layout)
    split = [
        {"file": output.name, **row} for row in split_changes(source_doc, result)
    ]
    rendered = _rendered_like(result, staged_bytes)
    if (output.read_bytes() if output.exists() else None) != previous_bytes:
        raise ValueError("Output changed while preparing the write; rerun against the current game file.")
    output.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(output, rendered)
    return {
        "path": output,
        **fit,
        "split_commands": split[:LISTED],
        "split_count": len(split),
        **({"text_qa_kept": kept} if kept else {}),
        **({"hand_edits_kept": held} if held else {}),
    }


def _rendered_like(document, like: bytes) -> str:
    """*document* as JSON laid out as the *like* file is: its indentation,
    line endings, final line break and byte order mark."""
    text = like.decode("utf-8-sig")
    indentation = re.search(r"\n([ \t]+)\"", text)
    indent = indentation.group(1) if indentation else None
    rendered = json.dumps(document, ensure_ascii=False, indent=indent,
                          separators=None if indent else (",", ":"))
    if "\r\n" in text:
        rendered = rendered.replace("\n", "\r\n")
    if text.endswith("\n"):
        rendered += "\r\n" if text.endswith("\r\n") else "\n"
    if like.startswith(b"\xef\xbb\xbf"):
        rendered = "\ufeff" + rendered
    return rendered


def fit_game(data: Path, layout) -> dict:
    """Fit the text write_rpgmaker_json wrote into a game's data folder to
    the game's Line widths, *layout*, in place, as each file would be fitted
    if written again now: once the widths change, text written earlier was
    fitted to the old ones. Only files holding the sources the writer keeps
    (``_original``) are read; each changed file is replaced atomically."""
    from util.len_translation import _write_atomic

    fitted, files, misfits, misfit_count = 0, [], [], 0
    for path in sorted(Path(data).glob("*.json")):
        before = path.read_bytes()
        if b'"_original"' not in before:
            continue
        document = json.loads(before.decode("utf-8-sig"))
        report = fit_written(document, path.name, layout)
        misfits += report["misfits"][: LISTED_MISFITS - len(misfits)]
        misfit_count += report["misfit_count"]
        if not report["fitted"]:
            continue
        rendered = _rendered_like(document, before)
        if path.read_bytes() != before:
            raise ValueError(f"{path.name} changed while being fitted; save the widths again.")
        _write_atomic(path, rendered)
        fitted += report["fitted"]
        files.append(path.name)
    return {
        "fitted": fitted,
        "files": files,
        "misfits": misfits,
        "misfit_count": misfit_count,
    }
