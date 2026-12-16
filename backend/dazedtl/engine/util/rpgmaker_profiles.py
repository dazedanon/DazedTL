"""Shared, Qt-independent RPG Maker workflow phase profiles."""

from util.rpgmaker_code_text import FAMILIES

# Phase profiles applied to rpgmakermvmz.py before each translation run
# ---------------------------------------------------------------------------

# Core database files — translated first (names/descriptions)
DB_FILES = {
    "Actors.json", "Armors.json", "Classes.json", "Enemies.json",
    "Items.json",  "MapInfos.json", "Skills.json",  "States.json",
    "System.json", "Weapons.json",
}

# Event files — translated in phases 1 / 1b / 2
EVENT_FILES_EXACT = {"CommonEvents.json", "Troops.json"}
# Any Map????.json is also an event file (matched by prefix below)

PHASE0_CONFIG = {
    # All event codes OFF — DB files use top-level name/description fields
    "CODE101": False, "CODE401": False, "CODE405": False,
    "CODE102": False, "CODE408": False,
    "CODE111": False, "CODE122": False, "CODE357": False,
    "CODE355655": False, "CODE657": False, "CODE356": False,
    "CODE320": False, "CODE324": False, "CODE325": False,
    "CODE108": False,
}

PHASE1_CONFIG = {
    # Safe dialogue / choices
    "CODE101": True,
    "CODE401": True,
    "CODE405": True,
    "CODE102": True,
    # Actor name, nickname and profile changes (CODE320, CODE324, CODE325)
    # are the project's, as its Event text sources found: some games keep
    # state in an actor's name (util/rpgmaker_scope).
    # Comment continuations are project-dependent: plugins sometimes display
    # them, but most games use them only as internal editor notes.
    "CODE408": False,
    # Risky codes OFF
    "CODE122": False,
    "CODE355655": False,
    "CODE357": False,
    "CODE657": False,
    "CODE356": False,
    "CODE111": False,
    "CODE108": False,
}

PHASE1B_CONFIG = {
    # Dialogue OFF (handled by Phase 1)
    "CODE101": False,
    "CODE401": False,
    "CODE405": False,
    "CODE102": False,
    "CODE408": False,
    # Only 111 ON — build the var-translation cache from string comparisons
    "CODE111": True,
    "CODE122": False,
    "CODE357": False,
    "CODE355655": False,
    "CODE657": False,
    "CODE356": False,
    "CODE320": False,
    "CODE324": False,
    "CODE325": False,
    "CODE108": False,
}

PHASE2_CONFIG = {
    # Dialogue OFF (already handled by Phase 1)
    "CODE101": False,
    "CODE401": False,
    "CODE405": False,
    "CODE102": False,
    "CODE408": False,
    # Name, nickname and profile changes OFF (Maps & events translates them)
    "CODE320": False,
    "CODE324": False,
    "CODE325": False,
    # Risky codes ON (111 OFF — cache already built by Phase 1b)
    "CODE122": True,
    "CODE357": True,
    "CODE111": False,
    "CODE356": False,   # plugin cmd — user can enable manually if needed
    "CODE108": False,   # comment — rarely needed
}


PROFILES = {
    "database": PHASE0_CONFIG,
    "dialogue": PHASE1_CONFIG,
    "variables": PHASE1B_CONFIG,
    "advanced": PHASE2_CONFIG,
}
# The codes Other event text translates, which the project's own options
# switch on or off over the phase's profile.
ADVANCED_CODES = frozenset(FAMILIES)


def phase_options(options, phase, ace, comments):
    """The engine options a run of *phase* freezes: the project's *options*
    under the phase's profile, with Other event text's codes as the project
    chose them, scripts written for VX Ace when *ace*, and Comment text
    (*comments*) deciding 408 in Maps & events."""
    settings = dict(options)
    profile = PROFILES.get(phase, {})
    if phase == "advanced":
        profile = {
            **profile,
            **{key: value for key, value in settings.items() if key in ADVANCED_CODES},
        }
    settings.update(profile)
    # The game decides how scripts are written, whatever the options say.
    settings["VXACE"] = ace
    if phase == "dialogue":
        settings["CODE408"] = comments
    return settings
