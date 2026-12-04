"""
Shared translation utilities for DazedTL.
Centralized translation function used across all modules.
"""

import os
import re
import json
import sqlite3
import time
import random
import unicodedata
import tiktoken
import urllib.request
from importlib import import_module
from types import SimpleNamespace
import hashlib
import threading
import uuid
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache, wraps
from dotenv import load_dotenv
from pathlib import Path
from retry import retry
from util.paths import (
    DATA_DIR,
    read_active_glossary,
    replace_with_retry,
    unlink_with_retry,
)
from util.provider_costs import (
    PRICE_RULES_VERSION,
    batch_price_factor,
    cache_read_multiplier,
    cache_write_multiplier,
    claude_version_name,
    has_billed_cache_writes,
    is_claude_model,
    is_claude_native,
    openai_batch_caches,
    received_at,
    shown_batch_price,
    time_price_factor,
    time_priced_route,
    uncached_usage,
    usage_cost,
)
from util import claude_tokens, request_debug
from util.batch_providers import (
    live_price_route,
    openai_usage,
    rejects_response_format,
    require_gemini_api,
    requires_json_schema,
)
from util import extensions
from util.sfx_reference import build_sfx_reference_text
from util.vocab import (
    character_priority,
    decorative_glossary_alias,
    glossary_category,
    split_glossary_row,
    split_vocab_source_aliases,
)
from util.languages import (
    JAPANESE,
    LATIN_LETTERS,
    active_source,
    sendable,
    source_pattern,
)
from util.prompt_pair import (
    GLOSSARY_HEADING,
    INSTRUCTIONS_HEADING,
    delivered_block,
    render as render_prompt,
    run_language,
    source_context_note,
)
from util.source_text import source_left
from util import system
from dazedtl.settings.providers import OWN_APIS, gateway_headers, gateway_session
from util.target_text import (
    BRACKETS,
    SKIPPED,
    clean_reply,
    corner_quotes,
    normalize_dialogue_typography,
    reply_quotes,
    stranded_kana,
    unsent_text,
)

class _LazyModule:
    """A provider SDK that loads on its first real use.

    Importing both SDKs took most of a worker's startup, seconds on Windows,
    and estimates and Batch collection never call a provider. Settings
    assigned before the SDK loads are kept, read back without loading it,
    and applied once it does.
    """

    def __init__(self, name):
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_settings", {})
        object.__setattr__(self, "_module", None)

    def _load(self):
        if self._module is None:
            module = import_module(self._name)
            for key, value in self._settings.items():
                setattr(module, key, value)
            object.__setattr__(self, "_module", module)
        return self._module

    def __getattr__(self, name):
        if self._module is None and name in self._settings:
            return self._settings[name]
        return getattr(self._load(), name)

    def __setattr__(self, name, value):
        if self._module is None:
            self._settings[name] = value
        else:
            setattr(self._module, name, value)

    def __delattr__(self, name):
        if self._module is None and name in self._settings:
            del self._settings[name]
        else:
            delattr(self._load(), name)


openai = _LazyModule("openai")
anthropic = _LazyModule("anthropic")

# The fixed GPT-4 token counter is shared by translation and Len estimates.
# Prefer its shipped table on clean/offline installations; explicit process
# configuration can still choose another cache directory.
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(DATA_DIR / "tokenizers"))


def batch_glossary_freeze():
    """Glossary text a Batch built its requests with, or None.

    Collect and consume read the freeze taken before collection, restoring it
    from batch state when its file is missing. Other phases, and Batches
    without a freeze, have none."""
    try:
        from util.vocab import (
            BATCH_GLOSSARY_FREEZE_FILE,
            batch_glossary_phase,
            restore_batch_glossary_freeze_from_state,
        )

        if batch_glossary_phase() in {"collect", "consume"}:
            if not BATCH_GLOSSARY_FREEZE_FILE.is_file():
                restore_batch_glossary_freeze_from_state()
            if BATCH_GLOSSARY_FREEZE_FILE.is_file():
                return BATCH_GLOSSARY_FREEZE_FILE.read_text(encoding="utf-8")
    except Exception:
        pass
    return None


def _batch_freeze_glossary_text(fallback=""):
    """Collect-time glossary freeze used for legacy (v4) batch key recovery."""
    frozen = batch_glossary_freeze()
    if frozen is not None:
        return frozen
    if fallback is not None and fallback != "":
        return fallback
    try:
        return read_active_glossary()
    except OSError:
        return ""


def _active_batch_cache_key_version() -> int:
    """Return the key version for the active batch run, else the current default."""
    # Estimate collection is intentionally isolated from resumable paid batch
    # state.  A queued legacy batch must not change how a fresh estimate keys
    # and deduplicates its requests.
    if get_batch_phase() == "estimate":
        return BATCH_CACHE_KEY_VERSION
    snapshotted = getattr(
        _thread_local, "batch_collect_cache_key_version", None
    )
    if snapshotted is not None:
        return snapshotted
    try:
        with _batch_file_lock():
            state = _read_batch_file(BATCH_STATE_FILE)
        if state:
            return int(state.get("cache_key_version", BATCH_CACHE_KEY_VERSION) or BATCH_CACHE_KEY_VERSION)
    except Exception:
        pass
    return BATCH_CACHE_KEY_VERSION


def _batch_stable_cache_context(subbed_text, history, sfx_text, live_vocab_text):
    """Glossary+SFX fingerprint for batch queue/result keys.

    v5+ batch identity ignores glossary/SFX: the paid provider result already
    baked collect-time context into the model output. Older runs still need the
    collect-time freeze so redownload/consume can rematch existing keys.
    """
    if _active_batch_cache_key_version() >= 5:
        return None
    freeze_text = _batch_freeze_glossary_text("")
    if not freeze_text:
        return live_vocab_text
    matched = buildMatchedVocabText(
        parseVocabWithCategories(freeze_text),
        subbed_text,
        history,
    )
    return matched + (sfx_text or "")


# Request logging includes complete prompt payloads and is therefore opt-in.
# The legacy module flag remains available for maintainers and tests, while
# normal users enable it with ``debugRequestLogs=true`` in their environment.
DEBUG = False
DEBUG_LOG_MAX_BYTES = 5 * 1024 * 1024
DEBUG_LOG_BACKUP_COUNT = 2

# Translation output should scale with its source payload, but short structured
# requests still need room for JSON scaffolding and provider reasoning tokens.
# Official providers with known larger limits may use the full safety ceiling;
# unknown OpenAI-compatible routes retain the conservative compatibility cap.
MIN_TRANSLATION_OUTPUT_TOKENS = 8192
COMPAT_TRANSLATION_OUTPUT_TOKENS = 8192
MISTRAL_TRANSLATION_OUTPUT_TOKENS = 16000
MAX_TRANSLATION_OUTPUT_TOKENS = 16384

# Set to True to disable Claude prompt caching for baseline cost comparison.
DISABLE_CACHE = False
# Runs whose frozen policy requires strict structured outputs never fall back to
# weaker JSON or text formats. Older runs keep the native fallbacks.
STRICT_STRUCTURED_OUTPUTS = False
# Whether the short-output checks measure a line without its codes and masks
# (content_text). Workers of runs frozen before the short-outputs policy
# (settings/preferences SHORT_OUTPUTS) measure the whole line, so a run
# approved before reuses every saved line its estimate counted.
CONTENT_TEXT = True
# Whether a reply's lines have the small kana a model leaves in a line
# holding no other Japanese written as Latin letters (util/target_text
# stranded_kana). Workers of runs frozen before the small-kana policy
# (settings/preferences SMALL_KANA) keep them, as they did when approved.
SMALL_KANA = True
# The cache read multiple a run froze from its route's own model list
# (settings/opencode cache_read_multiple), which prices its Live responses'
# cache reads in place of the route's rule (provider_costs usage_cost); None
# for every other run.
LIVE_CACHE_READ_MULTIPLE = None

# Thread-local per-file token breakdown; read by calculateCost() for Claude.
_thread_local = threading.local()

# Cross-thread running total of accurate cache-discounted cost (protected by lock).
_global_accurate_cost      = 0.0
_global_accurate_cost_lock = threading.Lock()


def _add_priced_cost(cost):
    """Add a priced response's cost to the total calculateCost reports."""
    global _global_accurate_cost
    with _global_accurate_cost_lock:
        _global_accurate_cost += cost


@extensions.point
def record_paid(figures):
    """One Live response this worker counted as it arrived
    (_record_live_cost), the billed item it is: *figures* hold its ``input``
    and ``output`` tokens, the billed ``usage`` it was priced from and its
    ``cost``. The host keeps each in the run's evidence ledger
    (compatibility/run_evidence), whose items make up the run's receipts; a
    fetched Batch result is kept as it is read (batch_result_paid)."""


def _usage_to_debug_dict(usage):
    """Extract token counts from provider usage objects for request debugging."""
    return request_debug.usage_to_dict(usage)


def _debug_logging_enabled() -> bool:
    return request_debug.enabled(legacy_enabled=DEBUG)


def _append_rotating_debug_log(path: Path, text: str) -> None:
    """Append debug text while retaining only a small bounded history."""
    request_debug.append_rotating(
        path,
        text,
        max_bytes=DEBUG_LOG_MAX_BYTES,
        backups=DEBUG_LOG_BACKUP_COUNT,
    )


@extensions.point
def _write_request_debug_log(provider, request_payload, usage):
    """Write the exact SDK payload text and returned token usage when enabled."""
    request_debug.write_request(
        provider,
        request_payload,
        usage,
        legacy_enabled=DEBUG,
        max_bytes=DEBUG_LOG_MAX_BYTES,
        backups=DEBUG_LOG_BACKUP_COUNT,
    )


def _log_live_response(provider, request_payload, response):
    """Log a Live response with the UTC time it arrived, the provider's
    ``created`` when it gives one, which the run's evidence records and its
    cost uses (_record_live_cost)."""
    _thread_local.received_at = received_at(getattr(response, "created", None))
    _write_request_debug_log(
        provider, request_payload, getattr(response, "usage", None)
    )

def _normalize_openai_base_url(url: str) -> str:
    """Ensure OpenAI SDK global base_url has a trailing slash."""
    _url = (url or "").strip()
    if _url and not _url.endswith("/"):
        _url += "/"
    return _url


def isClaudeModel(model):
    """True when the model name looks like an Anthropic Claude model."""
    return is_claude_model(model)


def isClaudeNative(model, api_url=None):
    """True when this model routes to the native Anthropic SDK
    (provider_costs.is_claude_native); *api_url* defaults to the engine's
    configured API URL."""
    live_api = os.getenv("api", "") if api_url is None else api_url
    return is_claude_native(model, live_api)


def getBatchProvider(model=None, api_url=None, api_provider=None):
    """Return the configured asynchronous batch backend, if supported."""
    from util.batch_providers import detect_batch_provider

    return detect_batch_provider(
        model if model is not None else os.getenv("model", ""),
        api_url=api_url,
        api_provider=api_provider,
    )


def isBatchSupported(model=None, api_url=None, api_provider=None):
    """Whether Batch Translate can preserve the normal request semantics."""
    return getBatchProvider(model, api_url, api_provider) is not None


def isMistralAPI():
    """True when requests go to the Mistral platform API (la Plateforme).

    Detection is URL-based: the adaptive rate limiter keys off x-ratelimit-*
    headers that only api.mistral.ai sends. Mistral models served through other
    OpenAI-compatible providers (Nvidia, OpenRouter, ...) use the generic path.
    """
    live_api = os.getenv("api", "").strip().lower()
    if "mistral.ai" in live_api:
        return True
    return not live_api and os.getenv("API_PROVIDER", "").strip().lower() == "mistral"


# Models that REJECT sampling params (temperature/top_p/top_k) with a 400 —
# Claude Opus 4.7 and up retired them in favour of adaptive thinking. Matches
# opus-4-7, opus-4-8, opus-4-10+ and fable, but NOT opus-4-6 or Sonnet/Haiku.
_NO_SAMPLING_RE = re.compile(r"opus-4-(?:[7-9]\b|[1-9]\d)|fable", re.I)

# Tracks which distinct batch sizes have already been cache-written during this estimate run.
# Each unique numLines value maps to a distinct output_config schema → one write per size.
# Persisted under a cross-process lock so concurrent GUI subprocesses share state.
_estimate_written_sizes: set = set()
_ESTIMATE_SIZES_FILE = Path("log/estimate_written_sizes.json")
_ESTIMATE_STATE_LOCK_FILE = Path("log/estimate_state.lock")
_ESTIMATE_STATIC_TOKENS_FILE = Path("log/estimate_static_tokens.json")
# The static prompts whose Claude count failed in this estimate: its other
# files take the approximate count without asking again, the next estimate
# asks again.
_estimate_static_uncounted: set = set()


@contextmanager
def _file_lock(path):
    """Cross-process lock held on `path` while the block runs, so concurrent
    file workers serialize a read-merge-write of a file they share."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            # LK_LOCK gives up after 10 one-second tries; keep waiting.
            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _estimate_state_lock():
    """Serialize estimate-only state shared by concurrent file workers."""
    return _file_lock(_ESTIMATE_STATE_LOCK_FILE)

def _load_estimate_written_sizes():
    """Load persisted written-sizes set from disk (for GUI subprocess sharing)."""
    global _estimate_written_sizes
    try:
        if _ESTIMATE_SIZES_FILE.exists():
            with open(_ESTIMATE_SIZES_FILE, "r", encoding="utf-8") as f:
                _estimate_written_sizes = set(json.load(f))
    except Exception:
        _estimate_written_sizes = set()

def _save_estimate_written_sizes():
    """Persist written-sizes set to disk."""
    try:
        _ESTIMATE_SIZES_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _ESTIMATE_SIZES_FILE.with_name(
            f"{_ESTIMATE_SIZES_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(list(_estimate_written_sizes), f)
        system.replace(tmp, _ESTIMATE_SIZES_FILE)
    except Exception:
        pass

def clear_estimate_written_sizes():
    """Reset the written-sizes file, and the prompts whose Claude count
    failed, at the start of a new estimate run."""
    global _estimate_written_sizes
    with _estimate_state_lock():
        _estimate_written_sizes = set()
        _estimate_static_uncounted.clear()
        system.unlink(_ESTIMATE_SIZES_FILE, ignore_errors=True)


def _estimate_static_token_count(static_system, model):
    """Count one static prompt with Claude once and reuse that count across
    parallel workers/runs; the approximate count it falls back to lasts only
    this estimate (clear_estimate_written_sizes)."""
    identity = hashlib.sha256(
        (str(model or "") + "\0" + str(static_system or "")).encode("utf-8")
    ).hexdigest()
    with _estimate_state_lock():
        cache = {}
        try:
            if _ESTIMATE_STATIC_TOKENS_FILE.is_file():
                loaded = json.loads(
                    _ESTIMATE_STATIC_TOKENS_FILE.read_text(encoding="utf-8")
                )
                if isinstance(loaded, dict):
                    cache = loaded
            cached = int(cache.get(identity, 0) or 0)
            if cached > 0:
                return cached
        except Exception:
            cache = {}

        token_count = None
        # A local run blocks the network, where the client would only retry.
        if (
            os.getenv("DAZEDTL_TEST_OFFLINE") != "1"
            and identity not in _estimate_static_uncounted
        ):
            try:
                from util.batch_providers import anthropic_client

                client = anthropic_client(openai.api_key, os.getenv("api", ""))
                backtick = chr(96) * 3
                system_block = [{
                    "type": "text",
                    "text": backtick + "\n" + static_system + "\n" + backtick,
                    "cache_control": {"type": "ephemeral", "ttl": "5m"},
                }]
                response = client.beta.messages.count_tokens(
                    betas=["token-counting-2024-11-01"],
                    model=model,
                    system=system_block,
                    messages=[{"role": "user", "content": "x"}],
                )
                token_count = int(response.input_tokens)
            except Exception:
                _estimate_static_uncounted.add(identity)
        if token_count is None:
            # Only Claude's own count is saved, so a later estimate asks again.
            return approximate_tokens(static_system)

        try:
            cache[identity] = token_count
            _ESTIMATE_STATIC_TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = _ESTIMATE_STATIC_TOKENS_FILE.with_name(
                f"{_ESTIMATE_STATIC_TOKENS_FILE.name}.{os.getpid()}.tmp"
            )
            tmp.write_text(
                json.dumps(cache, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8", newline="\n",
            )
            system.replace(tmp, _ESTIMATE_STATIC_TOKENS_FILE)
        except Exception:
            pass
        return token_count


# Keep the established import surface while allowing desktop review to use
# runtime-code validation without loading provider SDKs.
from util.runtime_text import (
    PROTECTED_PATTERNS, _GENERAL_CONTROL_PATTERN, _ORPHAN_BACKSLASH_PATTERN,
    _CONTROL_CODE_RE, _ORPHAN_BACKSLASH_RE, _FORMAT_SCOPE_RE,
    _escaped_orphan_backslash, _mask_mapped_control_codes, _format_scope_signature,
    extract_control_codes, validate_control_codes, protect_script_codes,
    restore_script_codes, _reprotect_cached_codes, split_protected_codes,
    without_protected_codes, written_orphan_backslashes,
)


def validate_placeholders(original_text, translated_text, replacements):
    """
    Validate that all placeholders from the original text appear in the translation.
    Returns: (is_valid, missing_placeholders, extra_placeholders)
    """
    if not replacements:
        return True, [], []
    
    # Get all placeholders
    all_placeholders = set(replacements.keys())
    
    # Count placeholders in original
    original_counts = {}
    for placeholder in all_placeholders:
        if isinstance(original_text, str):
            original_counts[placeholder] = original_text.count(placeholder)
        elif isinstance(original_text, list):
            original_counts[placeholder] = sum(str(item).count(placeholder) for item in original_text)
    
    # Count placeholders in translation
    translated_counts = {}
    for placeholder in all_placeholders:
        if isinstance(translated_text, str):
            translated_counts[placeholder] = translated_text.count(placeholder)
        elif isinstance(translated_text, list):
            translated_counts[placeholder] = sum(str(item).count(placeholder) for item in translated_text)
    
    # Find mismatches
    missing = []
    extra = []
    for placeholder in all_placeholders:
        orig_count = original_counts.get(placeholder, 0)
        trans_count = translated_counts.get(placeholder, 0)
        
        if trans_count < orig_count:
            missing.append(f"{placeholder} (expected {orig_count}, found {trans_count})")
        elif trans_count > orig_count:
            extra.append(f"{placeholder} (expected {orig_count}, found {trans_count})")
    
    is_valid = len(missing) == 0 and len(extra) == 0
    return is_valid, missing, extra


def content_text(text, protected=()):
    """*text* as the short-output checks measure it: without the codes
    protect_script_codes protects, the placeholders a protected request holds
    in their place, or the literal *protected* tokens a request names, such
    as Assistant-led's ⟦P0⟧ masks. None of them is the line's text, so a
    translation collapsed to its masks and a mark is as short as the mark.
    Runs frozen before that measure the whole line (CONTENT_TEXT)."""
    text = str(text)
    if not CONTENT_TEXT:
        return text.strip()
    for token in sorted(set(protected), key=len, reverse=True):
        text = text.replace(token, "")
    return without_protected_codes(text).strip()


def validate_translation_content(
    original_items, translated_items, langRegex, target_language=None,
    protected=None,
):
    """
    Validate hard content failures that make a translation unsafe or unusable.
    Returns: (is_valid, invalid_indices, reasons)

    Outputs that are too short to carry the source meaning or contain runaway
    character repetition are hard failures.  Accepting either result would
    cache and write visibly corrupt player text.  Short outputs are measured
    without codes and masks (content_text); *protected* lists each item's
    literal protected tokens when a request names any.
    """
    if not isinstance(original_items, list):
        original_items = [original_items]
        translated_items = [translated_items]
        protected = None if protected is None else [protected]
    
    invalid_indices = []
    reasons = []

    for i, (orig, trans) in enumerate(zip(original_items, translated_items)):
        orig_str = str(orig).strip()
        trans_str = str(trans).strip()
        tokens = protected[i] if protected else ()
        
        # Skip if original is empty or placeholder
        if not orig_str or orig_str == "Placeholder Text":
            continue
        
        # Check if original has content that needs translation
        has_source_text = bool(re.search(langRegex, orig_str))
        
        if has_source_text:
            # Original has Japanese text - translation must be substantial
            
            # Check 1: Translation is empty or just whitespace
            if not trans_str:
                invalid_indices.append(i)
                reasons.append(f"Line{i+1}: Empty translation for '{orig_str[:50]}...'")
                continue

            # Check 2: A substantial source cannot validly collapse to one
            # punctuation mark.  This used to be only a warning, which meant
            # the result was cached and written without entering the retry path.
            has_bracketed_control = bool(re.search(r'\\[A-Z]\[', trans_str))
            orig_text = content_text(orig_str, tokens)
            trans_text = content_text(trans_str, tokens)
            if len(trans_text) <= 1 and len(orig_text) > 3 and not has_bracketed_control:
                invalid_indices.append(i)
                reasons.append(
                    f"Line{i+1}: Translation unusually short ('{trans_str}') for "
                    f"'{orig_str[:50]}...'"
                )
                continue
            if (
                len(orig_text) > 10
                and len(trans_text) <= 2
                and not has_bracketed_control
                and not trans_text.isalnum()
            ):
                invalid_indices.append(i)
                reasons.append(
                    f"Line{i+1}: Translation suspiciously short ('{trans_str}') for "
                    f"'{orig_str[:50]}...'"
                )
                continue

            # Check 3: Long runs of one character are model degeneration, not
            # meaningful translation output.
            if re.search(r"(.)\1{44,}", trans_str):
                invalid_indices.append(i)
                reasons.append(
                    f"Line{i+1}: Excessive character repetition (possible model glitch)"
                )
                continue
            
            # Check 4: Runaway translation - translation is excessively long relative to original
            # Catches cases where the model repeats words endlessly (e.g. "it hurts it hurts it hurts...")
            # It measures codes too: a reply repeating one is runaway as well.
            ratio_limit = max(len(orig_str) * 8, 120)
            if len(orig_str) > 10 and len(trans_str) > ratio_limit:
                invalid_indices.append(i)
                reasons.append(f"Line{i+1}: Runaway translation (output {len(trans_str)} chars vs input {len(orig_str)} chars) for '{orig_str[:50]}...'")
                continue
            # Absolute cap: garbage outputs that are not caught by ratio alone
            if len(trans_str) > 4000 and len(trans_str) > len(orig_str) * 3:
                invalid_indices.append(i)
                reasons.append(f"Line{i+1}: Runaway translation (output {len(trans_str)} chars exceeds cap) for '{orig_str[:50]}...'")
                continue

            # Check 5: Japanese must not survive in player text, by the one
            # rule for what needs translating (util/source_text), which lets a
            # translation keep the source's punctuation, kaomoji and censor
            # masks, and a Chinese target the kanji it shares. Japanese
            # inside protected runtime-code parameters is absent here and is
            # restored only after validation.
            if source_left(trans_str, orig_str, target=target_language):
                invalid_indices.append(i)
                reasons.append(f"Line{i+1}: Source-language text remains in translation")
                continue

            # Check 6: Reject leaked structured-response scaffolding such as
            # `}Line1:` that can otherwise become a speaker label.
            if re.search(r"(?:^|[}\]])\s*Line\d+\s*:", trans_str, re.IGNORECASE):
                invalid_indices.append(i)
                reasons.append(f"Line{i+1}: Structured response marker leaked into translation")
                continue

    is_valid = len(invalid_indices) == 0
    return is_valid, invalid_indices, reasons


def content_problems(sources, translations, language, target, protected=None):
    """Why each of *translations* of *sources* fails the content check
    (validate_translation_content), by its index, as accept checks an
    assistant's receipt (dazedtl/translation/results) and Text QA a
    correction (util/qa/fitting): read in the source *language* into
    *target*, each with the kana Guided's reply cleanup writes otherwise
    (util/target_text `kana_written`), as Guided checks a reply once it is
    cleaned, so a small kana that cleanup repairs or leaves out fails no
    line. *protected* lists each one's literal protected tokens."""
    from util.languages import reading
    from util.target_text import kana_written

    protected = protected or [()] * len(sources)
    with reading(language, target):
        _valid, invalid, reasons = validate_translation_content(
            list(sources),
            [
                kana_written(text, target, tokens)
                for text, tokens in zip(translations, protected, strict=True)
            ],
            source_pattern(language=language),
            target,
            protected=list(protected),
        )
    return {
        index: reason.split(": ", 1)[-1]
        for index, reason in zip(invalid, reasons, strict=True)
    }


def _is_map_name_batch(request_instructions) -> bool:
    """Return True when this request appears to be map-location name translation."""
    if not request_instructions:
        return False
    if isinstance(request_instructions, (list, tuple)):
        return any(_is_map_name_batch(item) for item in request_instructions)
    lowered = str(request_instructions).casefold()
    return "rpg location name" in lowered


# One OpenCode session for this engine process, a Guided file or a reused
# worker's sequence of files, whose requests go out one after another and
# share their prompt's cached prefix (settings/providers gateway_headers).
GATEWAY_SESSION = gateway_session()

# Load .env, strip accidental whitespace, set base URL / org / API key.
# Gemini/Mistral use their endpoints only when no custom API URL is set.
load_dotenv()
api_provider = os.getenv("API_PROVIDER", "openai").lower()
env_api = os.getenv("api", "").strip()
if api_provider in ("gemini", "mistral") and not env_api:
    openai.base_url = _normalize_openai_base_url(OWN_APIS[api_provider])
    openai.organization = None
else:
    if env_api:
        openai.base_url = _normalize_openai_base_url(env_api)
    # Support both 'organization' (gui/.env.example) and legacy 'org' names
    org = os.getenv("organization") or os.getenv("org")
    if org:
        openai.organization = org.strip()
# The module client's own headers, a gateway's at its address.
openai.default_headers = gateway_headers(env_api, GATEWAY_SESSION)

# The SDK itself requires a non-empty value even when a local compatible server
# does not authenticate requests. Only use the placeholder for an explicitly
# keyless vault entry so missing cloud credentials still fail normally.
_env_key = os.getenv("key", "").strip()
_key_optional = os.getenv("API_KEY_OPTIONAL", "").strip().lower() in ("1", "true", "yes")
openai.api_key = _env_key or ("not-needed" if _key_optional else "")

# Translation cache management
CACHE_FILE = Path("log/translation_cache.json")
CACHE_LOCK_FILE = Path("log/translation_cache.lock")
CACHE_LOCK = threading.RLock()
CACHE_PENDING_MARKER = "__translation_pending__"
CACHE_PENDING_TTL = 600
CACHE_WAIT_INTERVAL = 0.25
BATCH_CACHE_KEY_VERSION = 5
# v5+: batch queue/result identity is payload + language + request_context only.
# Glossary/SFX still go into the provider prompt at collect time, and still
# fingerprint the live translation cache, but they must not block consume after
# Pass 2 harvests names into glossary.txt.

# Request context has two independent parts: preceding Japanese source and
# per-call instructions. Keeping both in the provider payload and cache key
# prevents source text from masquerading as model output or dropping directives.
CONTEXT_SOURCE = "source_context"
CONTEXT_INSTRUCTIONS = "instructions"
_REQUEST_CONTEXT_KINDS = {
    CONTEXT_SOURCE,
    CONTEXT_INSTRUCTIONS,
}
_cache = None

def _translation_cache_file_lock():
    """Cross-process lock for translation_cache.json."""
    return _file_lock(CACHE_LOCK_FILE)

_CACHE_SQLITE_HEADER = b"SQLite format 3\x00"
_CACHE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS translations "
    "(cache_key TEXT PRIMARY KEY, value_json TEXT NOT NULL)"
)


def _initialize_cache_database(path, values=None):
    connection = sqlite3.connect(path, timeout=30)
    try:
        connection.execute(_CACHE_SCHEMA)
        if values:
            connection.executemany(
                "INSERT OR REPLACE INTO translations(cache_key, value_json) "
                "VALUES (?, ?)",
                (
                    (
                        str(key),
                        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                    )
                    for key, value in values.items()
                ),
            )
        connection.commit()
    finally:
        connection.close()


def _ensure_cache_database():
    """Create the transactional cache and migrate the legacy JSON snapshot."""
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "rb") as cache_file:
                is_sqlite = cache_file.read(len(_CACHE_SQLITE_HEADER)) == _CACHE_SQLITE_HEADER
        except OSError:
            is_sqlite = False
        if is_sqlite:
            try:
                _initialize_cache_database(CACHE_FILE)
                return
            except sqlite3.DatabaseError:
                # Match the old cache's fail-open behavior: a corrupt cache is
                # replaceable and must never block translation work.
                pass

    legacy = {}
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as cache_file:
                loaded = json.load(cache_file)
                if isinstance(loaded, dict):
                    legacy = loaded
        except Exception:
            legacy = {}

    tmp_file = CACHE_FILE.with_name(
        f"{CACHE_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        if tmp_file.exists():
            system.unlink(tmp_file)
        _initialize_cache_database(tmp_file, legacy)
        system.replace(tmp_file, CACHE_FILE)
    finally:
        for leftover in (
            tmp_file,
            tmp_file.with_name(tmp_file.name + "-journal"),
        ):
            system.unlink(leftover, ignore_errors=True)


def _cache_connection():
    _ensure_cache_database()
    return sqlite3.connect(CACHE_FILE, timeout=30)


def _read_cache_entry(key):
    connection = _cache_connection()
    try:
        row = connection.execute(
            "SELECT value_json FROM translations WHERE cache_key = ?",
            (key,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except Exception:
        return None


def _write_cache_entry(key, value):
    connection = _cache_connection()
    try:
        with connection:
            connection.execute(
                "INSERT OR REPLACE INTO translations(cache_key, value_json) "
                "VALUES (?, ?)",
                (
                    key,
                    json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                ),
            )
    finally:
        connection.close()


def _delete_cache_entry(key):
    connection = _cache_connection()
    try:
        with connection:
            connection.execute(
                "DELETE FROM translations WHERE cache_key = ?",
                (key,),
            )
    finally:
        connection.close()


def _read_cache_from_disk():
    """Read the transactional cache; return an empty dict if unavailable."""
    try:
        connection = _cache_connection()
        try:
            rows = connection.execute(
                "SELECT cache_key, value_json FROM translations"
            ).fetchall()
        finally:
            connection.close()
        cache = {}
        for key, value_json in rows:
            try:
                cache[key] = json.loads(value_json)
            except Exception:
                continue
        return cache
    except Exception:
        return {}


def _write_cache_to_disk(cache):
    """Atomically replace the transactional cache with a complete snapshot."""
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = CACHE_FILE.with_name(
        f"{CACHE_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        if tmp_file.exists():
            system.unlink(tmp_file)
        _initialize_cache_database(tmp_file, cache)
        system.replace(tmp_file, CACHE_FILE)
    finally:
        for leftover in (
            tmp_file,
            tmp_file.with_name(tmp_file.name + "-journal"),
        ):
            system.unlink(leftover, ignore_errors=True)

def _is_pending_cache_entry(value):
    return isinstance(value, dict) and value.get(CACHE_PENDING_MARKER) is True

def _is_stale_pending_cache_entry(value):
    if not _is_pending_cache_entry(value):
        return False
    try:
        return time.time() - float(value.get("time", 0)) > CACHE_PENDING_TTL
    except Exception:
        return True

def _is_own_pending_cache_entry(value):
    return (
        _is_pending_cache_entry(value)
        and value.get("pid") == os.getpid()
        and value.get("thread") == threading.get_ident()
    )

def _pending_cache_entry():
    return {
        CACHE_PENDING_MARKER: True,
        "pid": os.getpid(),
        "thread": threading.get_ident(),
        "time": time.time(),
    }


def _track_cache_reservation(key):
    """Associate a newly claimed cache key with the active translation call."""
    scopes = getattr(_thread_local, "cache_reservation_scopes", None)
    if scopes:
        scopes[-1].add(key)


def _release_cache_reservation_key(key):
    """Remove *our* pending marker without disturbing another worker's value."""
    global _cache
    try:
        with CACHE_LOCK:
            with _translation_cache_file_lock():
                if _is_own_pending_cache_entry(_read_cache_entry(key)):
                    _delete_cache_entry(key)
                if isinstance(_cache, dict) and _is_own_pending_cache_entry(
                    _cache.get(key)
                ):
                    _cache.pop(key, None)
    except Exception:
        # Reservation cleanup is best effort. A stale marker remains bounded by
        # CACHE_PENDING_TTL and must never replace the translation exception.
        pass


@contextmanager
def _cache_reservation_scope():
    """Release unresolved cache reservations when one translate call exits."""
    scopes = getattr(_thread_local, "cache_reservation_scopes", None)
    if scopes is None:
        scopes = []
        _thread_local.cache_reservation_scopes = scopes
    reservations = set()
    scopes.append(reservations)
    try:
        yield
    finally:
        scopes.pop()
        for key in reservations:
            _release_cache_reservation_key(key)

def _merge_translation_caches(base, overlay):
    """Merge cache dictionaries while never replacing a translation with pending."""
    merged = dict(base or {})
    for key, value in (overlay or {}).items():
        existing = merged.get(key)
        if _is_pending_cache_entry(value) and existing is not None:
            if not _is_pending_cache_entry(existing):
                continue
            if not _is_stale_pending_cache_entry(existing):
                continue
        merged[key] = value
    return merged

def clear_cache():
    """Clear the translation cache (called at start of each run)"""
    global _cache
    with CACHE_LOCK:
        _cache = {}
        with _translation_cache_file_lock():
            for path in (
                CACHE_FILE,
                CACHE_FILE.with_name(CACHE_FILE.name + "-journal"),
                CACHE_FILE.with_name(CACHE_FILE.name + "-wal"),
                CACHE_FILE.with_name(CACHE_FILE.name + "-shm"),
            ):
                system.unlink(path, ignore_errors=True)

def load_cache():
    """Load the translation cache from disk."""
    global _cache
    with CACHE_LOCK:
        with _translation_cache_file_lock():
            disk_cache = _read_cache_from_disk()
            if _cache:
                disk_cache = _merge_translation_caches(disk_cache, _cache)
            _cache = disk_cache
        return _cache

def save_cache():
    """Save the translation cache to disk, preserving entries from other workers."""
    global _cache
    if _cache is None:
        return

    if (
        _translation_cache_writes_deferred()
        or getattr(_thread_local, "batch_collect_cache_snapshot", False)
    ):
        return
    
    with CACHE_LOCK:
        try:
            with _translation_cache_file_lock():
                disk_cache = _read_cache_from_disk()
                disk_cache = _merge_translation_caches(disk_cache, _cache)
                _cache = disk_cache
                _write_cache_to_disk(_cache)
        except Exception:
            pass


def _translation_cache_writes_deferred():
    return bool(getattr(_thread_local, "defer_translation_cache_writes", 0))


@contextmanager
def deferred_translation_cache_writes():
    """Buffer cache mutations and persist them once when the outer scope exits.

    Batch consume runs one file per subprocess and never makes live provider
    calls. It therefore does not need per-request pending markers or durable
    cache writes. Keeping the mutations in memory avoids repeatedly parsing and
    serializing the complete global cache while a fetched result set is applied.
    """
    depth = int(getattr(_thread_local, "defer_translation_cache_writes", 0))
    outermost = depth == 0
    if outermost:
        load_cache()
        _thread_local.deferred_translation_cache_dirty = False
    _thread_local.defer_translation_cache_writes = depth + 1
    try:
        yield
    finally:
        _thread_local.defer_translation_cache_writes = depth
        if outermost:
            dirty = bool(
                getattr(_thread_local, "deferred_translation_cache_dirty", False)
            )
            try:
                del _thread_local.deferred_translation_cache_dirty
            except AttributeError:
                pass
            if dirty:
                save_cache()


@contextmanager
def batch_collect_snapshot_reads():
    """Snapshot read-only collect inputs once for one file subprocess.

    Fresh collection clears the translation cache before speaker preflight.
    List requests only read that cache and are deduplicated again by their
    durable queue key, so rereading it under a cross-process lock for every
    chunk adds contention without changing submitted work. Live scalar name
    translations still use the synchronized cache path and update this
    process's in-memory copy.
    """
    previous_cache_mode = getattr(
        _thread_local, "batch_collect_cache_snapshot", None
    )
    previous_version = getattr(
        _thread_local, "batch_collect_cache_key_version", None
    )
    load_cache()
    version = _active_batch_cache_key_version()
    _thread_local.batch_collect_cache_snapshot = True
    _thread_local.batch_collect_cache_key_version = version
    try:
        yield
    finally:
        if previous_cache_mode is None:
            try:
                del _thread_local.batch_collect_cache_snapshot
            except AttributeError:
                pass
        else:
            _thread_local.batch_collect_cache_snapshot = previous_cache_mode
        if previous_version is None:
            try:
                del _thread_local.batch_collect_cache_key_version
            except AttributeError:
                pass
        else:
            _thread_local.batch_collect_cache_key_version = previous_version

def expand_clean_to_batch(clean_values, tItem, corrupted_map, no_japanese_map):
    """Re-insert skipped originals around AI-translated (clean) values.

    The cache key is built from the Japanese-only payload, so cached values hold
    only the translatable items. corrupted_map / no_japanese_map hold the skipped
    originals keyed by their position in the full batch. Returns a list aligned
    1:1 with tItem. Falls back to the source line if clean_values runs short.
    """
    expanded = []
    clean_idx = 0
    for j in range(len(tItem)):
        if j in corrupted_map:
            expanded.append(corrupted_map[j])
        elif j in no_japanese_map:
            expanded.append(no_japanese_map[j])
        elif clean_idx < len(clean_values):
            expanded.append(clean_values[clean_idx])
            clean_idx += 1
        else:
            expanded.append(tItem[j])
    return expanded

def _normalize_cache_request_context(request_context):
    """Return the stable, API-relevant form of conversation history."""
    if request_context is None:
        return ""
    if isinstance(request_context, (list, tuple)):
        values = [
            str(item) for item in request_context
            if item is not None and str(item).strip()
        ]
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    if isinstance(request_context, dict):
        return json.dumps(
            request_context,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    value = str(request_context)
    return value if value.strip() else ""


def _context_items(context):
    """Return non-empty request-context strings without changing their order."""
    if isinstance(context, (list, tuple)):
        return [str(item) for item in context if item and str(item).strip()]
    if context and str(context).strip():
        return [str(context)]
    return []


def _typed_request_context(source_context=None, instructions=None):
    """Build the cache-safe context document used by live and batch calls."""
    source_items = _context_items(source_context)
    instruction_items = _context_items(instructions)
    if not source_items and not instruction_items:
        return None
    return {
        "instructions": instruction_items,
        "source_items": source_items,
    }


def _initial_context_kind(context):
    """Infer legacy translateAI arguments while callers migrate to typed context."""
    if not _context_items(context):
        return CONTEXT_SOURCE
    # Existing scalar contexts come from data/translation_contexts.json and are
    # request instructions. Existing lists are preceding source captured by the
    # game parsers. Results generated inside translateAI are marked explicitly.
    return CONTEXT_SOURCE if isinstance(context, (list, tuple)) else CONTEXT_INSTRUCTIONS


def _request_context_parts(context, kind=None, request_instructions=None):
    """Return independent ``(source_items, instruction_items)`` lists.

    Legacy callers still pass either a source list or an instruction scalar.
    Modern callers and persisted batch entries use a document containing both.
    """
    parsed = context
    if isinstance(context, str) and context.strip().startswith("{"):
        try:
            parsed = json.loads(context)
        except json.JSONDecodeError:
            parsed = context

    source_items = []
    instruction_items = []
    if isinstance(parsed, dict):
        if "source_items" in parsed or "instructions" in parsed:
            source_items = _context_items(parsed.get("source_items"))
            instruction_items = _context_items(parsed.get("instructions"))
        else:
            legacy_kind = parsed.get("kind")
            legacy_items = parsed.get("items")
            if legacy_kind == CONTEXT_INSTRUCTIONS:
                instruction_items = _context_items(legacy_items)
            elif legacy_kind == CONTEXT_SOURCE:
                source_items = _context_items(legacy_items)
            else:
                resolved_kind = (
                    kind if kind in _REQUEST_CONTEXT_KINDS else CONTEXT_SOURCE
                )
                if resolved_kind == CONTEXT_INSTRUCTIONS:
                    instruction_items = _context_items(context)
                else:
                    source_items = _context_items(context)
    else:
        resolved_kind = (
            kind if kind in _REQUEST_CONTEXT_KINDS else _initial_context_kind(parsed)
        )
        if resolved_kind == CONTEXT_INSTRUCTIONS:
            instruction_items = _context_items(parsed)
        else:
            source_items = _context_items(parsed)

    instruction_items.extend(_context_items(request_instructions))
    return source_items, instruction_items


def _coerce_typed_request_context(context, default_kind=CONTEXT_SOURCE):
    """Return a typed context document, accepting serialized modern input."""
    source_items, instruction_items = _request_context_parts(
        context, default_kind
    )
    return _typed_request_context(source_items, instruction_items)


def _serialized_request_context_is_typed(context):
    """Whether persisted non-empty context uses the current typed schema."""
    if context is None or context == "":
        return True
    parsed = context
    if isinstance(context, str):
        try:
            parsed = json.loads(context)
        except json.JSONDecodeError:
            return False
    if not isinstance(parsed, dict):
        return False
    if set(parsed) != {"instructions", "source_items"}:
        return False
    instructions = parsed.get("instructions")
    source_items = parsed.get("source_items")
    if not isinstance(instructions, list) or not isinstance(source_items, list):
        return False
    combined = instructions + source_items
    return bool(combined) and all(
        item is not None and str(item).strip() for item in combined
    )


def _batch_entry_context_is_current(entry):
    """Whether a queued request is safe under the current context schema."""
    if not isinstance(entry, dict) or "request_context" not in entry:
        return False
    try:
        version = int(entry.get("cache_key_version", 1) or 1)
    except (TypeError, ValueError):
        return False
    return (
        version >= BATCH_CACHE_KEY_VERSION
        and _serialized_request_context_is_typed(entry.get("request_context"))
    )


def get_cache_key(payload, language, cache_context=None, request_context=None):
    """Generate a cache key for a payload and its dynamic/request context.

    ``cache_context`` is normally the subset of the active glossary matched to
    this payload. Keeping it in the key prevents a translation produced with an
    old spelling from surviving a relevant glossary edit, without invalidating
    unrelated payloads when some other glossary entry changes.
    """
    # Use hash to keep keys short but unique
    payload_str = str(payload) if payload is not None else ""
    combined = f"{payload_str}|{language}"
    # A Japanese source, every run's before the source became a setting,
    # keeps its keys; another source's translations never answer for it.
    source = active_source()
    if source != JAPANESE:
        combined += f"|source:{source}"
    # Preserve legacy keys when this payload matches no glossary entries. Those
    # translations are unaffected by glossary edits, so invalidating them would
    # only waste cache/batch work during an upgrade.
    if cache_context:
        context_hash = hashlib.sha256(
            str(cache_context).encode("utf-8")
        ).hexdigest()
        combined += f"|context:{context_hash}"
    normalized_request_context = _normalize_cache_request_context(request_context)
    if normalized_request_context:
        request_hash = hashlib.sha256(
            normalized_request_context.encode("utf-8")
        ).hexdigest()
        combined += f"|request:{request_hash}"
    return hashlib.md5(combined.encode("utf-8")).hexdigest()

def get_cached_translation(
    payload, language, cache_context=None, request_context=None
):
    """Get cached translation if it exists"""
    global _cache
    key = get_cache_key(payload, language, cache_context, request_context)

    if _translation_cache_writes_deferred():
        with CACHE_LOCK:
            entry = (_cache or {}).get(key)
            if entry is None or _is_pending_cache_entry(entry):
                return None
            return entry

    while True:
        with CACHE_LOCK:
            with _translation_cache_file_lock():
                entry = _read_cache_entry(key)
                if (
                    entry is None
                    or _is_stale_pending_cache_entry(entry)
                    or _is_own_pending_cache_entry(entry)
                ):
                    pending = _pending_cache_entry()
                    _write_cache_entry(key, pending)
                    _track_cache_reservation(key)
                    if _cache is None:
                        _cache = {}
                    _cache[key] = pending
                    return None

                if not _is_pending_cache_entry(entry):
                    if _cache is None:
                        _cache = {}
                    _cache[key] = entry
                    return entry

        time.sleep(CACHE_WAIT_INTERVAL)

@extensions.point
def cache_translation(
    payload, translation, language, cache_context=None, request_context=None
):
    """Cache a translation payload and its response"""
    global _cache
    key = get_cache_key(payload, language, cache_context, request_context)

    if _translation_cache_writes_deferred():
        with CACHE_LOCK:
            if _cache is None:
                _cache = {}
            _cache[key] = translation
            _thread_local.deferred_translation_cache_dirty = True
        return
    
    with CACHE_LOCK:
        with _translation_cache_file_lock():
            _write_cache_entry(key, translation)
            if _cache is None:
                _cache = {}
            _cache[key] = translation


@extensions.point
def keep_original_lines(
    payload, language, cache_context=None, request_context=None, lines=None
):
    """A response was kept but for *lines*, {line number: reason}, which
    keep their original text because they failed validation."""


def _log_kept_lines(config, filename, payload, output, kept, attempts, pbar):
    """Record the lines a kept response left in their original text."""
    if pbar:
        pbar.write(
            f"Kept the response but for {len(kept)} line(s), which keep their "
            "original text. Check mismatch log."
        )
    try:
        output = format_translation_response_for_log(output)
    except Exception:
        pass
    with open(config.mismatchLogPath, "a+", encoding="utf-8") as mismatchFile:
        mismatchFile.write(f"Lines kept in {active_source()}: {filename}\n")
        mismatchFile.write(f"After {attempts} attempts:\n")
        for reason in kept.values():
            mismatchFile.write(f"{reason}\n")
        mismatchFile.write(f"Input:\n{payload}\n")
        mismatchFile.write(f"Provider output:\n{output}\n\n")


# Variable translation map (code 122 <-> code 111 consistency)
VAR_MAP_FILE = Path("log/var_translation_map.json")
VAR_MAP_LOCK_FILE = Path("log/var_translation_map.lock")
VAR_MAP_LOCK = threading.Lock()
_var_map = None

def clear_var_map():
    """Clear the variable translation map (called at start of each run)"""
    global _var_map
    with VAR_MAP_LOCK:
        _var_map = {}
        system.unlink(VAR_MAP_FILE, ignore_errors=True)

def _load_var_map():
    """Load the variable translation map from disk (always re-reads to pick up
    entries written by other subprocesses)."""
    global _var_map
    _var_map = {}
    try:
        if VAR_MAP_FILE.exists():
            _var_map = json.loads(system.read_bytes(VAR_MAP_FILE))
    except Exception:
        _var_map = {}
    return _var_map

def _save_var_map():
    """Save the variable translation map to disk.
    Re-reads the file and merges under a cross-process lock, so entries other
    file workers saved are never lost; a re-read that fails raises instead of
    counting as empty."""
    global _var_map
    if _var_map is None:
        return
    with _file_lock(VAR_MAP_LOCK_FILE):
        disk_map = {}
        if VAR_MAP_FILE.exists():
            disk_map = json.loads(system.read_text(VAR_MAP_FILE))
        disk_map.update(_var_map)
        _var_map = disk_map
        tmp_file = VAR_MAP_FILE.with_suffix(".tmp")
        with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
            json.dump(_var_map, f, ensure_ascii=False, indent=2)
        system.replace(tmp_file, VAR_MAP_FILE)

def get_var_translation(original):
    """Look up a cached variable translation. Returns the translation or None."""
    with VAR_MAP_LOCK:
        m = _load_var_map()
        return m.get(original)

def set_var_translation(original, translated):
    """Store a variable translation and persist to disk.
    Skips if the translation is identical to the original (untranslated).
    """
    if original == translated:
        return
    with VAR_MAP_LOCK:
        m = _load_var_map()
        m[original] = translated
        _save_var_map()

def set_var_translations_batch(pairs):
    """Store multiple variable translations at once and persist to disk.
    pairs: list of (original, translated) tuples
    Skips pairs where the translation is identical to the original (untranslated).
    """
    with VAR_MAP_LOCK:
        m = _load_var_map()
        for original, translated in pairs:
            if original != translated:
                m[original] = translated
        _save_var_map()


# ===== Asynchronous provider batches (50% off all token usage) =====
# Batch integration by Len — two-pass collect/consume flow; see README Credits.
# Batch translation is a two-pass flow driven by the batch phase (kept in the
# BATCH_PHASE env var so GUI subprocesses inherit it):
#   collect: translateAI builds each cache-missed request (byte-identical to a
#            live request, including the cached system block) and queues it
#            instead of calling the API. Text is left untranslated.
#   estimate: same request construction as collect, written to an isolated
#             disposable queue that can never be submitted or resumed.
#   consume: translateAI feeds fetched responses through the normal validation
#            and restore path; missing or invalid results fail closed without a
#            surprise full-price live request.
# Between the passes, submit/poll/fetch the queue with runTranslationBatches().
BATCH_QUEUE_FILE   = Path("log/batch_requests.json")
BATCH_ESTIMATE_QUEUE_FILE = Path("log/estimate_requests.json")
BATCH_STATE_FILE   = Path("log/batch_state.json")
BATCH_RESULTS_FILE = Path("log/batch_results.json")
BATCH_LOCK_FILE    = Path("log/batch_files.lock")
BATCH_SUBMIT_LOCK_FILE = Path("log/batch_submit.lock")
# A desktop recovery worker may pin a linked legacy queue. Other callers keep
# the established queue lifecycle; the guard is checked inside the submit lock.
BATCH_QUEUE_EXPECTED = None
BATCH_LOCK = threading.RLock()
# Legacy public constants retained for extensions/tests. Submission uses the
# stricter provider-specific limits from util.batch_providers.
BATCH_MAX_REQUESTS = 100_000
BATCH_MAX_BYTES    = 200 * 1024 * 1024
BATCH_QUEUE_BUFFER_MAX_ENTRIES = 64
BATCH_QUEUE_BUFFER_MAX_SECONDS = 15.0

_batch_phase = None
_batch_results = None      # in-memory copy of BATCH_RESULTS_FILE (read-only during consume)
_batch_queue_pending = {}  # process-local queue entries not yet flushed to disk
_batch_sent_provider = None  # the saved Batch's provider, read once a phase


def set_batch_phase(phase):
    """Set the batch phase for this process and any subprocesses it spawns."""
    global _batch_phase, _batch_results, _batch_sent_provider
    _batch_phase = phase if phase in ("collect", "consume", "estimate") else None
    if _batch_phase:
        os.environ["BATCH_PHASE"] = _batch_phase
    else:
        os.environ.pop("BATCH_PHASE", None)
    _batch_results = None  # phase change invalidates the in-memory results copy
    _batch_sent_provider = None


def appliedBatchProvider(model=None):
    """The Batch provider whose results a consume pass applies and prices:
    the one the settings send a Batch to (getBatchProvider), else the one
    the run's saved Batch was sent to, so settings that no longer offer it,
    as a Custom Gemini-compatible proxy's no longer offer Gemini's, still
    apply its results, which never sends (translateAI); None for neither,
    and outside a consume pass the settings' alone."""
    global _batch_sent_provider
    provider = getBatchProvider(model)
    if provider or get_batch_phase() != "consume":
        return provider
    if _batch_sent_provider is None:
        # Written atomically (_write_batch_file), so it is read without the
        # batch file lock, which a caller pricing a result could be holding.
        state = _read_batch_file(BATCH_STATE_FILE)
        _batch_sent_provider = str(state.get("provider") or "")
    return _batch_sent_provider or None


def get_batch_phase():
    """Current batch phase, or None when batch translation is off."""
    if _batch_phase:
        return _batch_phase
    phase = os.getenv("BATCH_PHASE", "").strip().lower()
    return phase if phase in ("collect", "consume", "estimate") else None


def _batch_file_lock():
    """Cross-process lock for the batch queue/state/results files."""
    return _file_lock(BATCH_LOCK_FILE)


@contextmanager
def _batch_submit_lock():
    """Prevent concurrent paid submissions for the translation batch queue."""
    BATCH_SUBMIT_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(BATCH_SUBMIT_LOCK_FILE, "a+b") as lock_file:
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(
                "This translation batch is already being submitted by another "
                "DazedTL process. Wait for it to finish before trying again."
            ) from None
        try:
            yield
        finally:
            lock_file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


class BatchFileCorruptionError(RuntimeError):
    """A durable batch file exists but cannot be trusted for paid recovery."""


def _read_batch_file(path, *, strict=False):
    """Read a batch JSON object.

    Missing files remain equivalent to an empty object. ``strict`` is used at
    paid submission/recovery boundaries, where treating corruption as an empty
    run could submit the same work twice.
    """
    error = None
    try:
        if path.exists():
            data = json.loads(system.read_bytes(path))
            if isinstance(data, dict):
                return data
            error = "document is not a JSON object"
    except Exception as exc:
        error = str(exc)
    if error is not None:
        message = f"Batch recovery file is corrupt: {path} ({error})"
        print(f"[BATCH] {message}", flush=True)
        if strict:
            raise BatchFileCorruptionError(
                message
                + ". The operation was blocked to preserve recovery data and "
                "prevent duplicate paid work. Restore or inspect the file before "
                "clearing the batch run."
            )
    return {}


def _write_batch_file(path, data):
    """Atomically write a batch JSON file (no indent — queues can be large)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
        # json.dumps uses the C encoder; json.dump encodes in Python.
        f.write(json.dumps(data, ensure_ascii=False))
    # The app's poll reads queue snapshots and fragments while they change.
    replace_with_retry(tmp_file, path)


def _active_batch_queue_file():
    """Queue target for the current collect-like phase."""
    if get_batch_phase() == "estimate":
        return BATCH_ESTIMATE_QUEUE_FILE
    return BATCH_QUEUE_FILE


def _batch_queue_parts_dir(queue_file=None):
    """Directory of append-only collect fragments for one queue."""
    queue_file = Path(queue_file or _active_batch_queue_file())
    return queue_file.with_name(f"{queue_file.name}.parts")


def batchQueueDigest(queue):
    """Identify request content independently of queue fragment compaction."""
    return hashlib.sha256(json.dumps(queue, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


@extensions.point
def _join_queued_request(kept, entry):
    """The queue entry kept for a request two fragments both hold: the first.

    Identical payloads are queued once, so a later file's copy of a request
    carries nothing a submission needs; a host may join what it records about
    each copy, such as the files the request serves."""
    return kept


def _read_batch_queue(*, strict=False, queue_file=None):
    """Read the compact queue snapshot plus all durable collect fragments.

    Callers coordinating queue lifecycle changes must hold ``_batch_file_lock``.
    A fragment is one atomic write from a collect subprocess, which avoids
    rewriting and reparsing the full, growing queue for every request.
    """
    queue_file = Path(queue_file or _active_batch_queue_file())
    queue = _read_batch_file(queue_file, strict=strict)
    parts_dir = _batch_queue_parts_dir(queue_file)
    try:
        if parts_dir.is_symlink():
            raise OSError("path is a symbolic link")
        if not parts_dir.exists():
            return queue
        if not parts_dir.is_dir():
            raise OSError("path is not a trusted directory")
        paths = sorted(parts_dir.iterdir(), key=lambda path: path.name)
    except Exception as exc:
        message = f"Batch recovery directory is corrupt: {parts_dir} ({exc})"
        print(f"[BATCH] {message}", flush=True)
        if strict:
            raise BatchFileCorruptionError(
                message
                + ". The operation was blocked to preserve recovery data and "
                "prevent duplicate paid work."
            ) from exc
        return queue

    for path in paths:
        # Atomic-write leftovers cannot represent committed queue entries.
        if path.name.endswith(".tmp"):
            continue
        if path.suffix != ".json" or path.is_symlink() or not path.is_file():
            message = f"Batch recovery fragment is invalid: {path}"
            print(f"[BATCH] {message}", flush=True)
            if strict:
                raise BatchFileCorruptionError(
                    message
                    + ". The operation was blocked to preserve recovery data and "
                    "prevent duplicate paid work."
                )
            continue
        fragment = _read_batch_file(path, strict=strict)
        for key, entry in fragment.items():
            queue[key] = (
                _join_queued_request(queue[key], entry) if key in queue else entry
            )
    return queue


def _clear_batch_queue_parts(*, strict=False, queue_file=None):
    """Remove queue fragments without traversing unexpected directories."""
    parts_dir = _batch_queue_parts_dir(queue_file)
    try:
        if parts_dir.is_symlink():
            raise OSError(f"Batch queue fragments path is a link: {parts_dir}")
        if not parts_dir.exists():
            paths = []
        elif not parts_dir.is_dir():
            raise OSError(
                f"Batch queue fragments path is not a directory: {parts_dir}"
            )
        else:
            paths = list(parts_dir.iterdir())
    except Exception:
        if strict:
            raise
        return

    for path in paths:
        try:
            if path.is_dir() and not path.is_symlink():
                if strict:
                    raise OSError(
                        f"Unexpected directory in batch queue fragments: {path}"
                    )
                continue
            unlink_with_retry(path)
        except Exception:
            if strict:
                raise
    try:
        if parts_dir.exists():
            system.rmdir(parts_dir)
    except Exception:
        if strict:
            raise


def _clear_batch_queue_storage(*, strict=False, queue_file=None):
    """Remove the compact queue snapshot and its append-only fragments."""
    queue_file = Path(queue_file or _active_batch_queue_file())
    try:
        if queue_file.exists():
            system.unlink(queue_file)
    except Exception:
        if strict:
            raise
    _clear_batch_queue_parts(strict=strict, queue_file=queue_file)


@extensions.point
def _clear_run_batch_queue(*, strict=False, queue_file=None):
    """Clears this run's Batch queue; a host may retain its evidence first.

    Batch History maintenance clears leftover queues through the storage helper.
    """
    _clear_batch_queue_storage(strict=strict, queue_file=queue_file)


def _compact_batch_queue(*, strict=True, queue_file=None):
    """Merge durable fragments into the legacy queue snapshot once."""
    queue_file = Path(queue_file or _active_batch_queue_file())
    queue = _read_batch_queue(strict=strict, queue_file=queue_file)
    parts_dir = _batch_queue_parts_dir(queue_file)
    if parts_dir.exists():
        # Write the complete snapshot before deleting any fragment. A crash can
        # therefore leave duplicates, but never lose a collected request.
        _write_batch_file(queue_file, queue)
        _clear_batch_queue_parts(strict=strict, queue_file=queue_file)
    return queue


def _attach_glossary_freeze(state_doc: dict, source_state: dict | None = None) -> dict:
    """Keep collect-time glossary freeze across batch_state rewrites."""
    text = None
    if isinstance(source_state, dict):
        candidate = source_state.get("glossary_freeze")
        if isinstance(candidate, str) and candidate:
            text = candidate
    if text is None and isinstance(state_doc, dict):
        candidate = state_doc.get("glossary_freeze")
        if isinstance(candidate, str) and candidate:
            text = candidate
    if text is None:
        try:
            from util.vocab import BATCH_GLOSSARY_FREEZE_FILE

            if BATCH_GLOSSARY_FREEZE_FILE.is_file():
                text = BATCH_GLOSSARY_FREEZE_FILE.read_text(encoding="utf-8")
        except Exception:
            text = None
    if text is not None:
        state_doc["glossary_freeze"] = text
    return state_doc


def peek_cached_translation(
    payload, language, cache_context=None, request_context=None
):
    """Cache lookup that never blocks or writes a pending marker.

    The collect pass uses this instead of get_cached_translation so abandoned
    pending markers can't stall the consume pass for CACHE_PENDING_TTL."""
    key = get_cache_key(payload, language, cache_context, request_context)
    global _cache
    if getattr(_thread_local, "batch_collect_cache_snapshot", False):
        with CACHE_LOCK:
            entry = (_cache or {}).get(key)
        if entry is None or _is_pending_cache_entry(entry):
            return None
        return entry
    with CACHE_LOCK:
        with _translation_cache_file_lock():
            entry = _read_cache_entry(key)
            if entry is not None:
                if _cache is None:
                    _cache = {}
                _cache[key] = entry
    if entry is None or _is_pending_cache_entry(entry):
        return None
    return entry


@extensions.point
def queue_batch_request(
    payload, language, params, cache_context=None, provider=None,
    request_context=None,
):
    """Queue one Batches API request during the collect pass.

    Deduped by the same key the translation cache uses, so identical payloads
    with identical conversation context are only paid for once. Entries are
    buffered in memory and atomically persisted as a queue fragment by
    flush_batch_queue() at the end of each translateAI call.
    """
    typed_request_context = _coerce_typed_request_context(
        request_context, CONTEXT_SOURCE
    )
    normalized_request_context = _normalize_cache_request_context(
        typed_request_context
    )
    # v5+: glossary/SFX fingerprint the live cache and the collect-time prompt,
    # but must not identify paid batch results (Pass 2 harvests change them).
    batch_cache_context = None if BATCH_CACHE_KEY_VERSION >= 5 else cache_context
    key = get_cache_key(
        payload, language, batch_cache_context, normalized_request_context
    )
    with BATCH_LOCK:
        _batch_queue_pending[key] = {
            "payload": payload,
            "language": language,
            "params": params,
            "provider": provider or getBatchProvider(params.get("model", "")),
            "request_context": normalized_request_context,
            "cache_key_version": BATCH_CACHE_KEY_VERSION,
        }
    return key


def _batch_queue_writes_buffered():
    return bool(getattr(_thread_local, "buffer_batch_queue_writes", 0))


@contextmanager
def buffered_batch_queue_writes():
    """Coalesce collect writes while retaining periodic durable fragments.

    RPG Maker collection can discover thousands of requests in one process.
    Writing one tiny file after every parser call makes filesystem metadata the
    dominant cost. The buffer is flushed at a bounded entry/time interval and
    unconditionally when the scope exits, including exceptional exits.
    """
    depth = int(getattr(_thread_local, "buffer_batch_queue_writes", 0))
    outermost = depth == 0
    if outermost:
        _thread_local.batch_queue_last_flush = time.monotonic()
    _thread_local.buffer_batch_queue_writes = depth + 1
    try:
        yield
    finally:
        _thread_local.buffer_batch_queue_writes = depth
        if outermost:
            try:
                flush_batch_queue(force=True)
            finally:
                try:
                    del _thread_local.batch_queue_last_flush
                except AttributeError:
                    pass


def flush_batch_queue(*, force=False, queue_file=None):
    """Persist pending entries as one atomic queue fragment.

    Outside a buffered collect scope this remains an immediate durability
    boundary. Inside one, entry/time limits prevent unbounded recovery loss
    without producing a fragment for every parser call.
    """
    global _batch_queue_pending
    queue_file = Path(queue_file or _active_batch_queue_file())
    with BATCH_LOCK:
        if not _batch_queue_pending:
            return False
        if _batch_queue_writes_buffered() and not force:
            last_flush = float(
                getattr(_thread_local, "batch_queue_last_flush", 0.0) or 0.0
            )
            if (
                len(_batch_queue_pending) < BATCH_QUEUE_BUFFER_MAX_ENTRIES
                and time.monotonic() - last_flush
                < BATCH_QUEUE_BUFFER_MAX_SECONDS
            ):
                return False
        pending, _batch_queue_pending = _batch_queue_pending, {}
        try:
            with _batch_file_lock():
                # A corrupt legacy snapshot must still block new collection;
                # never hide or overwrite recovery data from an older build.
                _read_batch_file(queue_file, strict=True)
                parts_dir = _batch_queue_parts_dir(queue_file)
                part_name = (
                    f"{time.time_ns():020d}-{os.getpid()}-"
                    f"{threading.get_ident()}-{uuid.uuid4().hex}.json"
                )
                _write_batch_file(parts_dir / part_name, pending)
            _thread_local.batch_queue_last_flush = time.monotonic()
            return True
        except BatchFileCorruptionError:
            _batch_queue_pending.update(pending)
            raise
        except Exception:
            _batch_queue_pending.update(pending)
            raise


def batchQueueStaleContextCount(vocab_text=None, use_sfx_reference=None):
    """Return ``(stale, total)`` for queued requests under current dynamic context.

    This is used before resuming an unsubmitted queue. Submitted/fetched results
    are protected by the same context-aware result key; a mismatch stops consume
    rather than making an unapproved full-price live request.
    """
    flush_batch_queue(queue_file=BATCH_QUEUE_FILE)
    if vocab_text is None:
        vocab_text = _batch_freeze_glossary_text()
    vocab_pairs = parseVocabWithCategories(vocab_text or "")
    if use_sfx_reference is None:
        use_sfx_reference = os.getenv("useSfxReference", "true").strip().lower() in (
            "true", "1", "yes",
        )

    with _batch_file_lock():
        queue = _read_batch_queue(strict=True, queue_file=BATCH_QUEUE_FILE)

    stale = 0
    for recorded_key, entry in queue.items():
        # Queues created before instructions and source were independently
        # keyed cannot be submitted safely: consume would build another key.
        if not _batch_entry_context_is_current(entry):
            stale += 1
            continue
        payload = entry.get("payload", "")
        language = entry.get("language", "")
        try:
            entry_version = int(entry.get("cache_key_version", 1) or 1)
        except (TypeError, ValueError):
            entry_version = 1
        if entry_version >= 5:
            # v5+ batch identity ignores glossary/SFX drift.
            current_key = get_cache_key(
                payload,
                language,
                None,
                entry.get("request_context"),
            )
        else:
            matched_glossary = buildMatchedVocabText(
                vocab_pairs, payload, entry.get("request_context")
            )
            matched_sfx = build_sfx_reference_text(
                payload, enabled=bool(use_sfx_reference)
            )
            matched_context = matched_glossary + matched_sfx
            current_key = get_cache_key(
                payload,
                language,
                matched_context,
                entry.get("request_context"),
            )
        if current_key != recorded_key:
            stale += 1
    return stale, len(queue)


def take_batch_result(
    payload, language, cache_context=None, request_context=None
):
    """Return the fetched batch response dict for a payload, or None.

    The results file is loaded once per process — it is written before the
    consume pass starts and never changes mid-consume."""
    global _batch_results
    if _batch_results is None:
        with BATCH_LOCK:
            if _batch_results is None:
                with _batch_file_lock():
                    _batch_results = _read_batch_file(BATCH_RESULTS_FILE)
    current_key = get_cache_key(
        payload, language, cache_context, request_context
    )
    result = _batch_results.get(current_key)
    if result is not None or not request_context:
        return result

    # Already-paid batches fetched by older releases are keyed without
    # conversation history. Allow that exact legacy lookup only when the
    # active state itself predates the context-key format. Modern result sets
    # must never fall back across contexts.
    with _batch_file_lock():
        state = _read_batch_file(BATCH_STATE_FILE)
    if int(state.get("cache_key_version", 1) or 1) < 2:
        legacy_key = get_cache_key(payload, language, cache_context)
        return _batch_results.get(legacy_key)
    return None


class BatchResultUnavailableError(RuntimeError):
    """A Batch phase stopped before a Live request nobody approved: consume
    found no fetched result, or collection met text it could not queue.

    ``cause`` names a consume miss: "unreturned" when the Batch sent the
    request but the provider returned no result for it, "changed" when the
    Batch sent no request like it, or None when its requests are unknown."""

    def __init__(self, message, cause=None):
        super().__init__(message)
        self.cause = cause


class RunStoppingError(RuntimeError):
    """Nothing later in this run can succeed, such as when its provider
    refuses every request alike: the run stops with this message instead of
    sending the rest. A run frozen with the run-stop policy (RUN_STOPS) takes
    no further file; an older one fails only the file, as when approved."""


class RunRefusedError(RunStoppingError):
    """A provider refused a request for a reason every later request of the
    run shares, such as a thinking effort it does not take
    (compatibility/request_parameters)."""


class RequestRejectedError(Exception):
    """In a run frozen with the run-stop policy, the provider rejected a
    request with an error sending it again would get too
    (compatibility/run_stops): the call fails at once instead of being
    retried."""


class RequestUnprocessedError(Exception):
    """In a run frozen with the resend policy (RESENDS), a Live request the
    provider provably did not process and another try may pass, such as one
    that never connected or met a rate limit (compatibility/resends): the
    one error translateAI's retry sends again."""


# The errors the modules' per-line and per-page handling lets through to the
# file's result: a Batch phase's missing result and a run's stop.
RUN_STOPPING = (BatchResultUnavailableError, RunStoppingError)

# A run frozen with the run-stop policy (settings/preferences RUN_STOPS) ends
# at a RunStoppingError: its worker reports the stop (run_stop) and the run
# takes no further file. Runs frozen without it fail only the file.
RUN_STOPS = False
# The stops this worker raised, for a module that caught one.
_run_stops = []
# A run frozen with the resend policy (settings/preferences RESENDS) sends a
# failed Live request again only as _send_live says, and its SDK clients send
# nothing again themselves (sdk_retries).
RESENDS = False
# How many times in all translateAI sends a failing Live call, or under the
# resend policy its failing request, and the seconds between.
LIVE_TRIES = 5
RETRY_DELAY = 5
# The longest a provider's Retry-After is waited for, as the SDKs wait.
RETRY_AFTER_LIMIT = 60


def sdk_retries(sdk):
    """How often an SDK client (the openai or anthropic module) sends one
    Live request again itself: never in a run frozen with the resend policy,
    where translateAI's retry alone decides; the SDK's default otherwise."""
    return 0 if RESENDS else sdk.DEFAULT_MAX_RETRIES


def run_stop(error=None):
    """The message a run frozen with the run-stop policy stops with when
    *error* is a RunStoppingError or this worker raised one; else None."""
    if not RUN_STOPS:
        return None
    if isinstance(error, RunStoppingError):
        return str(error)
    return _run_stops[0] if _run_stops else None


def run_stop_errors():
    """The errors the broad file and parse handlers of the engines outside RPG
    Maker let through: a run's stop under the run-stop policy, so the file
    ends there; none in a run frozen without it, which fails only the file,
    as when approved."""
    return (RunStoppingError,) if RUN_STOPS else ()


def falls_back_to_json_mode(error, *, before_run_stops=True):
    """Whether a json_schema request that failed with *error* is sent again
    in JSON mode (json_object): when the error rejects the response format
    (batch_providers rejects_response_format), as Assistant-led does. A run
    frozen with the run-stop policy sends it again only then: any other
    rejection would come back alike, and counts once toward the run's stop.
    Runs frozen without it also send it again where the caller did before
    (*before_run_stops*), as when approved, unless the error says the server
    takes only json_schema, which JSON mode would get too."""
    if RUN_STOPS or not before_run_stops:
        return rejects_response_format(error)
    return not requires_json_schema(error)


# A consume miss is the file's failure reason beside its name in the run's
# banner, so it says what happened and what to do in plain words.
MISSING_BATCH_RESULT = {
    "unreturned": "The Batch ended without translating some of this file's "
    "lines, for example because it was canceled.",
    # Also a Batch an older engine version collected and submitted, which is
    # still collected (desktop/backend/manual ENGINE_VERSIONS).
    "changed": "Some of this file's lines no longer match the Batch's "
    "translations, for example because the file changed after the Batch was "
    "prepared, or an update changed how its lines are sent.",
    None: "The Batch has no translation for some of this file's lines.",
}
# An unreturned request whose provider gave its reason.
MISSING_BATCH_RESULT_REASON = (
    "The provider ended the Batch request for some of this file's lines with "
    "an error: {reason}"
)
MISSING_BATCH_RESULT_NEXT = (
    "No full-price request was sent. Translate this file again with Live or a "
    "new Batch."
)


@extensions.point
def batch_failure_reason(error):
    """How the error a provider ended a Batch request with, as the fetch kept
    it (batch_history provider_errors), reads beside the file's name, or None
    to give no reason; the host reads it as it reads provider errors."""
    return None


def _missing_batch_result(key):
    """Why the Batch has no result for *key*, in the words beside the file's
    name: its provider's reason for ending the request when it gave one,
    such as an error every request got, else the miss's cause."""
    from util.batch_history import submitted_results

    try:
        submitted = submitted_results()
    except BatchFileCorruptionError:
        submitted = {}
    if not submitted:
        return None, MISSING_BATCH_RESULT[None]
    if key not in submitted:
        return "changed", MISSING_BATCH_RESULT["changed"]
    reason = batch_failure_reason(submitted[key]) if submitted[key] else None
    return "unreturned", (
        MISSING_BATCH_RESULT_REASON.format(reason=reason)
        if reason
        else MISSING_BATCH_RESULT["unreturned"]
    )


@extensions.point
def require_batch_result(
    payload, language, cache_context=None, request_context=None
):
    """Return one fetched result or stop before an unapproved live API call."""
    result = take_batch_result(
        payload, language, cache_context, request_context
    )
    if result is None:
        cause, why = _missing_batch_result(
            get_cache_key(payload, language, cache_context, request_context)
        )
        raise BatchResultUnavailableError(f"{why} {MISSING_BATCH_RESULT_NEXT}", cause)
    return result


def pendingBatchRequests():
    """Number of queued batch requests (call after the collect pass)."""
    flush_batch_queue(queue_file=BATCH_QUEUE_FILE)
    with _batch_file_lock():
        return len(
            _compact_batch_queue(strict=True, queue_file=BATCH_QUEUE_FILE)
        )


def batchRunState():
    """Resume detector for an interrupted batch run.

    Returns:
      'partially_submitted' - at least one split job exists, with requests left
      'submitted' - provider batch(es) in flight (or ended but not fetched)
      'fetched'   - results on disk waiting for consume
      'queued'    - collect finished / submit declined; queue still on disk
      'corrupt'   - a recovery document exists but cannot be trusted
      None        - nothing to resume
    """
    try:
        with _batch_file_lock():
            state = _read_batch_file(BATCH_STATE_FILE, strict=True)
            results = _read_batch_file(BATCH_RESULTS_FILE, strict=True)
            queue = _read_batch_queue(strict=True, queue_file=BATCH_QUEUE_FILE)
            if state.get("status") == "partially_submitted" and state.get("batches"):
                return "partially_submitted"
            if state.get("batches"):
                return "submitted"
            if state.get("status") == "fetched" or results:
                return "fetched"
            if queue:
                return "queued"
    except BatchFileCorruptionError:
        return "corrupt"
    return None


def batchRunMetadata():
    """Return a copy of the active batch state used to validate safe resumes."""
    with _batch_file_lock():
        return dict(_read_batch_file(BATCH_STATE_FILE))


def saveQueuedBatchMetadata(
    file_set=None,
    runtime_profile=None,
    workflow_return=None,
):
    """Persist the file scope of an unsubmitted queue for safe resume."""
    from util.runtime_profile import copy_batch_runtime_profile
    from util.batch_history import active_key_name_for_environment

    saved_profile = copy_batch_runtime_profile(runtime_profile)
    with BATCH_LOCK:
        with _batch_file_lock():
            state = _read_batch_file(BATCH_STATE_FILE)
            state.update({
                "status": "queued",
                "run_id": state.get("run_id") or f"translation-{uuid.uuid4().hex}",
                "file_set": list(file_set or []),
                "model": os.getenv("model", ""),
                "provider": getBatchProvider(os.getenv("model", "")),
                "cache_key_version": BATCH_CACHE_KEY_VERSION,
                "key_name": active_key_name_for_environment(),
                "endpoint": os.getenv("api", "").strip(),
            })
            if saved_profile is not None:
                state["runtime_profile"] = saved_profile
            if isinstance(workflow_return, dict):
                engine = str(workflow_return.get("engine") or "").strip().lower()
                step_index = workflow_return.get("step_index")
                if engine in {"rpgmakermvmz", "wolfdawn"} and (
                    step_index is None
                    or (
                        isinstance(step_index, int)
                        and not isinstance(step_index, bool)
                        and step_index >= 0
                    )
                ):
                    state["workflow_return"] = {
                        "engine": engine,
                        "step_index": step_index,
                    }
            _write_batch_file(BATCH_STATE_FILE, state)


def saveBatchRuntimeProfile(runtime_profile, *, expected_state=None):
    """Attach an explicitly confirmed legacy profile to active recovery data."""
    from util.runtime_profile import copy_batch_runtime_profile

    saved_profile = copy_batch_runtime_profile(runtime_profile)
    if saved_profile is None:
        raise ValueError("A batch runtime profile is required")
    batch_ids = []
    with BATCH_LOCK:
        with _batch_file_lock():
            state = _read_batch_file(BATCH_STATE_FILE, strict=True)
            if not state:
                raise ValueError("No active batch state is available")
            if expected_state is not None and (
                state != expected_state or state.get("runtime_profile") is not None
            ):
                raise ValueError("The batch state changed before its legacy profile was confirmed")
            state["runtime_profile"] = saved_profile
            batch_ids = list(state.get("batch_ids") or [])
            batch_ids.extend(
                info.get("id")
                for info in (state.get("batches") or [])
                if info.get("id")
            )
            _write_batch_file(BATCH_STATE_FILE, state)

    try:
        from util.batch_history import upsert_history_entry

        for batch_id in dict.fromkeys(batch_ids):
            upsert_history_entry(batch_id, runtime_profile=saved_profile)
    except Exception as exc:
        print(f"[BATCH] history runtime-profile update failed: {exc}", flush=True)


def clearBatchFiles(*, strict=False):
    """Remove active queue/state/results. Never deletes durable batch history.

    When ``strict`` is true, surface cleanup failures instead of leaving an
    active run behind while the UI reports that it was discarded.
    """
    global _batch_results, _batch_queue_pending
    with BATCH_LOCK:
        fetched_ids = []
        had_results = False
        with _batch_file_lock():
            state = _read_batch_file(BATCH_STATE_FILE)
            if BATCH_QUEUE_EXPECTED is not None and state.get('run_id') != BATCH_QUEUE_EXPECTED['run_id']:
                raise ValueError('The linked batch owner changed. Its recovery files were preserved.')
            had_results = bool(_read_batch_file(BATCH_RESULTS_FILE)) or state.get("status") == "fetched"
            if had_results:
                fetched_ids = list(state.get("batch_ids") or [])
                if not fetched_ids:
                    fetched_ids = [b.get("id") for b in (state.get("batches") or []) if b.get("id")]
            _clear_run_batch_queue(
                strict=strict, queue_file=BATCH_QUEUE_FILE
            )
            for path in (BATCH_STATE_FILE, BATCH_RESULTS_FILE):
                try:
                    if path.exists():
                        system.unlink(path)
                except Exception:
                    if strict:
                        raise
            if strict:
                remaining = [
                    str(path)
                    for path in (BATCH_QUEUE_FILE, BATCH_STATE_FILE, BATCH_RESULTS_FILE)
                    if path.exists()
                ]
                parts_dir = _batch_queue_parts_dir(BATCH_QUEUE_FILE)
                if parts_dir.exists():
                    remaining.append(str(parts_dir))
                if remaining:
                    raise OSError(
                        "Could not discard batch recovery files: " + ", ".join(remaining)
                    )
        _batch_results = None
        _batch_queue_pending = {}
    try:
        from util.vocab import clear_batch_glossary_freeze

        clear_batch_glossary_freeze()
    except Exception:
        pass
    # Only mark history consumed when clearing after a successful fetch/consume,
    # never when discarding a still-submitted or queued run.
    if had_results:
        try:
            from util.batch_history import on_clear_active_files
            on_clear_active_files(had_results=True, fetched_ids=fetched_ids or None)
        except Exception as exc:
            print(f"[BATCH] history consume mark failed: {exc}", flush=True)


def clearEstimateRequests(*, strict=False):
    """Discard only the disposable request queue used by Estimate mode."""
    global _batch_queue_pending
    with BATCH_LOCK:
        with _batch_file_lock():
            _clear_run_batch_queue(
                strict=strict, queue_file=BATCH_ESTIMATE_QUEUE_FILE
            )
        if get_batch_phase() == "estimate":
            _batch_queue_pending = {}


def _get_anthropic_client():
    """The run's Claude client: its key, sent to its address."""
    from util.batch_providers import PROVIDER_ANTHROPIC, get_client

    return get_client(PROVIDER_ANTHROPIC)


def countClaudeTokens(requests, approximate, log_prefix):
    """Claude's own count of an estimate's requests (see claude_tokens.count).

    Anthropic bills by Claude's tokenizer, which differs from the approximate
    encoder. When the endpoint can't count them, this says why and returns None.
    """
    # A local run blocks the network, where the client would only retry.
    unavailable = "a local run has no network"
    if os.getenv("DAZEDTL_TEST_OFFLINE") != "1":
        try:
            key = os.getenv("key", "").strip()
            if not key:
                raise ValueError("no Claude API key")
            return claude_tokens.count(
                claude_tokens.CountClient(key, os.getenv("api", "")),
                requests,
                approximate,
            )
        except Exception as error:
            unavailable = f"{type(error).__name__}: {error}"
    print(
        f"{log_prefix} Claude's token count was unavailable ({unavailable}); "
        "input tokens are approximate.",
        flush=True,
    )
    return None


def _estimate_openai_cache_reads(prompt_token_sequences):
    """Estimate automatic OpenAI prefix-cache hits for an ordered request set.

    OpenAI caches exact prompt prefixes automatically once they reach 1,024
    tokens and reports hits in 128-token increments.  Track fingerprints at
    those boundaries so the estimate stays linear in the number of prompt
    tokens instead of comparing every request with every earlier request.

    This is deliberately an estimate: a matching prefix must also be routed to
    a machine holding that prefix, so the no-cache figure remains the safe
    upper bound shown to the user.
    """
    import hashlib
    import sys
    from array import array

    seen = set()
    cached_tokens = 0
    for tokens in prompt_token_sequences:
        # Each token's four little-endian bytes, hashed 128 tokens at a time:
        # the same digests as feeding them one by one, which took seconds for
        # a large queue.
        raw = array("I", tokens)
        if raw.itemsize != 4:
            raw = array("L", tokens)
        if sys.byteorder == "big":
            raw.byteswap()
        data = memoryview(raw).cast("B")
        hasher = hashlib.blake2b(digest_size=16)
        fingerprints = []
        request_cached_tokens = 0
        index = 1024
        if len(tokens) >= index:
            hasher.update(data[: index * 4])
            while True:
                fingerprint = (index, hasher.digest())
                fingerprints.append(fingerprint)
                if fingerprint in seen:
                    request_cached_tokens = index
                if index + 128 > len(tokens):
                    break
                hasher.update(data[index * 4 : (index + 128) * 4])
                index += 128
        cached_tokens += request_cached_tokens
        seen.update(fingerprints)
    return cached_tokens


# The output tokens an estimate allows per source-text token: the echoed JSON
# scaffold plus the translation's expansion. A change raises
# estimate_prices.OUTPUT_RULES_VERSION for Assistant-led quotes and the
# versions Guided's saved estimates follow (guided_runs.RUN_VERSION,
# full_estimate.ESTIMATE_VERSION).
OUTPUT_ALLOWANCE = 2.5


def output_allowance(source_tokens):
    """The output tokens an estimate allows a request whose source text
    counts ``source_tokens`` (OUTPUT_ALLOWANCE times)."""
    return round(source_tokens * OUTPUT_ALLOWANCE)


def prompt_text(params):
    """A request's messages as the OpenAI cache estimate encodes them."""
    return "\n".join(str(m.get("content", "")) for m in params.get("messages", []))


def openai_cache_counts(prompt_token_sequences):
    """The input tokens OpenAI's automatic cache may read in an ordered
    request set, those in prompts long enough to cache (1,024 tokens), then
    every prompt token. The prompts' tokens are read once, so they may come
    from a generator."""
    cacheable = total = 0

    def prompts():
        nonlocal cacheable, total
        for tokens in prompt_token_sequences:
            total += len(tokens)
            if len(tokens) >= 1024:
                cacheable += len(tokens)
            yield tokens

    return _estimate_openai_cache_reads(prompts()), cacheable, total


def openai_prompt_cache(params):
    """openai_cache_counts of requests with these parameters, encoded a few
    hundred at a time as estimateBatchCost encodes them, so a big game's
    tokens are never all held at once."""
    def prompts():
        for start in range(0, len(params), 512):
            yield from approximate_encode(
                prompt_text(value) for value in params[start : start + 512]
            )

    return openai_cache_counts(prompts())


# The approximate encoder: what DazedTL counts tokens with where a
# provider's own count isn't used. Text that reads as one of its special
# tokens, such as "<|endoftext|>" in a game's line, a speaker name or a
# glossary entry, is counted as the text it is.
def approximate_tokens(text):
    """The approximate encoder's count of ``text``."""
    return len(
        tiktoken.encoding_for_model("gpt-4").encode(text, disallowed_special=())
    )


def approximate_encode(texts):
    """The approximate encoder's tokens of each of ``texts``, encoded on its
    threads: the same tokens as approximate_tokens counts, several times
    faster for many texts."""
    return tiktoken.encoding_for_model("gpt-4").encode_batch(
        list(texts), disallowed_special=()
    )


def claude_prompt_cache(requests, provider, model, counted=None):
    """claude_tokens.cache of Claude requests with these parameters, each
    cached prefix counted by Claude when ``counted`` (claude_tokens.Count or
    Inputs of the same requests) holds its count, else by the approximate
    encoder. Guided's Batch estimate, Assistant-led's quote and the Live
    speaker estimate key and count a request's cached prefixes here."""
    return claude_tokens.cache(requests, provider, model, approximate_tokens, counted)


def claude_cache_cost(cache, inputs, outputs, in_rate, out_rate, *, reused=True):
    """What Claude requests cost at their Live rates with their cached
    prefixes (claude_tokens.Cache), from token counts, ``inputs`` holding the
    prefixes too, and per-token rates: each cache key written once and read
    by every later request that shares it, or, without ``reused``, written by
    every request. The input after the cached prefixes is priced as input.
    A Batch takes its discount on top (claude_cache_prices)."""
    # Approximate input leaves out the reply schema the cache key holds.
    dynamic = max(0, inputs - cache.cached)
    cached = cache.reused if reused else cache.unreused
    return (cached + dynamic) * in_rate + outputs * out_rate


def claude_cache_prices(cache, inputs, outputs, in_rate, out_rate):
    """A Claude Batch's cache figures and prices with its cached instructions
    (claude_tokens.Cache), from token counts and per-token rates, as
    estimateBatchCost and estimate_prices.prices both report them; None when
    it writes no cache (or ``cache`` is None), so it is priced without one.

    ``batch_cached_cost`` writes each cache key once and every later request
    that shares it reads it, ``batch_max_cost`` has every request write its
    own; the input after the cached prefixes is priced as input. The
    estimate then expects the explicit cache and shows its cached price
    (shown_batch_price).
    """
    if cache is None or not cache.writes:
        return None
    factor = batch_price_factor("anthropic")

    def priced(reused):
        return (
            claude_cache_cost(cache, inputs, outputs, in_rate, out_rate, reused=reused)
            * factor
        )

    return {
        "cache_write_tokens": cache.writes,
        "cache_read_tokens": cache.reads,
        "cache_max_write_tokens": cache.cached,
        "batch_cached_cost": priced(True),
        "batch_max_cost": priced(False),
        "uses_prompt_cache": True,
        "cache_kind": "explicit",
    }


@extensions.point
def estimateCostComparison(
    input_tokens,
    output_tokens,
    model=None,
    *,
    api_url=None,
    api_provider=None,
    batch_provider=None,
):
    """Return comparable no-cache live and Batch API estimates.

    This is the common baseline used by normal Estimate mode and the richer
    post-collection Batch Translate estimate. Prompt-cache savings are layered
    onto the latter separately because they require the complete request set.
    """
    est_model = model or os.getenv("model", "")
    pricing = getPricingConfig(est_model)
    input_tokens = max(0, int(input_tokens or 0))
    output_tokens = max(0, int(output_tokens or 0))
    live_cost = (
        input_tokens * pricing["inputAPICost"]
        + output_tokens * pricing["outputAPICost"]
    ) / 1_000_000
    provider = batch_provider
    if provider is None:
        provider = getBatchProvider(
            est_model,
            api_url=api_url,
            api_provider=api_provider,
        )
    return {
        "model": est_model,
        "provider": provider,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "live_cost": live_cost,
        "batch_cost": live_cost * batch_price_factor(provider) if provider else None,
        "batch_supported": provider is not None,
        "basis": "no_cache",
        "unestimated_thinking_tokens": unestimatedThinking(provider, est_model),
        # The rules these prices follow (DazedTL's translation/repricing).
        "price_rules": PRICE_RULES_VERSION,
    }


@extensions.point
def unestimatedThinking(provider, model):
    """Whether the model thinks when no effort is sent, billed as output an
    estimate cannot predict; a run's frozen effort replaces this
    (compatibility/request_parameters). The rule is settings/effort.thinks."""
    from dazedtl.settings.effort import thinks

    return thinks(provider, model)


def openai_cache_prices(
    inputs, outputs, reads, cacheable, dynamic, model, in_rate, out_rate, plain
):
    """An OpenAI Batch's cache figures and prices with its automatic prompt
    cache, from token counts and per-token rates, as estimateBatchCost and
    estimate_prices.prices both report them. ``reads`` are the input tokens
    expected to hit the cache, ``cacheable`` those in prompts long enough to
    cache, ``dynamic`` those after each request's cached prefix, and
    ``plain`` the Batch's price without a cache, as the caller priced it.

    Cached inputs cost the model's cache-read price (cache_read_multiplier)
    and, on models that bill them, written ones its cache-write price;
    Batch then applies its own discount (batch_price_factor). A model whose
    Batch doesn't cache (openai_batch_caches) expects no hits and writes
    nothing.
    ``batch_cached_cost`` is the price with the expected hits, ``plain`` when
    nothing is read on models that don't bill writes, and ``batch_max_cost``
    the price with none, every cacheable prompt written on models that bill
    writes. The estimate
    expects the cache, and shows its cached price (shown_batch_price), when it
    reads or writes any of it: a Batch whose prompts share no prefix still
    writes them.
    """
    caches = openai_batch_caches(model)
    if not caches:
        reads = 0
    multiplier = cache_write_multiplier("openai", model)
    factor = batch_price_factor("openai")
    # Without billed writes, the cached prefixes counted beside the rest of
    # the input.
    writes, max_writes, most = 0, inputs - dynamic, plain
    billed = caches and has_billed_cache_writes("openai", model)
    if billed:
        writes = max(0, min(inputs - reads, cacheable - reads))
        # Without a hit, every cacheable prompt is written instead.
        max_writes = min(inputs, cacheable)
        most = (
            (inputs - max_writes) * in_rate
            + max_writes * in_rate * multiplier
            + outputs * out_rate
        ) * factor
    cached = (
        (inputs - reads - writes) * in_rate
        + writes * in_rate * multiplier
        + reads * in_rate * cache_read_multiplier("openai", model)
        + outputs * out_rate
    ) * factor
    expected = bool(reads or writes)
    if not reads and not billed:
        # The same price, without the rounding of another formula.
        cached = plain
    return {
        "cache_write_tokens": writes,
        "cache_max_write_tokens": max_writes,
        "batch_cached_cost": cached,
        "batch_max_cost": most,
        "uses_prompt_cache": expected,
        "cache_kind": "automatic" if expected else None,
    }


@extensions.point
def estimateBatchCost(model=None, *, queue_file=None, log_prefix="[BATCH]"):
    """Print a cost estimate for the queued batch requests and return it.

    Cache hits inside a batch are best-effort, so a cached estimate is a range:
    ``batch_cached_cost`` when every request that can reuse a cached prefix
    does, ``batch_max_cost`` when none does. For Claude, each cache key (see
    claude_tokens.split) is then written once (1.25x input at the 5m TTL, 2x
    at 1h) and read by every other request that shares it at the model's read
    rate, or written by every request; everything is then halved by the batch
    discount. OpenAI automatic cache reads and separately billed GPT-5.6+
    cache writes are estimated from 1,024+ token prefixes. Gemini estimates
    exclude unpredictable thinking output and do not assume an implicit cache
    hit.
    """
    queue_file = Path(queue_file or BATCH_QUEUE_FILE)
    # Pending entries belong to the current process phase. Do not redirect a
    # different phase's in-memory buffer merely because another queue is being
    # priced explicitly.
    if queue_file == _active_batch_queue_file():
        flush_batch_queue(queue_file=queue_file)
    with _batch_file_lock():
        queue = _compact_batch_queue(strict=True, queue_file=queue_file)
    if not queue:
        print(f"{log_prefix} No requests need translation.", flush=True)
        return None

    dynamic_tokens = 0
    request_params = []
    request_dynamic = []  # each request's approximate tokens after its prefix
    prompt_token_sequences = []
    output_tokens = 0
    models = set()
    providers = set()
    entries = list(queue.values())
    # Requests are encoded a few hundred at a time on encode_batch's threads:
    # the same tokens as one encode() per text, several times faster for a
    # large queue, without holding every request's tokens at once.
    for start in range(0, len(entries), 512):
        chunk = entries[start : start + 512]
        chunk_params = [entry.get("params", {}) for entry in chunk]
        # Split system blocks at the cache breakpoint ("" = nothing cached).
        splits = [claude_tokens.split(params) for params in chunk_params]
        messages = approximate_encode(prompt_text(params) for params in chunk_params)
        dynamic = approximate_encode(dyn for _prefix, dyn in splits)
        payloads = approximate_encode(str(entry.get("payload", "")) for entry in chunk)
        for entry, params, message_tokens, dyn_tokens, payload_tokens in zip(
            chunk, chunk_params, messages, dynamic, payloads
        ):
            if params.get("model"):
                models.add(params["model"])
            if entry.get("provider"):
                providers.add(entry["provider"])
            prompt_token_sequences.append(message_tokens)
            request_params.append(params)
            request_dynamic.append(len(dyn_tokens) + len(message_tokens) + 8)
            dynamic_tokens += request_dynamic[-1]
            output_tokens += output_allowance(len(payload_tokens))

    est_model = model or next(iter(models), None) or os.getenv("model", "")
    est_provider = next(iter(providers), getBatchProvider(est_model))
    if est_provider == "gemini":
        # Requests queued for a Gemini Batch on another server, such as a
        # Custom Gemini-compatible proxy before it ran Live only, would be
        # refused when submitted, so no price is shown to approve them.
        require_gemini_api(os.getenv("api", ""))
    counted = None
    if est_provider == "anthropic":
        counted = countClaudeTokens(request_params, request_dynamic, log_prefix)
        if counted is not None:
            dynamic_tokens = round(dynamic_tokens * counted.scale)
            print(
                f"{log_prefix} Claude token count: {counted.sampled:,} of "
                f"{len(request_params):,} requests counted whole",
                flush=True,
            )

    cache = claude_prompt_cache(request_params, est_provider, est_model, counted)
    cache_write_tok, cache_read_tok = cache.writes, cache.reads
    cache_max_write_tok = cache.cached
    raw_input_tok = cache.cached + dynamic_tokens

    pricing = getPricingConfig(est_model)
    in_rate = pricing["inputAPICost"] / 1_000_000
    out_rate = pricing["outputAPICost"] / 1_000_000

    comparison = estimateCostComparison(
        raw_input_tok,
        output_tokens,
        est_model,
        batch_provider=est_provider,
    )
    batch_nocache = comparison["batch_cost"]
    if batch_nocache is None:
        # Legacy/test queues may omit provider metadata even though their
        # entries already represent Batch API work.
        batch_nocache = comparison["live_cost"] * batch_price_factor(est_provider)
    live_cost = comparison["live_cost"]
    batch_max = batch_nocache
    cache_kind = None
    claude_cache = (
        claude_cache_prices(cache, raw_input_tok, output_tokens, in_rate, out_rate)
        if est_provider == "anthropic"
        else None
    )
    if claude_cache is not None:
        cache_write_tok = claude_cache["cache_write_tokens"]
        cache_read_tok = claude_cache["cache_read_tokens"]
        cache_max_write_tok = claude_cache["cache_max_write_tokens"]
        batch_cached = claude_cache["batch_cached_cost"]
        batch_max = claude_cache["batch_max_cost"]
        cache_kind = claude_cache["cache_kind"]
    elif est_provider == "openai":
        cache_read_tok, cacheable_tokens, _ = openai_cache_counts(
            prompt_token_sequences
        )
        # The reads stay as counted, so the estimate is priced again for
        # another model from them; the hits are what this model's Batch reads.
        cache_read_tok = min(raw_input_tok, cache_read_tok)
        cached = openai_cache_prices(
            raw_input_tok,
            output_tokens,
            cache_read_tok,
            cacheable_tokens,
            dynamic_tokens,
            est_model,
            in_rate,
            out_rate,
            batch_nocache,
        )
        cache_write_tok = cached["cache_write_tokens"]
        cache_max_write_tok = cached["cache_max_write_tokens"]
        batch_cached = cached["batch_cached_cost"]
        batch_max = cached["batch_max_cost"]
        cache_kind = cached["cache_kind"]
    else:
        # We do not create Gemini explicit cache resources for these jobs.
        # Implicit hits are not guaranteed, so only expose the worst case.
        cache_write_tok = 0
        cache_read_tok = 0
        batch_cached = batch_nocache
    uses_prompt_cache = cache_kind is not None
    unestimated_thinking = comparison["unestimated_thinking_tokens"]

    request_state = "queued" if log_prefix == "[BATCH]" else "estimated"
    print(
        f"{log_prefix} {len(queue)} requests {request_state} for {est_model}",
        flush=True,
    )
    if cache_kind == "explicit":
        print(
            f"{log_prefix} cached prefixes: {cache.keys:,} "
            f"({cache_write_tok:,} tokens), in {cache_max_write_tok:,} tokens "
            "of the requests",
            flush=True,
        )
    elif cache_kind == "automatic":
        print(
            f"{log_prefix} estimated OpenAI automatic cache: "
            f"{cache_write_tok:,} write / {cache_read_tok:,} read tokens "
            f"(best-effort prefix routing)",
            flush=True,
        )
    print(
        f"{log_prefix} estimated input: {raw_input_tok:,} tokens | "
        f"estimated visible output: {output_tokens:,} tokens",
        flush=True,
    )
    if cache_kind == "explicit":
        print(f"{log_prefix} estimated cost: ${batch_cached:.4f} (batch, every cached prefix reused)", flush=True)
        print(f"{log_prefix}                 ${batch_max:.4f} (batch, no cached prefix reused)", flush=True)
    elif cache_kind == "automatic":
        print(f"{log_prefix} estimated cost: ${batch_cached:.4f} (batch + automatic cache)", flush=True)
        print(f"{log_prefix}                 ${batch_max:.4f} (batch, no cache hits)", flush=True)
    else:
        print(f"{log_prefix} estimated cost: ${batch_nocache:.4f} (batch)", flush=True)
    print(f"{log_prefix}                 ${live_cost:.4f} (live API)", flush=True)
    if unestimated_thinking:
        print(
            f"{log_prefix} NOTE: This model's thinking tokens are billed as output and cannot "
            "be predicted before the run; they are not included above.",
            flush=True,
        )
    return {
        "requests": len(queue),
        "model": est_model,
        "provider": est_provider,
        "cache_write_tokens": cache_write_tok,
        "cache_read_tokens": cache_read_tok,
        # Written instead when no cached prefix is reused.
        "cache_max_write_tokens": cache_max_write_tok,
        # In OpenAI prompts long enough to cache, for pricing them again.
        **({"cacheable_tokens": cacheable_tokens} if est_provider == "openai" else {}),
        "dynamic_tokens": dynamic_tokens,
        "input_tokens": raw_input_tok,
        "output_tokens": output_tokens,
        "batch_cached_cost": batch_cached,
        "batch_nocache_cost": batch_nocache,
        # The most a Batch costs: no cached prefix reused, so every one written.
        "batch_max_cost": batch_max,
        "live_cost": live_cost,
        "uses_prompt_cache": uses_prompt_cache,
        "cache_kind": cache_kind,
        "unestimated_thinking_tokens": unestimated_thinking,
        # Claude bills more tokens than the approximate count holds.
        "approximate_input": est_provider == "anthropic" and counted is None,
        "price_rules": PRICE_RULES_VERSION,
    }


def estimateTranslationCosts(model=None):
    """Price the isolated Estimate-mode queue using Batch Collect accounting."""
    estimate = estimateBatchCost(
        model,
        queue_file=BATCH_ESTIMATE_QUEUE_FILE,
        log_prefix="[ESTIMATE]",
    )
    if estimate is None:
        return None
    estimate = dict(estimate)
    estimate["batch_supported"] = True
    estimate["batch_cost"] = estimate[shown_batch_price(estimate)]
    estimate["basis"] = "request_queue"
    return estimate


OPENAI_BATCH_SEQUENTIAL_ENQUEUED_TOKEN_LIMIT = 600_000


def _estimate_openai_batch_input_tokens(params):
    """Conservatively count the complete request, including context and schema.

    Serialized request fields slightly overcount message framing. Add 5% and
    32 tokens for tokenizer/framing differences; this is not an account quota.
    """
    from util.batch_providers import _openai_batch_body

    # Match the existing queue estimator; do not download a model-specific
    # tokenizer while resuming paid work (model aliases also change over time).
    body = json.dumps(
        _openai_batch_body("openai", params), ensure_ascii=False, separators=(",", ":")
    )
    tokens = approximate_tokens(body)
    return (tokens * 105 + 99) // 100 + 32


@extensions.point
def _openai_batch_token_limit():
    value = os.getenv("openaiBatchTokenLimit", str(OPENAI_BATCH_SEQUENTIAL_ENQUEUED_TOKEN_LIMIT))
    try:
        limit = int(value)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        raise ValueError("openaiBatchTokenLimit must be a positive input-token limit")
    return limit


@extensions.point
def submitTranslationBatches(file_set=None, cost_estimate=None):
    """Submit queued requests to the configured provider's Batch API.

    Splits at the API limits and saves the custom_id -> cache-key mapping so
    fetchTranslationBatches can route results back. Also appends durable
    history entries (custom_ids survive later fetch/clear). Returns the batch ids.
    """
    with _batch_submit_lock():
        return _submit_translation_batches_unlocked(file_set, cost_estimate)


def _submit_translation_batches_unlocked(file_set=None, cost_estimate=None):
    """Submit while the caller holds the cross-process submission lock."""
    flush_batch_queue(queue_file=BATCH_QUEUE_FILE)
    with _batch_file_lock():
        queue = _compact_batch_queue(
            strict=True, queue_file=BATCH_QUEUE_FILE
        )
        previous_state = _read_batch_file(BATCH_STATE_FILE, strict=True)
    if BATCH_QUEUE_EXPECTED is not None:
        submitted_keys = {key for batch in previous_state.get("batches", [])
                          for key in (batch.get("custom_ids") or {}).values()}
        if (batchQueueDigest(queue) != BATCH_QUEUE_EXPECTED["digest"]
                or previous_state.get("run_id") != BATCH_QUEUE_EXPECTED["run_id"]
                or not submitted_keys.issubset(queue)):
            raise ValueError("The linked batch queue changed. Submission was blocked; prepare recovery again in Batch history.")
    if not queue:
        print("[BATCH] No batch requests queued.", flush=True)
        return []
    if any(not _batch_entry_context_is_current(entry) for entry in queue.values()):
        raise ValueError(
            "This queued batch predates combined instruction/source context and cannot "
            "be submitted safely. Re-collect it before submitting so paid "
            "results can be matched during consume."
        )

    from util.batch_providers import batch_limits, submit_batch

    batches = list(previous_state.get("batches") or [])
    submitted_keys = {
        key
        for batch in batches
        for key in (batch.get("custom_ids") or {}).values()
    }
    requests, id_map, size, input_tokens = [], {}, 0, 0
    models = set()
    providers = set()
    for entry in queue.values():
        m = (entry.get("params") or {}).get("model")
        if m:
            models.add(m)
        p = entry.get("provider") or getBatchProvider(m)
        if p:
            providers.add(p)
    if len(models) != 1 or len(providers) != 1:
        raise ValueError(
            "A batch queue must contain exactly one model and one provider; "
            f"found models={sorted(models)} providers={sorted(providers)}"
        )
    provider = next(iter(providers))
    max_requests, max_bytes = batch_limits(provider)
    from util.batch_history import (
        active_key_name_for_environment,
        entry_for_batch,
        key_name_for_batch,
    )

    current_key_name = active_key_name_for_environment()
    current_endpoint = os.getenv("api", "").strip() or OWN_APIS.get(provider, "")
    existing_key_names = {
        str(info.get("key_name") or key_name_for_batch(info.get("id", "")))
        for info in batches
    } - {""}
    if existing_key_names and (
        len(existing_key_names) != 1 or current_key_name not in existing_key_names
    ):
        expected = ", ".join(sorted(existing_key_names))
        raise ValueError(
            "Remaining split requests must use the same saved API key as the "
            f"already submitted batches. Select {expected!r} and resume again."
        )
    model = (
        (cost_estimate or {}).get("model")
        or previous_state.get("model")
        or next(iter(models), None)
        or os.getenv("model", "")
    )
    effective_file_set = list(
        file_set if file_set is not None else previous_state.get("file_set") or []
    )
    effective_estimate = (
        cost_estimate
        if cost_estimate is not None
        else previous_state.get("cost_estimate")
    )
    run_id = previous_state.get("run_id") or f"translation-{uuid.uuid4().hex}"
    existing_endpoints = {
        str(
            info.get("endpoint")
            or (entry_for_batch(str(info.get("id") or "")) or {}).get("endpoint")
            or ""
        ).strip()
        for info in batches
    } - {""}
    if len(existing_endpoints) > 1:
        raise ValueError(
            "The saved split batches use inconsistent API endpoints and "
            "cannot be resumed safely."
        )
    submitted_endpoint = (
        next(iter(existing_endpoints), "")
        or str(previous_state.get("endpoint") or "").strip()
        or current_endpoint
    )
    from dazedtl.settings.providers import own_api

    native = provider == "openai" and own_api("openai", submitted_endpoint)
    token_costs = {}
    sequential_limit = previous_state.get("sequential_token_limit", 0)
    if native:
        limit = sequential_limit or _openai_batch_token_limit()
        token_costs = {
            key: _estimate_openai_batch_input_tokens(entry["params"])
            for key, entry in queue.items()
        }
        for key, tokens in token_costs.items():
            if key not in submitted_keys and tokens > limit:
                raise ValueError(
                    f"One OpenAI batch request needs approximately {tokens:,} input tokens, "
                    f"above the sequential OpenAI cap of {limit:,}. Reduce the translation "
                    "batch size/context and re-collect before submitting."
                )
        if sum(token_costs.values()) > limit:
            sequential_limit = limit
    if sequential_limit:
        print(f"[BATCH] sequential OpenAI cap: {sequential_limit:,} estimated input tokens.", flush=True)
        if batches:
            # Resume must confirm the already-paid work succeeded before paying
            # for anything else. The submission lock covers this check and create.
            ended, statuses = checkTranslationBatchStatuses()
            failures = failedTranslationBatchStatuses(statuses)
            if failures:
                raise RuntimeError(
                    "Provider batch failed; queue preserved and later submissions blocked. "
                    + formatTranslationBatchFailures(failures)
                )
            if not ended:
                print("[BATCH] Current provider chunk is still active. Resume polling it first.", flush=True)
                return [b["id"] for b in batches]
    if batches:
        from util.batch_history import client_for_batch

        first_batch = batches[0]
        client = client_for_batch(
            str(first_batch.get("id") or ""),
            provider,
            str(first_batch.get("key_name") or current_key_name),
            str(first_batch.get("endpoint") or submitted_endpoint),
        )
    else:
        client = _get_anthropic_client() if provider == "anthropic" else None

    def _checkpoint(new_info, *, complete):
        """Persist each paid provider job before attempting the next split."""
        state_doc = {
            "status": "submitted" if complete else "partially_submitted",
            "run_id": run_id,
            "batches": batches,
            "submitted_at": previous_state.get("submitted_at")
            or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "model": model,
            "provider": provider,
            "endpoint": submitted_endpoint,
            "cache_key_version": BATCH_CACHE_KEY_VERSION,
            "file_set": effective_file_set,
            "cost_estimate": effective_estimate,
            "request_count": sum(
                len(batch.get("custom_ids") or {}) for batch in batches
            ),
        }
        if sequential_limit:
            state_doc["sequential_token_limit"] = sequential_limit
            state_doc["queued_request_count"] = len(queue)
        if previous_state.get("runtime_profile") is not None:
            state_doc["runtime_profile"] = previous_state["runtime_profile"]
        _attach_glossary_freeze(state_doc, previous_state)
        with BATCH_LOCK:
            with _batch_file_lock():
                _write_batch_file(BATCH_STATE_FILE, state_doc)
        try:
            from util.batch_history import record_submit

            record_submit(
                [new_info],
                model=model,
                provider=provider,
                file_set=effective_file_set,
                cost_estimate=effective_estimate,
                key_name=current_key_name,
                endpoint=submitted_endpoint,
            )
        except Exception as exc:
            print(f"[BATCH] history record_submit failed: {exc}", flush=True)

    def _submit():
        nonlocal requests, id_map, size, input_tokens
        if not requests:
            return
        submitted = submit_batch(provider, requests, client=client)
        info = {
            **submitted,
            "run_id": run_id,
            "custom_ids": id_map,
            "provider": provider,
            "key_name": current_key_name,
            "endpoint": submitted_endpoint,
            "cache_key_version": BATCH_CACHE_KEY_VERSION,
        }
        if sequential_limit:
            info["estimated_input_tokens"] = input_tokens
        batches.append(info)
        submitted_keys.update(id_map.values())
        complete = len(submitted_keys) == len(queue)
        _checkpoint(info, complete=complete)
        print(f"[BATCH] submitted {info['id']} ({len(requests)} requests)", flush=True)
        if sequential_limit and not complete:
            print("[BATCH] More queued requests remain. Resume will poll this chunk before submitting the next.", flush=True)
        requests, id_map, size, input_tokens = [], {}, 0, 0

    for i, (key, entry) in enumerate(queue.items()):
        if key in submitted_keys:
            continue
        custom_id = f"req-{i:06d}"
        params = entry["params"]
        request_size = len(json.dumps(params, ensure_ascii=False).encode("utf-8")) + 128
        if request_size > max_bytes:
            raise ValueError(
                f"Batch request {custom_id} is {request_size:,} bytes, above the "
                f"{max_bytes:,}-byte provider limit."
            )
        if requests and (
            len(requests) >= max_requests or size + request_size > max_bytes
            or (sequential_limit and input_tokens + token_costs[key] > sequential_limit)
            # Google derives one schema per provider batch. Split before the
            # journaled submission instead of submitting incompatible rows.
            or (
                STRICT_STRUCTURED_OUTPUTS
                and provider == "openrouter"
                and str(params.get("model", "")).startswith("google/")
                and params.get("response_format") != requests[0]["params"].get("response_format")
            )
        ):
            _submit()
            if sequential_limit:
                return [b["id"] for b in batches]
        requests.append({"custom_id": custom_id, "params": params})
        id_map[custom_id] = key
        size += request_size
        input_tokens += token_costs.get(key, 0)
    _submit()

    # A retry after the final provider job was checkpointed has no new work, but
    # older state files may still carry the partial marker. Normalize it.
    if batches and len(submitted_keys) == len(queue):
        with BATCH_LOCK:
            with _batch_file_lock():
                state_doc = _read_batch_file(BATCH_STATE_FILE)
                if state_doc.get("status") != "submitted":
                    state_doc["status"] = "submitted"
                    _write_batch_file(BATCH_STATE_FILE, state_doc)
    return [b["id"] for b in batches]


def checkTranslationBatches():
    """Print the processing status of submitted batches. True when all ended.

    Also returns a structured status list as the second value when called as
    ``ended, statuses = checkTranslationBatchStatuses()`` - prefer that helper
    for UI work. Kept for CLI/print compatibility.
    """
    ended, _statuses = checkTranslationBatchStatuses(print_status=True)
    return ended


def checkTranslationBatchStatuses(print_status=True):
    """Return (all_ended, statuses) for submitted batches.

    Provider-level terminal failures and their validation errors are retained
    so callers cannot mistake a rejected job for a successful empty result.
    """
    with _batch_file_lock():
        state = _read_batch_file(BATCH_STATE_FILE)
    if not state.get("batches"):
        if print_status:
            print("[BATCH] No submitted batches - submit the queue first.", flush=True)
        return False, []
    from util.batch_history import client_for_batch
    from util.batch_providers import retrieve_batch

    all_ended = True
    statuses = []
    for info in state["batches"]:
        bid = info["id"]
        provider = info.get("provider") or state.get("provider") or "anthropic"
        client = client_for_batch(
            bid,
            provider,
            str(info.get("key_name") or ""),
            str(info.get("endpoint") or state.get("endpoint") or ""),
        )
        normalized = retrieve_batch(provider, bid, client=client)
        api_status = normalized["api_status"]
        counts = normalized["counts"]
        if state.get("sequential_token_limit") and normalized["ended"] and counts.get("errored", 0):
            normalized = dict(normalized, terminal_failure=True)
            normalized["errors"] = list(normalized.get("errors") or []) + [{
                "message": "Current provider chunk contains failed requests; later submissions blocked."
            }]
        statuses.append({
            "id": bid,
            "provider": provider,
            "api_status": api_status,
            "counts": counts,
            "request_count": len(info.get("custom_ids") or {}),
            "terminal_failure": bool(normalized.get("terminal_failure")),
            "errors": list(normalized.get("errors") or []),
            "output_file_id": normalized.get("output_file_id"),
            "error_file_id": normalized.get("error_file_id"),
        })
        if print_status:
            parts = [f"{k[:4]}={v}" for k, v in counts.items() if v]
            suffix = ("  " + " ".join(parts)) if parts else ""
            print(
                f"[BATCH] {time.strftime('%H:%M:%S')}  {bid}: {api_status}{suffix}",
                flush=True,
            )
        if not normalized["ended"]:
            all_ended = False
        else:
            try:
                from util.batch_history import (
                    STATUS_CANCELED,
                    STATUS_ENDED,
                    STATUS_ERROR,
                    upsert_history_entry,
                )

                if api_status == "cancelled":
                    local_status = STATUS_CANCELED
                elif normalized.get("terminal_failure"):
                    local_status = STATUS_ERROR
                else:
                    local_status = STATUS_ENDED
                provider_errors = list(normalized.get("errors") or [])
                note = ""
                if provider_errors:
                    note = "; ".join(
                        str(item.get("message") or item.get("code") or "provider error")
                        for item in provider_errors
                    )[:1000]
                upsert_history_entry(
                    bid,
                    status=local_status,
                    api_status=api_status,
                    request_counts=counts,
                    provider_errors=provider_errors,
                    **({"notes": note} if note else {}),
                )
            except Exception as exc:
                print(
                    f"[BATCH] history status update failed for {bid}: {exc}",
                    flush=True,
                )
    return all_ended, statuses


def failedTranslationBatchStatuses(statuses):
    """Return provider jobs that ended unsuccessfully."""
    return [status for status in statuses if status.get("terminal_failure")]


def formatTranslationBatchFailures(statuses):
    """Build a concise actionable provider failure message."""
    details = []
    for status in failedTranslationBatchStatuses(statuses):
        messages = [
            str(error.get("message") or error.get("code") or "provider error")
            for error in (status.get("errors") or [])
        ]
        detail = "; ".join(messages) or f"provider status {status.get('api_status')}"
        details.append(f"{status.get('id')}: {detail}")
    return " | ".join(details)


def fetchTranslationBatches(batches=None):
    """Download finished batch results into the local results store.

    Successes are stored keyed by the payload cache key for the consume pass;
    errored/expired requests are reported; consume stops rather than silently
    switching to the live API
    during consume. Durable history retains custom_ids for later redownload.

    batches: optional list of {id, custom_ids} (defaults to active batch_state).
    Returns (succeeded, errored) counts.
    """
    global _batch_results
    with _batch_file_lock():
        state = _read_batch_file(BATCH_STATE_FILE)
    if state.get("sequential_token_limit") and state.get("status") == "partially_submitted":
        raise RuntimeError(
            "More queued requests remain. Resume the durable batch queue before fetching or consuming results."
        )
    if state.get("sequential_token_limit"):
        ended, statuses = checkTranslationBatchStatuses(print_status=False)
        if not ended or failedTranslationBatchStatuses(statuses):
            raise RuntimeError(
                "All sequential provider chunks must succeed before fetch/consume. "
                + formatTranslationBatchFailures(statuses)
            )
    batch_list = batches if batches is not None else (state.get("batches") or [])
    if not batch_list:
        print("[BATCH] No submitted batches - nothing to fetch.", flush=True)
        return 0, 0

    try:
        from util.batch_history import (
            _price_usage,
            client_for_batch,
            download_batch_results,
            record_fetch,
        )
    except Exception:
        client_for_batch = None
        download_batch_results = None
        record_fetch = None
        _price_usage = None

    results, errored = {}, []
    usage_totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "thinking_tokens": 0,
    }
    batch_ids = []
    history_parts = []
    for info in batch_list:
        bid = info.get("id")
        provider = info.get("provider") or state.get("provider") or "anthropic"
        if bid:
            batch_ids.append(bid)
        id_map = info.get("custom_ids", {})
        client = (
            client_for_batch(
                bid,
                provider,
                str(info.get("key_name") or ""),
                str(info.get("endpoint") or state.get("endpoint") or ""),
            )
            if client_for_batch
            else None
        )
        if download_batch_results is not None:
            # A Gemini Batch's files move with its client's key
            # (batch_providers._gemini_files).
            part, err_part, usage_part = download_batch_results(
                bid, id_map, client=client, provider=provider,
            )
        else:
            from util.batch_providers import download_results
            part, err_part, usage_part = download_results(
                provider, bid, id_map, client=client
            )
        results.update(part)
        errored.extend(err_part)
        for k, v in usage_part.items():
            usage_totals[k] = usage_totals.get(k, 0) + (v or 0)
        history_parts.append((bid, provider, part, err_part, usage_part))

    if state.get("sequential_token_limit"):
        expected = {
            key for info in state.get("batches", [])
            for key in (info.get("custom_ids") or {}).values()
        }
        if errored or set(results) != expected:
            raise RuntimeError(
                "Sequential batch results are incomplete or contain errors; "
                "queue preserved and consume/write blocked."
            )

    model = state.get("model") or os.getenv("model", "")
    aggregate_provider = state.get("provider") or (
        batch_list[0].get("provider") if batch_list else "anthropic"
    )
    actual_cost = None
    if _price_usage is not None and model:
        try:
            actual_cost = _price_usage(
                usage_totals, model, aggregate_provider or "anthropic"
            )
        except Exception:
            actual_cost = None

    with BATCH_LOCK:
        with _batch_file_lock():
            # Preserve corrupt recovery data and make the active result file an
            # exact snapshot of these batch ids. Cache keys omit the model, so
            # merging with a previous run can silently mix model outputs when
            # the new provider result set has errors or omissions.
            if BATCH_QUEUE_EXPECTED is not None:
                current = _read_batch_file(BATCH_STATE_FILE, strict=True)
                if current != state or current.get('run_id') != BATCH_QUEUE_EXPECTED['run_id']:
                    raise ValueError('The linked batch changed while downloading. Its recovery files were preserved.')
            _read_batch_file(BATCH_RESULTS_FILE, strict=True)
            _write_batch_file(BATCH_RESULTS_FILE, results)
            # Drop the queue; keep a lightweight fetched marker (ids for consume→history).
            # custom_ids stay in durable history - do not destroy recovery maps.
            _clear_run_batch_queue(queue_file=BATCH_QUEUE_FILE)
            fetched_state = {
                "status": "fetched",
                "run_id": state.get("run_id"),
                "batch_ids": batch_ids,
                "batches": [],
                "model": model,
                "provider": state.get("provider") or (
                    batch_list[0].get("provider") if batch_list else None
                ),
                "endpoint": state.get("endpoint") or (
                    batch_list[0].get("endpoint") if batch_list else None
                ),
                "cache_key_version": state.get("cache_key_version", 1),
                "result_keys": sorted(results),
                "file_set": state.get("file_set") or [],
                "cost_estimate": state.get("cost_estimate"),
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            if state.get("runtime_profile") is not None:
                fetched_state["runtime_profile"] = state["runtime_profile"]
            _attach_glossary_freeze(fetched_state, state)
            _write_batch_file(BATCH_STATE_FILE, fetched_state)
        _batch_results = None

    if record_fetch is not None:
        for bid, provider, part, err_part, usage_part in history_parts:
            try:
                part_cost = None
                if _price_usage is not None and model:
                    part_cost = _price_usage(usage_part, model, provider)
                record_fetch(
                    [bid],
                    succeeded=len(part),
                    errored=len(err_part),
                    usage=usage_part,
                    actual_cost=part_cost,
                    errors=err_part,
                )
            except Exception as exc:
                print(
                    f"[BATCH] history record_fetch failed for {bid}: {exc}",
                    flush=True,
                )

    print(f"[BATCH] fetched {len(results)} results ({len(errored)} errored).", flush=True)
    if actual_cost is not None:
        print(f"[BATCH] actual batch usage cost (est.): ${actual_cost:.4f}", flush=True)
    for cid, why in errored[:20]:
        print(f"[BATCH]   ! {cid}: {why}", flush=True)
    if len(errored) > 20:
        print(f"[BATCH]   ... ({len(errored) - 20} more)", flush=True)
    return len(results), len(errored)


def runTranslationBatches(poll=60):
    """Submit the queue (unless already submitted), poll to completion, fetch."""
    with _batch_file_lock():
        state = _read_batch_file(BATCH_STATE_FILE)
    if not state.get("batches"):
        if not submitTranslationBatches():
            return 0, 0
    print(f"[BATCH] polling every {poll}s (Ctrl-C is safe — resume later with runTranslationBatches)...", flush=True)
    while True:
        ended, statuses = checkTranslationBatchStatuses(print_status=True)
        if ended:
            failures = failedTranslationBatchStatuses(statuses)
            if failures:
                detail = formatTranslationBatchFailures(failures)
                raise RuntimeError(
                    "Provider batch failed; the local queue was preserved and "
                    f"consume was blocked. {detail}"
                )
            current = batchRunMetadata()
            if current.get("sequential_token_limit") and current.get("status") == "partially_submitted":
                print("[BATCH] Current provider chunk completed. Submitting the next queued chunk...", flush=True)
                submitTranslationBatches()
                continue
            break
        time.sleep(poll)
    return fetchTranslationBatches()


# ===== Mistral (la Plateforme) adaptive rate limiting =====
# Mistral enforces per-minute request and token limits that vary by tier/model.
# The limiter starts from a conservative seed, then pins itself to the real
# limits read from the live x-ratelimit-* response headers. One limiter is
# shared across file threads. Override seeds via
# mistralReqPerSec / mistralTokPerMin / mistralTokenHeadroom.
_mistral_limiter = None
_mistral_limiter_lock = threading.Lock()


def _estimate_mistral_tokens(text):
    # JP ~1 token/char with Mistral tokenizers; EN ~1 per 3.5 chars. Be pessimistic.
    return int(len(str(text)) * 1.1) + 8


def _header_int(headers, *names):
    """First present header among names parsed as int, else None."""
    for n in names:
        v = headers.get(n)
        if v is not None and str(v).strip() != "":
            try:
                return int(float(v))
            except (TypeError, ValueError):
                pass
    return None


def _header_float(headers, *names):
    """First present header among names parsed as float, else None.

    Used for the RPS limit header, which per-model is often FRACTIONAL
    (e.g. 0.08, 0.42, 0.83) — parsing it as int would floor those to 0."""
    for n in names:
        v = headers.get(n)
        if v is not None and str(v).strip() != "":
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


class AdaptiveLimiter:
    """Paces requests off live ratelimit headers.

    acquire() enforces two gates together:
      * requests: spaced >= min_interval (1/RPS) apart, so bursts can't overrun
        the per-minute request cap.
      * tokens: a minute-windowed input+output budget with a headroom margin.
    """

    def __init__(self, req_per_sec, tok_per_min, headroom):
        self.lock = threading.Lock()
        self.req_per_sec = max(0.001, float(req_per_sec))
        self.tok_per_min = tok_per_min
        self.headroom = headroom  # margin left under the TPM cap
        self.min_interval = 1.0 / self.req_per_sec
        self.next_request_at = time.monotonic()
        self.tokens_remaining = tok_per_min
        self.window_reset = time.monotonic() + 60

    def acquire(self, est_tokens):
        """Block until the request clears both the RPS pace and the TPM budget."""
        while True:
            with self.lock:
                now = time.monotonic()
                if now >= self.window_reset:
                    self.tokens_remaining = self.tok_per_min
                    self.window_reset = now + 60
                # token gate
                if self.tokens_remaining - est_tokens <= self.headroom:
                    sleep_for = max(0.05, self.window_reset - now)
                # request-pace gate
                elif now < self.next_request_at:
                    sleep_for = self.next_request_at - now
                else:
                    # both gates clear — reserve this slot
                    self.next_request_at = max(now, self.next_request_at) + self.min_interval
                    self.tokens_remaining -= est_tokens
                    return
            time.sleep(min(sleep_for, 5))

    def update(self, headers):
        """Sync budgets from the live ratelimit headers."""
        if not headers:
            return
        with self.lock:
            # Mistral's documented request cap is x-ratelimit-limit-requests
            # (RPM); accept alternate spellings too and /60 to a pacing interval.
            # A true per-second header, if present, is used undivided.
            limit_rps = _header_float(headers, "x-ratelimit-limit-req-second",
                                      "x-ratelimit-limit-requests-second")
            if limit_rps is None:
                limit_rpm = _header_float(headers, "x-ratelimit-limit-requests",
                                          "x-ratelimit-limit-req-minute",
                                          "x-ratelimit-limit-requests-minute")
                if limit_rpm is not None:
                    limit_rps = limit_rpm / 60.0
            if limit_rps and limit_rps > 0:
                self.req_per_sec = limit_rps
                self.min_interval = 1.0 / self.req_per_sec
            limit_tok = _header_int(headers, "x-ratelimit-limit-tokens",
                                    "x-ratelimit-limit-tokens-minute")
            if limit_tok and limit_tok > 0:
                self.tok_per_min = limit_tok
            rem_tok = _header_int(headers, "x-ratelimit-remaining-tokens",
                                  "x-ratelimit-remaining-tokens-minute")
            if rem_tok is not None:
                self.tokens_remaining = rem_tok
            # If the minute's request budget is already spent, hold off ~a minute.
            rem_req = _header_int(headers, "x-ratelimit-remaining-requests",
                                  "x-ratelimit-remaining-req-minute",
                                  "x-ratelimit-remaining-requests-minute")
            if rem_req is not None and rem_req <= 0:
                self.next_request_at = max(self.next_request_at, time.monotonic() + 60.0)


def _get_mistral_limiter():
    global _mistral_limiter
    with _mistral_limiter_lock:
        if _mistral_limiter is None:
            # mistralReqPerMin is a deprecated per-minute alias, converted to RPS.
            rps_env = os.getenv("mistralReqPerSec")
            if rps_env:
                req_per_sec = float(rps_env)
            elif os.getenv("mistralReqPerMin"):
                req_per_sec = max(0.05, float(os.getenv("mistralReqPerMin")) / 60.0)
            else:
                # Conservative seed; the first response's headers correct it.
                req_per_sec = 0.5
            _mistral_limiter = AdaptiveLimiter(
                req_per_sec,
                int(os.getenv("mistralTokPerMin", "50000") or 50000),
                int(os.getenv("mistralTokenHeadroom", "4000") or 4000),
            )
        return _mistral_limiter


def _keeps_provider_error(params):
    """Whether a failed Mistral request raises the provider's own error: a
    structured (json_schema) request in a strict structured run, which keeps
    it for the evidence and retry guards instead of sending a weaker output
    format, as translateText's OpenAI path does."""
    return (
        STRICT_STRUCTURED_OUTPUTS
        and (params.get("response_format") or {}).get("type") == "json_schema"
    )


def callMistral(params, retries=6):
    """Call the Mistral chat completions endpoint with adaptive pacing.

    Acquires from the shared limiter before each attempt, syncs budgets from
    the live x-ratelimit headers after each response, honours Retry-After on
    429, backs off with jitter on 5xx/network errors, and downgrades
    json_schema -> json_object for models without structured-output support
    except in strict structured runs (STRICT_STRUCTURED_OUTPUTS). In a run
    frozen with the resend policy (RESENDS) it sends each request once, its
    JSON-mode request aside, and translateAI's retry alone decides.
    """
    if RESENDS:
        retries = 0
    limiter = _get_mistral_limiter()
    est = sum(_estimate_mistral_tokens(m.get("content", "")) for m in params.get("messages", []))
    est += params.get("max_tokens", 0) // 2
    last_error = None
    attempt = 0
    while attempt <= retries:
        limiter.acquire(est)
        try:
            raw = openai.chat.completions.with_raw_response.create(**params)
            response = raw.parse()
            limiter.update(raw.headers)
            return response
        except openai.RateLimitError as e:
            last_error = e
            resp = getattr(e, "response", None)
            limiter.update(getattr(resp, "headers", None))
            # The last attempt raises at once, as the other errors do; under
            # the resend policy as the provider's own error, whose wait
            # translateAI's retry follows.
            if attempt >= retries:
                if RESENDS or _keeps_provider_error(params):
                    raise
                break
            retry_after = None
            try:
                retry_after = float(resp.headers.get("retry-after"))
            except (AttributeError, TypeError, ValueError):
                pass
            time.sleep(retry_after if retry_after is not None else min(60, 2 ** attempt + random.random() * 2))
        except openai.APIStatusError as e:
            last_error = e
            if _keeps_provider_error(params):
                if e.status_code < 500 or attempt >= retries:
                    raise
            # Mistral rejects unsupported params with 400/422 - downgrade the
            # structured-output format once and send it at once. The JSON-mode
            # request is a different request, not a retry, so it spends no
            # attempt: on the last attempt it is still sent.
            elif (
                e.status_code in (400, 422)
                and (params.get("response_format") or {}).get("type") == "json_schema"
                and falls_back_to_json_mode(e)
            ):
                params = dict(params)
                params["response_format"] = {"type": "json_object"}
                continue
            if e.status_code < 500 or attempt >= retries:
                raise Exception(f"Mistral API error ({e.status_code}): {e}") from e
            time.sleep(min(45, 2 ** attempt + random.random()))
        except openai.APIConnectionError as e:
            last_error = e
            if attempt >= retries:
                raise Exception(f"Mistral connection error: {e}") from e
            time.sleep(min(45, 2 ** attempt + random.random()))
        attempt += 1
    # Over the provider's error, whose status the run reports (run_stops).
    raise Exception(
        f"Mistral API failed after {retries + 1} attempts: {last_error}"
    ) from last_error


class TranslationConfig:
    """Configuration class to hold all translation settings"""
    
    def __init__(self, 
                 model=None,
                 language=None,
                 prompt=None,
                 vocab=None,
                 langRegex=None,
                 batchSize=None,
                 maxHistory=10,
                 estimateMode=False,
                 logFilePath="log/translationHistory.txt",
                 mismatchLogPath="log/mismatchHistory.txt",
                 convertQuotes=None,
                 useSfxReference=None,
                 validationRetries=2):
        
        # Load from environment if not provided
        self.model = model or os.getenv("model")
        self.language = run_language(language)
        
        # Load prompt and vocab files if not provided
        if prompt is None:
            try:
                from util.skills import load_system_prompt
                self.prompt = load_system_prompt()
            except FileNotFoundError:
                self.prompt = ""
        else:
            self.prompt = prompt
            
        if vocab is None:
            try:
                self.vocab = read_active_glossary()
            except OSError:
                self.vocab = ""
        else:
            self.vocab = vocab
        
        # The pattern of text to send, the source language's by default.
        self.langRegex = langRegex or source_pattern()
        
        # Set batch size — derive from pricing config unless explicitly supplied
        if batchSize is None:
            self.batchSize = getPricingConfig(self.model)["batchSize"]
        else:
            self.batchSize = batchSize
            
        self.maxHistory = maxHistory
        self.estimateMode = estimateMode
        self.logFilePath = logFilePath
        self.mismatchLogPath = mismatchLogPath
        self.validationRetries = max(0, min(2, int(validationRetries)))
        if convertQuotes is None:
            self.convertQuotes = os.getenv("convertQuotes", "true").strip().lower() in (
                "true", "1", "yes",
            )
        else:
            self.convertQuotes = bool(convertQuotes)
        if useSfxReference is None:
            self.useSfxReference = os.getenv(
                "useSfxReference", "true"
            ).strip().lower() in ("true", "1", "yes")
        else:
            self.useSfxReference = bool(useSfxReference)


_LITELLM_PRICING_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main"
    "/model_prices_and_context_window.json"
)
_PRICING_CACHE_FILE = Path("log/litellm_pricing.json")
_PRICING_CACHE_TTL  = 86_400  # 24 hours
_pricing_db: dict | None = None
_pricing_db_fetched_at: float = 0.0
_pricing_db_lock = threading.Lock()
_pricing_fetch_warned: bool = False  # print fetch-failure warning at most once per session


@extensions.point
def _load_litellm_pricing() -> dict | None:
    """Return the LiteLLM pricing DB, using a 24-hour disk cache."""
    global _pricing_db, _pricing_db_fetched_at, _pricing_fetch_warned

    with _pricing_db_lock:
        now = time.time()

        # Test discovery and execution must be hermetic. The suite runner sets
        # this before importing application modules so a stale/missing local
        # cache can never turn a test run into a live network request.
        if os.getenv("DAZEDTL_TEST_OFFLINE") == "1":
            return _pricing_db

        # In-memory cache still fresh
        if _pricing_db is not None and (now - _pricing_db_fetched_at) < _PRICING_CACHE_TTL:
            return _pricing_db

        # Try disk cache
        if _PRICING_CACHE_FILE.exists():
            try:
                disk = json.loads(_PRICING_CACHE_FILE.read_text(encoding="utf-8"))
                if (now - disk.get("fetched_at", 0)) < _PRICING_CACHE_TTL:
                    _pricing_db = disk["prices"]
                    _pricing_db_fetched_at = disk["fetched_at"]
                    return _pricing_db
            except Exception:
                pass

        # Fetch from GitHub
        try:
            with urllib.request.urlopen(_LITELLM_PRICING_URL, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            _pricing_db = data
            _pricing_db_fetched_at = now
            _pricing_fetch_warned = False  # reset if a later fetch succeeds
            try:
                _PRICING_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                _PRICING_CACHE_FILE.write_text(
                    json.dumps({"fetched_at": now, "prices": data}),
                    encoding="utf-8", newline="\n",
                )
            except Exception:
                pass
            return _pricing_db
        except Exception as fetch_err:
            # No internet / GitHub unreachable — warn once, then fall back
            if not _pricing_fetch_warned:
                _pricing_fetch_warned = True
                print(
                    f"[PRICING] Warning: Could not fetch live model pricing "
                    f"({fetch_err}). Cost estimates may be inaccurate — "
                    f"using built-in fallback prices.",
                    flush=True,
                )
            # Use stale disk cache if available
            if _pricing_db is not None:
                return _pricing_db
            try:
                disk = json.loads(_PRICING_CACHE_FILE.read_text(encoding="utf-8"))
                _pricing_db = disk["prices"]
                return _pricing_db
            except Exception:
                return None


# The catalog lists some first-party APIs' bare model IDs only under the
# provider's namespace, beside resellers that may charge differently.
_FIRST_PARTY_CATALOG = (
    ("kimi-", "moonshot"),
    ("moonshot-", "moonshot"),
    ("deepseek-", "deepseek"),
)


def _lookup_model_price(model: str):
    """Look up (input_per_1M, output_per_1M) from the LiteLLM pricing DB.

    Returns a (float, float) tuple or None if not found.
    Matching priority:
      1. Exact key match
      2. Exact match on the model portion after a provider prefix (e.g. "deepseek/deepseek-chat")
      3. The user's model name is a prefix of a DB key (handles dated suffixes like -20241022)
      4. A DB key model-part is a prefix of the user's model name
    """
    db = _load_litellm_pricing()
    if not db:
        return None

    model_lower = str(model or "").strip().lower()
    # Google APIs and the Gen AI SDK may return resource-style model names
    # (``models/gemini-...``), while pricing catalogs use the bare model id.
    # Leaving the resource prefix in place can accidentally prefix-match an
    # unrelated generic catalog entry with incomplete prices.
    if model_lower.startswith("models/"):
        model_lower = model_lower.removeprefix("models/")
    model_part = model_lower.rsplit("/", 1)[-1]
    requested_provider = (
        model_lower.split("/", 1)[0]
        if "/" in model_lower
        else next(
            (
                namespace
                for prefix, namespace in _FIRST_PARTY_CATALOG
                if model_part.startswith(prefix)
            ),
            "",
        )
    )

    def _extract(entry):
        inp = entry.get("input_cost_per_token")
        out = entry.get("output_cost_per_token")
        if inp is not None and out is not None:
            return round(inp * 1_000_000, 6), round(out * 1_000_000, 6)
        return None

    # Pass 1: exact key
    if model_lower in db:
        result = _extract(db[model_lower])
        if result:
            return result

    # Build a lookup of (stripped_key → original_key) for passes 2-4
    stripped: list[tuple[str, str]] = []
    for key in db:
        stripped_key = key.rsplit("/", 1)[-1].lower()
        # Catalog namespace placeholders such as
        # ``fireworks_ai/accounts/fireworks/models/`` have an empty model
        # portion. Every string starts with an empty string, so retaining one
        # here can make an unrelated non-chat entry win the prefix passes.
        if stripped_key:
            stripped.append((stripped_key, key))

    def _provider_preference(item: tuple[str, str]) -> int:
        skey, original = item
        original_lower = original.lower()
        if requested_provider and original_lower.startswith(
            requested_provider + "/"
        ):
            return 0
        if original_lower == skey:
            return 1
        return 2

    # Pass 2: exact match on stripped key
    candidates = [item for item in stripped if item[0] == model_part]
    for skey, orig in sorted(candidates, key=_provider_preference):
        result = _extract(db[orig])
        if result:
            return result

    # Pass 3: model name is a prefix of the DB key (e.g. "claude-3-5-sonnet" matches
    #          "claude-3-5-sonnet-20241022")
    candidates = [
        item for item in stripped if item[0].startswith(model_part)
    ]
    if candidates:
        # Prefer the shortest (most generic) key
        skey, orig = min(
            candidates,
            key=lambda item: (len(item[0]), _provider_preference(item)),
        )
        result = _extract(db[orig])
        if result:
            return result

    # Pass 4: DB key is a prefix of the model name (e.g. "gemini-2.0-flash" matches
    #          "gemini-2.0-flash-exp")
    candidates = [
        item for item in stripped if model_part.startswith(item[0])
    ]
    if candidates:
        skey, orig = min(
            candidates,
            key=lambda item: (-len(item[0]), _provider_preference(item)),
        )
        result = _extract(db[orig])
        if result:
            return result

    return None


def _claude_pricing(model):
    """getPricingConfig's table for a Claude model (is_claude_model), by its
    family and version as Anthropic writes them (claude_version_name), so
    OpenRouter's "claude-opus-4.5" reads as "claude-opus-4-5"."""
    model = claude_version_name(model)
    if "claude-fable" in model or "claude-mythos" in model:
        rates = (10.00, 50.00)
    elif "claude-opus-5-5" in model:
        rates = (4.00, 20.00)
    elif (
        "claude-opus-4-5" in model or "claude-opus-4-6" in model
        or "claude-opus-4-7" in model or "claude-opus-4-8" in model
        or "claude-opus-5" in model
    ):
        rates = (5.00, 25.00)
    elif "claude-opus" in model or "claude-3-opus" in model:
        # Opus 4, 4.1, 3
        rates = (15.00, 75.00)
    elif "claude-haiku-4-5" in model or "claude-haiku-4-6" in model:
        rates = (1.00, 5.00)
    elif "claude-3-5-haiku" in model or "claude-haiku-3-5" in model:
        rates = (0.80, 4.00)
    elif "claude-3-haiku" in model:
        rates = (0.25, 1.25)
    elif "haiku" in model:
        # An unknown Haiku version: the current flagship's price as a best guess.
        rates = (1.00, 5.00)
    elif "claude-sonnet-5" in model:
        # Sonnet 5 and 5.5
        rates = (2.00, 10.00)
    else:
        rates = (3.00, 15.00)
    return {
        "inputAPICost": rates[0],
        "outputAPICost": rates[1],
        "batchSize": 30,
        "frequencyPenalty": 0.05,
    }


def getPricingConfig(model):
    """
    Get pricing configuration for a given model.
    
    Args:
        model: The model name string
        
    Returns:
        dict: Dictionary containing inputAPICost, outputAPICost, batchSize, and frequencyPenalty
    """
    # Try to resolve pricing from the LiteLLM community pricing DB first.
    # This keeps costs accurate as providers update their prices without requiring
    # a code change.  Falls back to the hardcoded table below on failure.
    live_price = _lookup_model_price(model)
    if live_price:
        inp, out = live_price
        # Preserve model-specific batch / penalty overrides from the hardcoded table
        # by still running through the if-chain but replacing the cost fields.
        _live_override = {"inputAPICost": inp, "outputAPICost": out}
    else:
        _live_override = None

    # Hardcoded fallback table — used for batchSize / frequencyPenalty tuning and
    # as a cost fallback when the LiteLLM DB is unavailable.
    # Batch Size: GPT-3.5 struggles past 15 lines; GPT-4 struggles past 50.
    # If you get a MISMATCH LENGTH error, lower the batch size.
    if "gpt-3.5" in model:
        cfg = {"inputAPICost": 3.00,  "outputAPICost": 5.00,  "batchSize": 10, "frequencyPenalty": 0.2}
    elif "gpt-4.1-mini" in model:
        cfg = {"inputAPICost": 0.40,  "outputAPICost": 1.60,  "batchSize": 30, "frequencyPenalty": 0.05}
    elif "gpt-4.1" in model:
        cfg = {"inputAPICost": 2.00,  "outputAPICost": 8.00,  "batchSize": 30, "frequencyPenalty": 0.05}
    elif "gpt-5" in model:
        cfg = {"inputAPICost": 1.25,  "outputAPICost": 10.00, "batchSize": 30, "frequencyPenalty": 0.05}
    # DeepSeek API standard rates; off-peak hours cost half.
    # https://api-docs.deepseek.com/quick_start/pricing
    elif "deepseek-v4-pro" in model:
        cfg = {"inputAPICost": 1.32,  "outputAPICost": 3.96,  "batchSize": 30, "frequencyPenalty": 0.05}
    elif "deepseek" in model:
        cfg = {"inputAPICost": 0.30,  "outputAPICost": 1.20,  "batchSize": 30, "frequencyPenalty": 0.05}
    # Mistral — system prompt is resent per request (no prompt caching), so
    # throughput/cost favor larger batches. Live LiteLLM pricing overrides these.
    elif "mistral-large" in model or "pixtral-large" in model:
        cfg = {"inputAPICost": 2.00,  "outputAPICost": 6.00,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "magistral-medium" in model:
        cfg = {"inputAPICost": 2.00,  "outputAPICost": 5.00,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "mistral-medium-3.5" in model or "mistral-medium-3-5" in model or "mistral-medium-26" in model:
        # Medium 3.5 (v26.04) — also matches dated 26xx ids
        cfg = {"inputAPICost": 1.50,  "outputAPICost": 7.50,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "mistral-medium" in model:
        # Medium 3 / 3.1 (what -latest still points at)
        cfg = {"inputAPICost": 0.40,  "outputAPICost": 2.00,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "magistral-small" in model:
        cfg = {"inputAPICost": 0.50,  "outputAPICost": 1.50,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "mistral-small" in model:
        cfg = {"inputAPICost": 0.10,  "outputAPICost": 0.30,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "ministral" in model or "open-mistral" in model or "mistral-nemo" in model:
        cfg = {"inputAPICost": 0.10,  "outputAPICost": 0.10,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "codestral" in model:
        cfg = {"inputAPICost": 0.30,  "outputAPICost": 0.90,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif "mistral" in model or "pixtral" in model:
        cfg = {"inputAPICost": 2.00,  "outputAPICost": 6.00,  "batchSize": 40, "frequencyPenalty": 0.0}
    elif is_claude_model(model):
        # Only a Claude name, by the one rule, takes Claude's rates; another
        # model whose name holds a family word, such as "sonnet-like", takes
        # the unknown model's below.
        cfg = _claude_pricing(model)
    elif "gemini-3.6-flash" in model:
        # Google AI Developer API standard rates. Batch is applied separately
        # by estimateBatchCost/_price_usage at the provider's 50% discount.
        cfg = {"inputAPICost": 1.50, "outputAPICost": 7.50, "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-3.5-flash-lite" in model:
        cfg = {"inputAPICost": 0.30, "outputAPICost": 2.50, "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-3.5-flash" in model:
        cfg = {"inputAPICost": 1.50, "outputAPICost": 9.00, "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-2.0-flash-lite" in model:
        cfg = {"inputAPICost": 0.075, "outputAPICost": 0.30,  "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-2.0-flash" in model:
        cfg = {"inputAPICost": 0.10,  "outputAPICost": 0.40,  "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-2.5-flash-lite" in model:
        cfg = {"inputAPICost": 0.10,  "outputAPICost": 0.40,  "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-2.5-flash" in model:
        cfg = {"inputAPICost": 0.30,  "outputAPICost": 2.50,  "batchSize": 30, "frequencyPenalty": 0.0}
    elif "gemini-2.5-pro" in model:
        cfg = {"inputAPICost": 1.25,  "outputAPICost": 10.00, "batchSize": 30, "frequencyPenalty": 0.0}
    # Kimi API list rates; https://platform.kimi.ai/docs/pricing/chat
    elif "kimi-k3" in model:
        cfg = {"inputAPICost": 3.00,  "outputAPICost": 15.00, "batchSize": 30, "frequencyPenalty": 0.0}
    elif "kimi-k2.7-code-highspeed" in model:
        cfg = {"inputAPICost": 1.90,  "outputAPICost": 8.00,  "batchSize": 30, "frequencyPenalty": 0.0}
    elif "kimi-k2.7-code" in model or "kimi-k2.6" in model:
        cfg = {"inputAPICost": 0.95,  "outputAPICost": 4.00,  "batchSize": 30, "frequencyPenalty": 0.0}
    else:
        cfg = {
            "inputAPICost":    float(os.getenv("input_cost", 3.00)),
            "outputAPICost":   float(os.getenv("output_cost", 6.00)),
            "batchSize":       int(os.getenv("batchsize", 10)),
            "frequencyPenalty": float(os.getenv("frequency_penalty", 0.2)),
        }

    # Apply live pricing from LiteLLM if available — keeps costs up-to-date
    # without requiring code changes when providers reprice their models.
    if _live_override:
        cfg.update(_live_override)

    # Config / .env overrides win over model defaults so the Batch Size and
    # Frequency Penalty controls actually affect translation batching.
    env_batch = os.getenv("batchsize")
    if env_batch not in (None, ""):
        try:
            cfg["batchSize"] = max(1, int(env_batch))
        except (TypeError, ValueError):
            pass
    env_penalty = os.getenv("frequency_penalty")
    if env_penalty not in (None, ""):
        try:
            cfg["frequencyPenalty"] = float(env_penalty)
        except (TypeError, ValueError):
            pass

    return cfg


def batchList(inputList, batchSize):
    """Split a list into batches of specified size"""
    if not isinstance(batchSize, int) or batchSize <= 0:
        raise ValueError("batchSize must be a positive integer")
    
    return [inputList[i : i + batchSize] for i in range(0, len(inputList), batchSize)]


def parseVocabWithCategories(vocabText):
    """Parse vocabulary text and extract terms with their categories."""
    return list(_parsed_vocab(vocabText))


@lru_cache(maxsize=8)
def _parsed_vocab(vocabText):
    """parseVocabWithCategories' rows, parsed once per glossary text; every
    request of a run parsed the same glossary again."""
    pairs = []
    seen = set()
    currentCategory = None
    
    for line in vocabText.splitlines():
        line = line.strip()
        if (
            not line
            or line.startswith('```')
            or line.startswith(('Here are some vocabulary', GLOSSARY_HEADING))
        ):
            continue
        
        # Check if this is a category header
        if line.startswith('#'):
            currentCategory = line
            continue
            
        # Parse vocabulary term - extract both Japanese and English parts.
        # Rich entries may continue after the first parenthesized translation,
        # e.g. "サンク (Sank) - Male; protagonist..."; only "Sank" is the match key.
        paren_match = split_glossary_row(line)
        dash_match = re.match(r'^(.+?)\s+[–-]\s+(.+)$', line)
        if paren_match:
            japanese_term, english_term, _rest = paren_match

            # Create a tuple with both terms for matching
            term_pair = (japanese_term, english_term)
            if term_pair not in seen:
                pairs.append((term_pair, line, currentCategory))
                seen.add(term_pair)
        elif dash_match:
            japanese_term = dash_match.group(1).strip()
            english_term = dash_match.group(2).strip()
            
            # Create a tuple with both terms for matching
            term_pair = (japanese_term, english_term)
            if term_pair not in seen:
                pairs.append((term_pair, line, currentCategory))
                seen.add(term_pair)
        elif line and not line.startswith('#'):
            # Fallback for lines without parentheses - treat as single term
            term = line.strip()
            if term and term not in seen:
                pairs.append((term, line, currentCategory))
                seen.add(term)
    
    return tuple(pairs)


def normalize_vocab_source_key(source: str) -> str:
    """NFKC-normalize a glossary/speaker source for coverage checks."""
    return unicodedata.normalize("NFKC", str(source or "")).strip()


_JP_HONORIFIC_SUFFIX_RE = re.compile(r"(様|先生|博士|君)+$")


def honorific_stripped_speaker_forms(source: str) -> list[str]:
    """Return base name forms with trailing Japanese honorifics removed.

    Nameplates like ``ニーナ様`` should stay covered by curated ``ニーナ`` rows so
    preflight does not create a duplicate glossary entry and prompt context still
    receives the full character line.

    Do not strip ``さん`` / ``ちゃん`` (lexicalized ``おじさん``), or ``氏`` / ``殿``
    (``源氏``, ``御殿``), which are often part of the name itself.
    """
    text = str(source or "").strip()
    if not text or active_source() != JAPANESE:
        return []
    base = _JP_HONORIFIC_SUFFIX_RE.sub("", text).strip(" ・\u3000")
    if not base or base == text:
        return []
    return [base]


def speaker_source_lookup_keys(source: str) -> list[str]:
    """Return ordered lookup keys for a speaker/glossary source.

    Includes slash aliases, NFKC forms, trailing-honorific bases, and a small
    OCR lookalike map so nameplates like ``コア1Ａ``, ``二ーナ``, and ``ニーナ様``
    resolve to curated ``コア1A`` / ``ニーナ`` rows instead of being rewritten.
    """
    keys: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        text = str(value or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        keys.append(text)

    def _add_with_variants(value: str) -> None:
        _add(value)
        normalized = normalize_vocab_source_key(value)
        _add(normalized)
        # Kanji 二 is a common OCR/font stand-in for katakana ニ on nameplates.
        if "二" in normalized:
            _add(normalized.replace("二", "ニ"))
        if "二" in value:
            _add(value.replace("二", "ニ"))

    for alias in split_vocab_source_aliases(source):
        _add_with_variants(alias)
        for stripped in honorific_stripped_speaker_forms(alias):
            _add_with_variants(stripped)
    return keys


def _aliases_look_orthographic(aliases: list[str]) -> bool:
    """True when slash parts look like spelling variants, not short vs full name."""
    if len(aliases) < 2:
        return True
    lengths = [len(alias) for alias in aliases]
    if max(lengths) - min(lengths) > 2:
        return False
    # Full-name forms often use an interpunct or space (ネーナ・エヴァンス).
    if any(re.search(r"[・\s\u3000]", alias) for alias in aliases):
        return False
    return True


_NAMEPLATE_TITLE_PREFIXES = frozenset(
    {
        "lady",
        "lord",
        "sir",
        "dame",
        "dr",
        "mister",
        "mr",
        "mrs",
        "ms",
        "miss",
        "prof",
        "madame",
        "madam",
        "master",
        "captain",
        "capt",
        "saint",
        "st",
    }
)
_NAMEPLATE_SURNAME_PARTICLES = frozenset(
    {
        "van",
        "von",
        "de",
        "del",
        "della",
        "di",
        "da",
        "du",
        "des",
        "la",
        "le",
        "af",
        "al",
        "bin",
        "ibn",
        "mac",
        "mc",
    }
)


def _nameplate_token_key(token: str) -> str:
    return str(token or "").strip(" ,;:.").casefold()


_JP_NAMEPLATE_TITLE_PREFIX_RE = re.compile(
    r"^(レディ|ロード|ドクター|サー|教授|船長)([・\s\u3000]|$)"
)


def _source_has_nameplate_title(alias: str) -> bool:
    """True when the JP/source nameplate itself carries a title or honorific."""
    text = str(alias or "").strip()
    if not text:
        return False
    if _JP_HONORIFIC_SUFFIX_RE.search(text):
        return True
    if _JP_NAMEPLATE_TITLE_PREFIX_RE.match(text):
        return True
    for token in re.split(r"[\s・\u3000]+", text):
        if _nameplate_token_key(token) in _NAMEPLATE_TITLE_PREFIXES:
            return True
    return False


def nameplate_gloss_for_alias(alias: str, aliases: list[str], translated: str) -> str:
    """Pick the English nameplate gloss for one JP alias in a slash group.

    Orthographic groups (``クイーン / クィーン``) share one gloss.
    Short/full groups (``ニーナ / ネーナ・エヴァンス (Nena Evans)``) keep the full
    English on the long form, but everyday short nameplates use the given name
    (``Nena``) so dialogue boxes do not show the full name.

    English titles are kept only when the source alias also has a title/honorific
    (``レディ・ニーナ`` / ``ニーナ様`` -> ``Lady Nena``). Plain ``ニーナ`` against
    ``Lady Nena`` still resolves to ``Nena``. Surname particles (``van``, ``de``)
    keep the full gloss so ``van Helsing`` does not collapse to ``van``.

    ``alias`` should be the live source being resolved (including honorifics), not
    only a curated slash-alias spelling.
    """
    gloss = str(translated or "").strip()
    # The rules read Japanese nameplates.
    if (
        not gloss
        or len(aliases) <= 1
        or active_source() != JAPANESE
        or _aliases_look_orthographic(aliases)
    ):
        return gloss
    longest = max(aliases, key=len)
    query = str(alias or "").strip()
    compare = query
    stripped = honorific_stripped_speaker_forms(query)
    if stripped:
        compare = stripped[0]
    if compare == longest or query == longest or len(compare) >= len(longest):
        return gloss
    tokens = gloss.split()
    if not tokens:
        return gloss
    first_key = _nameplate_token_key(tokens[0])
    if first_key in _NAMEPLATE_SURNAME_PARTICLES:
        return gloss
    if first_key in _NAMEPLATE_TITLE_PREFIXES:
        if _source_has_nameplate_title(query):
            # Source carried a title; keep title + given name on the nameplate.
            if len(tokens) == 1:
                return gloss
            title = tokens[0].strip(" ,;:")
            given = tokens[1].strip(" ,;:")
            return f"{title} {given}".strip() or gloss
        # Plain source name: drop English titles, then take the given name.
        while tokens and _nameplate_token_key(tokens[0]) in _NAMEPLATE_TITLE_PREFIXES:
            tokens = tokens[1:]
        if not tokens:
            return gloss
    return tokens[0].strip(" ,;:") or gloss


def _japanese_term_in_text(term, text):
    """
    Check if a Japanese term appears in text as a standalone word, not as a
    substring of a longer run of the same script (katakana/hiragana/kanji).
    E.g. 'キス' will NOT match inside 'テキスト' because both neighbours are katakana.
    Falls back to plain substring check for non-Japanese or mixed terms.
    """
    if term not in text:
        return False
    pattern = _japanese_term_pattern(term)
    if pattern is None:
        return True  # mixed-script term: plain substring match already confirmed above
    return bool(pattern.search(text))


@lru_cache(maxsize=16384)
def _japanese_term_pattern(term):
    """A single-script term's standalone-word matcher, or None for a mixed one.

    Glossaries hold more terms than ``re``'s own cache, so building them inline
    recompiled each one for every request.
    """
    KATAKANA = r'ァ-ヴーｦ-ﾟ'
    HIRAGANA = r'ぁ-ゔ'
    KANJI = r'一-龠'
    if re.search(rf'[{KATAKANA}]', term) and not re.search(rf'[{HIRAGANA}{KANJI}]', term):
        pattern = rf'(?<![{KATAKANA}]){re.escape(term)}(?![{KATAKANA}])'
    elif re.search(rf'[{HIRAGANA}]', term) and not re.search(rf'[{KATAKANA}{KANJI}]', term):
        pattern = rf'(?<![{HIRAGANA}]){re.escape(term)}(?![{HIRAGANA}])'
    elif re.search(rf'[{KANJI}]', term) and not re.search(rf'[{KATAKANA}{HIRAGANA}]', term):
        pattern = rf'(?<![{KANJI}]){re.escape(term)}(?![{KANJI}])'
    else:
        return None
    return re.compile(pattern)


def _vocab_term_in_text(term, text):
    """Match any vocab term variant against the current batch text.

    Slash-separated character aliases (``ニーナ / ネーナ・エヴァンス``) are expanded
    only in speaker/Game Characters matching inside ``buildMatchedVocabText``.
    Expanding them here would make ordinary Terms rows like ``攻撃／防御`` match
    on either half.
    """
    if not term:
        return False

    for variant, japanese in _vocab_term_variants(term):
        if japanese:
            if _japanese_term_in_text(variant, text):
                return True
        elif variant in text and (
            # A Japanese source's Latin terms, such as HP, match anywhere; an
            # English source's terms match whole words and their plurals, so
            # "Cat" is in "Cats" but not in "Category".
            active_source() == JAPANESE or _latin_term_pattern(variant).search(text)
        ):
            return True

    return False


@lru_cache(maxsize=16384)
def _latin_term_pattern(term):
    """A term's matcher as a whole word of Latin text, or its plural."""
    return re.compile(
        rf"(?<![{LATIN_LETTERS}]){re.escape(term)}(?:e?s)?(?![{LATIN_LETTERS}])"
    )


@lru_cache(maxsize=16384)
def _vocab_term_variants(term):
    """A term's nonempty match variants, each with whether it is Japanese."""
    variants = [str(term).strip()]
    if isinstance(term, str):
        variants.extend(part.strip() for part in re.split(r"[,、]", term) if part.strip())
    return tuple(
        (variant, bool(re.search(r'[一-龠ぁ-ゔァ-ヴーｦ-ﾟ｡-ﾟ]', variant)))
        for variant in variants
        if variant
    )


def _render_decorative_vocab_alias(line: str, source_alias: str,
                                   target_alias: str) -> str:
    """Render the first ``source (target)`` pair without its label marker."""
    row = split_glossary_row(line)
    if row is None:
        return line
    return f"{source_alias} ({target_alias}){row[2]}"


def _collect_json_string_values(value):
    """Collect only translatable string values from a parsed JSON payload."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        values = []
        for item in value:
            values.extend(_collect_json_string_values(item))
        return values
    if isinstance(value, dict):
        values = []
        for item in value.values():
            values.extend(_collect_json_string_values(item))
        return values
    return []


def _text_for_vocab_search(subbedText):
    """Return text that should participate in vocab matching."""
    text = str(subbedText)
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r'^```(?:json)?\s*', '', stripped, flags=re.IGNORECASE)
        stripped = re.sub(r'\s*```$', '', stripped)

    try:
        parsed = json.loads(stripped)
    except (TypeError, json.JSONDecodeError):
        return text

    values = _collect_json_string_values(parsed)
    return "\n".join(values) if values else text


@lru_cache(maxsize=4096)
def _speaker_alias_pattern(alias):
    """Compile one reusable speaker-position matcher.

    Large game glossaries can contain more aliases than ``re``'s process-wide
    512-entry cache.  Building every pattern inline made batch collection evict
    and recompile the same glossary patterns for every request chunk.
    """
    return re.compile(
        rf"(?m)^\s*(?:\[|【)?{re.escape(alias)}(?:\]|】)?\s*"
        rf"(?=[:：|「『“\"'(（])"
    )


def _speaker_alias_in_text(alias, text):
    """Match a character-name component only in a speaker-tag position."""
    if not alias or len(alias) < 2:
        return False
    # Supported forms include `果歩 "..."`, `果歩「...」`, `[果歩]: ...`, and
    # `【果歩】...`. Restricting aliases to the start of a logical line avoids
    # treating ordinary prose mentions as speaker identity.
    return bool(_speaker_alias_pattern(alias).search(text))


@lru_cache(maxsize=8)
def _vocab_index(vocabPairs):
    """What buildMatchedVocabText derives from the glossary alone.

    Every request of a run rebuilt it and tested each entry with several
    regular expressions, about half of an estimate or Batch collection for a
    game with a large glossary. ``needles`` holds, per entry, every text one
    of its matches needs to find in the request, so entries with none of them
    present are skipped without changing which entries match.
    """

    # Explicit prose entries are authoritative over aliases inferred from
    # decorated database labels.  This lets a project override or enrich the
    # clean spelling without having to remove generated ``▼Term`` rows.
    literal_pair_sources = {
        term[0]
        for term, _line, _category in vocabPairs
        if isinstance(term, tuple) and len(term) == 2
    }

    # Legacy # Speakers entries can overlap hand-curated character entries.
    # Keep only the highest-authority spelling for each character source.
    character_authority = {}
    character_component_sources = {}
    character_source_aliases = {}
    for candidate_term, candidate_line, candidate_category in vocabPairs:
        if not isinstance(candidate_term, tuple) or len(candidate_term) != 2:
            continue
        candidate_primary = glossary_category(candidate_category)
        priority = character_priority(candidate_category)
        if not priority:
            continue
        source = candidate_term[0]
        english_alias = candidate_term[1]
        aliases = split_vocab_source_aliases(source)
        alias_group = len(aliases) > 1
        authority_keys = list(dict.fromkeys([source, *aliases]))
        for alias in authority_keys:
            previous = character_authority.get(alias)
            if previous is None or priority > previous[0] or (
                alias_group and priority == previous[0]
            ):
                character_authority[alias] = (priority, candidate_line)
            if english_alias:
                character_source_aliases.setdefault(alias, set()).add(english_alias)
        if candidate_primary == "game characters":
            components = [
                item for item in re.split(r"[\s\u3000]+", source.strip())
                if len(item) >= 2 and item not in {"/", "／"}
            ]
            # Slash-separated orthographic variants are aliases, not name parts.
            if alias_group:
                components = list(aliases)
            if len(components) > 1 or alias_group:
                for component in components:
                    for alias in split_vocab_source_aliases(component):
                        character_component_sources.setdefault(alias, set()).add(source)

    needles = []
    for term, _line, category in vocabPairs:
        texts = []
        if isinstance(term, tuple):
            japanese_term, english_term = term
            category_primary = glossary_category(category)
            source_aliases = split_vocab_source_aliases(japanese_term)
            texts.extend([japanese_term, english_term, *source_aliases])
            if category_primary == "game characters":
                components = [
                    item for item in re.split(r"[\s\u3000]+", japanese_term.strip())
                    if len(item) >= 2 and item not in {"/", "／"}
                ]
                if len(source_aliases) > 1:
                    components = list(source_aliases)
                for component in components:
                    texts.append(component)
                    texts.extend(character_source_aliases.get(component, ()))
            # Removing an occurrence of the full term can join a decorated
            # alias only where the term itself is present, which is a needle.
            decorative_alias = decorative_glossary_alias(japanese_term, english_term)
            if decorative_alias is not None:
                texts.extend(decorative_alias)
        else:
            texts.append(term)
        found = set()
        for text in texts:
            text = str(text)
            if text.strip():
                found.add(text)
            found.update(variant for variant, _japanese in _vocab_term_variants(text))
        needles.append(tuple(found))
    return SimpleNamespace(
        literal_pair_sources=literal_pair_sources,
        character_authority=character_authority,
        character_component_sources=character_component_sources,
        character_source_aliases=character_source_aliases,
        needles=tuple(needles),
    )


def buildMatchedVocabText(vocabPairs, subbedText, history=None):
    """Build formatted vocabulary text for terms found in the current batch."""
    matchedCategories = {}
    vocabPairs = tuple(vocabPairs)
    index = _vocab_index(vocabPairs)
    literal_pair_sources = index.literal_pair_sources
    character_authority = index.character_authority
    character_component_sources = index.character_component_sources
    character_source_aliases = index.character_source_aliases

    # Only match against the current request text. History is deliberately not
    # searched so stale terms are not resent in unrelated batches.
    textToSearch = _text_for_vocab_search(subbedText)

    # Use word boundaries for Japanese if appropriate, or allow substring as before.
    for (term, line, category), needles in zip(vocabPairs, index.needles):
        if not any(needle in textToSearch for needle in needles):
            continue
        # Check if term is a tuple (Japanese, English) or a single term
        term_found = False
        exact_match = False
        matched_lines = []
        if isinstance(term, tuple):
            # Check both Japanese and English terms
            japanese_term, english_term = term
            category_primary = glossary_category(category)
            component_targets = character_component_sources.get(japanese_term)
            speaker_alias_match = _speaker_alias_in_text(
                japanese_term, textToSearch
            ) or any(
                _speaker_alias_in_text(alias, textToSearch)
                for alias in character_source_aliases.get(japanese_term, ())
            )
            if (
                category_primary in {"game characters", "speakers"}
                and component_targets
                and len(component_targets) == 1
                and japanese_term not in component_targets
                and speaker_alias_match
            ):
                # A short generated speaker entry must not compete with the
                # unique curated full-name character entry for a speaker tag.
                continue
            authoritative = character_authority.get(japanese_term)
            if authoritative is not None and authoritative[1] != line:
                continue
            japanese_match = _vocab_term_in_text(japanese_term, textToSearch)
            source_aliases = split_vocab_source_aliases(japanese_term)
            if (
                not japanese_match
                and category_primary in {"game characters", "speakers"}
                and len(source_aliases) > 1
            ):
                # Slash aliases are speaker/character coverage, not general Terms.
                japanese_match = any(
                    _vocab_term_in_text(alias, textToSearch) or alias in textToSearch
                    for alias in source_aliases
                )
            if not japanese_match and category_primary == "game characters":
                components = [
                    item for item in re.split(r"[\s\u3000]+", japanese_term.strip())
                    if len(item) >= 2 and item not in {"/", "／"}
                ]
                if len(source_aliases) > 1:
                    components = list(source_aliases)
                japanese_match = any(
                    character_component_sources.get(component) == {japanese_term}
                    and (
                        _speaker_alias_in_text(component, textToSearch)
                        or any(
                            _speaker_alias_in_text(alias, textToSearch)
                            for alias in character_source_aliases.get(component, ())
                        )
                    )
                    for component in components
                )
            # Character names often appear inside compound event/map labels,
            # e.g. ユウイベント. For character sections only, a substring is
            # intentional and should still attach the authoritative spelling.
            if (
                not japanese_match
                and category_primary in {"game characters", "speakers"}
                and (
                    japanese_term in textToSearch
                    or any(alias in textToSearch for alias in source_aliases)
                )
            ):
                japanese_match = True
            english_match = _vocab_term_in_text(english_term, textToSearch)
            exact_match = japanese_match or english_match
            if exact_match:
                term_found = True

            # A generated label such as ``▼ルドゥレンス (▼Ludurens)`` also
            # supplies ``ルドゥレンス (Ludurens)`` to ordinary prose.  Remove
            # exact decorated occurrences before testing the clean alias so a
            # marked-only payload retains the original row rather than being
            # mistaken for a bare occurrence.
            decorative_alias = decorative_glossary_alias(
                japanese_term, english_term
            )
            if decorative_alias is not None:
                source_alias, target_alias = decorative_alias
                alias_is_explicit = source_alias in literal_pair_sources
                alias_source_text = textToSearch.replace(japanese_term, "")
                alias_target_text = textToSearch.replace(english_term, "")
                alias_found = (
                    not alias_is_explicit
                    and (
                        _vocab_term_in_text(source_alias, alias_source_text)
                        or _vocab_term_in_text(target_alias, alias_target_text)
                    )
                )
                if alias_found:
                    matched_lines.append(_render_decorative_vocab_alias(
                        line, source_alias, target_alias
                    ))
                    term_found = True
        else:
            # Single term check
            if _vocab_term_in_text(term, textToSearch):
                exact_match = True
                term_found = True
        
        if term_found:
            if category not in matchedCategories:
                matchedCategories[category] = []
            if exact_match:
                matched_lines.insert(0, line)
            for matched_line in matched_lines:
                if matched_line not in matchedCategories[category]:
                    matchedCategories[category].append(matched_line)

    # Format matched vocabulary with categories
    if matchedCategories:
        formattedLines = [
            GLOSSARY_HEADING + " with the approved spelling and translation.\n"
        ]
        for category, lines in matchedCategories.items():
            if category:  # Only add category header if it exists
                formattedLines.append(category)
            formattedLines.extend(lines)
            formattedLines.append("")  # Add blank line between categories
        matchedVocabText = f"\n{chr(10).join(formattedLines).rstrip()}\n"
    else:
        matchedVocabText = ""
    
    return matchedVocabText


def createContextParts(config, subbedText, formatType, history=None, *, speaker_names=()):
    """Create separate glossary, SFX-reference, system, and user context.

    Returns ``(static_system, glossary_text, sfx_text, user)``. Both dynamic
    blocks stay outside Claude's cached static prefix, while remaining
    distinguishable for evaluation and review exports.

    Cached in static_system:
      - data/skills/system.md content (plus optional game Translation Frame / quirks / custom overlays)

    Dynamic:
      - only glossary terms found in the current batch text
      - character guidance for explicitly supplied current speakers
      - only SFX reference records found in the current batch text
    """
    vocabPairs = parseVocabWithCategories(getattr(config, "vocab", "") or "")
    match_text = subbedText
    if speaker_names:
        # Match speaker metadata without adding it to translatable text or SFX.
        # Prefer an exact curated source form before trying the shared nameplate
        # normalization/honorific/OCR lookup keys.
        character_sources = set()
        for term, _line, category in vocabPairs:
            if isinstance(term, tuple) and character_priority(category):
                character_sources.update(split_vocab_source_aliases(term[0]))
        tags = []
        for name in speaker_names:
            key = next((key for key in speaker_source_lookup_keys(name) if key in character_sources), name)
            tags.append(f"[{key}]:")
        # Speaker-position matching retains the existing unique-full-name and
        # curated-over-generated rules without matching opaque request IDs.
        match_text = json.dumps([_text_for_vocab_search(subbedText), *tags], ensure_ascii=False)
    matchedVocabText = buildMatchedVocabText(vocabPairs, match_text, history)
    # The SFX dictionary reads Japanese onomatopoeia.
    matchedSfxText = build_sfx_reference_text(
        subbedText,
        enabled=bool(getattr(config, "useSfxReference", True))
        and active_source() == JAPANESE,
    )

    static_system = render_prompt(config.prompt, active_source(), config.language)

    if formatType == "json":
        user = f"```json\n{subbedText}\n```"
    else:
        user = subbedText

    return static_system, matchedVocabText, matchedSfxText, user


def createContext(config, subbedText, formatType, history=None):
    """Backward-compatible combined dynamic-context wrapper."""
    static_system, glossary_text, sfx_text, user = createContextParts(
        config, subbedText, formatType, history
    )
    return static_system, glossary_text + sfx_text, user


def createTranslationSchema(numLines):
    """Create the stable historical ``LineN`` translation schema.

    Keeping the response shape aligned with the input avoids model-side
    rewrites between a keyed object and a positional array. Extraction and
    logging sort these keys numerically, so providers may serialize them in
    any object-key order without changing translation order.
    """
    count = max(1, int(numLines or 1))
    properties = {}
    required = []
    for i in range(1, count + 1):
        line_key = f"Line{i}"
        properties[line_key] = {"type": "string"}
        required.append(line_key)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def createLegacyTranslationSchema(numLines):
    """Backward-compatible name for the canonical ``LineN`` schema."""
    return createTranslationSchema(numLines)


@extensions.point
def _translation_completion_limit(
    user,
    ceiling=MAX_TRANSLATION_OUTPUT_TOKENS,
    floor=MIN_TRANSLATION_OUTPUT_TOKENS,
):
    """Size output while retaining safe minimum and maximum bounds."""
    payload_tokens = approximate_tokens(str(user or ""))
    ceiling = max(1, int(ceiling))
    floor = min(ceiling, max(1, int(floor)))
    return min(
        ceiling,
        max(floor, payload_tokens * 2),
    )


def _choice_failure_diagnostic(choice):
    """Summarize non-success response metadata without assuming SDK fields."""
    finish_reason = getattr(choice, "finish_reason", None)
    message = getattr(choice, "message", None)
    refusal = getattr(message, "refusal", None)
    details = []
    if finish_reason and str(finish_reason).casefold() != "stop":
        details.append(f"finish_reason={finish_reason}")
    if refusal:
        refusal_text = re.sub(r"\s+", " ", str(refusal)).strip()
        if len(refusal_text) > 500:
            refusal_text = refusal_text[:497] + "..."
        details.append(f"refusal={refusal_text}")
    return "; ".join(details)


def format_translation_response_for_log(raw_text) -> str:
    """Pretty-print a model/cache response with LineN keys in numeric order.

    Logs stay human-readable whether the provider returned a translations
    array or a LineN object (including lexically ordered keys).
    """
    if raw_text is None:
        return ""
    if not isinstance(raw_text, str):
        try:
            parsed = raw_text
        except Exception:
            return str(raw_text)
    else:
        try:
            parsed = json.loads(raw_text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return str(raw_text)

    if not isinstance(parsed, dict):
        try:
            return json.dumps(parsed, indent=4, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(parsed)

    if isinstance(parsed.get("translations"), list):
        ordered = {
            f"Line{i + 1}": value
            for i, value in enumerate(parsed["translations"])
        }
        return json.dumps(ordered, indent=4, ensure_ascii=False)

    numeric_keys = []
    for key in parsed.keys():
        match = re.fullmatch(r"Line(\d+)", str(key))
        if match:
            numeric_keys.append(int(match.group(1)))
    if numeric_keys:
        ordered = {
            f"Line{n}": parsed.get(f"Line{n}", "")
            for n in sorted(numeric_keys)
        }
        return json.dumps(ordered, indent=4, ensure_ascii=False)

    try:
        return json.dumps(parsed, indent=4, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(parsed)


def _anthropic_content_text(content) -> str:
    """Join text from Anthropic message content blocks.

    Newer Claude models often return a ThinkingBlock (no ``.text``) before the
    TextBlock. Only blocks that expose ``.text`` contribute to the result.
    """
    if not content:
        return ""
    return "".join(getattr(b, "text", "") or "" for b in content)


class _AnthropicCompat:
    """OpenAI-shaped wrapper around an Anthropic response (text + usage)."""
    class _Usage:
        def __init__(self, prompt, completion, cr, cw, cw_1h=None):
            self.prompt_tokens               = prompt
            self.completion_tokens           = completion
            self.cache_read_input_tokens     = cr
            self.cache_creation_input_tokens = cw
            # How many writes used the one-hour cache; None when unrecorded.
            self.cache_creation_1h_input_tokens = cw_1h
        @property
        def model_extra(self):
            return {
                "cache_read_input_tokens":     self.cache_read_input_tokens,
                "cache_creation_input_tokens": self.cache_creation_input_tokens,
            }
    class _Choice:
        class _Msg:
            def __init__(self, c): self.content = c
        def __init__(self, c):
            self.message = _AnthropicCompat._Choice._Msg(c)
    def __init__(self, text, prompt, output, cr, cw, cw_1h=None):
        self.choices = [_AnthropicCompat._Choice(text)]
        self.usage   = _AnthropicCompat._Usage(prompt, output, cr, cw, cw_1h)


def _context_heading(kind):
    if kind == CONTEXT_INSTRUCTIONS:
        return INSTRUCTIONS_HEADING
    return source_context_note()


def _context_block(history, kind):
    items = _context_items(history)
    if not items:
        return ""
    return _context_heading(kind) + "\n```\n" + "\n".join(items) + "\n```"


def _delivered_context_block(delivered_context):
    """Label the translation already delivered for the preceding source lines."""
    items = _context_items(delivered_context)
    if not items:
        return ""
    return delivered_block(items)


def _request_context_blocks(history, context_kind, request_instructions=None,
                            delivered_context=None):
    """Build separate instruction, source and delivered-English blocks."""
    source_items, instruction_items = _request_context_parts(
        history, context_kind, request_instructions
    )
    blocks = []
    if instruction_items:
        blocks.append(_context_block(instruction_items, CONTEXT_INSTRUCTIONS))
    if source_items:
        blocks.append(_context_block(source_items, CONTEXT_SOURCE))
        delivered = _delivered_context_block(delivered_context)
        if delivered:
            blocks.append(delivered)
    return blocks


def _provider_system_blocks(system, vocab_text=""):
    """Return the provider-neutral ordered system-prompt content blocks.

    The first block is the stable translation method shared by every request.
    Dynamic glossary and SFX guidance follows it as a second system block so
    both Claude and OpenAI give that guidance the same role and ordering while
    still allowing a cache breakpoint at the end of the static prefix.
    """
    blocks = [{"type": "text", "text": f"```\n{system}\n```"}]
    dynamic_system = str(vocab_text or "").strip()
    if dynamic_system:
        blocks.append({"type": "text", "text": dynamic_system})
    return blocks


def _provider_user_messages(user, history, context_kind,
                            request_instructions=None, delivered_context=None):
    """Return the identical conversational suffix used by every provider."""
    messages = [
        {"role": "user", "content": block}
        for block in _request_context_blocks(
            history, context_kind, request_instructions, delivered_context
        )
    ]
    messages.append({"role": "user", "content": f"```\n{user}\n```"})
    return messages


def _require_request_text(system, user):
    """Refuse a request whose system prompt or user text is empty. Both
    builders run it, so a live request and a Batch row are checked alike."""
    for role, text in (("system", system), ("user", user)):
        if not text or not str(text).strip():
            raise ValueError(f"The request's {role} text is empty")


@extensions.point
def buildClaudeRequest(system, user, history, formatType, model, numLines=None,
                       vocab_text="", context_kind=CONTEXT_SOURCE,
                       request_instructions=None, cache_ttl="5m",
                       delivered_context=None):
    """Build the native Anthropic request kwargs.

    Shared by live calls (translateText) and batch collection (translateAI) so
    both use the same logical prompt. When ``cache_ttl`` is not ``None``, only
    the first, static system block is cached. Dynamic system guidance and user
    messages follow the explicit breakpoint and cannot bust that prefix.
    The cache lasts five minutes, not an hour: a Batch starts most requests
    together, so many write the cache instead of reading it (about one in ten
    read it in real Claude Batches), and a five-minute write costs 1.25 times
    input where a one-hour write costs twice.
    """
    _require_request_text(system, user)
    ant_system = _provider_system_blocks(system, vocab_text)
    if not DISABLE_CACHE and cache_ttl is not None:
        ttl = "1h" if str(cache_ttl).lower() == "1h" else "5m"
        ant_system[0]["cache_control"] = {"type": "ephemeral", "ttl": ttl}

    native_msgs = _provider_user_messages(
        user, history, context_kind, request_instructions, delivered_context
    )

    ant_kwargs = dict(
        model=model,
        max_tokens=_translation_completion_limit(user),
        system=ant_system,
        messages=native_msgs,
    )
    if formatType == "json" and numLines is not None:
        ant_kwargs["output_config"] = {
            "format": {
                "type": "json_schema",
                "schema": createLegacyTranslationSchema(numLines),
            }
        }
    elif not _NO_SAMPLING_RE.search(model or ""):
        # Plain completions still allow explicit sampling params (except on
        # Opus 4.7+ which rejects them with a 400).
        ant_kwargs["temperature"] = 0
    # Do not pass temperature with output_config: newer Claude (e.g. Opus 4.7)
    # returns errors such as "temperature is not supported" for structured outputs.
    return ant_kwargs


@extensions.point
def buildOpenAIRequest(system, user, history, penalty, formatType, model,
                       numLines=None, vocab_text="", api_provider=None,
                       context_kind=CONTEXT_SOURCE,
                       request_instructions=None, use_cache_routing=False,
                       api_url=None, delivered_context=None):
    """Build OpenAI-compatible kwargs shared by live and batch requests."""
    _require_request_text(system, user)

    provider = (api_provider or os.getenv("API_PROVIDER", "openai")).lower()
    from dazedtl.settings.providers import completion_field as uses_completion_field
    from dazedtl.settings.providers import (
        deepseek_model,
        opencode_route,
        own_api,
        response_format,
    )

    endpoint = os.getenv("api", "") if api_url is None else str(api_url or "")
    model_l = str(model or "").lower()
    gpt6_family = re.search(r"(?:^|/)gpt-6-(astra|sol|luna)(?:-|$)", model_l)
    is_deepseek = deepseek_model(model)
    is_mistral = provider == "mistral" or isMistralAPI()
    system_blocks = _provider_system_blocks(system, vocab_text)
    supports_explicit_cache = (
        provider == "openai" and "gpt-5.6" in model_l
    )
    if supports_explicit_cache:
        # Match Claude's explicit static-prefix boundary. Dynamic glossary/SFX
        # content remains system guidance but does not enter the cache key.
        system_blocks[0]["prompt_cache_breakpoint"] = {"mode": "explicit"}
        system_content = system_blocks
    else:
        # Keep broad OpenAI-compatible endpoint support: several providers only
        # accept string system content even though the logical blocks are shared.
        system_content = "\n\n".join(block["text"] for block in system_blocks)

    messages = [{"role": "system", "content": system_content}]
    messages.extend(_provider_user_messages(
        user, history, context_kind, request_instructions, delivered_context
    ))

    params = {"model": model, "messages": messages}
    if supports_explicit_cache:
        # The API supports prompt_cache_options before some OpenAI SDK releases
        # expose it as a typed keyword. extra_body is the SDK's forward-compatible
        # path; the batch adapter materializes it as a normal top-level API field.
        cache_fields = {"prompt_cache_options": {"mode": "explicit"}}
        if use_cache_routing:
            cache_identity = "\0".join((
                model_l,
                str(numLines or ""),
                system_blocks[0]["text"],
            ))
            cache_fields["prompt_cache_key"] = (
                "dazedtl-" + hashlib.sha256(
                    cache_identity.encode("utf-8")
                ).hexdigest()[:32]
            )
        params["extra_body"] = cache_fields
    # Batch requests name Kimi's Batch provider instead of the OpenAI protocol.
    completion_field = uses_completion_field(provider, endpoint)
    # DeepSeek's own API allows far longer replies than other DeepSeek hosts,
    # and its models think by default within max_tokens.
    # https://api-docs.deepseek.com/api/create-chat-completion
    # OpenCode's routes list an output limit far above the ceiling for every
    # model they serve, DeepSeek's included (settings/opencode catalog).
    full_ceiling = own_api("deepseek", endpoint) or opencode_route(endpoint) is not None
    if is_deepseek and not full_ceiling:
        completion_ceiling = COMPAT_TRANSLATION_OUTPUT_TOKENS
    elif completion_field or provider == "gemini" or full_ceiling:
        completion_ceiling = MAX_TRANSLATION_OUTPUT_TOKENS
    elif is_mistral:
        completion_ceiling = MISTRAL_TRANSLATION_OUTPUT_TOKENS
    else:
        completion_ceiling = COMPAT_TRANSLATION_OUTPUT_TOKENS
    completion_limit = _translation_completion_limit(
        user,
        completion_ceiling,
    )
    if completion_field:
        params["max_completion_tokens"] = completion_limit
    else:
        params["max_tokens"] = completion_limit

    if formatType == "json" and numLines is not None:
        params["response_format"] = response_format(
            provider,
            endpoint,
            model,
            createTranslationSchema(numLines),
            "translation_response",
        )
    if provider == "gemini":
        params["temperature"] = 0
        thinking_budget_str = os.getenv("GEMINI_THINKING_BUDGET")
        if thinking_budget_str:
            try:
                params["extra_body"] = {
                    "extra_body": {
                        "google": {
                            "thinking_config": {
                                "thinking_budget": int(thinking_budget_str)
                            }
                        }
                    }
                }
            except (ValueError, TypeError):
                pass
    elif is_mistral:
        params["temperature"] = 0
    elif gpt6_family:
        # Astra requires reasoning; Sol and Luna also support none. Omit
        # sampling/penalty overrides instead of taking the legacy chat path.
        # https://developers.openai.com/api/docs/guides/latest-model
        params["reasoning_effort"] = "low" if gpt6_family.group(1) == "astra" else "none"
    elif "gpt-5" in model_l:
        params["reasoning_effort"] = "none" if "gpt-5.6" in model_l else "minimal"
    else:
        params["temperature"] = 0
        params["frequency_penalty"] = penalty
    return params


def _check_message_content(messages):
    """Refuse a request with a message of no content before it is sent. The
    builders never make one; an extension that replaces them might. The error
    names the message, not its text, which logs and run evidence keep."""
    for i, message in enumerate(messages):
        if not message.get("content") or not str(message.get("content")).strip():
            raise ValueError(
                f"Message {i} ({message.get('role', 'no role')}) of the request is empty"
            )


@extensions.point
def sendChatCompletion(params):
    """Send an OpenAI-compatible chat request through the module client. A
    host may layer a request format of its own over it, such as one that
    sends a request's lines one call at a time."""
    return openai.chat.completions.create(**params)


@extensions.point
def translateText(system, user, history, penalty, formatType, model, numLines=None,
                  vocab_text="", context_kind=CONTEXT_SOURCE,
                  request_instructions=None, delivered_context=None):
    """Send translation request to the selected API.

    system:     Static system prompt (data/skills/system.md). Cached by Claude.
    vocab_text: Per-batch vocabulary (dynamic, never cached to avoid cache busting).
    delivered_context: English already delivered for the source context lines.
    """
    # The builders check this too; an extension may replace them.
    _require_request_text(system, user)

    _is_claude = isClaudeNative(model)
    _is_mistral = not _is_claude and isMistralAPI()

    # --- API Call Logic ---
    # Re-apply env vars here so that GUI config changes (which update os.environ
    # but cannot re-run module-level code) are always reflected at call time.
    _live_api = os.getenv("api", "").strip()
    _live_key = os.getenv("key", "").strip()
    _live_provider = os.getenv("API_PROVIDER", "openai").lower()
    if _live_provider in ("gemini", "mistral") and not _live_api:
        openai.base_url = _normalize_openai_base_url(OWN_APIS[_live_provider])
    elif _live_api:
        openai.base_url = _normalize_openai_base_url(_live_api)
    openai.default_headers = gateway_headers(_live_api, GATEWAY_SESSION)
    _live_key_optional = os.getenv("API_KEY_OPTIONAL", "").strip().lower() in ("1", "true", "yes")
    openai.api_key = _live_key or ("not-needed" if _live_key_optional else "")

    api_provider = _live_provider

    # One canonical OpenAI-compatible builder feeds both live requests and
    # JSONL batch rows. Keep responseFormat in sync for the existing live
    # compatibility fallback below.
    if not _is_claude:
        params = buildOpenAIRequest(
            system, user, history, penalty, formatType, model, numLines,
            vocab_text=vocab_text, api_provider=api_provider,
            context_kind=context_kind,
            request_instructions=request_instructions,
            use_cache_routing=True,
            delivered_context=delivered_context,
        )
        responseFormat = params.get("response_format", {"type": "text"})
        _check_message_content(params.get("messages", ()))

    # Use native Anthropic SDK — the OpenAI compat endpoint strips cache_control
    # and never returns cache_read/creation_input_tokens.
    if _is_claude:
        # Built by the shared builder so live and batch requests share one
        # layout and the same prompt cache; only live adds delivered English.
        ant_kwargs = buildClaudeRequest(
            system, user, history, formatType, model, numLines,
            vocab_text=vocab_text, context_kind=context_kind,
            request_instructions=request_instructions,
            delivered_context=delivered_context,
        )
        _check_message_content(ant_kwargs.get("messages", ()))

        from util.batch_providers import anthropic_client, create_anthropic_message

        # The run's address, where its Batches, model list and token counts
        # go too.
        ant_client = anthropic_client(
            openai.api_key,
            _live_api,
            session=GATEWAY_SESSION,
            max_retries=sdk_retries(anthropic),
        )
        try:
            ant_resp = create_anthropic_message(ant_client, ant_kwargs)
        except Exception as e:
            raise Exception(f"Anthropic API error: {e}")

        _ant_text = _anthropic_content_text(ant_resp.content)
        _u = ant_resp.usage
        _cr  = getattr(_u, "cache_read_input_tokens",     0) or 0
        _cw  = getattr(_u, "cache_creation_input_tokens", 0) or 0
        _inp = getattr(_u, "input_tokens",  0) or 0
        _out = getattr(_u, "output_tokens", 0) or 0

        # input_tokens (native SDK) = non-cached portion; add cache fields for true total.
        _total_prompt = _inp + _cr + _cw

        compat_response = _AnthropicCompat(_ant_text, _total_prompt, _out, _cr, _cw)
        _log_live_response("anthropic", ant_kwargs, compat_response)
        return compat_response

    # The routes below send through the SDK's module client.
    openai.max_retries = sdk_retries(openai)

    # Mistral (la Plateforme): same OpenAI-compatible request, but routed
    # through the adaptive rate limiter so the per-minute request/token
    # budgets are paced off the live response headers instead of tripping 429s.
    if _is_mistral:
        response = callMistral(params)
        if not response or not hasattr(response, 'choices') or not response.choices:
            raise Exception("API returned invalid or empty response - retrying...")
        _log_live_response("mistral", params, response)
        return response

    # Call API (reaches here only for non-Claude providers)
    try:
        response = sendChatCompletion(params)
    except openai.APIStatusError as e:
        # Strict structured runs keep the provider error for the evidence and
        # retry guards instead of retrying with a weaker output format.
        if STRICT_STRUCTURED_OUTPUTS and formatType == "json" and numLines is not None:
            raise
        # Handle HTTP status errors (404, 500, etc.)
        if e.status_code == 404:
            # OpenAI and Anthropic answer an unknown model with a 404 too.
            raise Exception(f"API endpoint or model not found (404) - check the model ({model}) and your API_PROVIDER and base URL settings. Error: {e}")
        elif e.status_code >= 500:
            raise Exception(f"API server error ({e.status_code}) - retrying... Error: {e}")
        elif (
            e.status_code in (400, 422)
            and formatType == "json"
            and "json_schema" in str(responseFormat)
            and falls_back_to_json_mode(e, before_run_stops=e.status_code == 400)
        ):
            # Provider doesn't support json_schema (e.g. Claude) — fall back to json_object
            responseFormat = {"type": "json_object"}
            params["response_format"] = responseFormat
            try:
                response = openai.chat.completions.create(**params)
            except openai.APIStatusError as fallback_error:
                if requires_json_schema(fallback_error):
                    raise Exception(f"API requires json_schema response format but rejected the schema. Original error: {e}")
                raise Exception(f"API call failed: {e}. Fallback also failed: {fallback_error}")
            except Exception as fallback_error:
                raise Exception(f"API call failed: {e}. Fallback also failed: {fallback_error}")
        elif (
            e.status_code == 400
            and "json_schema" not in str(responseFormat)
            and requires_json_schema(e)
        ):
            # response_format.type was rejected (e.g. sent "text" or "json_object" to a model
            # that only accepts json_schema). Remove response_format and retry with no constraint.
            params.pop("response_format", None)
            try:
                response = openai.chat.completions.create(**params)
            except Exception as fallback_error:
                raise Exception(f"API call failed: {e}. Fallback also failed: {fallback_error}")
        else:
            raise Exception(f"API status error ({e.status_code}): {e}")
    except (openai.APIConnectionError, openai.RateLimitError) as e:
        # These should always be retried
        raise Exception(f"API connection/rate limit error - retrying... Error: {e}")
    except Exception as e:
        if STRICT_STRUCTURED_OUTPUTS and formatType == "json" and numLines is not None:
            raise
        # Check if it's a 404 error or other HTTP error that should be retried
        error_str = str(e).lower()
        if "404" in error_str or "not found" in error_str:
            raise Exception(f"API returned 404 Not Found - check your API configuration. Original error: {e}")
        
        # If structured output fails, fallback to json_object
        if formatType == "json" and "json_schema" in str(responseFormat) and \
                falls_back_to_json_mode(e):
            responseFormat = {"type": "json_object"}
            params["response_format"] = responseFormat
            try:
                response = openai.chat.completions.create(**params)
            except Exception as fallback_error:
                # If fallback also fails, raise the original error for retry
                raise Exception(f"API call failed: {e}. Fallback also failed: {fallback_error}")
        else:
            raise e
    
    # Validate response before returning
    if not response or not hasattr(response, 'choices') or not response.choices:
        raise Exception("API returned invalid or empty response - retrying...")

    _log_live_response(api_provider, params, response)
    return response


def extractTranslation(translatedTextList, isList, pbar=None, language=None):
    """Extract translation from JSON response, its text written for the
    target *language* (util/target_text; None reads as English).

    This function is resilient to a few common model mistakes:
    - Wraps output in code fences or outer quotes
    - Uses smart quotes instead of straight quotes
    - Inserts an extra leading quote in values (e.g. :""Word" -> :"Word")
    - Trailing commas before } or ]

    If strict JSON parsing fails, falls back to a regex-based extractor that
    captures LineN values in numeric order.
    """
    s = str(translatedTextList or "").strip()

    # Fast exit
    if not s:
        return None

    # Remove code fences if present
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*```$", "", s)

    # Trim wrapping quotes around the whole JSON blob (common in logs)
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {'"', "'"}:
        # Only strip if it still looks like JSON inside
        if s[1:2] == "{" and s[-2:-1] == "}":
            s = s[1:-1]

    # A Latin-script target's typographic quotes as ASCII (util/target_text).
    s = reply_quotes(s, language)

    # Remove trailing commas before object/array closures
    s = re.sub(r",(\s*[}\]])", r"\1", s)

    # Repair common doubled leading quote in values: :""Word" -> :"Word"
    # Ensure we don't alter legitimate empty strings (:"")
    s = re.sub(r":\s*\"\"(?=[^\",}\]\s])", r':"', s)

    # Attempt strict parse first
    try:
        lineDict = json.loads(s)

        # Handle array-based schema: {"translations": ["...", ...]}
        if isinstance(lineDict, dict) and "translations" in lineDict and isinstance(lineDict["translations"], list):
            stringList = [
                normalize_dialogue_typography(str(v), language)
                for v in lineDict["translations"]
            ]
            return stringList if isList else (stringList[0] if stringList else None)

        # Build list in numeric order if keys are LineN
        numeric_keys = []
        for k in lineDict.keys():
            m = re.fullmatch(r"Line(\d+)", str(k))
            if m:
                numeric_keys.append(int(m.group(1)))

        if numeric_keys:
            stringList = [lineDict.get(f"Line{n}", "") for n in sorted(numeric_keys)]
        else:
            # Fallback to values order if no LineN keys found
            stringList = list(lineDict.values())

        # Escaped Unicode only becomes punctuation after JSON decoding.
        stringList = [
            normalize_dialogue_typography(value, language) for value in stringList
        ]
        return stringList if isList else (stringList[0] if stringList else None)

    except Exception as e:
        # Fallback: regex-based extraction tolerant to one or two opening quotes
        # Captures escaped quotes within values too
        try:
            pairs = re.findall(r'"Line(\d+)"\s*:\s*"{1,2}((?:\\.|[^"\\])*)"', s)
            if not pairs:
                raise ValueError("No LineN pairs found")

            # Sort numerically and unescape JSON string content
            items = []
            for n_str, v in sorted(((int(n), v) for n, v in pairs), key=lambda x: x[0]):
                try:
                    # Decode JSON escapes reliably by round-tripping as a JSON string
                    decoded = json.loads(f'"{v}"')
                except Exception:
                    decoded = v
                items.append(normalize_dialogue_typography(decoded, language))

            return items if isList else (items[0] if items else None)
        except Exception as e2:
            if pbar:
                pbar.write(f"extractTranslation Error: {e2} after JSON error {e} on String {translatedTextList}")
            return None


_FILE_COST_COUNTERS = (
    "file_batch_read",
    "file_batch_write",
    # The part of file_batch_write that used the one-hour cache.
    "file_batch_write_1h",
    "file_batch_regular",
    "file_batch_output",
    # Live usage, already priced response by response (_record_live_cost).
    "file_live_cost",
)


def _time_priced_route(model):
    """The configured route of *model* when its Live price depends on when
    each response arrived (provider_costs time_priced_route), or None."""
    return time_priced_route(os.getenv("api", ""), model)


def _live_usage(usage, route):
    """A Live response's billed counts as provider_costs.usage_cost reads
    them: an OpenAI-shaped response's as batch_providers.openai_usage reads
    them for both methods on ``route``, or an Anthropic one's cache reads
    and writes."""
    if callable(getattr(usage, "model_dump", None)):
        body = usage.model_dump()
    else:
        body = {
            key: getattr(usage, key, None)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
    counts = openai_usage(body, route)
    extra = getattr(usage, "model_extra", None) or {}
    for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        value = getattr(usage, key, None) or extra.get(key)
        if value:
            counts[key] = int(value)
    return uncached_usage(counts)


def _record_live_cost(usage, model):
    """Price one Live response by the rule both methods' recorded spend
    follows (provider_costs.usage_cost): its cache reads and writes at the
    route's cache prices, Live cache writes lasting five minutes, all at the
    price of the time it arrived. Add it to the file's and the run's cost,
    which calculateCost then reports in place of pricing the token totals,
    and record it as a billed item (record_paid). A refused request and the
    clarification sent for it arrive as one response, priced together."""
    pricing = getPricingConfig(model)
    route = live_price_route(model)
    billed = {**_live_usage(usage, route), "cache_creation_1h_input_tokens": 0}
    cost = usage_cost(
        billed,
        route,
        model,
        pricing["inputAPICost"] / 1_000_000,
        pricing["outputAPICost"] / 1_000_000,
        time_price_factor(
            _time_priced_route(model), getattr(_thread_local, "received_at", None)
        ),
        LIVE_CACHE_READ_MULTIPLE,
    )
    _thread_local.file_live_cost = getattr(_thread_local, "file_live_cost", 0) + cost
    _add_priced_cost(cost)
    _thread_local.file_cost_ready = True
    record_paid(
        {
            "input": int(getattr(usage, "prompt_tokens", 0) or 0),
            "output": int(getattr(usage, "completion_tokens", 0) or 0),
            "cost": cost,
            "usage": billed,
        }
    )


# The per-file counters fetched Batch results add to, by the usage keys
# provider_costs.usage_cost reads.
_BATCH_USAGE_COUNTERS = {
    "file_batch_read": "cache_read_input_tokens",
    "file_batch_write": "cache_creation_input_tokens",
    "file_batch_write_1h": "cache_creation_1h_input_tokens",
    "file_batch_regular": "input_tokens",
    "file_batch_output": "output_tokens",
}


def _batch_usage():
    """The current file's fetched Batch results' usage."""
    return {
        key: getattr(_thread_local, name, 0)
        for name, key in _BATCH_USAGE_COUNTERS.items()
    }


@extensions.point
def batch_usage_cost(usage, model, provider):
    """What fetched Batch results with ``usage`` cost on ``provider``'s Batch:
    the model's Live rates with the route's cache prices
    (provider_costs.usage_cost), then the Batch discount. Guided's file
    lines, its TOTAL and the Batch history all price results by it; a frozen
    OpenRouter policy layers its own rates on it
    (compatibility/openrouter_pricing)."""
    pricing = getPricingConfig(model)
    return usage_cost(
        usage,
        provider,
        model,
        pricing["inputAPICost"] / 1_000_000,
        pricing["outputAPICost"] / 1_000_000,
        batch_price_factor(provider),
    )


def _batch_results_cost(usage, model):
    """What fetched Batch results with ``usage`` cost on the run's Batch,
    for a file line and the run's TOTAL alike."""
    return batch_usage_cost(usage, model, appliedBatchProvider(model) or "anthropic")


def batch_result_paid(result, model):
    """A fetched Batch *result* as the billed item it is: its ``input`` and
    ``output`` tokens, its billed ``usage`` by the keys
    provider_costs.usage_cost reads, and its ``cost`` on the run's Batch.
    Consume counts it as it reads it (_count_batch_result), and the run's
    evidence ledger keeps it at its first read in the run
    (compatibility/batch_validation)."""

    def count(key):
        value = result.get(key)
        return int(value) if value else 0

    reads = count("cache_read_input_tokens")
    writes = count("cache_creation_input_tokens")
    one_hour = result.get("cache_creation_1h_input_tokens")
    usage = {
        "cache_read_input_tokens": reads,
        "cache_creation_input_tokens": writes,
        # A result saved before Anthropic's TTL split was recorded used the
        # one-hour cache, as every Batch then did.
        "cache_creation_1h_input_tokens": writes if one_hour is None else int(one_hour),
        "input_tokens": max(0, count("prompt_tokens") - reads - writes),
        "output_tokens": count("completion_tokens"),
    }
    return {
        "input": usage["input_tokens"] + reads + writes,
        "output": usage["output_tokens"],
        "cost": _batch_results_cost(usage, model),
        "usage": usage,
    }


def _count_batch_result(result, model):
    """Count one fetched Batch *result* as consume reads it: add its billed
    usage to the file's counters, which the file's line prices once the file
    is done (calculateCost), and its price to the run's TOTAL."""
    paid = batch_result_paid(result, model)
    for name, key in _BATCH_USAGE_COUNTERS.items():
        setattr(
            _thread_local, name, getattr(_thread_local, name, 0) + paid["usage"][key]
        )
    _add_priced_cost(paid["cost"])


_BATCH_COLLECT_FILE_COUNTERS = (
    "source_items",
    "queued_items",
    "queued_requests",
    "cached_items",
    "cached_requests",
    # Lines saved translations answered before they reached translateAI,
    # counted by the host's run records.
    "reused_items",
)


def reset_batch_collect_file_stats():
    """Reset the lightweight collect summary for the current worker thread."""
    for name in _BATCH_COLLECT_FILE_COUNTERS:
        setattr(_thread_local, f"batch_collect_{name}", 0)


def batch_collect_file_stats():
    """Return request-preparation counts for the current file's collect pass."""
    return {
        name: int(getattr(_thread_local, f"batch_collect_{name}", 0) or 0)
        for name in _BATCH_COLLECT_FILE_COUNTERS
    }


def _record_batch_collect_stats(**increments):
    for name, amount in increments.items():
        if name not in _BATCH_COLLECT_FILE_COUNTERS:
            continue
        attr = f"batch_collect_{name}"
        setattr(
            _thread_local,
            attr,
            int(getattr(_thread_local, attr, 0) or 0) + int(amount or 0),
        )


def begin_file_cost_tracking(model=None):
    """Start an isolated per-file accurate-cost window.

    Persistent RPG Maker batch workers reuse one process for many files, so the
    cross-file accurate total cannot identify the cost of the current file.
    Reset the per-file counters explicitly, including for files that are fully
    satisfied by the translation cache and therefore record zero new usage.
    """
    for name in _FILE_COST_COUNTERS:
        setattr(_thread_local, name, 0)
    reset_batch_collect_file_stats()
    # Another Live route opens it with its first priced response
    # (_record_live_cost), so its estimates keep pricing token totals.
    _thread_local.file_cost_window_active = bool(
        isClaudeModel(model) or get_batch_phase() == "consume"
    )
    _thread_local.file_cost_ready = bool(
        isClaudeModel(model) or get_batch_phase() == "consume"
    )


def priced_cost():
    """What every response priced in this process so far cost, the run's
    TOTAL calculateCost reports."""
    with _global_accurate_cost_lock:
        return _global_accurate_cost


def reset_accurate_cost():
    """Start the cross-file accurate total afresh, as a new worker process
    would, so a worker reused for several files reports each file's total."""
    global _global_accurate_cost
    with _global_accurate_cost_lock:
        _global_accurate_cost = 0.0


def calculateCost(inputTokens, outputTokens, model):
    """
    Calculate the cost of translation based on token usage and model pricing.

    A Live run adds up its responses, each priced as it arrived by the rule
    both methods' recorded spend follows (_record_live_cost), and a Batch's
    consume adds up its fetched results' cache-aware usage at the Batch
    discount.

    Call pattern:
      Per-file call: an explicit file window or the ready flag translateAI
                     sets reads thread-local accumulators spanning every
                     translateAI call for the file, then resets and closes
                     the window.
      TOTAL call:    the file window and ready flag are both closed, so return
                     the cross-thread _global_accurate_cost running sum.

    An estimate prices nothing as it goes, so it prices the token totals, as
    does a call counting no tokens: a file nothing was sent for.
    """
    if (
        getattr(_thread_local, 'file_cost_window_active', False)
        or getattr(_thread_local, 'file_cost_ready', False)
    ):
        # Per-file call: compute from accumulators (may be 0 for disk-cached files),
        # reset everything, return the file cost.
        cost = _batch_results_cost(_batch_usage(), model) + getattr(
            _thread_local, 'file_live_cost', 0
        )
        for name in _FILE_COST_COUNTERS:
            setattr(_thread_local, name, 0)
        _thread_local.file_cost_window_active = False
        _thread_local.file_cost_ready  = False
        return cost
    # TOTAL call: every priced response accumulates here.
    accurate = priced_cost()
    if accurate > 0 and (inputTokens or outputTokens):
        return accurate

    # An estimate, or no priced response: naive calculation.
    # For Claude models, use the accumulated static_system token count (the portion
    # that is cache-written at the live 5-minute TTL rate = 1.25x input rate).
    # Remaining tokens are billed at the regular input rate.
    pricing = getPricingConfig(model)
    if isClaudeModel(model):
        static_tok  = getattr(_thread_local, 'estimate_static_tokens', 0)
        regular_tok = getattr(_thread_local, 'estimate_regular_tokens', 0)
        batch_count = max(1, getattr(_thread_local, 'estimate_batch_count', 1))
        _thread_local.estimate_static_tokens  = 0
        _thread_local.estimate_regular_tokens = 0
        _thread_local.estimate_batch_count    = 0
        # If cache is disabled, every batch is a write (2x) — no reads ever.
        # Otherwise: each distinct batch size (= distinct output_config schema) gets exactly
        # one cache write on first use; all subsequent batches of that size are reads (0.10x).
        # Load from disk first so GUI subprocesses (one per file) share warm-cache state.
        global _estimate_written_sizes
        if DISABLE_CACHE:
            write_batches = batch_count
            read_batches  = 0
        else:
            # File estimates can run concurrently. Claim newly seen output
            # schemas under one cross-process lock so exactly one worker counts
            # each prompt-cache write while every other worker counts a read.
            with _estimate_state_lock():
                _load_estimate_written_sizes()
                seen_sizes = getattr(_thread_local, 'estimate_seen_sizes', set())
                new_sizes = seen_sizes - _estimate_written_sizes
                write_batches = len(new_sizes)
                read_batches = batch_count - write_batches
                _estimate_written_sizes.update(new_sizes)
                _save_estimate_written_sizes()
            _thread_local.estimate_seen_sizes = set()
        write_cost = (
            write_batches * static_tok / 1_000_000
        ) * pricing["inputAPICost"] * cache_write_multiplier(
            "anthropic", model, "5m"
        )
        read_cost    = (
            read_batches * static_tok / 1_000_000
        ) * pricing["inputAPICost"] * cache_read_multiplier("anthropic", model)
        regular_cost = (regular_tok / 1_000_000) * pricing["inputAPICost"]
        inputCost    = write_cost + read_cost + regular_cost
    else:
        inputCost = (inputTokens / 1_000_000) * pricing["inputAPICost"]
    outputCost = (outputTokens / 1_000_000) * pricing["outputAPICost"]
    return inputCost + outputCost


@extensions.point
def requestTokens(system, vocab_text, user, history, instructions):
    """The ``[input, output]`` tokens an estimate counts for one request: its
    system prompt and matched glossary, its text, and its instructions and
    preceding source. A host may count a request format of its own."""
    return countTokens(
        system + vocab_text, user, instructions + _context_items(history)
    )


def countTokens(system, user, history):
    """Count tokens for cost estimation"""
    inputTotalTokens = 0
    outputTotalTokens = 0

    # Input
    if isinstance(history, list):
        for line in history:
            inputTotalTokens += approximate_tokens(line)
    else:
        inputTotalTokens += approximate_tokens(history)
    inputTotalTokens += approximate_tokens(system)
    inputTotalTokens += approximate_tokens(user)

    # Output
    outputTotalTokens += output_allowance(approximate_tokens(user))

    return [inputTotalTokens, outputTotalTokens]


def last_translation_had_mismatch() -> bool:
    """Return whether the latest translateAI call on this thread fell back."""
    return bool(getattr(_thread_local, "last_translation_had_mismatch", False))


def report_mismatch(filename):
    """Tells the run that a chunk of *filename* kept its source text after a
    mismatch: a MISMATCH_EVENT line on standard output, which the run counts
    as the file's mismatches (util/translation_task). Standard output is read
    as it is written, unlike the mismatch log."""
    try:
        print(f"MISMATCH_EVENT:{filename}", flush=True)
    except Exception:
        pass


def found_mismatch(mismatches, filename):
    """A mismatch an engine module found itself, as a reply with the wrong
    number of lines whose lines keep their source text: *filename* joins the
    module's *mismatches* and the run counts it, as translateAI's own."""
    if filename not in mismatches:
        mismatches.append(filename)
    report_mismatch(filename)


def reply_to_write(translated, lines, mismatches, lock, *filenames):
    """What an engine module writes of the reply translateAI returned for
    *lines*, sent as one list: None when the reply does not have one
    translation per line sent, else its translations with None for each that
    came back as it was sent. A None keeps its source text exactly.

    A reply of the wrong length is never written, since its lines may not be
    in their places: the files of its lines, *filenames*, join the module's
    *mismatches* and the run counts it once (found_mismatch), under the
    module's *lock*. A line that comes back as it was sent is text left
    untranslated: translateAI returns a chunk that failed validation, and a
    line of a reply it otherwise kept, as they were sent, and has counted
    them itself; a Batch collect pass and an estimate leave every line so.
    Written, such a line would replace its source with the form it was sent
    in, often with its line breaks turned into spaces."""
    if len(translated) != len(lines):
        with lock:
            found_mismatch(mismatches, filenames[0])
            for filename in filenames[1:]:
                if filename not in mismatches:
                    mismatches.append(filename)
        return None
    return [
        None if reply == sent else reply
        for reply, sent in zip(translated, lines, strict=True)
    ]


def _retry_live_translation(func):
    """Retry live provider work; batch phases only read or write local data.
    A RunStoppingError stops the run at once instead, and a
    RequestRejectedError fails the call: every retry would be refused alike.
    A run frozen with the resend policy (RESENDS) sends the call once: its
    failed request alone is sent again, and only if unprocessed (_send_live),
    since sending the whole call again would also send its other requests,
    whose answers it may have paid for and not kept."""

    def attempt(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (RunStoppingError, RequestRejectedError) as error:
            return _Final(error)

    retried = retry(exceptions=Exception, tries=LIVE_TRIES, delay=RETRY_DELAY)(
        attempt
    )

    @wraps(func)
    def wrapped(*args, **kwargs):
        if get_batch_phase():
            return func(*args, **kwargs)
        result = (attempt if RESENDS else retried)(*args, **kwargs)
        if isinstance(result, _Final):
            if RUN_STOPS and isinstance(result.error, RunStoppingError):
                _run_stops.append(str(result.error))
            raise result.error
        return result

    return wrapped


class _Final:
    """An error carried past the retry decorator, which retries every
    exception, because no retry can succeed."""

    def __init__(self, error):
        self.error = error


def _send_live(config, send):
    """The response of the Live request *send* sends, each failure logged
    for the run. In a run frozen with the resend policy (RESENDS) it is sent
    again, up to LIVE_TRIES in all, only while the provider provably did not
    process it (RequestUnprocessedError); any other error fails it at once,
    since a request that may have been billed must not be paid twice. Runs
    frozen without it send it once here, and translateAI's retry sends the
    whole call again."""
    for left in reversed(range(LIVE_TRIES if RESENDS else 1)):
        try:
            return send()
        except Exception as error:
            message = f"[API_ERROR] {error}"
            # Print to stdout so the GUI captures it immediately, and only
            # there: the progress bar's write goes to stdout too, which
            # printed each failed attempt twice in the Run log.
            print(message, flush=True)
            # Also write to the translation log file for persistence
            try:
                Path(config.logFilePath).parent.mkdir(parents=True, exist_ok=True)
                with open(config.logFilePath, "a", encoding="utf-8") as log:
                    log.write(f"{message}\n")
                    log.flush()
            except Exception:
                pass
            if not left or not isinstance(error, RequestUnprocessedError):
                raise
            time.sleep(_retry_delay(error))


def _retry_delay(error):
    """Seconds before a request that failed with *error* is sent again:
    RETRY_DELAY, or the longer wait its provider's answer asks for
    (Retry-After, as with a rate limit), at most RETRY_AFTER_LIMIT."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        headers = getattr(getattr(error, "response", None), "headers", None)
        for name, unit in (("retry-after-ms", 0.001), ("retry-after", 1)):
            try:
                wait = float(headers.get(name)) * unit
            except (AttributeError, TypeError, ValueError):
                continue
            if wait > 0:
                return min(max(RETRY_DELAY, wait), RETRY_AFTER_LIMIT)
        error = error.__cause__ or error.__context__
    return RETRY_DELAY


@extensions.point
@_cache_reservation_scope()
@_retry_live_translation
def translateAI(text, history, config, filename=None, pbar=None, lock=None,
                mismatchList=None, context_kind=None, request_instructions=None,
                glossary_names=(), line_files=None, line_places=None):
    """
    Main translation entry point used by all modules.

    Returns [translatedText, [inputTokens, outputTokens]]. Legacy ``history``
    arguments are inferred by shape; ``request_instructions`` remains attached
    to every chunk while Japanese source context rolls forward independently.
    ``glossary_names`` are names the instructions mention, such as who uses a
    skill; their glossary entries join each chunk's matched glossary.
    ``line_files`` lists, for each line of a call gathering lines of several
    files (map display names), the files that line belongs to; a rejected
    chunk adds its lines' files to ``mismatchList`` instead of ``filename``.
    ``line_places`` names each line's place in its file (util/line_places);
    only a run's records read it, and no request holds it.

    While a chunk's request is built, ``_thread_local.request_lines`` holds
    the positions in ``text`` of the lines it sends, for run records: a chunk
    leaves out lines without source text, so its requests do not follow the
    call's lines one for one.
    """
    _thread_local.last_translation_had_mismatch = False
    _thread_local.request_lines = None
    if not text:
        return [text, [0, 0]]

    # Use TRANSLATION_RUN_LOG env var as log path if set.
    run_log = os.getenv("TRANSLATION_RUN_LOG")
    if run_log:
        # Make sure parent dir exists
        try:
            Path(run_log).parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        config.logFilePath = run_log

    # Ensure log directory exists for the configured path
    try:
        Path(config.logFilePath).parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    # Token tracking: [input, output].
    totalTokens = [0, 0]

    # Init per-file Batch accumulators on first call on this thread (never
    # reset here - they span all translateAI calls for a file; reset by
    # calculateCost). Live responses are priced as they arrive.
    if not hasattr(_thread_local, 'file_batch_read'):
        _thread_local.file_batch_read    = 0
        _thread_local.file_batch_write   = 0
        _thread_local.file_batch_write_1h = 0
        _thread_local.file_batch_regular = 0
        _thread_local.file_batch_output  = 0
    _thread_local.file_cost_ready = False  # will be set True at end of translateAI

    # Provider batch phase; Estimate uses the collect request builder with a
    # disposable queue and never reaches a provider call.
    batch_phase = get_batch_phase()
    batch_provider = (
        appliedBatchProvider(config.model)
        if batch_phase == "consume"
        else getBatchProvider(config.model)
    )
    if batch_phase and not batch_provider:
        raise ValueError("This endpoint does not support provider Batch jobs. The batch phase was stopped; no live request was made.")
    if batch_phase and config.estimateMode and batch_phase != "estimate":
        raise ValueError("An estimate cannot execute a provider batch phase. No live request was made.")
    if batch_phase in {"collect", "estimate"} and isinstance(text, list):
        _record_batch_collect_stats(source_items=len(text))
    
    if isinstance(text, list):
        formatType = "json"
        chunk_size = config.batchSize
        tList = batchList(text, chunk_size)
        if line_files is not None and len(line_files) != len(text):
            line_files = None
    else:
        formatType = "json"
        chunk_size = 1
        line_files = None
        tList = [text]

    # Every mode sends preceding source lines as context. Keep a stable copy so
    # live translations and fetched batch results never replace that Japanese
    # context with model output.
    initial_history = list(history) if isinstance(history, list) else history
    initial_source, persistent_instructions = _request_context_parts(
        initial_history,
        context_kind,
        request_instructions,
    )
    source_batches = [
        list(item) if isinstance(item, list) else item for item in tList
    ]
    # Live chunks also see the English delivered for those same source lines,
    # so a scene split across chunks keeps its narration tense and address.
    # Provider batches build every request before any result exists. The
    # English stays out of cache identity: it derives from the keyed source.
    delivered_batches = {}

    for index, tItem in enumerate(tList):
        request_history = initial_source
        delivered_context = None
        if isinstance(tItem, list):
            if index > 0:
                previous_source = source_batches[index - 1]
                request_history = (
                    previous_source[-config.maxHistory:]
                    if isinstance(previous_source, list)
                    else previous_source
                )
                previous_delivered = delivered_batches.get(index - 1)
                if (
                    not batch_phase
                    and isinstance(previous_source, list)
                    and isinstance(previous_delivered, list)
                    and len(previous_delivered) == len(previous_source)
                ):
                    delivered_context = previous_delivered[-config.maxHistory:]
        request_context = _typed_request_context(
            request_history, persistent_instructions
        )
        is_map_name_batch = _is_map_name_batch(persistent_instructions)
        # Check if text contains target language
        if not re.search(config.langRegex, str(tItem)):
            if pbar is not None:
                pbar.update(len(tItem) if isinstance(tItem, list) else 1)
            if isinstance(tItem, list):
                for j in range(len(tItem)):
                    tItem[j] = unsent_text(
                        tItem[j], config.language, SKIPPED, quotes=False
                    )
                tList[index] = tItem
            else:
                tList[index] = unsent_text(
                    tItem, config.language, SKIPPED, quotes=False
                )
            continue

        # Ellipsis-only bypass: strings whose translatable content is purely '…' characters
        # (e.g. "「………」") should never be sent to the AI — just convert brackets and pass through.
        def _is_ellipsis_only(s):
            inner = (
                str(s)
                .strip()
                .lstrip('「『〝')
                .rstrip('」』〞〟')
                .strip()
            )
            return bool(inner) and all(c in '\u2026\u30FC' for c in inner)

        def _convert_ellipsis(s):
            return unsent_text(
                str(s), config.language, BRACKETS, quotes=config.convertQuotes
            )

        if isinstance(tItem, list):
            if all(_is_ellipsis_only(s) for s in tItem):
                tList[index] = [_convert_ellipsis(s) for s in tItem]
                if pbar is not None:
                    pbar.update(len(tItem))
                continue
        else:
            if _is_ellipsis_only(tItem):
                tList[index] = _convert_ellipsis(tItem)
                if pbar is not None:
                    pbar.update(1)
                continue

        # Protect script codes before translation
        protected_items = []
        all_replacements = {}
        
        if isinstance(tItem, list):
            for j in range(len(tItem)):
                if not tItem[j] or not str(tItem[j]).strip():
                    protected_items.append("Placeholder Text")
                    all_replacements[j] = {}
                else:
                    collapsed = re.sub(r'(.)\1{9,}', lambda m: m.group(1) * 10, tItem[j])
                    protected_text, replacements = protect_script_codes(collapsed)
                    protected_items.append(protected_text)
                    all_replacements[j] = replacements
        else:
            if not tItem or not str(tItem).strip():
                protected_items = "Placeholder Text"
                all_replacements[0] = {}
            else:
                collapsed = re.sub(r'(.)\1{9,}', lambda m: m.group(1) * 10, tItem)
                protected_items, all_replacements[0] = protect_script_codes(collapsed)
        
        # Filter out corrupted/mojibake text (U+FFFD) from the batch before API call
        corrupted_map = {}  # original_index -> original_text
        if isinstance(tItem, list):
            for j in range(len(tItem)):
                if tItem[j] and "\ufffd" in str(tItem[j]):
                    corrupted_map[j] = tItem[j]
        elif tItem and "\ufffd" in str(tItem):
            # Single corrupted string - skip translation entirely
            tList[index] = tItem
            if pbar is not None:
                pbar.update(1)
            continue

        # Skip non-Japanese lines (AI empties them); restore after translation.
        no_japanese_map = {}  # original_index -> already-cleaned text
        if isinstance(tItem, list):
            for j in range(len(tItem)):
                if j in corrupted_map:
                    continue
                item_str = str(tItem[j]).strip() if tItem[j] else ""
                if item_str and item_str != "Placeholder Text" and not sendable(item_str, config.langRegex):
                    no_japanese_map[j] = unsent_text(
                        tItem[j], config.language, SKIPPED, quotes=config.convertQuotes
                    ).strip()

        # Combine skip sets and rebuild protected_items / all_replacements
        skip_indices = set(corrupted_map.keys()) | set(no_japanese_map.keys())
        if isinstance(tItem, list) and skip_indices:
            clean_indices = [j for j in range(len(tItem)) if j not in skip_indices]

            if not clean_indices:
                # Every item is either corrupted or untranslatable — reassemble and move on
                result = []
                for j in range(len(tItem)):
                    if j in corrupted_map:
                        result.append(corrupted_map[j])
                    elif j in no_japanese_map:
                        result.append(no_japanese_map[j])
                    else:
                        result.append(tItem[j])
                tList[index] = result
                if pbar is not None:
                    pbar.update(len(tItem))
                continue

            # Rebuild protected_items and all_replacements for translatable items only
            protected_items = [protected_items[j] for j in clean_indices]
            new_replacements = {}
            for new_idx, old_idx in enumerate(clean_indices):
                new_replacements[new_idx] = all_replacements.get(old_idx, {})
            all_replacements = new_replacements

        # The lines of ``text`` this chunk sends, skipped lines left out.
        request_lines = [
            index * chunk_size + j
            for j in range(len(tItem) if isinstance(tItem, list) else 1)
            if j not in skip_indices
        ]
        _thread_local.request_lines = request_lines

        # Build filtered tItem for validation (excludes skipped items)
        if isinstance(tItem, list) and skip_indices:
            clean_tItem = [tItem[j] for j in range(len(tItem)) if j not in skip_indices]
        else:
            clean_tItem = tItem

        # Format for translation
        if isinstance(tItem, list):
            payload = {f"Line{i+1}": string for i, string in enumerate(protected_items)}
            payload = json.dumps(payload, indent=4, ensure_ascii=False)
            subbedT = payload
        else:
            subbedT = json.dumps({"Line1": protected_items}, indent=4, ensure_ascii=False)

        # Build the matched glossary context before cache/batch lookup. Its
        # fingerprint is part of the lookup key, so results produced under an
        # older relevant spelling cannot bypass the current glossary.
        static_system, glossary_text, sfx_text, user = createContextParts(
            config, subbedT, formatType, request_history,
            speaker_names=tuple(glossary_names or ()),
        )
        vocab_text = glossary_text + sfx_text
        # Live prompts may use a growing glossary during sequential consume.
        # Batch/cache keys stay pinned to the collect-time freeze.
        key_context = _batch_stable_cache_context(
            subbedT, request_history, sfx_text, vocab_text
        )

        # Batch collect/estimate queues list payloads only. Single strings (speaker and
        # variable names) translate live — modules memoize them and embed the
        # results into later payloads, so they must resolve identically in both
        # passes or the consume pass couldn't match the queued payload keys.
        # This is the names-first phase; names are a tiny share of the volume.
        queue_for_batch = (
            batch_phase in {"collect", "estimate"}
            and isinstance(tItem, list)
        )

        # Check cache for this exact payload (the collect pass uses a
        # non-blocking peek so no pending markers are left behind for the
        # consume pass to wait on)
        if queue_for_batch or batch_phase == "estimate":
            cached_result = peek_cached_translation(
                subbedT, config.language, key_context, request_context
            )
        else:
            cached_result = get_cached_translation(
                subbedT, config.language, key_context, request_context
            )
        if cached_result is not None:
            cached_values = cached_result if isinstance(cached_result, list) else [cached_result]
            source_values = clean_tItem if isinstance(clean_tItem, list) else [clean_tItem]
            controls_ok, _control_errors = validate_control_codes(
                source_values, cached_values, all_replacements
            )
            protected_source_values = (
                protected_items if isinstance(protected_items, list) else [protected_items]
            )
            cached_content_values = [
                _reprotect_cached_codes(value, all_replacements.get(line, {}))
                for line, value in enumerate(cached_values)
            ]
            if is_map_name_batch:
                content_ok = True
                for orig, trans in zip(protected_source_values, cached_content_values):
                    orig_str = str(orig).strip()
                    trans_str = str(trans).strip()
                    if (
                        orig_str
                        and orig_str != "Placeholder Text"
                        and re.search(config.langRegex, orig_str)
                        and not trans_str
                    ):
                        content_ok = False
                        break
            else:
                _content_ok, invalid_indices, _content_reasons = validate_translation_content(
                    protected_source_values,
                    cached_content_values,
                    config.langRegex,
                    config.language,
                )
                # A line a kept response left in its original text is
                # cached as its source (keep_original_lines).
                content_ok = len(invalid_indices) < len(cached_values) and all(
                    cached_values[j] == source_values[j] for j in invalid_indices
                )
            if len(source_values) != len(cached_values) or not controls_ok or not content_ok:
                # Ignore stale/corrupt cache entries. A successful live result
                # below overwrites the same key.
                cached_result = None

        if cached_result is not None:
            # Older cached dialogue predates glyph normalization, and a
            # stray slash cached before 2026-12 is escaped as a drawn
            # backslash. Repair both at the output boundary as well, without
            # another paid provider call.
            if isinstance(cached_result, list):
                cached_result = [
                    normalize_dialogue_typography(
                        written_orphan_backslashes(source, v), config.language
                    )
                    for source, v in zip(source_values, cached_result)
                ]
            else:
                cached_result = normalize_dialogue_typography(
                    written_orphan_backslashes(clean_tItem, cached_result),
                    config.language,
                )
            if queue_for_batch:
                _record_batch_collect_stats(
                    cached_items=len(source_values),
                    cached_requests=1,
                )
            # Estimate mode: keep original tList[index]; cached length may differ.
            if not config.estimateMode:
                if isinstance(tItem, list):
                    # Cached value is Japanese-only; re-expand skipped items for this batch.
                    if (corrupted_map or no_japanese_map) and isinstance(cached_result, list):
                        expanded_cached = expand_clean_to_batch(
                            cached_result, tItem, corrupted_map, no_japanese_map
                        )
                        tList[index] = expanded_cached
                    else:
                        tList[index] = cached_result
                    delivered_batches[index] = tList[index]
                else:
                    tList[index] = cached_result

            if lock and pbar is not None:
                with lock:
                    pbar.update(len(tItem) if isinstance(tItem, list) else 1)

            # Consume pass: still record what was applied. Cache hits used to
            # skip the log entirely, which left the GUI Translation Log empty
            # after a resume even though translated/ was written.
            if batch_phase == "consume" and not config.estimateMode:
                try:
                    if isinstance(cached_result, list):
                        out_payload = {
                            f"Line{i+1}": string for i, string in enumerate(cached_result)
                        }
                        formatted_output = json.dumps(out_payload, indent=4, ensure_ascii=False)
                    else:
                        formatted_output = json.dumps(
                            {"Line1": cached_result}, indent=4, ensure_ascii=False
                        )
                    Path(config.logFilePath).parent.mkdir(parents=True, exist_ok=True)
                    with open(config.logFilePath, "a", encoding="utf-8") as logFile:
                        logFile.write("[CACHE] Applied cached translation (no new API call)\n")
                        logFile.write(f"Input:\n{subbedT}\n")
                        logFile.write(f"Output:\n{formatted_output}\n")
                        logFile.flush()
                except Exception:
                    pass

            continue

        # Batch collect pass: queue the request (built exactly like a live one)
        # instead of calling the API. The text stays untranslated; the consume
        # pass fills it in from the fetched batch results. History carries the
        # preceding source lines so the model still sees scene context.
        if queue_for_batch:
            numLines = len(clean_tItem) if isinstance(tItem, list) else 1
            if batch_provider == "anthropic":
                # The five-minute cache, as Live requests use: a Batch starts
                # most of its requests together, so many write the cache
                # instead of reading it, and a five-minute write costs 1.25x
                # input where a one-hour write costs 2x.
                params = buildClaudeRequest(
                    static_system, user, request_history, formatType,
                    config.model, numLines, vocab_text=vocab_text,
                    context_kind=CONTEXT_SOURCE,
                    request_instructions=persistent_instructions,
                )
            else:
                params = buildOpenAIRequest(
                    static_system, user, request_history, 0.05, formatType,
                    config.model, numLines, vocab_text=vocab_text,
                    api_provider=batch_provider,
                    context_kind=CONTEXT_SOURCE,
                    request_instructions=persistent_instructions,
                )
            queue_batch_request(
                subbedT,
                config.language,
                params,
                cache_context=key_context,
                provider=batch_provider,
                request_context=request_context,
            )
            _record_batch_collect_stats(
                queued_items=numLines,
                queued_requests=1,
            )
            if lock and pbar is not None:
                with lock:
                    pbar.update(len(tItem))
            continue

        # Calculate estimate if in estimate mode
        if config.estimateMode:
            estimate = requestTokens(
                static_system, vocab_text, user, request_history,
                persistent_instructions,
            )
            totalTokens[0] += estimate[0]
            totalTokens[1] += estimate[1]

            # Track exact cache write size (static_system, constant across batches)
            # and accumulate non-cached (vocab + user + history) tokens per batch.
            if isClaudeNative(config.model):
                # Count the shared static prefix once across every concurrent
                # file worker. The keyed result persists across estimate runs
                # until the model or prompt changes.
                if not getattr(_thread_local, 'estimate_static_tokens', 0):
                    _thread_local.estimate_static_tokens = (
                        _estimate_static_token_count(static_system, config.model)
                    )
                regular_tok = max(0, estimate[0] - getattr(_thread_local, 'estimate_static_tokens', 0))
                _thread_local.estimate_regular_tokens = getattr(_thread_local, 'estimate_regular_tokens', 0) + regular_tok
                _thread_local.estimate_batch_count = getattr(_thread_local, 'estimate_batch_count', 0) + 1
                # Track unique batch sizes seen this file (each maps to a distinct schema)
                _size = len(clean_tItem) if isinstance(clean_tItem, list) else 1
                _seen = getattr(_thread_local, 'estimate_seen_sizes', set())
                _seen.add(_size)
                _thread_local.estimate_seen_sizes = _seen
            
            # Cache the payload with original text as placeholder for future estimates
            if isinstance(tItem, list):
                cache_translation(
                    subbedT, tItem, config.language,
                    cache_context=key_context,
                    request_context=request_context,
                )
            else:
                cache_translation(
                    subbedT, [tItem], config.language,
                    cache_context=key_context,
                    request_context=request_context,
                )
            
            continue

        # --- Translation and Validation Retry Block ---
        # A fetched provider result may be validated once, but a consume pass
        # must never turn a missing/invalid discounted result into an implicit
        # full-price live retry. The user can start normal Translate explicitly.
        max_retries = 0 if batch_phase == "consume" else getattr(config, "validationRetries", 2)
        final_translations = None
        last_raw_translation = ""
        from_batch = False
        numLines = len(clean_tItem) if isinstance(tItem, list) else 1

        # The latest attempt's lines that passed, when only some failed:
        # (lines, {failed index: reason}). A later retry failing whole does
        # not lose them.
        partial = None

        for attempt in range(max_retries + 1):
            is_valid = True

            # On retries, prepend the correction note to the USER message so the
            # cached static_system block is never modified (avoids cache busting).
            current_user = user
            if attempt > 0:
                retry_note = (
                    f"IMPORTANT: Your previous attempt was incorrect or incomplete. Please ensure:\n"
                    f"1. The entire output is translated to {config.language} with no untranslated characters\n"
                    f"2. The JSON structure is correct with NO EMPTY or near-empty translations\n"
                    f"   - Every line with {active_source()} text MUST be fully translated\n"
                    f"   - Do NOT leave translations empty (\"\") or as single punctuation marks (\":\")\n"
                    f"3. ALL placeholders (like __PROTECTED_0__, __PROTECTED_1__, etc.) are preserved EXACTLY as they appear in the input\n"
                    f"   - Do not modify, translate, or remove any __PROTECTED_N__ placeholders\n"
                    f"   - Keep them in the exact same position in your translation\n"
                    f"4. Do NOT repeat the same letter or symbol many times in a row (e.g. uuuuuuuu... or broken tails)\n"
                    f"   - Keep moans/effects natural; never output long runs of one character\n\n"
                )
                current_user = retry_note + user
                if pbar:
                    pbar.write(f"Retrying translation... (Attempt {attempt + 1}/{max_retries + 1})")

            # Translate - a consume pass must use the matching fetched result.
            from_batch = False
            if batch_phase == "consume" and attempt == 0:
                batch_result = require_batch_result(
                    subbedT,
                    config.language,
                    cache_context=key_context,
                    request_context=request_context,
                )
                response = _AnthropicCompat(
                    batch_result.get("text", ""),
                    batch_result.get("prompt_tokens", 0) or 0,
                    batch_result.get("completion_tokens", 0) or 0,
                    batch_result.get("cache_read_input_tokens", 0) or 0,
                    batch_result.get("cache_creation_input_tokens", 0) or 0,
                    batch_result.get("cache_creation_1h_input_tokens"),
                )
                from_batch = True
                # Counted as it is read, so nothing after the read, such as a
                # result this call misses later, drops it from what the file
                # paid for.
                _count_batch_result(batch_result, config.model)
                # A Batch's results arrive together, at its own price.
                _thread_local.received_at = None
                _write_request_debug_log(
                    f"{batch_provider or 'provider'}-batch",
                    {"payload": subbedT}, response.usage,
                )
            if not from_batch:
                if batch_phase == "consume":
                    raise BatchResultUnavailableError(
                        "[BATCH] Consume attempted to use the live API. The run "
                        "was stopped before any full-price fallback request."
                    )
                if batch_phase == "collect":
                    # Collection runs before the Batch cost review, so a Live
                    # request here would be paid work nobody approved.
                    raise BatchResultUnavailableError(
                        "[BATCH] Collection attempted a Live request for text it "
                        "could not queue. Preparation stopped before sending it."
                    )
                # Set again when the response arrives (_log_live_response).
                _thread_local.received_at = None
                response = _send_live(
                    config,
                    lambda: translateText(
                        static_system, current_user, request_history, 0.05,
                        formatType, config.model, numLines,
                        vocab_text=vocab_text,
                        context_kind=CONTEXT_SOURCE,
                        request_instructions=persistent_instructions,
                        delivered_context=delivered_context,
                    ),
                )
            choice = response.choices[0]
            message = getattr(choice, "message", None)
            translatedText = getattr(message, "content", None)
            response_diagnostic = _choice_failure_diagnostic(choice)
            if isinstance(translatedText, str) and translatedText:
                last_raw_translation = translatedText
            else:
                diagnostic_suffix = (
                    f"; {response_diagnostic}" if response_diagnostic else ""
                )
                last_raw_translation = (
                    f"[No translation content returned{diagnostic_suffix}]"
                )

            # Update token count for this attempt
            totalTokens[0] += response.usage.prompt_tokens
            totalTokens[1] += response.usage.completion_tokens
            if not from_batch and not config.estimateMode:
                _record_live_cost(response.usage, config.model)

            # --- Debug Token Logging ---
            if _debug_logging_enabled():
                try:
                    entry = f"\n--- Batch ({len(clean_tItem) if isinstance(tItem, list) else 1} lines) ---\n"
                    entry += f"Prompt: {response.usage.prompt_tokens} tokens | Output: {response.usage.completion_tokens} tokens\n"
                    if hasattr(response.usage, "cache_read_input_tokens"):
                        cr = getattr(response.usage, "cache_read_input_tokens", 0) or 0
                        cw = getattr(response.usage, "cache_creation_input_tokens", 0) or 0
                        cache_status = "HIT" if cr > 0 else ("WRITE" if cw > 0 else "MISS")
                        entry += f"Cache: {cache_status} (read={cr}, write={cw})\n"
                    _append_rotating_debug_log(Path("log/debug.log"), entry)
                except Exception:
                    pass

            # Clean the translation first for consistency
            cleaned_text = (
                clean_reply(translatedText, config.language)
                if isinstance(translatedText, str)
                else ""
            )

            # Process and validate translation result
            if cleaned_text:
                if isinstance(tItem, list):
                    extracted = extractTranslation(
                        cleaned_text, True, pbar, config.language
                    )
                    if extracted is not None and SMALL_KANA:
                        extracted = [
                            stranded_kana(line, config.language) for line in extracted
                        ]

                    # Check 1: Mismatch in length -> still a hard failure
                    if extracted is None or len(clean_tItem) != len(extracted):
                        is_valid = False
                        if pbar:
                            pbar.write(
                                f"Length mismatch: expected {len(clean_tItem)}, "
                                f"got {len(extracted) if extracted else 0}"
                            )
                    else:
                        # Check 2: Validate placeholders are preserved
                        # Flatten all_replacements for batch validation
                        all_protected_text = protected_items
                        placeholder_valid, missing, extra = validate_placeholders(
                            all_protected_text,
                            extracted,
                            {
                                k: v
                                for replacements in all_replacements.values()
                                for k, v in replacements.items()
                            },
                        )

                        if not placeholder_valid:
                            is_valid = False
                            if pbar:
                                if missing:
                                    pbar.write(f"Missing placeholders: {', '.join(missing)}")
                                if extra:
                                    pbar.write(f"Extra placeholders: {', '.join(extra)}")
                        else:
                            restored_for_validation = [
                                restore_script_codes(line, all_replacements.get(j, {}))
                                for j, line in enumerate(extracted)
                            ]
                            control_valid, control_reasons = validate_control_codes(
                                clean_tItem, restored_for_validation, all_replacements
                            )
                            if not control_valid:
                                is_valid = False
                                if pbar:
                                    pbar.write("Control-code mismatch detected:")
                                    for reason in control_reasons[:5]:
                                        pbar.write(f"  - {reason}")
                            else:
                                # Check 3: Validate that translations are not empty or nearly empty
                                if is_map_name_batch:
                                    content_valid = True
                                    invalid_indices = []
                                    content_reasons = []
                                    for idx, (orig, trans) in enumerate(
                                        zip(clean_tItem, extracted), start=1
                                    ):
                                        orig_str = str(orig).strip()
                                        trans_str = str(trans).strip()
                                        if (
                                            not orig_str
                                            or orig_str == "Placeholder Text"
                                            or not re.search(config.langRegex, orig_str)
                                        ):
                                            continue
                                        if not trans_str:
                                            content_valid = False
                                            invalid_indices.append(idx - 1)
                                            content_reasons.append(
                                                f"Line{idx}: Empty translation for "
                                                f"'{orig_str[:50]}...'"
                                            )
                                else:
                                    content_valid, invalid_indices, content_reasons = validate_translation_content(
                                        clean_tItem,
                                        extracted,
                                        config.langRegex,
                                        config.language,
                                    )

                                # Strip "Placeholder Text" from individual lines (AI placeholder for untranslatable input)
                                # Also apply the 「→" / 」→" replacements here per-line (safe now that JSON is parsed)
                                def _clean_extracted_line(line):
                                    if not isinstance(line, str):
                                        return line
                                    line = line.replace("Placeholder Text", "").strip()
                                    return corner_quotes(
                                        line, config.language, config.convertQuotes
                                    )

                                if not content_valid:
                                    is_valid = False
                                    failed = dict(zip(invalid_indices, content_reasons))
                                    if len(failed) < len(extracted):
                                        # The other lines are good: if no
                                        # attempt passes whole, keep them and
                                        # only these lines' original text.
                                        partial = (
                                            [
                                                protected_items[j]
                                                if j in failed
                                                else _clean_extracted_line(line)
                                                for j, line in enumerate(extracted)
                                            ],
                                            failed,
                                        )
                                    if pbar:
                                        pbar.write(f"Invalid translation content detected:")
                                        for reason in content_reasons[:5]:  # Show first 5 issues
                                            pbar.write(f"  - {reason}")
                                        if len(content_reasons) > 5:
                                            pbar.write(
                                                f"  ... and {len(content_reasons) - 5} more issues"
                                            )
                                else:
                                    # Set translations (line count matches, placeholders valid, and content is good)
                                    final_translations = [
                                        _clean_extracted_line(line) for line in extracted
                                    ]
                else:
                    # Single string: extract from JSON schema response
                    extracted = extractTranslation(
                        cleaned_text, False, pbar, config.language
                    )
                    if SMALL_KANA:
                        extracted = stranded_kana(extracted, config.language)
                    if extracted is None:
                        is_valid = False
                        if pbar:
                            pbar.write(
                                f"Failed to extract translation from response: {cleaned_text[:100]}"
                            )
                    else:
                        # Validate placeholders against extracted value
                        placeholder_valid, missing, extra = validate_placeholders(
                            protected_items, extracted, all_replacements[0]
                        )

                        if not placeholder_valid:
                            is_valid = False
                            if pbar:
                                if missing:
                                    pbar.write(f"Missing placeholders: {', '.join(missing)}")
                                if extra:
                                    pbar.write(f"Extra placeholders: {', '.join(extra)}")
                        else:
                            restored_for_validation = restore_script_codes(
                                extracted, all_replacements[0]
                            )
                            control_valid, control_reasons = validate_control_codes(
                                tItem, restored_for_validation, all_replacements
                            )
                            if not control_valid:
                                is_valid = False
                                if pbar:
                                    pbar.write("Control-code mismatch detected:")
                                    for reason in control_reasons:
                                        pbar.write(f"  - {reason}")
                            else:
                                # Validate content for single string
                                final_cleaned = extracted.replace("Placeholder Text", "")
                                content_valid, _, content_reasons = validate_translation_content(
                                    tItem,
                                    final_cleaned,
                                    config.langRegex,
                                    config.language,
                                )

                                if not content_valid:
                                    is_valid = False
                                    if pbar:
                                        pbar.write(f"Invalid translation content:")
                                        for reason in content_reasons:
                                            pbar.write(f"  - {reason}")
                                else:
                                    # Accept output - all validations passed
                                    final_cleaned = corner_quotes(
                                        final_cleaned,
                                        config.language,
                                        config.convertQuotes,
                                    )
                                    final_translations = final_cleaned
            else:
                is_valid = False
                if pbar:
                    detail = (
                        f" ({response_diagnostic})" if response_diagnostic else ""
                    )
                    pbar.write(f"AI returned no translation content{detail}")

            if (
                not is_valid
                and cleaned_text
                and response_diagnostic
                and pbar
            ):
                pbar.write(f"Provider response metadata: {response_diagnostic}")

            # If translation is valid, break the retry loop
            if is_valid:
                break
        
        # --- End of Retry Block ---

        # After the loop, handle the final result. A response whose only
        # faults are some lines' content keeps its other lines.
        kept_lines = {}
        if final_translations is None and partial is not None:
            final_translations, kept_lines = partial
        if final_translations is not None: # Success case
            # Restore protected script codes
            if isinstance(tItem, list):
                for j in range(len(final_translations)):
                    if j in kept_lines:
                        final_translations[j] = clean_tItem[j]
                    elif j in all_replacements:
                        final_translations[j] = restore_script_codes(
                            final_translations[j],
                            all_replacements[j],
                            as_written=True,
                        )

                # Cache before expansion; key is Japanese-only, so value must match.
                if not config.estimateMode:
                    cache_translation(
                        subbedT,
                        list(final_translations),
                        config.language,
                        cache_context=key_context,
                        request_context=request_context,
                    )
                    if kept_lines:
                        keep_original_lines(
                            subbedT,
                            config.language,
                            key_context,
                            request_context,
                            {
                                j + 1: re.sub(r"^Line\d+: ", "", reason)
                                for j, reason in kept_lines.items()
                            },
                        )
                if kept_lines:
                    _log_kept_lines(
                        config, filename, subbedT, last_raw_translation,
                        kept_lines, max_retries + 1, pbar,
                    )

                # Re-insert skipped items at original positions
                if corrupted_map or no_japanese_map:
                    final_translations = expand_clean_to_batch(
                        final_translations, tItem, corrupted_map, no_japanese_map
                    )
            else:
                final_translations = restore_script_codes(
                    final_translations,
                    all_replacements[0],
                    as_written=True,
                )
            
            formatted_output = last_raw_translation
            try:
                formatted_output = format_translation_response_for_log(
                    last_raw_translation
                )
            except Exception:
                pass
            
            # Only open and write to log file when we have something to log
            try:
                with open(config.logFilePath, "a", encoding="utf-8") as logFile:
                    if from_batch:
                        logFile.write("[BATCH] Applied provider batch result\n")
                    logFile.write(f"Input:\n{subbedT}\n")
                    logFile.write(f"Output:\n{formatted_output}\n")
                    logFile.flush()  # Ensure data is written to disk immediately
            except Exception:
                pass  # Don't fail if logging fails

            # Non-list payloads cache here; lists are cached above.
            if not config.estimateMode and not isinstance(tItem, list):
                cache_translation(
                    subbedT,
                    final_translations,
                    config.language,
                    cache_context=key_context,
                    request_context=request_context,
                )

            tList[index] = final_translations
            if isinstance(tItem, list):
                delivered_batches[index] = final_translations

            if lock and pbar is not None:
                with lock:
                    pbar.update(len(tItem) if isinstance(tItem, list) else 1)

        else: # Validation fallback after all retries
            _thread_local.last_translation_had_mismatch = True
            if pbar:
                pbar.write(
                    f"Validation mismatch after {max_retries + 1} attempts; "
                    "original text kept. Check mismatch log."
                )

            report_mismatch(filename)

            formatted_mismatch_output = last_raw_translation
            try:
                formatted_mismatch_output = format_translation_response_for_log(
                    last_raw_translation
                )
            except Exception:
                pass
            with open(config.mismatchLogPath, "a+", encoding="utf-8") as mismatchFile:
                mismatchFile.write(f"Validation mismatch: {filename}\n")
                mismatchFile.write(
                    f"Original text kept after {max_retries + 1} attempts.\n"
                )
                mismatchFile.write(f"Input:\n{subbedT}\n")
                mismatchFile.write(
                    f"Provider output:\n{formatted_mismatch_output}\n\n"
                )
                mismatchFile.flush()  # Ensure data is written to disk immediately

            # Also write to the main translation log so the GUI log viewer can display it
            try:
                with open(config.logFilePath, "a", encoding="utf-8") as logFile:
                    logFile.write(f"[MISMATCH] Validation mismatch: {filename}\n")
                    logFile.write(
                        f"[MISMATCH] Original text kept after "
                        f"{max_retries + 1} attempts.\n"
                    )
                    logFile.write("[MISMATCH] Input:\n")
                    for mline in subbedT.splitlines():
                        logFile.write(f"[MISMATCH] {mline}\n")
                    logFile.write("[MISMATCH] Provider output:\n")
                    for mline in formatted_mismatch_output.splitlines():
                        logFile.write(f"[MISMATCH] {mline}\n")
                    logFile.write("[MISMATCH] End mismatch\n")
                    logFile.flush()
            except Exception:
                pass  # Don't fail if logging fails

            rejected_files = (
                [name for line in request_lines for name in line_files[line]]
                if line_files is not None
                else [filename]
            )
            for name in rejected_files:
                if name and mismatchList is not None and name not in mismatchList:
                    mismatchList.append(name)

            tList[index] = tItem

    _thread_local.request_lines = None

    # Combine if multilist
    if tList and isinstance(tList[0], list):
        tList = [t for sublist in tList for t in sublist]
    
    # Collect-like passes merge this call's requests into their own disk queue.
    if batch_phase in {"collect", "estimate"}:
        flush_batch_queue()

    # Live responses and fetched Batch results were priced as they arrived;
    # file_* accumulators hold full per-file totals, which calculateCost()
    # reads.
    _is_claude_final = isClaudeModel(config.model)
    # A Live call's file cost is what its responses were priced at, none when
    # the cache answered every line, so calculateCost reads the accumulators.
    if not config.estimateMode and (
        _is_claude_final or batch_phase not in {"collect", "estimate"}
    ):
        _thread_local.file_cost_ready = True  # signals calculateCost to use file accumulators

    # Return result
    if isinstance(text, list):
        return [tList, totalTokens]
    else:
        return [tList[0], totalTokens]
