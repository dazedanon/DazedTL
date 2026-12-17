"""Engine-independent request and result contracts, without provider calls."""

import json
import math
import re
from collections import Counter

from dazedtl.compatibility.estimate_prices import (
    OUTPUT_RULES_VERSION,
    output_multiple,
    output_tokens,
    prices,
)

from .files import digest, unique_object

# API runs under this policy send a request's lines keyed "1" to "N" instead
# of their unit IDs, which can be long paths and would otherwise repeat in
# every list a request holds and in the reply. A run freezes the policy in
# its configuration, so earlier runs keep resuming with their own payloads.
LINE_KEYS = "line-keys-v1"
# Unlike Guided's packed-page note, this one does not ask for each line's own
# format: in a 2026-10-27 A/B on gpt-6-luna, neither wording drew [Name]:
# labels, and both turned Name「...」 into Name: "..." about as often.
SCENES = "These lines come from separate scenes; keep each scene's speakers and context to its own lines:"
SPEAKERS = (
    "Speakers by line (context only: do not translate these labels, add them to dialogue, "
    "or include them in the output). Use them with the glossary for character voice and pronoun context, "
    "and preserve any speaker tags actually present in the source."
)

# Who uses the skill whose battle message a line holds (translation/
# skill_users), by line, as Guided notes its skill messages.
SKILL_USERS = (
    "Skill users by line (context only; do not include them in the output). "
    "A battle message's subject, its %1 or the battler named before it, is the battler "
    "using the skill: where a line's skill users are listed, use pronouns that fit them."
)


def source_language(context):
    """The source language of a request, whose context names it when it is
    not Japanese."""
    # Imported when used: test stand-ins for the engine's util package may be
    # in place when requests are first imported.
    from dazedtl.languages import JAPANESE

    return context.get("source_language", JAPANESE)


def target_language(context):
    """The target language of a request, which its context names; one
    compiled without it translates into English."""
    from dazedtl.languages import ENGLISH

    return context.get("target_language") or ENGLISH


def voice(context):
    """The note on speakers and voice for a request."""
    return (
        "A line without a listed speaker has no identified speaker, which is valid. "
        "Do not inherit a previous speaker or infer identity or gender from speech style. "
        "Narration and UI need not have a speaker. Resolve the subject and addressee separately from the speaker, "
        f"using the surrounding {source_language(context)} in the same scene and event branch. "
        "Preserve source-supported ambiguity and voice without inventing a character identity."
    )


QA_NOTES = "Source ambiguities for targeted review; these are uncertainties, not established facts:"

# An assistant reads a request's lines once each (assistant_view): these
# context fields go into each line's entry under the name given, the
# provider's message is left out, since it holds every line and these fields
# again, and so are digests and what the lines and notes say in words.
BY_LINE = {
    "speakers": "speaker",
    "line_kinds": "kind",
    "qa_notes": "ambiguity",
    "skill_users": "skill_users",
}
UNREAD = {"user", "context_sha256", "request_sha256", "actor_names", "stretches"}
LINE_NOTE = (
    "Each line's speaker, kind, ambiguity and skill_users are context only: do not translate them, "
    "add them to dialogue or include them in the output. Use the speaker with the glossary for character "
    "voice and pronoun context, and preserve any speaker tags actually present in the source. An ambiguity "
    "is a source uncertainty for targeted review, not an established fact. A battle message's subject, its "
    "%1 or the battler named before it, is the battler using the skill: where a line lists skill_users, "
    "use pronouns that fit them. tokens, max_lines and max_characters are the line's bounds."
)


def scene_list(scenes):
    """The note naming which lines of a packed request belong to each scene,
    from (scene, unit IDs) in request order."""
    return (
        SCENES
        + "\n"
        + "\n".join(
            f"- {scene}: {len(ids)} {'line' if len(ids) == 1 else 'lines'}, {ids[0]} to {ids[-1]}"
            for scene, ids in scenes
        )
    )


def _scene_spans(note, ids):
    """A scene_list note as (scene, first, last) line positions, [] without
    one, or None when the note names lines some other way."""
    if not note:
        return []
    head, _, rest = note.partition("\n")
    if head != SCENES:
        return None
    spans, position = [], 0
    for line in rest.split("\n"):
        for count in range(1, len(ids) - position + 1):
            tail = f": {count} {'line' if count == 1 else 'lines'}, {ids[position]} to {ids[position + count - 1]}"
            if (
                line.startswith("- ")
                and line.endswith(tail)
                and len(line) > len(tail) + 2
            ):
                spans.append((line[2 : -len(tail)], position + 1, position + count))
                position += count
                break
        else:
            return None
    return spans if position == len(ids) else None


def _valid_stretches(value, sources):
    """Whether a batch's stretches (organize NEIGHBOURS) are valid: each
    names its first and last source ID, in request order and apart, and the
    lines before it as [source, translation or null] pairs."""
    positions = {identity: position for position, identity in enumerate(sources)}
    if not isinstance(value, list) or not value:
        return False
    after = -1
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"first", "last", "before"}
            or not isinstance(item["first"], str)
            or not isinstance(item["last"], str)
            or item["first"] not in positions
            or item["last"] not in positions
            or not after < positions[item["first"]] <= positions[item["last"]]
            or not isinstance(item["before"], list)
            or not item["before"]
            or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or not pair[0].strip()
                or (pair[1] is not None and not isinstance(pair[1], str))
                for pair in item["before"]
            )
        ):
            return False
        after = positions[item["last"]]
    return True


def stretch_context(request, keys):
    """The note on the stretches of partly translated scenes a request holds
    (organize NEIGHBOURS), from one definition with Guided's
    (util/request_packing), labelled by the keys its reader sees: line
    positions under LINE_KEYS, else unit IDs; "" for a request without."""
    from util.request_packing import lines_label, scene_stretches, stretch_note

    context = request["context"]
    if not context.get("stretches"):
        return ""
    positions = any(key != identity for identity, key in keys.items())

    def label(item):
        first, last = keys[item["first"]], keys[item["last"]]
        if positions:
            return lines_label(int(first), int(last))
        return first if first == last else f"{first} to {last}"

    return stretch_note(
        [
            (label(item), [tuple(pair) for pair in item["before"]])
            for item in context["stretches"]
        ],
        scene_stretches(target_language(context)),
    )


def provider_keys(request, configuration):
    """Unit ID -> the key a provider sees for its line: its position under
    LINE_KEYS, else the ID itself. A request whose scene note names lines
    another way, as a hand-written plan's may, keeps its IDs so the note
    still matches."""
    ids = list(request["sources"])
    context = request.get("context", {})
    if (
        configuration.get("lineKeys") != LINE_KEYS
        or "line_kinds" not in context
        or _scene_spans(context.get("scene_context", ""), ids) is None
    ):
        return {identity: identity for identity in ids}
    return {identity: str(position) for position, identity in enumerate(ids, 1)}


def shown_sources(request):
    """A request's lines as the model reads them: each name code its compile
    showed as the actor's name (translation/name_codes) in that form."""
    shown = request.get("context", {}).get("actor_names", {})
    return {
        identity: shown[identity]["text"] if identity in shown else text
        for identity, text in request["sources"].items()
    }


def shown_constraints(request):
    """A request's constraints as the model reads them. A line that shows
    name codes as names keeps each name as a protected token in place of its
    code, since the restored reply must hold every code, and its character
    bound counts the names in place of the codes."""
    shown = request.get("context", {}).get("actor_names", {})
    if not shown:
        return request["constraints"]
    constraints = dict(request["constraints"])
    for identity, record in shown.items():
        rule = dict(request["constraints"].get(identity, {}))
        text, codes = record["text"], record["codes"]
        rule["tokens"] = list(
            dict.fromkeys(
                [token for token in rule.get("tokens", []) if token in text]
                + list(codes)
            )
        )
        if "max_characters" in rule:
            source = request["sources"][identity]
            rule["max_characters"] = max(
                1, rule["max_characters"] - len(source) + len(text)
            )
        constraints[identity] = rule
    return constraints


def restored(request, result):
    """A reply's lines with the name codes their shown lines showed as names
    put back (util/actor_names restore), as many of each as the line lacks,
    so the reply keeps the game's codes."""
    from util.actor_names import restore

    shown = request.get("context", {}).get("actor_names", {})
    if not shown or not isinstance(result, dict):
        return result
    sources = request["sources"]
    value = dict(result)
    for identity, record in shown.items():
        text = value.get(identity)
        if not isinstance(text, str) or identity not in sources:
            continue
        codes = record["codes"]
        value[identity] = restore(
            text,
            codes,
            {
                name: sources[identity].count(code) - text.count(code)
                for name, code in codes.items()
            },
        )
    return value


def provider_sources(request, configuration):
    keys = provider_keys(request, configuration)
    return {keys[identity]: text for identity, text in shown_sources(request).items()}


def _ranges(positions):
    spans = []
    for position in positions:
        if spans and spans[-1][1] == position - 1:
            spans[-1][1] = position
        else:
            spans.append([position, position])
    return ", ".join(
        str(first) if first == last else f"{first}-{last}" for first, last in spans
    )


def provider_view(request, configuration):
    """What a provider reads of a request: its user message, sources and
    constraints by key, the scene note and the reply instruction. Under
    LINE_KEYS, speakers and kinds are listed as line ranges, and lines
    without a speaker are left out instead of listed as null."""
    keys = provider_keys(request, configuration)
    context = request["context"]
    if all(key == identity for identity, key in keys.items()):
        return {
            "keys": keys,
            "user": context["user"],
            "sources": request["sources"],
            "constraints": shown_constraints(request),
            "scene_context": context.get("scene_context", ""),
            # The user message holds it by unit ID (logical_request).
            "stretches": "",
            "reply": (
                "Return only a JSON object mapping each supplied source ID to its translated string. "
                "Do not add, remove, merge, or rename IDs. Speaker labels and surrounding source are context only."
            ),
        }

    def grouped(values):
        groups = {}
        for identity, value in values.items():
            if value is not None:
                groups.setdefault(value, []).append(int(keys[identity]))
        return groups

    sources = provider_sources(request, configuration)
    parts = []
    speakers = grouped(context["speakers"])
    if speakers:
        parts.append(
            SPEAKERS
            + "\n"
            + "\n".join(f"{name}: {_ranges(lines)}" for name, lines in speakers.items())
        )
    parts.append(
        "Line kinds (context only; do not include them in the output): "
        + "; ".join(
            f"{kind} {_ranges(lines)}"
            for kind, lines in grouped(context["line_kinds"]).items()
        )
        + "\n"
        + voice(context)
    )
    if context.get("qa_notes"):
        parts.append(
            QA_NOTES
            + "\n"
            + json.dumps(
                {
                    keys[identity]: note
                    for identity, note in context["qa_notes"].items()
                },
                ensure_ascii=False,
            )
        )
    if context.get("skill_users"):
        parts.append(
            SKILL_USERS
            + "\n"
            + "\n".join(
                f"{keys[identity]}: {note}"
                for identity, note in context["skill_users"].items()
            )
        )
    parts.append(
        "Translate only the following source text, keeping its keys, order and the required output schema:\n```json\n"
        + json.dumps(sources, ensure_ascii=False)
        + "\n```"
    )
    from util.request_packing import lines_label

    spans = _scene_spans(context.get("scene_context", ""), list(request["sources"]))
    return {
        "keys": keys,
        "user": "\n\n".join(parts),
        "sources": sources,
        "constraints": {
            keys[identity]: rule
            for identity, rule in shown_constraints(request).items()
        },
        "scene_context": SCENES
        + "\n"
        + "\n".join(
            f"- {scene}: {lines_label(first, last)}" for scene, first, last in spans
        )
        if spans
        else "",
        "stretches": stretch_context(request, keys),
        "reply": (
            "Return only a JSON object mapping each line key to its translated string. "
            "Do not add, remove, merge, or rename keys. Speaker labels and surrounding source are context only."
        ),
    }


def assistant_guidance(shared):
    """What every request an assistant reads shares, from the context
    fields *shared* that they hold alike, as it reads it once, with the note
    on reading their lines (assistant_view)."""
    return _read(shared) | {"lines_note": f"{LINE_NOTE} {voice(shared)}"}


def assistant_view(request, shared=()):
    """A request as an assistant translating it reads it: each line once,
    by ID, as the model reads it, with its speaker, kind, notes and bounds;
    the note on its partly translated stretches; and the rest of its
    context, without what *shared* names, which the assistant reads once
    (assistant_guidance)."""
    context = request["context"]
    by_line = {
        name: context[key]
        for key, name in BY_LINE.items()
        if isinstance(context.get(key), dict)
    }
    rules = shown_constraints(request)
    lines = {}
    for identity, text in shown_sources(request).items():
        line = {"text": text}
        for name, values in by_line.items():
            if values.get(identity) is not None:
                line[name] = values[identity]
        lines[identity] = line | rules.get(identity, {})
    stretches = stretch_context(
        request, {identity: identity for identity in request["sources"]}
    )
    return {
        "lines": lines,
        **({"stretches": stretches} if stretches else {}),
        "context": _read(
            {key: value for key, value in context.items() if key not in shared}
        ),
    }


def _read(context):
    """The fields of *context* an assistant reads as they are: none its
    lines carry, by ID (BY_LINE), or it never reads (UNREAD), and none
    empty."""
    return {
        key: value
        for key, value in context.items()
        if not (key in BY_LINE and isinstance(value, dict))
        and key not in UNREAD
        and value not in ("", {}, [], None)
    }


def delivered_params(params, lines, context):
    """A Live payload, *params*, of a request with the translation already
    delivered for the earlier lines it quotes, *lines*
    (organize DELIVERED), in Guided's block right after those lines and
    before the request's own text, as Guided's Live chunks send it
    (util/prompt_pair delivered_block)."""
    from util.prompt_pair import delivered_block

    from dazedtl.compatibility import plamo

    if plamo.is_document(params):
        # Those lines close the scene before the request, so they go as pairs.
        return plamo.with_delivered(params, lines)
    *before, own = params["messages"]
    block = delivered_block(lines, source_language(context), target_language(context))
    return {**params, "messages": [*before, {"role": "user", "content": block}, own]}


def from_provider(request, configuration, result):
    """A provider's reply with its line keys mapped back to unit IDs."""
    keys = provider_keys(request, configuration)
    if all(key == identity for identity, key in keys.items()):
        return result
    value = _parsed(result)
    identities = {key: identity for identity, key in keys.items()}
    if not isinstance(value, dict) or set(value) != set(identities):
        raise ValueError("Response keys do not match the requested lines.")
    return {identities[key]: text for key, text in value.items()}


def plan_input(value, *, allow_legacy=False, allow_empty=False):
    """A validated source plan. With allow_empty it may hold no batch, as
    organize's does when every line already has a translation."""
    if not isinstance(value, dict):
        raise ValueError("A source plan must be a JSON object.")
    legacy = allow_legacy and "version" not in value
    fields = {"complete", "inputs", "batches"} | (set() if legacy else {"version"})
    if not legacy and (type(value.get("version")) is not int or value["version"] != 2):
        raise ValueError(
            "New source plans require version 2 with line kinds and explicit speakers. Use plan-format for an example."
        )
    if set(value) != fields or type(value["complete"]) is not bool:
        raise ValueError("A plan requires version, complete, inputs, and batches.")
    if (
        not isinstance(value["inputs"], list)
        or not value["inputs"]
        or not all(isinstance(path, str) for path in value["inputs"])
    ):
        raise ValueError("Bind the plan to its source and guidance files.")
    batches = value["batches"]
    if not isinstance(batches, list) or not (batches or allow_empty):
        raise ValueError("The plan must contain at least one source batch.")
    identities = set()
    for batch in batches:
        allowed = {
            "id",
            "sources",
            "speakers",
            "source_context",
            "scene_context",
            "instruction_key",
            "constraints",
        }
        if not legacy:
            allowed |= {"kinds", "qa_notes", "stretches"}
        if not isinstance(batch, dict) or set(batch) - allowed:
            raise ValueError(
                "Unknown batch fields. Keep injection metadata in the engine's source store."
            )
        name = batch.get("id")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 240
            or name in identities
        ):
            raise ValueError(
                "Every batch needs a unique, stable ID below 241 characters."
            )
        identities.add(name)
        sources = batch.get("sources")
        if (
            not isinstance(sources, dict)
            or not sources
            or any(
                not isinstance(key, str)
                or not key
                or len(key) > 240
                or not isinstance(text, str)
                or not text.strip()
                for key, text in sources.items()
            )
        ):
            raise ValueError("Each batch needs an ID-to-source-text object.")
        if "speakers" in batch and (
            not isinstance(batch["speakers"], dict)
            or set(batch["speakers"]) != set(sources)
            or any(
                speaker is not None
                and (not isinstance(speaker, str) or "\n" in speaker)
                for speaker in batch["speakers"].values()
            )
        ):
            raise ValueError(
                "Speaker metadata must match every source ID; use null when unknown."
            )
        if not legacy:
            kinds = batch.get("kinds")
            if (
                not isinstance(kinds, dict)
                or set(kinds) != set(sources)
                or any(
                    not isinstance(kind, str)
                    or kind not in {"dialogue", "narration", "ui", "unknown"}
                    for kind in kinds.values()
                )
            ):
                raise ValueError(
                    "Classify every source ID as dialogue, narration, ui, or unknown."
                )
            if "speakers" not in batch:
                raise ValueError(
                    "Record a speaker for every source ID; null is valid for unknown or inapplicable speakers."
                )
            for identity, speaker in batch["speakers"].items():
                if speaker is not None and (
                    not speaker.strip() or any(char in speaker for char in "\r\n\0")
                ):
                    raise ValueError(
                        "Speaker names must be nonempty single-line text; use null when unknown."
                    )
                if kinds[identity] == "ui" and speaker is not None:
                    raise ValueError(
                        "UI text has no speaker; use null and keep character names in the source text."
                    )
            notes = batch.get("qa_notes", {})
            if (
                not isinstance(notes, dict)
                or set(notes) - set(sources)
                or any(
                    not isinstance(note, str)
                    or not note.strip()
                    or len(note) > 2000
                    or "\0" in note
                    for note in notes.values()
                )
            ):
                raise ValueError(
                    "QA notes must describe a concrete source ambiguity, keyed by source ID, in 1–2000 characters."
                )
            if "stretches" in batch and not _valid_stretches(
                batch["stretches"], sources
            ):
                raise ValueError(
                    "Stretches name their first and last source ID in order and the earlier lines before them."
                )
        for key in ("source_context", "scene_context", "instruction_key"):
            if key in batch and not isinstance(batch[key], str):
                raise ValueError("Batch context and instruction keys must be text.")
        constraints = batch.get("constraints", {})
        if not isinstance(constraints, dict) or set(constraints) - set(sources):
            raise ValueError("Constraints must refer to this batch's source IDs.")
        for key, rule in constraints.items():
            if not isinstance(rule, dict) or set(rule) - {
                "tokens",
                "max_lines",
                "max_characters",
            }:
                raise ValueError(
                    "Supported constraints are protected tokens, max_lines, and max_characters."
                )
            tokens = rule.get("tokens", [])
            if not isinstance(tokens, list) or not all(
                isinstance(token, str) and token and token in sources[key]
                for token in tokens
            ):
                raise ValueError("Declare only protected tokens present in the source.")
            for bound in ("max_lines", "max_characters"):
                if bound in rule and (type(rule[bound]) is not int or rule[bound] < 1):
                    raise ValueError("Layout bounds must be positive whole numbers.")
    return value


def output_schema(sources):
    return {
        "type": "object",
        "properties": {key: {"type": "string"} for key in sources},
        "required": list(sources),
        "additionalProperties": False,
    }


def _parsed(result):
    if isinstance(result, str):
        text = result.strip()
        if text.startswith("```json\n") and text.endswith("\n```"):
            text = text[8:-4]
        try:
            return json.loads(text, object_pairs_hook=unique_object)
        except (ValueError, TypeError) as exc:
            raise ValueError(
                "The response is not a single translation JSON object."
            ) from exc
    return result


# The common masks an extractor puts in place of codes, such as ⟦P0⟧ and {W0}.
MASKS = re.compile(r"⟦[^⟧\r\n]+⟧|\{W\d+\}")


def protected_tokens(request, identity):
    """The literal tokens a line's translation keeps as its source holds them:
    those its constraints name and the common masks, which are always
    protected, even when an adapter omits its contract."""
    rule = request.get("constraints", {}).get(identity, {})
    return set(rule.get("tokens", [])) | set(
        MASKS.findall(request["sources"][identity])
    )


def result_value(request, result):
    """A reply's translations by unit ID, its name codes restored, refusing
    one that changed a protected token, a mask or a layout bound."""
    result = restored(request, _parsed(result))
    sources = request["sources"]
    if not isinstance(result, dict) or set(result) != set(sources):
        raise ValueError("Response IDs do not match the requested source IDs.")
    for identity, text in result.items():
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Every requested unit needs a nonempty translation.")
        rule = request.get("constraints", {}).get(identity, {})
        if any(
            text.count(token) != sources[identity].count(token)
            for token in protected_tokens(request, identity)
        ):
            raise ValueError("The response changed a protected token.")
        if Counter(MASKS.findall(text)) != Counter(MASKS.findall(sources[identity])):
            raise ValueError("The response added or removed a protected mask.")
        if "max_lines" in rule and len(text.split("\n")) > rule["max_lines"]:
            raise ValueError("The response has more rows than its max_lines allows.")
        if "max_characters" in rule and len(text) > rule["max_characters"]:
            raise ValueError("The response is longer than its max_characters allows.")
    return dict(result)


def logical_request(batch, context):
    if "kinds" in batch:
        context = dict(context)
        context.update(
            line_kinds=batch["kinds"],
            speakers=batch["speakers"],
            qa_notes=batch.get("qa_notes", {}),
        )
        context["user"] += (
            "\n\nLine classification (context only; do not include it in the output):\n"
            + json.dumps(batch["kinds"], ensure_ascii=False)
            + "\nUnknown speakers are valid. Do not inherit a previous speaker or infer identity or gender from speech style. "
            "Narration and UI need not have a speaker. Resolve the subject and addressee separately from the speaker, "
            f"using the surrounding {source_language(context)} in the same scene and event branch. "
            "Preserve source-supported ambiguity and voice without inventing a character identity."
        )
        if context["qa_notes"]:
            context["user"] += (
                "\nSource ambiguities for targeted review; these are uncertainties, not established facts:\n"
                + json.dumps(context["qa_notes"], ensure_ascii=False)
            )
        if context.get("skill_users"):
            context["user"] += (
                "\n"
                + SKILL_USERS
                + "\n"
                + json.dumps(context["skill_users"], ensure_ascii=False)
            )
        if batch.get("stretches"):
            # Payloads label them by line key (provider_view); an assistant
            # translating itself reads them here by unit ID.
            context["stretches"] = batch["stretches"]
            context["user"] += "\n" + stretch_context(
                {"context": context},
                {identity: identity for identity in batch["sources"]},
            )
        context.pop("request_sha256", None)
        context["request_sha256"] = digest(context)
    value = {
        "id": batch["id"],
        "sources": batch["sources"],
        "context": context,
        "constraints": batch.get("constraints", {}),
    }
    semantic = {
        key: item
        for key, item in context.items()
        if key not in {"context_sha256", "request_sha256"}
    }
    if "reference_translations" in semantic:
        semantic["reference_translations"] = {
            "matches": semantic["reference_translations"].get("matches", {})
        }
    # Folder relocation and cache bookkeeping do not change what the model sees.
    value["fingerprint"] = digest({**value, "context": semantic})
    return value


def sent_text(params):
    """The text a request's input tokens count: the system blocks and
    messages as the model reads them, without the request body's JSON
    escaping and keys or its response schema; for a PLaMo document, the
    text of each call it sends."""
    from dazedtl.compatibility import plamo

    if plamo.is_document(params):
        return plamo.sent_text(params)

    def text(content):
        if isinstance(content, str):
            return content
        return "".join(
            block.get("text", "") for block in content if isinstance(block, dict)
        )

    sent = [text(params.get("system") or [])]
    sent += [text(message["content"]) for message in params.get("messages", [])]
    return "\n".join(part for part in sent if part)


def sent_tokens(params, count_tokens):
    """A request's input tokens counted as Guided's estimate counts them."""
    return count_tokens(sent_text(params)) + 8


def quote(
    requests,
    configuration,
    provider,
    count_tokens,
    inputs=None,
    cache=None,
    prompts=None,
):
    """Prices the requests for a Batch of ``provider`` (the engine's Batch
    provider name, None for a route without one); ``inputs`` is the
    provider's own input count when it has one, otherwise their approximate
    count. ``cache`` holds the cost of Claude's cached instructions
    (util/claude_tokens.Cache) and ``prompts`` the OpenAI cache counts
    (CACHE_COUNTS) of the requests, with the input tokens counted on the way
    when the engine counts them; see price."""
    prompts = prompts or {}
    if inputs is None:
        inputs = prompts.get("input_tokens")
    if inputs is None:
        inputs = sum(sent_tokens(item["params"], count_tokens) for item in requests)
    outputs = sum(
        output_tokens(
            count_tokens(
                json.dumps(provider_sources(item, configuration), ensure_ascii=False)
            )
        )
        for item in requests
    )
    return price(
        {
            "requests": len(requests),
            "units": sum(len(item["sources"]) for item in requests),
            **{key: prompts[key] for key in CACHE_COUNTS if key in prompts},
            "input_tokens": inputs,
            "output_tokens": outputs,
            "output_rules": OUTPUT_RULES_VERSION,
        },
        configuration,
        provider,
        cache,
    )


# What a quote counted, which pricing it again under other settings keeps,
# with the version of the rule its output was counted by.
COUNTS = ("requests", "units", "input_tokens", "output_tokens", "output_rules")
# What an OpenAI quote also counts for its automatic prompt cache.
CACHE_COUNTS = ("cache_read_tokens", "cacheable_tokens")


def counted(quote):
    """The counts a saved quote holds."""
    return {key: quote[key] for key in (*COUNTS, *CACHE_COUNTS) if key in quote}


def repriceable(quote, provider):
    """Whether a saved quote's counts can be priced for a Batch of
    ``provider``: an OpenAI price needs its cache counts, which quotes from
    before they were priced lack."""
    return provider != "openai" or all(key in quote for key in CACHE_COUNTS)


def price(counts, configuration, provider, cache=None):
    """A quote of counted requests at these settings' rates, priced as
    Guided prices its estimates (compatibility/estimate_prices). A Batch
    whose provider caches prompts costs from every cached prompt reused to
    none, and the quote's cost is the most it can cost, with the price when
    every one is reused beside it."""
    rates = configuration["rates"]
    if any(
        type(rates.get(key)) not in (int, float)
        or not math.isfinite(rates[key])
        or rates[key] < 0
        for key in ("input", "output")
    ):
        raise ValueError("Choose valid model pricing before estimating API work.")
    if configuration.get("openrouterBatch") and provider == "openrouter":
        from dazedtl.settings.openrouter import validate_policy

        # A frozen policy this version can't run is never priced.
        validate_policy(configuration["openrouterBatch"], configuration["model"])
    value = prices(counts, configuration, provider, cache)
    batch = value["batch_max_cost"]
    reused = (
        value["batch_cached_cost"]
        if batch is not None and value["batch_cached_cost"] < batch
        else None
    )
    return {
        **counted(counts),
        "live_cost": value["live_cost"],
        "batch_cost": batch,
        **({"batch_cost_reused": reused} if reused is not None else {}),
        "cost": batch
        if configuration["mode"] == "batch" and batch is not None
        else value["live_cost"],
        "model": configuration["model"],
        "provider": configuration["provider"],
        # The Batch provider that priced it (repricing.quote_route).
        "route": provider,
        "rates": rates,
        "unestimated_thinking_tokens": value["unestimated_thinking_tokens"],
        "thinking_effort": value["thinking_effort"],
        "price_rules": value["price_rules"],
        "basis": "Complete compiled requests; "
        f"{output_multiple():g}× source-token output allowance"
        + (
            "; the higher Batch price reuses no cached instructions, the lower reuses every one it can"
            if reused is not None
            else ", no assumed cache savings"
        )
        + ". Provider reasoning, retries, and images are additional.",
    }
