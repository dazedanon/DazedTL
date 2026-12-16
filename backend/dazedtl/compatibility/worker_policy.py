"""Restore frozen rates and generation parameters in private native workers."""

import json
import math
import sys
import time
from pathlib import Path
from typing import Any, cast

from dazedtl import system
from dazedtl.settings import effort
from dazedtl.settings.preferences import (
    BATTLE_MESSAGE_USERS_LEVELS,
    CHOICE_COLLECTION,
    CODE_NAMEPLATES,
    GALGE_ARGUMENTS,
    GALGE_CHOICES,
    GENERATION_PARAMETERS,
    HAND_EDITS,
    LEFT_ROWS_LEVELS,
    LINE_NAMES,
    MAP_NAME_IDENTITIES,
    MARKED_NAMES,
    NAME_BOX_TITLES,
    PAGE_PACKING,
    PLUGIN_BREAKS,
    RESENDS,
    REUSE_STRETCHES,
    RUN_STOPS,
    SAME_LINE_SPEAKERS,
    SHORT_OUTPUTS,
    SMALL_KANA,
    SOURCE_TEXT_LEVELS,
    SPEAKER_CONTEXT,
    STRETCH_NEIGHBOURS,
    SYSTEM_TEXT,
    batch_input_tokens,
    output_tokens,
)
from dazedtl.settings.providers import infer_provider, openrouter_host
from dazedtl.storage import write_json
from dazedtl.translation.refusals import POLICY as REFUSAL_POLICY

from . import plamo, resends, run_stops, state_requests
from .request_parameters import configure_builders
from .run_evidence import Evidence


def configure_batch_allowance(translation, policy):
    allowance = batch_input_tokens((policy or {}).get("batchInputTokens"))
    if allowance is None:
        translation._openai_batch_token_limit.remove("allowance")
    else:
        translation._openai_batch_token_limit.layer(
            "allowance", lambda _native: allowance
        )


def configure_prices(translation, prices):
    """Frozen rates replace the catalog, including after its normal cache TTL."""
    if prices is None:
        translation._load_litellm_pricing.remove("frozen-prices")
    else:
        translation._load_litellm_pricing.layer("frozen-prices", lambda _native: prices)


def configure_short_outputs(translation, policy):
    """Runs frozen before the short-outputs policy measure short outputs
    with their codes, as their estimate did, so they reuse what it counted."""
    translation.CONTENT_TEXT = bool(
        policy and policy.get("shortOutputs") == SHORT_OUTPUTS
    )


def configure_small_kana(translation, policy):
    """Runs frozen before the small-kana policy keep the small kana a reply
    leaves, as they did when approved."""
    translation.SMALL_KANA = bool(policy and policy.get("smallKana") == SMALL_KANA)


def configure_cache_reads(translation, policy):
    """A run's Live cache reads cost the multiple it froze from its route's
    own model list (settings/opencode cache_read_multiple), or its route's
    rule without one."""
    translation.LIVE_CACHE_READ_MULTIPLE = (policy or {}).get("cacheReadMultiple")


def _ids(value):
    """Whether a policy's drawn variable or tested actor ids read as the run
    froze them."""
    return isinstance(value, list) and all(
        type(item) is int and item > 0 for item in value
    )


def configure_states(plan, root, policy):
    module = sys.modules.get("modules.rpgmakermvmz")
    if module is not None and plan.get("engine") in {"MVMZ", "RPG Maker MV/MZ"}:
        cast(Any, module).SPEAKER_CONTEXT = bool(
            policy and policy.get("speakerContext") == SPEAKER_CONTEXT
        )
        cast(Any, module).SAME_LINE_SPEAKERS = bool(
            policy and policy.get("sameLineSpeakers") == SAME_LINE_SPEAKERS
        )
        cast(Any, module).CODE_NAMEPLATES = bool(
            policy and policy.get("codeNameplates") == CODE_NAMEPLATES
        )
        cast(Any, module).MARKED_NAMES = bool(
            policy and policy.get("markedNames") == MARKED_NAMES
        )
        cast(Any, module).NAME_BOX_TITLES = bool(
            policy and policy.get("nameBoxTitles") == NAME_BOX_TITLES
        )
        left_rows = (policy or {}).get("leftRows")
        cast(Any, module).LEFT_ROWS = (
            LEFT_ROWS_LEVELS.get(left_rows, 0) if isinstance(left_rows, str) else 0
        )
        cast(Any, module).PAGE_PACKING = bool(
            policy and policy.get("pagePacking") == PAGE_PACKING
        )
        cast(Any, module).CHOICE_COLLECTION = bool(
            policy and policy.get("choiceCollection") == CHOICE_COLLECTION
        )
        cast(Any, module).GALGE_CHOICES = bool(
            policy and policy.get("galgeChoices") == GALGE_CHOICES
        )
        cast(Any, module).GALGE_ARGUMENTS = bool(
            policy and policy.get("galgeArguments") == GALGE_ARGUMENTS
        )
        cast(Any, module).PLUGIN_BREAKS = bool(
            policy and policy.get("pluginBreaks") == PLUGIN_BREAKS
        )
        system_text = bool(policy and policy.get("systemText") == SYSTEM_TEXT)
        cast(Any, module).SYSTEM_TEXT = system_text
        cast(Any, module).DRAWN_VARIABLES = frozenset(
            policy.get("drawnVariables", ()) if policy and system_text else ()
        )
        cast(Any, module).TESTED_ACTORS = frozenset(
            policy.get("testedActors", ()) if policy else ()
        )
        source_text = (policy or {}).get("sourceText")
        cast(Any, module).SOURCE_TEXT = (
            SOURCE_TEXT_LEVELS.get(source_text, 0)
            if isinstance(source_text, str)
            else 0
        )
        from util.source_text import keep_staged

        # The lines the user edited by hand, which the run froze in its
        # folder beside its staged originals, where its worker runs.
        keep_staged(
            Path.cwd() if policy and policy.get("handEdits") == HAND_EDITS else None
        )
        users = (policy or {}).get("battleMessageUsers")
        cast(Any, module).BATTLE_MESSAGE_USERS = (
            BATTLE_MESSAGE_USERS_LEVELS.get(users, 0) if isinstance(users, str) else 0
        )
        if policy and policy.get("stateGrouping") == state_requests.POLICY:
            state_requests.configure(
                module,
                sys.modules["util.translation"],
                root,
                policy["entriesPerRequest"],
            )
        else:
            state_requests.restore(module)


def keep_paid_items(translation, root, plan, evidence):
    """Keep what the run in *root* pays for in its evidence ledger, each
    billed item once, where its records and TOTAL read it (process_view
    paid_receipts): its *evidence* keeps them when the run froze it. A Batch
    run frozen without it, as a recovery imported from the original tool
    is, keeps its results there all the same, in the ledger's
    batch_validation part, unless its earlier attempts saved receipts
    without a ledger (attempt.json): its results read again would count in
    those and in the ledger alike."""
    if evidence is None:
        if plan.get("mode") != "batch":
            return
        root = Path(root)
        if not (root / "log/dazedtl-process.sqlite3").is_file():
            try:
                attempt = json.loads(system.read_text(root / "attempt.json"))
            except FileNotFoundError:
                attempt = {}
            if attempt.get("receipts"):
                return
        from .batch_validation import Ledger
        from .batch_validation import install as install_batch_validation

        install_batch_validation(Ledger(root), translation)
    from util import translation_task

    from .process_view import paid_receipts

    translation_task.paid_receipts.layer(
        "evidence", lambda _native, folder: paid_receipts(folder)
    )


def install(*, coordinator=False):
    from desktop.backend import manual_environment

    def prepare(native_prepare, root):
        plan = json.loads(system.read_text(Path(root) / "plan.json"))
        policy = plan.get("dazedtl_request_policy")
        grouping_root = root
        if plan.get("batch_link"):
            from desktop.backend.batches import batch_root

            grouping_root = batch_root(root, plan)
            original_plan = Path(grouping_root) / "plan.json"
            policy = (
                json.loads(system.read_text(original_plan)).get(
                    "dazedtl_request_policy"
                )
                if original_plan.is_file() and not original_plan.is_symlink()
                else None
            )
        from util.provider_costs import valid_read_multiple

        from dazedtl.settings.openrouter import STRUCTURED_OUTPUTS, validate_policy

        from . import openrouter_batch, openrouter_pricing

        if policy is not None and not isinstance(policy, dict):
            raise ValueError(
                "This run's saved model options are invalid or unsupported."
            )
        router_policy = (policy or {}).get("openrouterBatch")
        if router_policy is not None:
            validate_policy(router_policy, plan["settings"]["model"])
            if not openrouter_batch.is_route(plan["settings"].get("api")):
                raise ValueError(
                    "This frozen OpenRouter Batch policy belongs to a different connection."
                )
        openrouter_batch.configure(router_policy, grouping_root)

        def checkpoint_reader():
            from .batch_evidence import install as install_batch_evidence
            from .checkpoints import install as install_checkpoints
            from .speaker_results import install as install_speaker_results

            install_checkpoints(sys.modules.get("modules.rpgmakermvmz"), root, plan)
            install_batch_evidence(sys.modules["util.translation"], root, plan)
            install_speaker_results(sys.modules.get("modules.rpgmakermvmz"), root)
            if coordinator:
                from .batch_continuation import (
                    install_worker as install_batch_continuation,
                )

                install_batch_continuation(root, plan)

        if policy is None:
            result = native_prepare(root)
            from util import translation

            openrouter_pricing.configure(translation, None)
            configure_batch_allowance(translation, None)
            configure_prices(translation, None)
            configure_builders(translation, None)
            plamo.configure(translation, None)
            translation.STRICT_STRUCTURED_OUTPUTS = False
            configure_short_outputs(translation, None)
            configure_small_kana(translation, None)
            configure_cache_reads(translation, None)
            run_stops.configure(translation, None, root)
            resends.configure(translation, None)
            configure_states(plan, grouping_root, None)
            checkpoint_reader()
            keep_paid_items(translation, root, plan, None)
            return result
        if (
            not isinstance(policy, dict)
            or policy.get("version") != 1
            or policy.get("model") != plan["settings"]["model"]
            or policy.get("generationParameters") not in (None, GENERATION_PARAMETERS)
            or policy.get("refusalRetry") not in (None, REFUSAL_POLICY)
            or policy.get("requestFormat") not in (None, plamo.POLICY)
            or (
                policy.get("requestFormat") is not None
                and plan["settings"].get("API_PROVIDER") != "openai"
            )
            or policy.get("stateGrouping") not in (None, state_requests.POLICY)
            or policy.get("choiceCollection") not in (None, CHOICE_COLLECTION)
            or policy.get("galgeChoices") not in (None, GALGE_CHOICES)
            or policy.get("galgeArguments") not in (None, GALGE_ARGUMENTS)
            or policy.get("pluginBreaks") not in (None, PLUGIN_BREAKS)
            or policy.get("systemText") not in (None, SYSTEM_TEXT)
            or not _ids(policy.get("drawnVariables", []))
            or not _ids(policy.get("testedActors", []))
            or policy.get("speakerContext") not in (None, SPEAKER_CONTEXT)
            or policy.get("sameLineSpeakers") not in (None, SAME_LINE_SPEAKERS)
            or policy.get("markedNames") not in (None, MARKED_NAMES)
            or policy.get("nameBoxTitles") not in (None, NAME_BOX_TITLES)
            or policy.get("codeNameplates") not in (None, CODE_NAMEPLATES)
            or policy.get("leftRows") not in (None, *LEFT_ROWS_LEVELS)
            or policy.get("pagePacking") not in (None, PAGE_PACKING)
            or policy.get("reuseStretches") not in (None, REUSE_STRETCHES)
            or policy.get("stretchNeighbours") not in (None, STRETCH_NEIGHBOURS)
            or policy.get("mapNameIdentities") not in (None, MAP_NAME_IDENTITIES)
            or policy.get("sourceText") not in (None, *SOURCE_TEXT_LEVELS)
            or policy.get("shortOutputs") not in (None, SHORT_OUTPUTS)
            or policy.get("smallKana") not in (None, SMALL_KANA)
            or policy.get("runStops") not in (None, RUN_STOPS)
            or policy.get("resends") not in (None, RESENDS)
            or policy.get("lineNames") not in (None, LINE_NAMES)
            or policy.get("handEdits") not in (None, HAND_EDITS)
            or policy.get("thinkingEffortRefusals") not in (None, effort.REFUSALS)
            or policy.get("battleMessageUsers")
            not in (None, *BATTLE_MESSAGE_USERS_LEVELS)
            or policy.get("openrouterStructuredOutputs")
            not in (None, STRUCTURED_OUTPUTS)
            or type(policy.get("entriesPerRequest")) is not int
            or not 1 <= policy["entriesPerRequest"] <= 100
            or plan["settings"]["batchsize"] != policy["entriesPerRequest"]
            or any(
                type(policy.get(key)) not in (int, float)
                or not math.isfinite(policy[key])
                or policy[key] < 0
                for key in ("inputRate", "outputRate")
            )
            or "cacheReadMultiple" in policy
            and not valid_read_multiple(policy["cacheReadMultiple"])
        ):
            raise ValueError(
                "This run's saved model options are invalid or unsupported."
            )
        batch_input_tokens(policy.get("batchInputTokens"))
        output_allowance = output_tokens(policy.get("maxOutputTokens"))
        thinking_effort = effort.checked(policy.get("thinkingEffort"))
        thinking_listed = policy.get("thinkingEffortListed")
        provider = infer_provider(
            plan["settings"].get("API_PROVIDER"), plan["settings"].get("api", "")
        )
        host = openrouter_host(policy.get("openrouterHost", ""))
        strict_router = policy.get("openrouterStructuredOutputs") == STRUCTURED_OUTPUTS
        if (host or strict_router) and provider != "openrouter":
            raise ValueError(
                "This run's selected host requires an OpenRouter connection."
            )
        model = policy["model"].strip().lower().removeprefix("models/")
        prices = {
            model: {
                "input_cost_per_token": policy["inputRate"] / 1_000_000,
                "output_cost_per_token": policy["outputRate"] / 1_000_000,
            }
        }
        cache = Path(root) / "log/litellm_pricing.json"
        if cache.is_symlink() or cache.parent.is_symlink():
            raise ValueError(
                "The run's derived pricing cache must stay inside its workspace."
            )
        # Seed before native preparation, so the engine's first import sees these
        # rates without fetching a catalog. Preserve native context/import ordering.
        write_json(cache, {"fetched_at": time.time(), "prices": prices})
        result = native_prepare(root)
        from util import translation

        openrouter_pricing.configure(
            translation, router_policy, thinking_effort=thinking_effort
        )
        configure_batch_allowance(translation, policy)
        configure_prices(translation, prices)
        translation.STRICT_STRUCTURED_OUTPUTS = bool(strict_router)
        configure_short_outputs(translation, policy)
        configure_small_kana(translation, policy)
        configure_cache_reads(translation, policy)
        record = evidence = None
        if policy.get("generationParameters") and plan.get("mode") in {
            "estimate",
            "batch",
            "translate",
        }:
            evidence = Evidence(
                root,
                plan["mode"],
                plan,
                share_stretches=policy.get("reuseStretches") == REUSE_STRETCHES,
                stretch_neighbours=policy.get("stretchNeighbours")
                == STRETCH_NEIGHBOURS,
                map_name_identities=policy.get("mapNameIdentities")
                == MAP_NAME_IDENTITIES,
                source_aware=SOURCE_TEXT_LEVELS.get(str(policy.get("sourceText")), 0)
                >= 2,
                line_names=policy.get("lineNames") == LINE_NAMES,
            )
            evidence.install(translation)
            record = evidence.record
        keep_paid_items(translation, root, plan, evidence)
        configure_builders(
            translation,
            policy.get("generationParameters"),
            record,
            openrouter_host=host,
            max_output_tokens=output_allowance,
            structured_outputs=strict_router,
            batch=plan.get("mode") == "batch" or bool(plan.get("batch_link")),
            openrouter_batch=router_policy,
            provider=provider,
            thinking_effort=thinking_effort,
            thinking_listed=thinking_listed,
            thinking_refusals=policy.get("thinkingEffortRefusals"),
            request_format=policy.get("requestFormat"),
        )
        plamo.configure(translation, policy.get("requestFormat"))
        run_stops.configure(translation, policy, root, coordinator=coordinator)
        resends.configure(translation, policy)
        configure_states(plan, grouping_root, policy)
        checkpoint_reader()
        from .batch_refusals import install_worker

        install_worker(grouping_root, {**plan, "dazedtl_request_policy": policy})
        return result

    manual_environment.prepare.layer("request-policy", prepare)
