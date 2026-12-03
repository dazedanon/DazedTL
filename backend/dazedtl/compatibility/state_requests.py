"""Coalesce compatible state calls while retaining the native field writer."""

import json
import re
import threading
from copy import copy, deepcopy
from pathlib import Path

from dazedtl.storage import write_json
from dazedtl.translation.files import digest, read_json

POLICY = "compatible-states-v1"


def stored(options):
    """A call's keyword options as saved JSON; tuples of names become lists."""
    return {
        key: list(value) if isinstance(value, tuple) else value
        for key, value in options.items()
    }


def replayed(options):
    """Saved keyword options as the native call takes them."""
    return {
        key: tuple(value) if isinstance(value, list) else value
        for key, value in options.items()
    }


def groups(calls, limit, context):
    result = []
    for index, call in enumerate(calls):
        key = context(call)
        chosen = None
        if key is not None:
            for group in result:
                merged = [
                    text for member in group for text in calls[member]["text"]
                ] + call["text"]
                if len(merged) <= limit and context(
                    {**call, "text": merged}
                ) == key == context(calls[group[0]]):
                    chosen = group
                    break
        if chosen is None:
            chosen = []
            result.append(chosen)
        chosen.append(index)
    return result


def remaining_calls(current, frozen):
    result = []
    for call in current:
        matches = [
            (index, original)
            for index, original in enumerate(frozen)
            if (original["stateIndex"], original["kind"])
            == (call["stateIndex"], call["kind"])
        ]
        if len(matches) != 1:
            raise ValueError(
                "Saved state grouping no longer matches the frozen source. Prepare a new run."
            )
        index, original = matches[0]
        if call["kind"] == "basic" and all(
            field in original["fields"] for field in call["fields"]
        ):
            offsets = [original["fields"].index(field) for field in call["fields"]]
        else:
            offsets = list(range(len(original["text"])))
        if (
            call["stateId"] != original["stateId"]
            or call["text"] != [original["text"][offset] for offset in offsets]
            or call["history"] != original["history"]
            or call["extra"] != original["extra"]
            or call.get("options", {}) != original.get("options", {})
        ):
            raise ValueError(
                "Saved state grouping no longer matches the frozen source. Prepare a new run."
            )
        result.append((index, offsets))
    return result


def places(calls):
    """The place in States.json of each line of saved *calls* (the engine's
    util/line_places), or None when a call's lines are not its fields."""
    from util.rpgmaker_qa_preflight import pointer

    found = []
    for call in calls:
        fields = (
            call["fields"] if call["kind"] == "basic" else ["note"] * len(call["text"])
        )
        if len(fields) != len(call["text"]):
            return None
        found += [pointer((call["stateIndex"], field)) for field in fields]
    return found


LAYER = "state-groups"


def configure(module, translation, root, limit):
    local = threading.local()

    def grouping_config():
        """The config groups are chosen with, and whether it holds a Batch's
        glossary freeze. A Batch built its requests with that freeze, while
        saving them harvests names from earlier files into the live glossary."""
        glossary = translation.batch_glossary_freeze()
        if glossary is None:
            return module.TRANSLATION_CONFIG, False
        config = copy(module.TRANSLATION_CONFIG)
        config.vocab = glossary
        return config, True

    def context(call, config):
        if call["kind"] != "basic" or not isinstance(call["history"], str):
            return None
        text = call["text"]
        if any(
            not isinstance(value, str)
            or "\ufffd" in value
            or not re.search(module.TRANSLATION_CONFIG.langRegex, value)
            or re.search(r"\\[nNvV]\[", value)
            for value in text
        ):
            return None
        protected = [
            translation.protect_script_codes(
                re.sub(r"(.)\1{9,}", lambda match: match[1] * 10, value)
            )[0]
            for value in text
        ]
        payload = json.dumps(
            {f"Line{i + 1}": value for i, value in enumerate(protected)},
            indent=4,
            ensure_ascii=False,
        )
        options = call.get("options", {})
        system, glossary, sfx, _ = translation.createContextParts(
            config,
            payload,
            "json",
            [],
            speaker_names=tuple(options.get("glossary_names", ())),
        )
        return system, glossary, sfx, call["history"], call["extra"], options

    def dispatch(native, text, history, *extra, **options):
        state = getattr(local, "state", None)
        if state is None:
            return native(text, history, *extra, **options)
        # A grouped request names its lines' places from the saved calls.
        options.pop("line_places", None)
        if state["capture"]:
            state["calls"].append(
                {
                    "text": deepcopy(text),
                    "history": history,
                    "extra": list(extra),
                    "stateId": state["stateId"],
                    "fields": state["fields"] if not state["seen"] else [],
                    "stateIndex": state["stateIndex"],
                    "kind": "basic"
                    if state["fields"] and not state["seen"]
                    else "notes",
                    # Saved only when present, as runs before options were.
                    **({"options": stored(options)} if options else {}),
                }
            )
            state["seen"] = True
            return [deepcopy(text), [0, 0]]
        index = state["index"]
        expected = state["calls"][index]
        if (text, history, list(extra), stored(options)) != (
            expected["text"],
            expected["history"],
            expected["extra"],
            expected.get("options", {}),
        ):
            raise ValueError(
                "The state request mapping changed. No fallback request was sent."
            )
        state["index"] += 1
        member, offsets = state["remaining"][index]
        group = next(group for group in state["groups"] if member in group)
        first = group[0]
        if first not in state["results"]:
            sources = [
                value for member in group for value in state["frozen"][member]["text"]
            ]
            history = state["frozen"][first]["history"]
            extra = state["frozen"][first]["extra"]
            if len(group) > 1:
                associations = [
                    {"stateId": state["frozen"][member]["stateId"], "field": field}
                    for member in group
                    for field in state["frozen"][member]["fields"]
                ]
                if len(associations) != len(sources):
                    raise ValueError(
                        "Grouped state fields no longer match their source IDs."
                    )
                mapping = {
                    f"Line{i + 1}": value for i, value in enumerate(associations)
                }
                history += (
                    "\n\nState field associations (context only; translate only the supplied source strings):\n"
                    + json.dumps(mapping, ensure_ascii=False)
                )
            response, tokens = native(
                sources,
                history,
                *extra,
                **replayed(state["frozen"][first].get("options", {})),
                line_places=places(state["frozen"][member] for member in group),
            )
            if not isinstance(response, list) or len(response) != len(sources):
                raise ValueError(
                    "Grouped state response IDs do not match the saved source mapping."
                )
            offset = 0
            for member in group:
                size = len(state["frozen"][member]["text"])
                state["results"][member] = response[offset : offset + size]
                offset += size
            state["tokens"][index] = tokens
        member, offsets = state["remaining"][index]
        return [
            [deepcopy(state["results"][member][offset]) for offset in offsets],
            state["tokens"].get(index, [0, 0]),
        ]

    def parse(native, data, filename):
        state = {"capture": True, "calls": [], "results": {}, "tokens": {}, "index": 0}
        local.state = state
        try:
            for state_index, item in enumerate(data):
                if item is not None:
                    fields = [
                        key
                        for key in (
                            "name",
                            "description",
                            "message1",
                            "message2",
                            "message3",
                            "message4",
                        )
                        if item.get(key)
                        and module._entry_field_needs_translation(item, key)
                    ]
                    state.update(
                        stateId=item.get("id"),
                        stateIndex=state_index,
                        seen=False,
                        fields=fields,
                    )
                    module.searchSS(deepcopy(item), None)
            calls = state["calls"]
            if any(not isinstance(call["text"], list) for call in calls):
                local.state = None
                return native(data, filename)
            path = (
                Path(root)
                / "log"
                / ("dazedtl-state-groups-" + digest(filename)[:16] + ".json")
            )
            identity = digest({"calls": calls, "limit": limit, "policy": POLICY})
            config, batch = grouping_config()

            def keyed(call):
                return context(call, config)

            if path.exists():
                saved = read_json(path)
                if saved.get("policy") != POLICY:
                    raise ValueError("Saved state grouping policy is unsupported.")
                frozen = saved["calls"]
                if saved.get("identity") != digest(
                    {"calls": frozen, "limit": limit, "policy": POLICY}
                ):
                    raise ValueError(
                        "Saved state grouping no longer matches its frozen request limit or source."
                    )
                remaining = remaining_calls(calls, frozen)
                chosen = saved["groups"]
                if batch:
                    # A Batch that submitted its estimate's requests saved no
                    # grouping before saving results, and earlier releases
                    # grouped there by the harvested live glossary.
                    regrouped = groups(frozen, limit, keyed)
                    if regrouped != chosen:
                        chosen = regrouped
                        write_json(path, {**saved, "groups": chosen})
            else:
                frozen = calls
                remaining = [
                    (index, list(range(len(call["text"]))))
                    for index, call in enumerate(calls)
                ]
                chosen = groups(calls, limit, keyed)
                write_json(
                    path,
                    {
                        "policy": POLICY,
                        "identity": identity,
                        "calls": calls,
                        "groups": chosen,
                    },
                )
            if (
                not isinstance(chosen, list)
                or any(
                    not isinstance(group, list)
                    or not group
                    or any(type(member) is not int for member in group)
                    or group != sorted(group)
                    for group in chosen
                )
                or sorted(member for group in chosen for member in group)
                != list(range(len(frozen)))
            ):
                raise ValueError(
                    "Saved state grouping is invalid. No fallback request was sent."
                )
            state.update(
                capture=False, groups=chosen, frozen=frozen, remaining=remaining
            )
            return native(data, filename)
        finally:
            local.state = None

    module.translateAI.layer(LAYER, dispatch)
    module.parseSS.layer(LAYER, parse)


def restore(module):
    module.translateAI.remove(LAYER)
    module.parseSS.remove(LAYER)
