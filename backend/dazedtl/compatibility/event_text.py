"""Read installed event-text controls without importing the translation engine."""

import ast
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from dazedtl.translation.files import digest

# The sources Other event text translates.
OTHER = (
    "CODE122",
    "CODE357",
    "CODE355655",
    "CODE356",
    "CODE657",
    "CODE108",
)
# Actor name, nickname and profile changes, which Maps & events translates
# where findings turn them on (engine util/rpgmaker_scope `Names`).
CHANGES = ("CODE320", "CODE324", "CODE325")
# Every source findings decide.
CODES = (*OTHER, *CHANGES)
SELECTORS = {"CODE357": "ENABLED_PLUGINS_357", "CODE355655": "ENABLED_PATTERNS_355655"}
# Plugins split these codes' commands on spaces. Their findings say how each
# built-in handler joins a translation's words and which exact commands stay
# untranslated, kept in these options.
WORDED = {
    "CODE356": ("SPACES_356", "NBSP_356", "KEEP_356"),
    "CODE108": ("SPACES_108", "NBSP_108", "KEEP_108"),
}
# Findings for these codes can add the game's own patterns or handlers for
# text nothing installed captures, kept in these options; see
# engine/util/custom_patterns.py.
CUSTOM = {
    "CODE357": "CUSTOM_357",
    "CODE355655": "CUSTOM_355655",
    "CODE356": "CUSTOM_356",
    "CODE108": "CUSTOM_108",
}
FIELDS = (
    *CODES,
    "CODE122_VAR_RANGES",
    *SELECTORS.values(),
    *(key for keys in WORDED.values() for key in keys),
    *CUSTOM.values(),
)
LABELS = (
    "Variable assignments (122)",
    "MZ plugin commands (357)",
    "Script text (355/655)",
    "MV plugin commands (356)",
    "Picture labels (657)",
    "Comment labels (108)",
    "Actor name changes (320)",
    "Nickname changes (324)",
    "Profile changes (325)",
)
COVERAGE = {
    "CODE122": "IDs select the assignment's starting variable only. Check its entire start/end range, operation, expression, and every internal use. The parser replaces the expression with a quoted translation.",
    "CODE357": "Registered plugin names match headers by substring and use fixed argument keys across commands. Built-in handlers also apply. Individual commands or argument keys cannot be excluded here. Findings can add this game's own handlers for exact plugin commands and arguments.",
    "CODE355655": "Registered patterns translate their captured text. Built-in script handlers also apply. Variable-writing patterns are not restricted by the Code 122 variable IDs. Findings can add this game's own patterns, which take a line before the others.",
    "CODE356": "One switch enables all built-in MV command handlers. Findings can name exact commands to leave untranslated, how each handler joins words, and this game's own patterns, which take a command before the built-in handlers; there is no per-event filter.",
    "CODE657": "Processes the value of メッセージ = ... entries. Other keys are internal and skipped. There is no per-occurrence filter.",
    "CODE108": "Processes the installed comment/notetag patterns throughout selected files. Findings can name exact comments to leave untranslated, how each marker joins words, and this game's own patterns, which take a comment before the installed ones; there is no per-pattern checkbox.",
    "CODE320": "Maps & events translates actor-name changes throughout selected files. The names of an actor the game tests, in a Conditional Branch or a script comparing its name, always stay as they are, as do names holding ■ or _. There is no other per-actor filter.",
    "CODE324": "Maps & events translates nickname changes throughout selected files. There is no per-actor filter.",
    "CODE325": "Maps & events translates profile changes throughout selected files. There is no per-actor filter.",
}


def _literals(tree):
    result = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                try:
                    result[target.id] = ast.literal_eval(value)
                except ValueError, TypeError:
                    pass
    return result


def _builtins(tree, key, subject):
    branches = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and key
        in {item.id for item in ast.walk(node.test) if isinstance(item, ast.Name)}
        and "codeList" in ast.unparse(node.test)
    ]
    branch = max(branches, key=lambda node: len(node.body), default=None)
    if not branch:
        return []
    found = []
    # Only direct dispatch conditions and their elif chain, not regex literals
    # inside handler bodies or conditions inside the selectable-registry loop.
    for statement in branch.body:
        node = statement
        while isinstance(node, ast.If):
            names = {
                item.id for item in ast.walk(node.test) if isinstance(item, ast.Name)
            }
            if subject in names and not any(
                name.startswith("ENABLED_") for name in names
            ):
                for comparison in (
                    item
                    for item in ast.walk(node.test)
                    if isinstance(item, ast.Compare)
                ):
                    operands = [comparison.left, *comparison.comparators]
                    if any(
                        isinstance(item, ast.Name) and item.id == subject
                        for item in operands
                    ):
                        found.extend(
                            item.value
                            for item in operands
                            if isinstance(item, ast.Constant)
                            and isinstance(item.value, str)
                        )
            # The preserved MV choice handler has an unconditional string test.
            # Its actual regex guard is inside the body; it still belongs to
            # the coarse source switch and has no independent control.
            elif (
                key == "CODE356"
                and isinstance(node.test, ast.Constant)
                and isinstance(node.test.value, str)
            ):
                found.append(node.test.value)
            node = node.orelse[0] if len(node.orelse) == 1 else None
    return sorted(set(found))


@lru_cache(maxsize=4)
def _catalog(path, reader, stamps):
    tree = ast.parse(Path(path).read_bytes())
    # The plugin registry, script patterns, comment markers and built-in MV
    # command handlers are the code-text reader's
    # (engine/util/rpgmaker_code_text.py); the module keeps its other
    # handlers inline.
    shared = _literals(ast.parse(Path(reader).read_bytes()))
    handlers = shared.get("HEADER_MAPPINGS_357")
    patterns = shared.get("PATTERNS_355655")
    if not isinstance(handlers, dict) or not isinstance(patterns, dict):
        raise ValueError("The installed engine has no supported event-text registry.")
    controls = []
    for key, label in zip(CODES, LABELS):
        choices, builtins = [], []
        if key == "CODE357":
            choices = [
                {
                    "id": name,
                    "group": "Message and picture text"
                    if any(
                        arg.lower() in {"text", "message", "messagetext"}
                        for arg in args
                    )
                    else "Other plugin text",
                    "details": "Header substring: "
                    + name
                    + "; fixed argument keys: "
                    + ", ".join(args),
                }
                for name, (args, _font) in sorted(handlers.items())
            ]
            builtins = _builtins(tree, key, "headerString")
        elif key == "CODE355655":
            choices = [
                {
                    "id": name,
                    "group": "Variable assignments"
                    if "gameVariables" in name
                    else "Multiline scripts"
                    if multiline
                    else "Single-line scripts",
                    "details": ("Multiline" if multiline else "Single-line")
                    + "; last regex capture is translated: "
                    + regex,
                }
                for name, (regex, multiline) in sorted(patterns.items())
            ]
            builtins = _builtins(tree, key, "jaString")
        elif key == "CODE356":
            read = (
                *shared.get("PATTERNS_356", ()),
                shared.get("POPUP_356"),
                shared.get("NAME_356"),
            )
            builtins = sorted(
                {*_builtins(tree, key, "jaString"), *(row[0] for row in read if row)}
            )
        elif key == "CODE108":
            builtins = [marker for marker, _regex in shared.get("PATTERNS_108", ())]
        controls.append(
            {
                "key": key,
                "label": label,
                "coverage": COVERAGE[key],
                "selector": SELECTORS.get(key),
                "choices": choices,
                "builtins": builtins,
            }
        )
    # Findings depend on the registry and built-in handlers, not on the rest
    # of the module, which engine fixes change in almost every release.
    fingerprint = digest(
        {
            "handlers": handlers,
            "patterns": patterns,
            "builtins": {row["key"]: row["builtins"] for row in controls},
        }
    )
    return {"fingerprint": fingerprint, "source": str(path), "controls": controls}


def catalog(source):
    paths = (
        Path(source) / "modules/rpgmakermvmz.py",
        Path(source) / "util/rpgmaker_code_text.py",
    )
    if any(path.is_symlink() for path in paths):
        raise ValueError("The installed event-text registry must be a regular file.")
    stamps = tuple(
        (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        for stat in (path.stat() for path in paths)
    )
    return deepcopy(_catalog(*map(str, paths), stamps))


def validate_options(options, source):
    from util.engine_options import validate_engine_options

    if not isinstance(options, dict) or set(options) - set(FIELDS):
        raise ValueError("Unknown event-text setting.")
    values = validate_engine_options({"rpgmakermvmz": options}, source)["rpgmakermvmz"]
    if any(key in values for keys in WORDED.values() for key in keys[:2]):
        builtins = {row["key"]: row["builtins"] for row in catalog(source)["controls"]}
        for code, (spaces, nbsp, _keep) in WORDED.items():
            chosen = [*values.get(spaces, []), *values.get(nbsp, [])]
            if set(chosen) - set(builtins[code]) or len(set(chosen)) != len(chosen):
                raise ValueError(
                    "Choose one spacing for each installed built-in handler."
                )
    return values


def custom_problems(options, documents):
    from util.custom_patterns import problems

    return problems(options, documents)
