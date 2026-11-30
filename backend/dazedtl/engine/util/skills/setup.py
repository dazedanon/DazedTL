"""Load editable clipboard skills from data/skills/."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from util.paths import SKILLS_DIR, runtime_data_file
from util.rpgmaker_markers import SUPPORTED_CODE408_MARKERS
from util.rpgmaker_rewrap import WRAPPED_NOTE_TAGS

_ENGINE_MARKERS = {
    "rpgmaker": ("<!-- engine:rpgmaker -->", "<!-- /engine:rpgmaker -->"),
    "wolf": ("<!-- engine:wolf -->", "<!-- /engine:wolf -->"),
}

RPGMAKER_QA_FOCUSES = (
    ("release", "Full game — coverage & release gate"),
    ("database", "Targeted — database files"),
    ("risky-codes", "Targeted — risky event codes"),
    ("dialogue", "Targeted — dialogue, lore & wordplay"),
)

_RPGMAKER_QA_FILENAME = "rpgmaker_translation_qa.md"
_WALKTHROUGH_SKILL_RELATIVE = Path("build-game-walkthrough") / "SKILL.md"
_GENERIC_SETUP_SKILL_RELATIVE = Path("setup-generic-game") / "SKILL.md"
_LOCALIZATION_INVESTIGATION_FILENAME = "localization_investigation.md"
_INVESTIGATION_PHASE_PLACEHOLDER = "{{LOCALIZATION_INVESTIGATION_PHASE}}"
# Investigation discovery runs as three blind subagent passes (thorough) or
# one pass (standard); the file holds both and a prompt keeps the chosen one.
_DISCOVERY_MARKERS = {
    True: ("<!-- discovery:thorough -->", "<!-- /discovery:thorough -->"),
    False: ("<!-- discovery:standard -->", "<!-- /discovery:standard -->"),
}
_CHARACTER_IDENTITY_PLACEHOLDER = "{{CHARACTER_IDENTITY_RULES}}"
_FIRST_LOOK_PLACEHOLDER = "{{FIRST_LOOK}}"
_ON_SCREEN_PLACEHOLDER = "{{ON_SCREEN}}"

_SPEAKER_CROSSCHECK = {
    "rpgmaker": "Actors.json and dialogue across the full event corpus",
    "wolf": "DataBase*.project.json and dialogue across the full event corpus",
}


def build_known_speakers_context(
    engine: str, speakers: Iterable[tuple[str, str]]
) -> str:
    """Render collected nameplates as provisional Setup evidence.

    Speaker collection translates isolated nameplates before Setup has inspected
    the story.  Preserve the useful source-name inventory without presenting its
    context-limited target spellings as approved glossary decisions.
    """
    pairs = [(str(source).strip(), str(target).strip()) for source, target in speakers]
    pairs = [(source, target) for source, target in pairs if source and target]
    if not pairs:
        return ""
    try:
        crosscheck = _SPEAKER_CROSSCHECK[engine]
    except KeyError as exc:
        raise ValueError(f"Unknown setup engine: {engine!r}") from exc

    speaker_lines = "\n".join(f"  {source} ({target})" for source, target in pairs)
    return (
        "<known_speakers>\n"
        "The source names below were extracted from game files before Project Setup. "
        "Targets in parentheses are context-limited machine guesses: they are provisional, "
        "not approved glossary spellings.\n"
        "Use the source names as discovery anchors. Independently verify every target against "
        f"{crosscheck}; replace any unsupported guess. Do not prefer or preserve a target merely "
        "because it appears in this block. For short or ambiguous katakana proper names, search "
        "the full corpus for longer forms, aliases, and self-identification. Treat phonetic, lexical, "
        "and lore-based readings as competing hypotheses. Apply the character-name evidence hierarchy "
        "in Project Setup's investigation phase before finalizing the Glossary.\n\n"
        f"{speaker_lines}\n"
        "</known_speakers>\n"
    )


def _read_skill_file(name: str) -> str:
    path = runtime_data_file(SKILLS_DIR / name)
    if not path.is_file():
        raise FileNotFoundError(f"Skill file missing: {path}")
    return path.read_text(encoding="utf-8")


def _extract_engine_section(text: str, engine: str) -> str:
    """Keep shared body + the requested engine block; drop other engine blocks."""
    start_tag, end_tag = _ENGINE_MARKERS.get(engine, (None, None))
    if not start_tag:
        return text

    result_parts: list[str] = []
    pos = 0
    while pos < len(text):
        next_starts = [
            (text.find(marker[0], pos), eng, marker)
            for eng, marker in _ENGINE_MARKERS.items()
            if text.find(marker[0], pos) != -1
        ]
        if not next_starts:
            result_parts.append(text[pos:])
            break
        next_starts.sort(key=lambda x: x[0])
        idx, eng, (s_tag, e_tag) = next_starts[0]
        result_parts.append(text[pos:idx])
        end_idx = text.find(e_tag, idx)
        if end_idx == -1:
            raise ValueError(f"Unclosed engine block {s_tag} in skill file")
        block_body = text[idx + len(s_tag) : end_idx]
        if eng == engine:
            result_parts.append(block_body.strip("\n") + "\n")
        pos = end_idx + len(e_tag)
    return "".join(result_parts).strip() + "\n"


def _choose_discovery(text: str, thorough: bool) -> str:
    """Keep the chosen discovery section of the investigation and drop the other."""
    for choice, (start, end) in _DISCOVERY_MARKERS.items():
        if text.count(start) != 1 or text.count(end) != 1:
            raise ValueError("The investigation skill must hold both discovery sections")
        head, rest = text.split(start, 1)
        body, tail = rest.split(end, 1)
        text = head + (body.strip("\n") + "\n\n" if choice == thorough else "") + tail.lstrip("\n")
    return text


def _investigation_phase(thorough: bool) -> str:
    """The investigation phase both setup prompts embed, with the chosen discovery."""
    return _choose_discovery(_read_skill_file(_LOCALIZATION_INVESTIGATION_FILENAME).strip(), thorough)


def load_project_setup(
    engine: str = "rpgmaker",
    *,
    prepend: str = "",
    thorough: bool = False,
    first_look: str = "",
    on_screen: str = "",
) -> str:
    """Load one Setup prompt with its shared investigation phase for *engine*.

    *first_look* is the section that has the assistant see the untouched game
    run before any other work, which the app words with its own launch check
    command; without one the prompt has none, as for Assistant-led, whose
    starting prompt takes that look itself. *on_screen* is how the assistant
    confirms RPG Maker widths on screen (with_on_screen).
    """
    raw = _read_skill_file("project_setup.md")
    if raw.count(_FIRST_LOOK_PLACEHOLDER) != 1:
        raise ValueError("Project Setup skill must contain exactly one first look placeholder")
    raw = raw.replace(
        _FIRST_LOOK_PLACEHOLDER + "\n\n",
        first_look.strip() + "\n\n---\n\n" if first_look.strip() else "",
    )
    body = _extract_engine_section(raw, engine)
    if body.count(_INVESTIGATION_PHASE_PLACEHOLDER) != 1:
        raise ValueError(
            "Project Setup skill must contain exactly one investigation phase placeholder"
        )
    body = body.replace(_INVESTIGATION_PHASE_PLACEHOLDER, _investigation_phase(thorough))
    body = _embed_identity_rules(body)
    marker_list = ", ".join(
        f"`{marker}`" for marker in sorted(SUPPORTED_CODE408_MARKERS)
    )
    body = body.replace("{{SUPPORTED_CODE408_MARKERS}}", marker_list or "none")
    body = with_on_screen(_with_note_tags(body), on_screen)
    if prepend:
        return prepend.rstrip() + "\n\n" + body
    return body


def load_clipboard_skill(name: str) -> str:
    """Load a static clipboard prompt from ``data/skills``.

    Read on every copy so edits made in the Skills tab take effect immediately.
    Only a plain Markdown filename is accepted to keep callers inside the shipped
    skills directory.
    """
    path_name = Path(name)
    if path_name.name != name or path_name.suffix.casefold() != ".md":
        raise ValueError(f"Invalid clipboard skill filename: {name!r}")
    return _with_note_tags(_read_skill_file(name).strip()) + "\n"


def with_on_screen(text: str, on_screen: str) -> str:
    """A width task with *on_screen*, how the app has the assistant confirm
    the widths on screen for the game's engine, where it asks for it: one
    text, which the app words with its own helper commands, for Project
    Setup and the Line widths task alike."""
    if _ON_SCREEN_PLACEHOLDER not in text:
        return text
    if not on_screen.strip():
        raise ValueError("Say how this game's widths are confirmed on screen.")
    return text.replace(_ON_SCREEN_PLACEHOLDER, on_screen.strip())


def _with_note_tags(text: str) -> str:
    """A prompt naming the note tags DazedTL wraps where it asks for them."""
    return text.replace(
        "{{WRAPPED_NOTE_TAGS}}", ", ".join(f"`{tag}`" for tag in WRAPPED_NOTE_TAGS)
    )


def load_walkthrough_skill(game_root: str | Path, engine: str) -> str:
    """Load the packaged walkthrough skill with one selected project context."""
    root = str(game_root).strip()
    engine_name = str(engine).strip()
    if not root:
        raise ValueError("A game root is required for the walkthrough skill")
    if not engine_name:
        raise ValueError("An engine hint is required for the walkthrough skill")

    path = runtime_data_file(SKILLS_DIR / _WALKTHROUGH_SKILL_RELATIVE)
    if not path.is_file():
        raise FileNotFoundError(f"Skill file missing: {path}")
    prompt = path.read_text(encoding="utf-8")
    replacements = {
        "{{GAME_ROOT}}": str(Path(root).expanduser().resolve()),
        "{{ENGINE}}": engine_name,
    }
    for placeholder, value in replacements.items():
        if prompt.count(placeholder) != 1:
            raise ValueError(
                f"Walkthrough skill must contain exactly one {placeholder} placeholder"
            )
        prompt = prompt.replace(placeholder, value)
    return prompt.strip() + "\n"


def load_generic_project_setup(game_root: str | Path, *, thorough: bool = False) -> str:
    """Load the generic project-context skill for one exact game folder."""
    root = str(game_root).strip()
    if not root:
        raise ValueError("A project root is required for generic setup")

    path = runtime_data_file(SKILLS_DIR / _GENERIC_SETUP_SKILL_RELATIVE)
    if not path.is_file():
        raise FileNotFoundError(f"Skill file missing: {path}")
    prompt = path.read_text(encoding="utf-8")
    placeholder = "{{GAME_ROOT}}"
    if prompt.count(placeholder) != 1:
        raise ValueError(
            f"Generic setup skill must contain exactly one {placeholder} placeholder"
        )
    if prompt.count(_INVESTIGATION_PHASE_PLACEHOLDER) != 1:
        raise ValueError("Generic setup must contain exactly one investigation phase placeholder")
    prompt = _embed_identity_rules(prompt.replace(_INVESTIGATION_PHASE_PLACEHOLDER, _investigation_phase(thorough)))
    return prompt.replace(
        placeholder, str(Path(root).expanduser().resolve())
    ).strip() + "\n"


def _embed_identity_rules(prompt: str) -> str:
    if prompt.count(_CHARACTER_IDENTITY_PLACEHOLDER) != 1:
        raise ValueError("Setup skill must contain exactly one character identity placeholder")
    return prompt.replace(_CHARACTER_IDENTITY_PLACEHOLDER, _read_skill_file("character_identity.md").strip())


def rpgmaker_qa_skill_file() -> Path:
    """The RPG Maker QA policy file, as QA reads it."""
    return runtime_data_file(SKILLS_DIR / _RPGMAKER_QA_FILENAME)


# The QA policy's section for a task of an Assistant-led game's units (engine
# util/qa/units), which its focus's section ends with.
_QA_UNITS_SECTION = "qa-lines:units"


def rpgmaker_qa_skill_parts(focus: str, units: bool = False) -> tuple[str, str]:
    """The shared RPG Maker QA policy and one focus's section, separately;
    with *units*, the focus's section ends with what a task of an
    Assistant-led game's units reads otherwise."""
    valid_focuses = {key for key, _label in RPGMAKER_QA_FOCUSES}
    if focus not in valid_focuses:
        raise ValueError(f"Unknown RPG Maker QA focus: {focus!r}")

    text = _read_skill_file(_RPGMAKER_QA_FILENAME)
    bodies: dict[str, str] = {}
    sections: list[tuple[int, int]] = []
    for name in [
        *(f"qa-focus:{key}" for key, _label in RPGMAKER_QA_FOCUSES),
        _QA_UNITS_SECTION,
    ]:
        start_marker = f"<!-- {name} -->"
        end_marker = f"<!-- /{name} -->"
        start = text.find(start_marker)
        if start == -1:
            raise ValueError(f"QA skill is missing focus marker: {start_marker}")
        end = text.find(end_marker, start + len(start_marker))
        if end == -1:
            raise ValueError(f"QA skill is missing focus marker: {end_marker}")
        if text.find(start_marker, start + len(start_marker)) != -1:
            raise ValueError(f"QA skill has duplicate focus marker: {start_marker}")
        bodies[name] = text[start + len(start_marker) : end].strip()
        sections.append((start, end + len(end_marker)))
    selected = bodies[f"qa-focus:{focus}"]
    if selected and units:
        selected += "\n\n" + bodies[_QA_UNITS_SECTION]

    common_parts: list[str] = []
    pos = 0
    for start, end in sorted(sections):
        if start < pos:
            raise ValueError("QA focus sections must not overlap")
        common_parts.append(text[pos:start])
        pos = end
    common_parts.append(text[pos:])

    if not selected:
        raise ValueError(f"QA focus section is empty: {focus}")
    return "".join(common_parts).strip(), selected


def load_rpgmaker_qa_skill(focus: str) -> str:
    """Load the shared RPG Maker QA rules plus one exhaustive-screen focus."""
    common, selected = rpgmaker_qa_skill_parts(focus)
    return f"{common}\n\n{selected}\n"


def skills_dir() -> Path:
    return SKILLS_DIR
