"""Accepted translations by unit, which organize keeps: a line keeps its
translation while its unit ID and source text stay the same, whichever
request answered it, so an organize after a guidance change, an extractor
fix, a game update or a packing shift quotes only the lines without one, as
Guided reuses a saved line by its file and source text however its prompt
changed (architecture, Result reuse).

Results keeps each request's receipt under the request's fingerprint, which
digests its whole context, the glossary and guidance included, and a receipt
names its lines by unit ID only. The index here keeps beside the receipts,
for each one, the request it answers: its ID, each line's source by unit ID
and its language pair, read once from a run plan that holds the request.
A fingerprint fixes all of that, so an entry never goes out of date; one
whose receipt is gone, as after Start over, is dropped.
"""

from datetime import datetime

from dazedtl.storage import write_json

from . import organize
from .files import digest, project_path, read_json
from .jobs import now
from .project import WORK
from .requests import result_value, source_language, target_language
from .results import Results, indexed, line_problems, unsent_line, untranslated

INDEX = WORK + "/work/accepted-units.json"
# The requests of lines imported from translation files, by fingerprint, as
# run plans hold their runs' requests (save_import).
IMPORTS = WORK + "/work/imported"
# Raise when an entry would record something else of the same request.
VERSION = 1
# Organize under this policy leaves each unit with a current translation out
# of its requests (run_compiler); the operation's compile record freezes it,
# so an organize started before keeps every unit.
POLICY = "unit-results-v1"
# An organize given the option to send cold lines again, which its compile
# record freezes under this name, packs again each line whose current
# translation came from a request that started without the lines before it
# (cold), so it is translated with them; an organize frozen without it
# keeps every current translation.
COLD = "cold-lines-v1"
# The provenance key of a receipt a run saved for a request it set aside
# unsent (settled), naming by line the receipt each translation came from,
# which cold() judges the line by.
SETTLED = "settled"
# The provenance of a receipt of lines imported from a translation file
# (save_import), which holds its own index entry, since no run plan holds
# its request.
IMPORTED = "translation-file"
# The provenance of a receipt of a line the user edited by hand on the Lines
# page (save_edit), kept as an import's is, which answers its line before
# any other receipt for as long as it is saved (current).
EDITED = "hand-edit"
_PREFIXES = {IMPORTED: "imported-", EDITED: "edited-"}


def entry(request):
    """The index entry of a compiled request."""
    context = request["context"]
    return {
        "id": request["id"],
        "sources": request["sources"],
        "language": source_language(context),
        "target": target_language(context),
    }


def _saved(source):
    try:
        value = read_json(project_path(source, INDEX, exists=False))
    except OSError, ValueError:
        return {}
    if (
        not isinstance(value, dict)
        or value.get("version") != VERSION
        or not isinstance(value.get("requests"), dict)
    ):
        return {}
    # An entry that can't be read is looked up again.
    return {
        key: item
        for key, item in value["requests"].items()
        if isinstance(item, dict)
        and set(item) == {"id", "sources", "language", "target"}
        and isinstance(item["sources"], dict)
        and all(isinstance(text, str) for text in item["sources"].values())
    }


def entries(store, project_id, source, listing):
    """The index entry of each saved receipt in listing (Results.listing), by
    fingerprint. A receipt not indexed yet is looked up in the project's run
    plans, which are read only for the receipts they hold."""
    saved = _saved(source)
    receipts = {key for key, (path, _stamp) in listing.items() if path}
    found = {key: value for key, value in saved.items() if key in receipts}
    for fingerprint, request in held(
        store, project_id, receipts - set(found), source
    ).items():
        found[fingerprint] = entry(request)
    if found != saved:
        write_json(
            project_path(source, INDEX, exists=False),
            {"version": VERSION, "requests": found},
        )
    return found


def held(store, project_id, fingerprints, source=None):
    """The compiled requests of fingerprints, by fingerprint: each read from
    a run plan of the project that holds it or, in the game at *source*, as
    a request of lines imported from a translation file (save_import).
    Plans are read only for the requests they hold, and one that can't be
    read is passed over."""
    missing, found = set(fingerprints), {}
    for job in store.list(project_id) if missing else ():
        if job["kind"] != "translation" or missing.isdisjoint(
            job["fingerprints"].values()
        ):
            continue
        try:
            _job, plan = store.load(job["id"], project_id)
        except OSError, ValueError:
            continue
        for request in plan["requests"]:
            if request["fingerprint"] in missing:
                found[request["fingerprint"]] = request
                missing.discard(request["fingerprint"])
        if not missing:
            break
    if missing and source is not None:
        for fingerprint in sorted(missing):
            request = _imported(source, fingerprint)
            if request is not None:
                found[fingerprint] = request
    return found


def current(source, units, language, target, found, listing):
    """The request whose saved receipt answers each of units (organize's)
    with a current translation, by unit ID: of the receipts of found (entries)
    whose requests held the unit with the same source text in this language
    pair, the one that gave it its translation last, not its source text
    (results.untranslated), keeping the unit's protected tokens and layout
    bounds. Guided's newest compatible run wins the same way. A correction
    gave its receipt's lines their text only where it changed them
    (Results.given), so it never brings back lines a newer request
    translated again. A hand edit's receipt (save_edit) answers before any
    other, whenever that was saved, as a hand edit holds in Guided: the
    save checked its text, which may keep source text, such as Sakura
    (桜)."""
    return {
        identity: fingerprint
        for identity, (fingerprint, _text, _given) in _answers(
            source, units, language, target, found, listing
        ).items()
    }


def _answers(source, units, language, target, found, listing):
    """Each unit's current translation (current) by unit ID, as the
    fingerprint of the receipt that gives it, its text, and when that receipt
    gave it (Results.given), in nanoseconds."""
    wanted = {unit["id"]: unit for unit in units}
    holding = {}
    for fingerprint, value in found.items():
        if (value["language"], value["target"]) != (language, target):
            continue
        identities = [
            identity
            for identity, text in value["sources"].items()
            if identity in wanted and wanted[identity]["source"] == text
        ]
        if identities:
            holding[fingerprint] = identities
    results = Results(source)
    answered, newest, edited = {}, {}, set()
    for fingerprint in sorted(
        holding,
        key=lambda key: (_edit(found[key]), listing[key][1][3]),
        reverse=True,
    ):
        edit = _edit(found[fingerprint])
        request = indexed(fingerprint, found[fingerprint])
        try:
            value = results.get(request, listing[fingerprint][0])
        except OSError, ValueError:
            value = None
        if not value:
            continue
        given = results.given(value, listing[fingerprint][1][3])
        for identity in holding[fingerprint]:
            unit = wanted[identity]
            text = value["translations"][identity]
            if identity in edited:
                continue
            if edit:
                edited.add(identity)
                answered[identity] = (fingerprint, text, given[identity])
                newest[identity] = given[identity]
                continue
            if (
                identity in answered and given[identity] <= newest[identity]
            ) or untranslated(unit["source"], text, language, target):
                continue
            try:
                result_value(
                    {
                        "sources": {identity: unit["source"]},
                        "constraints": {identity: unit["constraints"]},
                    },
                    {identity: text},
                )
            except ValueError:
                continue
            answered[identity] = (fingerprint, text, given[identity])
            newest[identity] = given[identity]
    return answered


def _edit(value):
    """Whether an index entry is a hand edit's (save_edit)."""
    return value["id"].startswith(_PREFIXES[EDITED])


def settled(store, job, plan):
    """The translations of each request of the run *job*, with its frozen
    *plan*, that it has not sent yet and whose every line another run gave a
    current translation (current) since the run was quoted, by request ID,
    each with the fingerprint of the receipt that gave each line (SETTLED).
    Its worker sets those aside rather than pay for their lines again
    (runner.Runner.settle), by the rule organize leaves translated lines out
    by, so an organize after would quote none of them either. A line
    translated before the run was quoted was in its quote on purpose, as a
    Text QA request's or a cold line's is, and a receipt of the run's own
    requests is its own work (a request whose own receipt another run saved
    is accepted on recovery)."""
    requests = [
        request
        for request in plan["requests"]
        if job["states"][request["id"]]["state"] == "pending"
    ]
    if not requests:
        return {}
    quoted = datetime.fromisoformat(job["created"])
    since = round(quoted.timestamp() * 1e6) * 1000
    source = plan["source"]
    listing = Results(source).listing()
    own = set(job["fingerprints"].values())
    found = {
        fingerprint: value
        for fingerprint, value in entries(
            store, job["project_id"], source, listing
        ).items()
        if fingerprint not in own
    }
    pairs = {}
    for request in requests:
        context = request["context"]
        pairs.setdefault(
            (source_language(context), target_language(context)), []
        ).append(request)
    value = {}
    for (language, target), rows in pairs.items():
        answers = _answers(
            source,
            [
                {
                    "id": identity,
                    "source": text,
                    "constraints": row.get("constraints", {}).get(identity, {}),
                }
                for row in rows
                for identity, text in row["sources"].items()
            ],
            language,
            target,
            found,
            listing,
        )
        for row in rows:
            lines = {
                identity: answer
                for identity in row["sources"]
                if (answer := answers.get(identity)) and answer[2] > since
            }
            if lines and len(lines) == len(row["sources"]):
                value[row["id"]] = (
                    {identity: answer[1] for identity, answer in lines.items()},
                    {identity: answer[0] for identity, answer in lines.items()},
                )
    return value


def cold(store, project_id, source, units, answered, language, target, quotes):
    """The unit IDs of answered (current) whose translation came from a
    request that started cold: one a run compiled without source context
    although its first line in play order follows lines of its group
    (organize._before under organize.LEAD_IN), as every request but a split
    scene's later parts of an organize frozen before that policy did. Lines
    before count as organize's layout quotes them, without those DazedTL
    writes itself (organize.unsent), even one an earlier receipt answers,
    which layout would quote, so each line sent again gets context.
    A line a correction gave its text keeps it (Results.corrected),
    as does one imported from a translation file, one without source
    letters, or one answered by a request no run plan holds any more."""
    unsent = organize.unsent(units, language, target, quotes)
    quoted = [unit for unit in units if unit["id"] not in unsent]
    position = {unit["id"]: index for index, unit in enumerate(quoted)}
    results = Results(source)
    answered = _origins(results, answered)
    found = set()
    for fingerprint, request in held(store, project_id, set(answered.values())).items():
        if request["context"].get("preceding_japanese_source_context"):
            continue
        first = min(
            (
                position[identity]
                for identity in request["sources"]
                if identity in position
            ),
            default=None,
        )
        if first is None or not organize._before(quoted, first, True):
            continue
        corrected = results.corrected(request)
        found.update(
            identity
            for identity in request["sources"]
            if answered.get(identity) == fingerprint
            and identity in position
            and identity not in corrected
        )
    return found


def _origins(results, answered):
    """answered (current) with each line a run set aside unsent (SETTLED)
    named by the receipt its translation came from, which says how it was
    translated."""
    listing = results.listing()
    origins = {}
    for fingerprint in set(answered.values()):
        path = listing.get(fingerprint, (None, None))[0]
        try:
            value = read_json(path) if path else {}
        except OSError, ValueError:
            value = {}
        from_ = (value.get("provenance") or {}).get(SETTLED)
        if isinstance(from_, dict):
            origins[fingerprint] = from_
    return {
        identity: origins.get(fingerprint, {}).get(identity, fingerprint)
        for identity, fingerprint in answered.items()
    }


def record(units, answered, found):
    """A run's record of the units organize left out: each one's kind,
    speaker, the request whose receipt answers it and any constraints, such
    as the protected tokens its translation keeps as written, by unit ID in
    play order, and those requests' index entries, which the run's export
    and results read the translations by (Results.reused_units)."""
    return {
        "units": {
            unit["id"]: {
                "request": answered[unit["id"]],
                "kind": unit["kind"],
                "speaker": unit["speaker"],
            }
            | ({"constraints": unit["constraints"]} if unit["constraints"] else {})
            for unit in units
            if unit["id"] in answered
        },
        "requests": {
            fingerprint: found[fingerprint]
            for fingerprint in dict.fromkeys(answered.values())
        },
    }


def answering(source, plan, listing, edits):
    """The receipts that answer the run *plan*'s lines now in place of the
    ones its requests and its record of reused lines name, by unit ID, each
    as the request its receipt answers: the receipt of each hand edit in
    force of *edits* (unit_edits `in_place`), which answers before any
    other (current), and, for a line the plan reused from a receipt no
    longer saved, as after the edit it named was edited again or taken
    back, the receipt that answers it now (current), if any. *listing* is
    Results.listing."""
    value = {}
    for identity, fingerprint in edits.items():
        if listing.get(fingerprint, (None, None))[0]:
            request = _imported(source, fingerprint)
            if request is not None:
                value[identity] = request
    reused = plan.get("reused") or {"units": {}, "requests": {}}
    pairs = {}
    for identity, row in reused["units"].items():
        given = reused["requests"].get(row["request"])
        if (
            identity in value
            or listing.get(row["request"], (None, None))[0]
            or not given
            or identity not in given["sources"]
        ):
            continue
        pairs.setdefault((given["language"], given["target"]), []).append(
            {
                "id": identity,
                "source": given["sources"][identity],
                "constraints": row.get("constraints", {}),
            }
        )
    if not pairs:
        return value
    found = {
        fingerprint: item
        for fingerprint, item in {
            **_saved(source),
            **{request["fingerprint"]: entry(request) for request in plan["requests"]},
        }.items()
        if listing.get(fingerprint, (None, None))[0]
    }
    requests = {}
    for (language, target), units in pairs.items():
        answered = current(source, units, language, target, found, listing)
        held = {unit["id"]: unit["constraints"] for unit in units}
        for identity, fingerprint in answered.items():
            if fingerprint not in requests:
                requests[fingerprint] = _imported(source, fingerprint) or indexed(
                    fingerprint, found[fingerprint]
                )
            value[identity] = requests[fingerprint]
            if held[identity]:
                # Its tokens as current read the receipt keeping them.
                requests[fingerprint]["constraints"][identity] = held[identity]
    return value


def _imported(source, fingerprint):
    """The request of lines imported from a translation file with
    *fingerprint*, in the game at *source*, or None for another request or
    one that can't be read."""
    if not all(char in "0123456789abcdef" for char in fingerprint):
        return None
    try:
        value = read_json(
            project_path(source, f"{IMPORTS}/{fingerprint}.json", exists=False)
        )
    except OSError, ValueError:
        return None
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("id"), str)
        or not isinstance(value.get("sources"), dict)
        or not isinstance(value.get("constraints"), dict)
        or not isinstance(value.get("context"), dict)
    ):
        return None
    return value if value.get("fingerprint") == fingerprint else None


def translations(store, project_id, source, units, language, target, quotes=True):
    """Each of *units*' current translation as the game gets it, by unit ID:
    its newest saved receipt's (current), else, for a line without source
    letters, what DazedTL writes for it (organize.unsent). A unit with
    neither is left out."""
    results = Results(source)
    listing = results.listing()
    found = entries(store, project_id, source, listing)
    return _translations(results, listing, found, units, language, target, quotes)


def _translations(results, listing, found, units, language, target, quotes):
    """translations() of *units* from receipts read already: their *listing*
    and, in *found*, the entries of those that may answer the units."""
    answered = current(results.source, units, language, target, found, listing)
    value = {}
    if answered:
        reused = record(units, answered, found)
        for row in results.reused_units(reused, list(reused["units"]), listing, quotes):
            if "translation" in row:
                value[row["source_id"]] = row["translation"]
    left = [unit for unit in units if unit["id"] not in value]
    for identity, unit in organize.unsent(left, language, target, quotes).items():
        value[identity] = unsent_line(unit["source"], target, quotes)
    return value


class GroupTranslations:
    """translations() for a reader that asks a group at a time and asks
    again, as the Lines page does. A unit's translation never depends on
    another unit's, so a group's answer is read from the receipts holding
    its units alone and kept while those stay as they were: opening one file
    of a game of 80,000 lines reads a few receipts, not all of them, which
    takes ten seconds there, and a new receipt costs only the groups whose
    lines it holds. `refresh` reads which receipts are saved now; the other
    methods answer from that reading.
    """

    def __init__(self, store, project_id, source, units, language, target, quotes):
        self.store, self.project_id, self.source = store, project_id, source
        self.pair, self.quotes = (language, target), quotes
        self.groups = {}
        for unit in units:
            self.groups.setdefault(unit["group"], []).append(unit)
        self.results = Results(source)
        self.listing, self.found, self.holders = {}, {}, {}
        # Each group's answer with the receipts it was read from, and the
        # groups whose answer is known to match the receipts last read.
        self.kept, self.current = {}, set()

    def refresh(self):
        self.results = Results(self.source)
        listing = self.results.listing()
        if listing == self.listing:
            return
        self.found = entries(self.store, self.project_id, self.source, listing)
        holders = {}
        for fingerprint, value in self.found.items():
            for identity in value["sources"]:
                holders.setdefault(identity, []).append(fingerprint)
        self.listing, self.holders, self.current = listing, holders, set()

    def _receipts(self, group):
        """The receipts holding the group's units, each with its stat
        signature, which changes when the receipt is saved again."""
        return {
            fingerprint: self.listing[fingerprint][1]
            for unit in self.groups[group]
            for fingerprint in self.holders.get(unit["id"], ())
        }

    def known(self, group):
        """Whether of() answers for the group without reading receipts."""
        if group not in self.current:
            kept = self.kept.get(group)
            if kept is None or kept[0] != self._receipts(group):
                return False
            self.current.add(group)
        return True

    def of(self, group):
        """The current translation of each of the group's units that has
        one, by unit ID."""
        if not self.known(group):
            receipts = self._receipts(group)
            self.kept[group] = (
                receipts,
                _translations(
                    self.results,
                    self.listing,
                    {fingerprint: self.found[fingerprint] for fingerprint in receipts},
                    self.groups[group],
                    *self.pair,
                    self.quotes,
                ),
            )
            self.current.add(group)
        return self.kept[group][1]


# What a spreadsheet program writes in place of a cell it read as a broken
# formula, such as a translation starting with "-" or "=" saved from Excel.
SPREADSHEET_ERRORS = frozenset(
    {
        "#BLOCKED!",
        "#BUSY!",
        "#CALC!",
        "#CONNECT!",
        "#DIV/0!",
        "#ERROR!",
        "#FIELD!",
        "#GETTING_DATA",
        "#N/A",
        "#NAME?",
        "#NULL!",
        "#NUM!",
        "#REF!",
        "#SPILL!",
        "#UNKNOWN!",
        "#VALUE!",
    }
)


def import_problems(source, units, translations, language, target):
    """Why each of *translations*, by unit ID, would not be kept as its
    unit's translation in the game at *source*: the checks a saved
    translation passes there (results.line_problems), that it is its source text, which reads as no
    translation (results.untranslated), or a spreadsheet's error value."""
    request = _request(units, translations, language, target)
    problems = line_problems(request, translations, codes=Results(source).codes)
    for identity, text in translations.items():
        if identity in problems:
            continue
        if text.strip().upper() in SPREADSHEET_ERRORS:
            problems[identity] = (
                "It is a spreadsheet's error value, not a translation; "
                "a cell starting with - or = can read as a formula."
            )
        elif untranslated(units[identity]["source"], text, language, target):
            problems[identity] = "It is the line's source text, not a translation."
    return problems


def _request(units, translations, language, target, imported="", kind=IMPORTED):
    """The request a receipt of *translations* answers: their units' source
    text and constraints, in the language pair. Each import, or hand edit by
    *kind*, is a request of its own, named by when it was *imported*, so the
    newest one's receipt wins (current) even when an earlier import gave
    the same lines."""
    sources = {identity: units[identity]["source"] for identity in translations}
    fingerprint = digest(
        {
            "kind": kind,
            "sources": sources,
            "translations": translations,
            "language": language,
            "target": target,
            "imported": imported,
        }
    )
    return {
        "id": _PREFIXES[kind] + fingerprint[:12],
        "fingerprint": fingerprint,
        "sources": sources,
        "constraints": {
            identity: units[identity]["constraints"] for identity in translations
        },
        "context": {"source_language": language, "target_language": target},
    }


def save_import(source, units, translations, language, target, file):
    """Saves *translations*, by unit ID, imported from the translation file
    named *file*, as the receipt of a request holding just those lines, so
    each unit keeps its imported translation as it would a run's: the newest
    receipt wins (current). Its index entry is saved beside the others and
    inside the receipt, since no run plan holds the request. Every line
    passed import_problems."""
    _saved_request(
        source,
        _request(units, translations, language, target, now()),
        translations,
        {"kind": IMPORTED, "file": file},
    )


def save_edit(source, unit, text, language, target):
    """Saves *text* the user edited by hand as *unit*'s translation, as the
    receipt of a request of its own, which answers the unit before any other
    (current) until drop_edit takes it out; its fingerprint. The text passed
    the hand-edit save check (hand_edits `refusal`), which may keep source
    text, so the receipt's own check reads it with the edit."""
    from util.source_text import keeping

    request = _request(
        {unit["id"]: unit}, {unit["id"]: text}, language, target, now(), EDITED
    )
    with keeping([(unit["source"], text)]):
        _saved_request(source, request, {unit["id"]: text}, {"kind": EDITED})
    return request["fingerprint"]


def drop_edit(source, fingerprint):
    """Takes out a hand edit's receipt (save_edit), its request and its index
    entry, so the receipts it answered before answer the line again."""
    from dazedtl import system

    if _imported(source, fingerprint) is None:
        return
    system.unlink(
        project_path(
            source, Results(source).relative({"fingerprint": fingerprint}), exists=False
        ),
        missing_ok=True,
    )
    saved = _saved(source)
    if saved.pop(fingerprint, None) is not None:
        write_json(
            project_path(source, INDEX, exists=False),
            {"version": VERSION, "requests": saved},
        )
    system.unlink(
        project_path(source, f"{IMPORTS}/{fingerprint}.json", exists=False),
        missing_ok=True,
    )


def _saved_request(source, request, translations, provenance):
    """Saves the receipt of a request no run plan holds, with its request and
    index entry, as save_import and save_edit do."""
    value = entry(request)
    # Saved first, so a receipt never answers a request nothing holds.
    write_json(
        project_path(source, f"{IMPORTS}/{request['fingerprint']}.json", exists=False),
        request,
    )
    Results(source).accept(request, translations, provenance)
    saved = _saved(source)
    saved[request["fingerprint"]] = value
    write_json(
        project_path(source, INDEX, exists=False),
        {"version": VERSION, "requests": saved},
    )
