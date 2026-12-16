"""Prepare one private engine process from its frozen manual-run plan."""
from __future__ import annotations

import json
import os
from pathlib import Path
from util import extensions, system

ROOT = Path(__file__).resolve().parents[2]


def local_run(plan):
    """Whether a run's worker gets no credential and no network: an estimate,
    or a run that only writes saved and local translations
    (``dazedtl_local_only``, which translateAI also refuses to send from)."""
    return plan["mode"] == "estimate" or plan.get("dazedtl_local_only") is True


@extensions.point
def prepare(root):
    root = Path(root).resolve()
    plan = json.loads(system.read_text(root / "plan.json"))
    os.chdir(root)
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                       "TIKTOKEN_CACHE_DIR": str(ROOT / "data/tokenizers"),
                       "DAZED_GAME_ROOT": str(root / "game"), "DAZED_GLOSSARY_PATH": str(root / "game/.dazedtl/glossary.txt"),
                       "DAZED_INCLUDE_GLOSSARY_BASE": "true", "TRANSLATION_RUN_LOG": str(root / "log/translation.txt")})
    import util.paths as paths
    paths.PROMPT_PATH = root / "context/system.md"
    paths.GLOSSARY_BASE_PATH = root / "context/base-glossary.txt"
    paths.TRANSLATION_CONTEXTS_PATH = root / "context/translation_contexts.json"
    paths.SFX_REFERENCE_PATH = root / "context/sfx.json"
    from util import api_keys
    # Batch history resolves stored credential names through the same vault.
    # A run keeps its selected name even if the UI chooses another credential.
    api_keys.API_KEYS_PATH = root.parents[2] / "settings/api_keys.json"
    if not local_run(plan):
        load_vault = api_keys.load_vault
        def pinned_vault(path=None):
            value = load_vault(path)
            if path is None and plan["key_name"] in value["keys"]:
                value["active"] = plan["key_name"]
            return value
        api_keys.load_vault = pinned_vault
    else:
        api_keys.API_KEYS_PATH = root / "unused-local-vault.json"
        # Local estimation cannot turn into paid requests, including a
        # provider-specific fallback or a tokenizer download.
        os.environ["DAZEDTL_TEST_OFFLINE"] = "1"
        if plan.get("dazedtl_local_only") is True:
            os.environ["DAZEDTL_LOCAL_ONLY"] = "1"
    if os.getenv('DAZEDTL_TEST_OFFLINE') == '1':
        import socket
        def blocked(*_args, **_kwargs):
            raise RuntimeError("Network access is disabled for this local run.")
        socket.create_connection = socket.socket.connect = socket.socket.connect_ex = blocked
    if plan.get("workflow"):
        os.environ.update(plan["workflow"].get("environment", {}))
        # Messages go on to a new page after the rows their window shows.
        rows = plan["workflow"].get("widths", {}).get("messageRows")
        if rows:
            os.environ["messageRows"] = str(rows)
    import util.translation as translation
    if plan.get('batch_link'):
        from .batches import batch_root
        linked = batch_root(root, plan)
        for name, filename in {'BATCH_QUEUE_FILE': 'batch_requests.json', 'BATCH_STATE_FILE': 'batch_state.json',
                               'BATCH_RESULTS_FILE': 'batch_results.json', 'BATCH_LOCK_FILE': 'batch_files.lock',
                               'BATCH_SUBMIT_LOCK_FILE': 'batch_submit.lock'}.items():
            setattr(translation, name, linked / 'log' / filename)
        translation.BATCH_QUEUE_EXPECTED = plan['batch_link']
        from util import batch_history
        batch_history.BATCH_HISTORY_FILE = linked / 'log/batch_history.json'
        for name in ('BATCH_QUEUE_FILE', 'BATCH_STATE_FILE', 'BATCH_RESULTS_FILE'):
            setattr(batch_history, name, getattr(translation, name))
    from importlib import import_module
    from util.engine_options import apply_engine_options
    from util.translation_task import TRANSLATION_MODULE_SPECS
    module_path = next((item[2] for item in TRANSLATION_MODULE_SPECS if item[0] == plan["engine"]), None)
    if module_path is None:
        from .manual import RETIRED_ENGINE
        raise ValueError(RETIRED_ENGINE.format(engine=plan["engine"]))
    module = import_module(module_path)
    apply_engine_options(module, plan["engines"])
    return plan
