"""Install-time patches for the rewritten Forge plugin (unified forge.js)."""

from __future__ import annotations

import json
import re
from pathlib import Path

_BOOTSTRAP_START = "/*<DazedMTLTool-Forge-bootstrap>*/"
_BOOTSTRAP_END = "/*</DazedMTLTool-Forge-bootstrap>*/"

_MODIFIER_ALIASES = {
    "control": "ctrl",
    "ctrl": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "meta": "meta",
    "cmd": "meta",
    "command": "meta",
    "win": "meta",
}

_TOGGLE_UI_KEYSTR_RE = re.compile(
    r"(id:`toggle_ui`,name:`Toggle Cheat UI`,desc:`Show/Hide the cheat panel`,keyStr:`)[^`]+(`)"
)
_SHOW_LAUNCHER_DEFAULT_RE = re.compile(
    r"(favorites:\{\},showLauncher:)![01](,quickSaveSlot:1)"
)
_CONFIG_FILENAME_RE = re.compile(r"`forge-config\.json`")
_CONFIG_PATH_EXPRESSION = (
    "window.__dazedForgeConfigPath || `.dazedtl/forge-config.json`"
)
# The minifier renames identifiers between upstream builds, so the anchors
# below capture names from stable code shapes instead of pinning them.
_ID = r"[A-Za-z_$][\w$]*"
_STORAGE_INIT_RE = re.compile(
    rf"if\((?P<path>{_ID})===null\)try\{{let (?P<require>{_ID})={_ID}\(\);"
    rf"if\(!(?P=require)\)return;let (?P<fs>{_ID})=(?P=require)\(`fs`\);"
    rf"if\(!(?P=fs)\)return;(?P<store>{_ID})=(?P=fs);"
    rf"(?P<body>.*?)\}}catch\((?P<error>{_ID})\)\{{(?P<warn>{_ID})\((?P=error)\),"
    rf"(?P=path)=(?P<name>{_ID})\}}"
)
_KEYS_TAB_KEYDOWN_GUARD_RE = re.compile(
    rf"!(?P<shortcuts>{_ID})\._isFocusedOnInput\(\)&&!(?P=shortcuts)\._hasSelection\(\)"
    rf"&&!\((?P<ui>{_ID})\.visible&&(?P=ui)\.activeTab===(?P<tabs>{_ID})\.Shortcuts\)"
)
_QUICK_LOAD_RE = re.compile(
    rf"quickLoad:function\(\)\{{var {_ID}={_ID}\(function\*\({_ID}=1\)\{{"
    rf"if\(window\.DataManager&&window\.SceneManager&&window\.Scene_Map\)try\{{"
    rf"let {_ID}=window\.DataManager\.loadGame\({_ID}\);"
    rf"[^{{}}]*?(?P<api>{_ID})\.scene\.completeQuickLoad\("
)
# Defines dazedForgeBootstrap, which sets up the file Forge keeps a player's
# settings in and the values they start from.
_BOOTSTRAP_JS = (
    Path(__file__).with_name("bootstrap.js").read_text(encoding="utf-8").strip()
)
# Defines window.__dazedForgeQuickLoad, which the patched quickLoad calls.
_QUICK_LOAD_JS = (
    Path(__file__).with_name("quick_load.js").read_text(encoding="utf-8").strip()
)


def forge_key_str(hotkey: str) -> str:
    """Convert a Dazed forgeHotkey value to Forge shortcut keyStr format."""
    raw = (hotkey or "F10").strip()
    if not raw:
        return "f10"
    parts = re.split(r"\s*\+\s*|\s+", raw)
    out: list[str] = []
    for part in parts:
        token = part.strip().lower()
        if not token:
            continue
        mapped = _MODIFIER_ALIASES.get(token)
        if mapped:
            if mapped not in out:
                out.append(mapped)
        else:
            out.append(token)
    return " ".join(out) or "f10"


def toggle_key(text: str) -> str | None:
    """The key the bootstrap in a patched Forge opens it with, as a player
    reads it ("Ctrl+F10"), or None without one."""
    found = re.search(r'var toggleKey = ("(?:[^"\\]|\\.)*");', text)
    try:
        key = json.loads(found.group(1)) if found else None
    except ValueError:
        return None
    if not isinstance(key, str):
        return None
    return "+".join(part.capitalize() for part in key.split()) or None


def _bootstrap_js(hotkey: str) -> str:
    key_str = json.dumps(forge_key_str(hotkey))
    return f"""{_BOOTSTRAP_START}
(function () {{
  var toggleKey = {key_str};
{_BOOTSTRAP_JS}
  dazedForgeBootstrap(toggleKey);
}})();
{_QUICK_LOAD_JS}
{_BOOTSTRAP_END}"""


def _strip_existing_bootstrap(text: str) -> str:
    while True:
        start = text.find(_BOOTSTRAP_START)
        if start < 0:
            return text
        end = text.find(_BOOTSTRAP_END, start)
        if end < 0:
            return text
        text = text[:start] + text[end + len(_BOOTSTRAP_END) :]
    return text


def _patch_toggle_ui_default(text: str, hotkey: str) -> str:
    """Rewrite Forge's built-in toggle_ui default (Ctrl C) to the Dazed hotkey."""
    key = forge_key_str(hotkey)
    text, n = _TOGGLE_UI_KEYSTR_RE.subn(rf"\g<1>{key}\2", text, count=1)
    if n == 0:
        raise ValueError("Could not patch toggle_ui keyStr in modern Forge bundle")
    return text


def _disable_launcher_default(text: str) -> str:
    """Hide modern Forge's floating launcher; the toggle shortcut remains active."""
    text, n = _SHOW_LAUNCHER_DEFAULT_RE.subn(r"\g<1>!1\2", text, count=1)
    if n == 0:
        raise ValueError("Could not disable modern Forge launcher default")
    return text


def _relocate_config_file(text: str) -> str:
    """Store Forge's runtime settings under the ignored game metadata folder."""
    text, count = _CONFIG_FILENAME_RE.subn(
        _CONFIG_PATH_EXPRESSION, text, count=1
    )
    if count != 1:
        raise ValueError("Could not relocate modern Forge config file")
    return text


def _patch_storage_adapter(text: str) -> str:
    """Load Forge settings from the bootstrap's file/localStorage adapter.

    Upstream resolves its own game root and migrates a www/ copy; the
    bootstrap already resolved the metadata path and migrated older copies.
    """
    def patch(match: re.Match) -> str:
        path, store = match.group("path"), match.group("store")
        reader = re.search(
            rf"{re.escape(store)}\.existsSync\({re.escape(path)}\)\)"
            rf"(?P<read>{_ID})\({re.escape(path)}\)",
            match.group("body"),
        )
        if not reader:
            raise ValueError("Could not find modern Forge's settings reader")
        fs = match.group("fs")
        return (
            f"if({path}===null)try{{let {fs}=window.__dazedForgeFs;"
            f"if(!{fs})return;{store}={fs};{path}=window.__dazedForgeConfigPath;"
            f"{store}.existsSync({path})&&{reader.group('read')}({path})"
            f"}}catch({match.group('error')}){{{match.group('warn')}"
            f"({match.group('error')}),{path}={match.group('name')}}}"
        )

    text, count = _STORAGE_INIT_RE.subn(patch, text)
    if count != 1:
        raise ValueError("Could not patch modern Forge settings storage")
    return text


def _keep_toggle_ui_active_on_keys_tab(text: str) -> str:
    """Keep the required panel toggle active while other keys are disabled."""
    match = _KEYS_TAB_KEYDOWN_GUARD_RE.search(text)
    if not match:
        raise ValueError("Could not keep Forge's UI toggle active on Keys tab")
    shortcuts, ui, tabs = match.group("shortcuts", "ui", "tabs")
    keys_tab = f"{ui}.visible&&{ui}.activeTab==={tabs}.Shortcuts"
    replacements = (
        (
            match.group(0),
            f"!{shortcuts}._isFocusedOnInput()&&!{shortcuts}._hasSelection()",
        ),
        (
            f"{shortcuts}._isFocusedOnInput()||{keys_tab}||",
            f"{shortcuts}._isFocusedOnInput()||",
        ),
        (
            f"for(let e of {shortcuts}.shortcuts)if(!(!e.enabled||!e.keyStr))try{{",
            f"for(let e of {shortcuts}.shortcuts)if(!(!e.enabled||!e.keyStr||"
            f"{keys_tab}&&e.id!==`toggle_ui`))try{{",
        ),
    )
    for old, new in replacements:
        if text.count(old) != 1:
            raise ValueError("Could not keep Forge's UI toggle active on Keys tab")
        text = text.replace(old, new, 1)
    return text


def _quick_load_from_own_scene(text: str) -> str:
    """Send Forge's quick load through the bootstrap's loading scene."""
    matches = list(_QUICK_LOAD_RE.finditer(text))
    if len(matches) != 1:
        raise ValueError("Could not route Forge's quick load through its own scene")
    api = matches[0].group("api")
    start = matches[0].start()
    return (
        text[:start]
        + f"quickLoad:(e=1)=>window.__dazedForgeQuickLoad(e,t=>{api}.scene.__dazedQuickLoadNow(t)),"
        + "__dazedQuickLoadNow:"
        + text[start + len("quickLoad:") :]
    )


def apply_modern_forge_patches(text: str, hotkey: str) -> str:
    """Inject the Dazed hotkey and settings bootstrap, keep the toggle active
    and quick load from a scene of its own."""
    text = _strip_existing_bootstrap(text)
    text = _patch_toggle_ui_default(text, hotkey)
    text = _disable_launcher_default(text)
    text = _relocate_config_file(text)
    text = _patch_storage_adapter(text)
    text = _keep_toggle_ui_active_on_keys_tab(text)
    text = _quick_load_from_own_scene(text)
    bootstrap = _bootstrap_js(hotkey)
    match = re.search(r"\*/\s*\n", text)
    if not match:
        return bootstrap + "\n" + text
    pos = match.end()
    return text[:pos] + bootstrap + "\n" + text[pos:]
