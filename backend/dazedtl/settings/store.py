"""Atomic preferences and profiles; saved secrets are never returned to the UI."""

import json
import time
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard

from dazedtl.storage import WorkspaceError, read_versioned_json, write_json
from dazedtl.translation.files import RECORD_LIMIT

from . import effort, language_pair, opencode, openrouter, preferences, providers

# What a saved Guided run says once the connection it froze is gone
# (Settings.resume_unavailable): its Resume can only fail, and Translate
# sends its files' remaining lines with the connection selected now.
RUN_CONNECTION_REMOVED = (
    "The connection this run used was removed from Settings, so it can't be resumed. "
    "Press Translate to send what is left with your current connection and model."
)


def efforts(connection, state, configured):
    """Refuses a thinking effort Settings is saving for a model that does not
    take it (settings/effort). A choice saved before, which a model has
    stopped taking, stays saved and reads as the provider default."""
    saved = connection["model_options"] if connection else state["model_options"]
    provider = connection["provider"] if connection else None
    for model, options in configured.items():
        level = options.get("thinkingEffort")
        if (
            level is not None
            and level != saved.get(model, {}).get("thinkingEffort")
            and not effort.takes(
                provider, model, level, effort.record(connection, model)
            )
        ):
            raise ValueError(
                f"{model} doesn't take thinking effort {effort.label(level)}. "
                "Choose one of the efforts Settings offers for it."
            )


def saved_translator(workspace) -> str:
    """The translator's name saved in the profile at `workspace`, read where
    only the profile is known, such as the engine's game writes
    (engine/util/window_title); empty when none is saved or the settings
    can't be read."""
    try:
        value = json.loads(
            (Path(workspace) / "settings" / "settings.json").read_text(encoding="utf-8")
        )
        name = value["legacy"]["values"].get("translatorName", "")
    except OSError, ValueError, KeyError, TypeError, AttributeError:
        return ""
    return name if isinstance(name, str) else ""


class Settings:
    def __init__(self, workspace, adapter):
        from dazedtl.languages import DEFAULT_SOURCE

        self.adapter = adapter
        self._openrouter_prices = {}
        self.path = Path(workspace) / "settings" / "settings.json"
        self.metadata = adapter.settings_metadata()
        self.empty = {
            "version": 3,
            "revision": 0,
            # The language new games start in (settings/language_pair).
            "sourceLanguage": DEFAULT_SOURCE,
            "values": {
                key: self.metadata["values"][key] for key in ("language", "model")
            },
            "legacy": {"values": self.metadata["values"], "engines": {}, "draft": None},
            "model_options": {},
            "active": "",
            "connections": [],
            "draft": None,
        }
        if not self.path.exists():
            self._import()
        self._read()

    def _validate(self, value):
        invalid = WorkspaceError(
            "workspace_invalid",
            "Saved settings are invalid. The original file was left unchanged.",
        )
        if (
            type(value.get("revision")) is not int
            or value["revision"] < 0
            or not isinstance(value.get("legacy"), dict)
            or not isinstance(value["legacy"].get("values"), dict)
            or not isinstance(value["legacy"].get("engines"), dict)
        ):
            raise invalid
        try:
            preferences.values(value.get("values"))
            preferences.model_options(value.get("model_options"))
            if (
                language_pair.source_language(value.get("sourceLanguage"))
                != value["sourceLanguage"]
            ):
                raise invalid
        except ValueError as exc:
            raise invalid from exc
        connections = value.get("connections")
        if not isinstance(connections, list) or len(connections) > 1000:
            raise invalid
        identities, runtime_names = set(), set()
        for connection in connections:
            if not isinstance(connection, dict) or any(
                not isinstance(connection.get(key), str)
                for key in (
                    "id",
                    "name",
                    "runtime_name",
                    "endpoint",
                    "secret",
                    "model",
                    "organization",
                )
            ):
                raise invalid
            if (
                not connection["id"]
                or connection["id"] in identities
                or not connection["runtime_name"]
                or connection["runtime_name"] in runtime_names
            ):
                raise invalid
            if (
                not (
                    connection.get("provider") is None
                    or isinstance(connection.get("provider"), str)
                    and connection["provider"] in providers.PROVIDERS
                )
                or not isinstance(connection.get("protocol"), str)
                or connection["protocol"] not in providers.PROTOCOLS
                or type(connection.get("keyless")) is not bool
            ):
                raise invalid
            if not isinstance(connection.get("check"), dict) or not isinstance(
                connection.get("models"), list
            ):
                raise invalid
            verification = connection["check"]
            if not isinstance(verification.get("status"), str) or verification[
                "status"
            ] not in {
                "not_checked",
                "verified",
                "reachable",
                "failed",
                "unavailable",
                "unsupported",
            }:
                raise invalid
            if not isinstance(verification.get("message"), str) or not (
                verification.get("checkedAt") is None
                or isinstance(verification.get("checkedAt"), str)
            ):
                raise invalid
            if any(not isinstance(model, str) for model in connection["models"]):
                raise invalid
            try:
                preferences.model_options(connection.get("model_options"))
                if "catalog" in connection:
                    # Read as the check that kept it chose (providers.listing).
                    (
                        opencode
                        if providers.listing(connection) in providers.OPENCODE
                        else openrouter
                    ).validate_catalog(connection["catalog"])
                if "efforts" in connection:
                    effort.valid_list(connection["efforts"])
                if "effort_checks" in connection:
                    effort.valid_checks(connection["effort_checks"])
                if "batch_endpoints" in connection:
                    openrouter.validate_endpoints(connection["batch_endpoints"])
                host = providers.openrouter_host(connection.get("openrouter_host", ""))
                if host and connection["provider"] != "openrouter":
                    raise ValueError("Only OpenRouter connections can select a host.")
            except ValueError as exc:
                raise invalid from exc
            identities.add(connection["id"])
            runtime_names.add(connection["runtime_name"])
        if (
            not isinstance(value.get("active"), str)
            or value["active"]
            and value["active"] not in identities
        ):
            raise invalid
        draft = value.get("draft")
        if draft is not None:
            if not isinstance(draft, dict) or not isinstance(
                draft.get("connections"), dict
            ):
                raise invalid
            try:
                preferences.text(draft.get("language"), "target language")
                if "sourceLanguage" in draft:
                    language_pair.source_language(draft["sourceLanguage"])
                for identity, profile in draft["connections"].items():
                    if (
                        identity
                        and identity not in identities
                        or not isinstance(profile, dict)
                    ):
                        raise invalid
                    preferences.text(profile.get("model"), "model ID")
                    preferences.model_options(profile.get("model_options"), draft=True)
            except ValueError as exc:
                raise invalid from exc

    def _read(self):
        if (
            self.path.is_symlink()
            or self.path.exists()
            and self.path.stat().st_size > RECORD_LIMIT
        ):
            raise WorkspaceError(
                "workspace_invalid", "Choose a regular settings file below 8 MB."
            )
        return read_versioned_json(
            self.path,
            self.empty,
            {1: preferences.upgrade_v1, 2: preferences.upgrade_v2},
            self._validate,
        )

    def _write(self, value, bump=True, check=False):
        """Saves *value*, or with `check` only refuses what saving would."""
        self._validate(value)
        if bump:
            value["revision"] += 1
        if len(json.dumps(value).encode()) > RECORD_LIMIT:
            raise ValueError("Saved settings are too large.")
        if not check:
            write_json(self.path, value)

    @staticmethod
    def _connection(value, identity=None):
        selected = value["active"] if identity is None else identity
        return next(
            (item for item in value["connections"] if item["id"] == selected), None
        )

    @staticmethod
    def _revision(value, revision):
        if type(revision) is not int or value["revision"] != revision:
            raise ValueError(
                "Settings changed elsewhere. Reopen Settings before saving."
            )

    @staticmethod
    def _configured(connection) -> TypeGuard[dict[str, Any]]:
        return bool(
            connection
            and connection["provider"]
            and (connection["secret"] or connection["keyless"])
        )

    @staticmethod
    def _frozen_connection(state, name):
        """The saved connection a Guided run or Batch froze by its runtime
        name, None once it was removed: a connection added again is a new
        one with its own name, even with the same provider and key."""
        return next(
            (item for item in state["connections"] if item["runtime_name"] == name),
            None,
        )

    def resume_unavailable(self, plan):
        """Why the saved Guided run of `plan` can't resume, "" while it can:
        the connection it froze was removed from Settings, which nothing
        there can bring back, so Translate is the way on. A run that sends
        nothing (estimate, offline) needs no connection."""
        if plan.get("mode") in {"estimate", "offline"} or self._frozen_connection(
            self._read(), plan.get("key_name")
        ):
            return ""
        return RUN_CONNECTION_REMOVED

    def batch_connection(self, batch, plan):
        """Resolve the submitted account without using the current selection."""
        connection = self._frozen_connection(
            self._read(), batch.get("key_name") or plan.get("key_name")
        )
        if connection is None:
            raise ValueError(
                "The connection this Batch used was removed from Settings, so DazedTL can't read its status or collect its results. Press Translate to send what is left with your current connection and model."
            )
        if not self._configured(connection):
            raise ValueError(
                "This Batch's saved connection is unavailable. Restore that connection in Settings to read its status."
            )
        frozen = plan.get("settings", {})
        endpoint = batch.get("endpoint") or frozen.get("api")
        protocol = (
            "openai"
            if batch["provider"] in {"openrouter", "kimi"}
            else batch["provider"]
        )
        if (
            not endpoint
            or providers.route(protocol, endpoint)
            != providers.route(connection["protocol"], providers.address(connection))
            or batch["provider"] == "openrouter"
            and connection["provider"] != "openrouter"
            or connection["organization"] != frozen.get("organization", "")
        ):
            raise ValueError(
                "This Batch's saved provider, server, or organization changed. Restore its original connection before reading status."
            )
        return {
            "secret": connection["secret"],
            "keyless": connection["keyless"],
            "endpoint": endpoint,
            "organization": connection["organization"],
            **(
                {
                    "openrouterBatch": (plan.get("dazedtl_request_policy") or {}).get(
                        "openrouterBatch"
                    )
                }
                if batch["provider"] == "openrouter"
                else {}
            ),
        }

    def _import(self):
        saved, vault, draft = self.adapter.import_settings()
        state = {
            "version": 1,
            "revision": saved["revision"],
            "values": saved["values"],
            "engines": saved["engines"],
            "active": "",
            "connections": [],
            "draft": None,
        }
        for name, entry in vault["keys"].items():
            active = name == vault["active"]
            endpoint = entry["endpoint"] or (saved["values"]["api"] if active else "")
            protocol = saved["values"]["API_PROVIDER"] if active else "openai"
            if active:
                protocol, effective = self.adapter.engine_route(
                    saved["values"]["model"], protocol, endpoint
                )
                provider = providers.infer_provider(protocol, effective)
            else:
                effective = endpoint
                provider = None
                for identity, definition in providers.PROVIDERS.items():
                    if identity != "custom" and providers.route(
                        definition["protocol"], endpoint
                    ) == providers.route(
                        definition["protocol"], definition["endpoint"]
                    ):
                        protocol = definition["protocol"]
                        provider = identity
                        break
            try:
                providers.endpoint(endpoint)
            except ValueError:
                provider = None
            if protocol == "anthropic" and provider == "custom":
                provider = None
            if entry["keyless"] and provider and endpoint:
                provider = "custom"
            if provider and provider != "custom":
                endpoint = ""
            connection = {
                "id": uuid.uuid4().hex,
                "runtime_name": name,
                "name": name,
                "provider": provider,
                "protocol": protocol,
                "endpoint": endpoint,
                "secret": entry["secret"],
                "keyless": entry["keyless"],
                "organization": saved["values"].get("organization", "")
                if active
                else "",
                "model": saved["values"]["model"] if active else "",
                "check": providers.unchecked(),
                "models": [],
            }
            state["connections"].append(connection)
            if active:
                state["active"] = connection["id"]
        if draft:
            values = deepcopy(draft["values"])
            model = values.pop("model", state["values"]["model"])
            for key in ("api", "API_PROVIDER", "organization"):
                values.pop(key, None)
            state["draft"] = {
                "values": values,
                "engines": draft["engines"],
                "models": {state["active"]: model},
            }
        state = preferences.upgrade_v2(preferences.upgrade_v1(state))
        state["version"] = 3
        self._write(state, bump=False)

    def _values(self, state):
        values = {
            **self.metadata["values"],
            **state["legacy"]["values"],
            **state["values"],
        }
        connection = self._connection(state)
        if connection:
            values.update(
                model=connection["model"],
                API_PROVIDER=connection["protocol"],
                api=providers.address(connection),
                organization=connection["organization"],
            )
        return values

    def game_update(self, state=None):
        """Where players' GameUpdate downloads patches, for every game; each
        game adds its own repository."""
        values = self._values(state or self._read())
        forge = values.get("gameUpdateForge", "gitlab")
        return {
            # GameUpdate names the Gitea API forgejo; earlier versions saved gitea.
            "forge": "forgejo" if forge == "gitea" else forge,
            "host": values.get("gameUpdateHost", ""),
            "username": values.get("gameUpdateUsername", ""),
            "branch": values.get("gameUpdateBranch", "main"),
        }

    def translator(self, state=None):
        """The translator's name for translated games' window titles; empty
        leaves every game's own title (engine/util/window_title)."""
        return self._values(state or self._read()).get("translatorName", "")

    def save_publishing(self, revision, values):
        """Saves Settings' Publishing tab: GameUpdate's defaults and the
        translator's name."""
        state = self._read()
        self._revision(state, revision)
        translator = (
            values.pop("translator", None) if isinstance(values, dict) else None
        )
        if not isinstance(translator, str) or len(translator) > 2000:
            raise ValueError("Enter the translator name as short text.")
        translator = " ".join(translator.split())
        if len(translator) > 80:
            raise ValueError("Enter a translator name of up to 80 characters.")
        checked = self.adapter.check_game_update(values)
        state["legacy"]["values"].update(
            gameUpdateForge=checked["forge"],
            gameUpdateHost=checked["host"],
            gameUpdateUsername=checked["username"],
            gameUpdateBranch=checked["branch"],
            translatorName=translator,
        )
        self._write(state)
        return self.describe()

    def _preferences(self, state):
        """The saved preferences Settings edits, as a draft would hold them."""
        values = {key: self._values(state)[key] for key in ("language", "model")}
        values["sourceLanguage"] = state["sourceLanguage"]
        selected = self._connection(state)
        return {
            "values": values,
            "modelOptions": deepcopy(
                selected["model_options"] if selected else state["model_options"]
            ),
        }

    def _pending(self, state):
        """The active connection's draft, or None when it changes nothing.

        Drafts belong to one connection. Another connection's draft, or one an
        earlier version left for a connection that no longer exists, is not a
        pending edit here; only a changed shared language would be. A draft
        that matches the saved values leaves Settings nothing to save or
        revert, so it must not block switching models either.
        """
        draft = state["draft"]
        if not draft:
            return None
        saved = self._preferences(state)
        profile = draft["connections"].get(state["active"])
        pending = {
            "values": {
                "language": draft["language"],
                "model": profile["model"] if profile else saved["values"]["model"],
                "sourceLanguage": draft.get(
                    "sourceLanguage", saved["values"]["sourceLanguage"]
                ),
            },
            "modelOptions": deepcopy(
                profile["model_options"] if profile else saved["modelOptions"]
            ),
        }
        return None if pending == saved else pending

    def describe(self):
        state = self._read()
        saved = self._preferences(state)
        update = self.game_update(state)
        connections = []
        for item in state["connections"]:
            # Incomplete imported entries stay recoverable, but unsafe old URL
            # query strings are never reflected into the renderer.
            try:
                endpoint = providers.endpoint(item["endpoint"])
            except ValueError:
                endpoint = ""
            connections.append(
                {
                    key: item[key]
                    for key in (
                        "id",
                        "name",
                        "provider",
                        "protocol",
                        "keyless",
                        "model",
                        "organization",
                        "check",
                        "models",
                    )
                }
                | {
                    "endpoint": endpoint,
                    "check": {
                        key: item["check"][key]
                        for key in ("status", "message", "checkedAt")
                    },
                    "has_secret": bool(item["secret"]),
                    "openrouter_host": item.get("openrouter_host", ""),
                    "needsSetup": not self._configured(item),
                }
            )
        result = {
            "revision": state["revision"],
            "values": saved["values"],
            "modelOptions": saved["modelOptions"],
            "defaultEntriesPerRequest": preferences.DEFAULT_ENTRIES_PER_REQUEST,
            "defaultOutputTokens": preferences.DEFAULT_OUTPUT_TOKENS,
            "defaultBatchInputTokens": preferences.DEFAULT_BATCH_INPUT_TOKENS,
            "activeConnectionId": state["active"],
            "connections": connections,
            "providers": [
                {
                    "id": name,
                    "label": definition["label"],
                    **({"plan": definition["plan"]} if "plan" in definition else {}),
                    "connectionName": providers.connection_name(name),
                    "protocol": definition["protocol"],
                    "defaultEndpoint": definition["endpoint"],
                    "keyless": definition.get("keyless", False),
                }
                for name, definition in providers.PROVIDERS.items()
            ],
            "checksEnabled": self.adapter.allow_providers,
            "publishing": {
                "forge": update["forge"],
                "host": update["host"],
                "owner": update["username"],
                "branch": update["branch"],
                "translator": self.translator(state),
            },
        }
        pending = self._pending(state)
        if pending:
            result["draft"] = pending
        return result

    def ready(self):
        connection = self._connection(self._read())
        return self._configured(connection) and bool(connection["model"].strip())

    def language(self):
        """The target language, which needs no connection or model prices."""
        return self._read()["values"]["language"]

    def source_language(self):
        """The language new games start in."""
        return self._read()["sourceLanguage"]

    def convert_quotes(self):
        """Whether translations write corner brackets as quotes, the
        convertQuotes setting Guided's engine reads (on by default)."""
        value = self._values(self._read()).get("convertQuotes", True)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"true", "1", "yes"}

    def guided_configuration(
        self, mode, *, cached_only=False, unpriced=False, pair=None
    ):
        """A Guided run's frozen settings, translating between the game's
        language *pair* (settings/language_pair), Japanese into Settings'
        target when none is given."""
        from .execution import configuration

        state = self._read()
        pair = pair or language_pair.default(self)
        return {
            **configuration(
                self, mode, cached_only=cached_only, unpriced=unpriced, pair=pair
            ),
            "engine_settings": language_pair.frozen(self._values(state), pair),
            "stateGrouping": "compatible-states-v1",
            **preferences.FROZEN_POLICIES,
        }

    def connection_summary(self):
        from .execution import connection_summary

        return connection_summary(self)

    def translation_defaults(self):
        state = self._read()
        values = self._values(state)
        active = self._connection(state)
        if active and not self._configured(active):
            values["model"] = ""
        result = self.adapter.provider_defaults(values)
        if active and active["provider"] == "openrouter" and values["model"]:
            # While whether it runs Batch isn't read yet, Batch stays the
            # default, as a chosen Batch stays Batch (openrouter.Unread).
            available = openrouter.batch(active, values["model"])
            result.update(
                batch_supported=available.supported,
                batch_reason=available.reason,
                batch_looked_up=available.looked_up,
                default_mode=(
                    "batch"
                    if available.supported or not available.looked_up
                    else "translate"
                )
                if self.adapter.allow_providers
                else "estimate",
            )
        elif (
            active
            and active["provider"] == "kimi"
            and values["model"]
            and not result["batch_supported"]
        ):
            result["batch_reason"] = "Kimi's Batch runs only K2.6 and K2.7 Code."
        elif providers.own_api("openrouter", values.get("api", "")):
            result.update(
                batch_supported=False,
                batch_reason="Choose the OpenRouter connection preset for Batch.",
                default_mode="translate"
                if self.adapter.allow_providers
                else "estimate",
            )
        return result

    def model_defaults(
        self, connection_id, model, *, cached_only=False, batch_endpoints=None
    ):
        """The rates, output allowance and efforts Settings shows for *model*
        on the active connection, with the note its rates need on a route
        priced by the hour (provider_costs time_price_note)."""
        state = self._read()
        if connection_id != state["active"]:
            raise ValueError("The active connection changed. Reopen Settings.")
        active = self._connection(state)
        value = self.connection_defaults(
            active, model, cached_only=cached_only, batch_endpoints=batch_endpoints
        )
        if active and value:
            from util.provider_costs import time_price_note, time_priced_route

            note = time_price_note(time_priced_route(providers.address(active), model))
            if note:
                value = {**value, "rateNote": note}
        return value

    def connection_defaults(
        self, active, model, *, cached_only=False, batch_endpoints=None
    ):
        """The rates, output allowance and efforts of *model* on the saved
        connection *active*, which needn't be the active one."""
        if active and active["provider"] == "openrouter":
            if batch_endpoints is not None:
                active = {**active, "batch_endpoints": batch_endpoints}
            value = openrouter.describe(active, model)
            cached = self._openrouter_prices.get(
                (active["id"], model, active.get("openrouter_host", ""))
            )
            if cached:
                value.update(
                    {key: item for key, item in cached[1].items() if key != "host"},
                    stale=time.monotonic() - cached[0] > 600,
                )
            return {
                **value,
                "thinkingEffort": effort.describe(
                    "openrouter",
                    model,
                    effort.record(active, model),
                    effort.kept(active),
                ),
            }
        if active and providers.free(active["provider"]):
            # A server that bills nothing (LM Studio) prices every model at
            # 0, with no lookup, so estimates never ask for its rates.
            return {
                "model": model,
                "inputRate": 0,
                "outputRate": 0,
                "source": "free",
                "updatedAt": None,
                "stale": False,
                "thinkingEffort": self._effort(active, model),
            }
        if active and active["provider"] in providers.OPENCODE:
            return {
                **opencode.describe(active, model),
                "thinkingEffort": self._effort(active, model),
            }
        if cached_only:
            cached = getattr(
                getattr(self.adapter, "model_defaults", None), "cached", None
            )
            return cached(model) if cached is not None else {}
        return {
            **self.adapter.model_defaults.describe(model),
            "thinkingEffort": self._effort(active, model),
        }

    @staticmethod
    def _effort(connection, model) -> dict[str, Any]:
        """The efforts Settings offers for *model* on *connection*
        (settings/effort describe), with the checks it offers where a level
        is offered only once a check passed it."""
        provider = connection["provider"] if connection else None
        value: dict[str, Any] = dict(
            effort.describe(
                provider,
                model,
                effort.record(connection, model),
                effort.kept(connection),
            )
        )
        if connection and effort.checkable(provider, model):
            saved = connection.get("effort_checks", {}).get(effort.model_id(model), {})
            value["check"] = {
                "levels": [
                    {
                        "value": level,
                        "label": effort.label(level),
                        "sends": effort.sent(provider, model, level),
                    }
                    for level in effort.LEVELS
                ],
                "results": [
                    {"value": level, "label": effort.label(level), **saved[level]}
                    for level in effort.LEVELS
                    if level in saved
                ],
                "replyTokens": providers.CHECK_TOKENS,
                "local": providers.local(providers.address(connection)),
            }
        return value

    def check_effort(self, connection_id, model, level):
        """Sends, on the user's click, the one short request that checks
        whether the active connection's server takes *level* for *model*, a
        model whose efforts nothing else describes (settings/effort
        checkable), and saves what it said: a level it accepted is offered
        for runs, one it refused shows the reason. A request that could not
        say either saves nothing and fails with its reason."""
        if not self.adapter.allow_providers:
            raise ValueError("Effort checks are unavailable in offline mode.")
        state = self._read()
        if connection_id != state["active"]:
            raise ValueError("The active connection changed. Reopen Settings.")
        connection = self._connection(state)
        if not self._configured(connection):
            raise ValueError("Choose the provider and save this connection first.")
        model = preferences.text(model, "model ID", required=True)
        if len(effort.model_id(model)) > 200:
            # Saved checks keep model IDs of at most 200 characters.
            raise ValueError("Model IDs over 200 characters can't be checked.")
        if effort.checked(level) is None:
            raise ValueError("Choose a thinking effort to check.")
        if not effort.checkable(connection["provider"], model):
            raise ValueError(
                "DazedTL already knows which thinking efforts this model takes."
            )
        result = providers.check_effort(connection, model, level, effort.trial(level))
        if result["status"] == "failed":
            raise ValueError(result["message"])
        # Sent outside the app lock, so it saves under it: a run's worker
        # thread may mark a check refused meanwhile (refused_in_run).
        with self.adapter.lock:
            current = self._read()
            latest = self._connection(current, connection_id)
            if not latest or any(
                latest.get(key) != connection.get(key)
                for key in (
                    "provider",
                    "protocol",
                    "endpoint",
                    "keyless",
                    "organization",
                )
            ):
                raise ValueError(
                    "The connection changed while checking it. Check the effort again."
                )
            self._keep_check(
                current,
                latest,
                model,
                level,
                result["status"] == "accepted",
                result["message"],
            )
        return self._effort(latest, model)

    def _keep_check(self, state, connection, model, level, passed, message):
        """Saves one check's outcome for *connection* in *state*."""
        connection["effort_checks"] = effort.keep_check(
            connection.get("effort_checks", {}),
            model,
            level,
            passed,
            message,
            datetime.now(UTC).isoformat(),
        )
        self._write(state, bump=False)

    def refused_in_run(self, run):
        """Saves a failed run's refusal of its thinking effort as a refused
        check, so Settings stops offering a level a check passed once the
        server refuses it in a run. *run* is what the run froze: its
        connection (``connection_id``, or Guided's ``key_name``),
        ``protocol``, ``endpoint``, ``organization``, ``model`` and
        ``thinkingEffort``, with the ``message`` it ended with and when it
        ended (``ended``, ISO 8601). Only a run that ended with the effort's
        own refusal (settings/effort rejection) counts, and only on the
        connection, address and organization it ran on while a check there,
        saved before the run ended, still holds that level passed: a run is
        reported again after a restart, and a later check stands. The frozen
        run itself never changes."""
        model, level = run.get("model"), run.get("thinkingEffort")
        if (
            level not in effort.LEVELS
            or not isinstance(model, str)
            or run.get("message") != effort.rejection(model, level)
        ):
            return
        try:
            ended = datetime.fromisoformat(run["ended"])
        except KeyError, TypeError, ValueError:
            return
        if ended.tzinfo is None:
            return
        try:
            state = self._read()
        except OSError, ValueError:
            return  # The run's own outcome stands; Settings reports its file.
        connection = next(
            (
                item
                for item in state["connections"]
                if item["id"] == run.get("connection_id")
                or item["runtime_name"] == run.get("key_name")
            ),
            None,
        )
        if (
            not connection
            or connection["organization"] != run.get("organization", "")
            or providers.route(connection["protocol"], providers.address(connection))
            != providers.route(run.get("protocol"), run.get("endpoint") or "")
        ):
            return
        saved = (
            connection.get("effort_checks", {})
            .get(effort.model_id(model), {})
            .get(level, {})
        )
        try:
            checked = datetime.fromisoformat(saved["checkedAt"])
        except KeyError, TypeError, ValueError:
            return
        if not saved.get("passed") or checked.tzinfo is None or checked >= ended:
            return
        try:
            self._keep_check(
                state,
                connection,
                model,
                level,
                False,
                "Refused during a translation run. Check it again once the server takes it.",
            )
        except OSError, ValueError:
            pass  # The run's own outcome stands; the check stays as it was.

    def batch_lookup(self, *, connection_id=None, model=None):
        """Select a targeted endpoint read; observations never call this."""
        active = self._connection(self._read())
        if connection_id is not None and connection_id != (
            active["id"] if active else ""
        ):
            raise ValueError("The active connection changed. Reopen Settings.")
        if (
            not active
            or active["provider"] != "openrouter"
            or not self.adapter.allow_providers
            or not self._configured(active)
            or active["check"]["status"] != "verified"
        ):
            return None
        model = (
            active["model"]
            if model is None
            else preferences.text(model, "model ID", required=True)
        )
        if not model or not openrouter.batch(active, model).endpoints_due:
            return None
        return {"connection": active, "model": model}

    def retain_batch_endpoints(self, lookup, endpoints, *, persist):
        state = self._read()
        active, previous = self._connection(state), lookup["connection"]
        keys = (
            "id",
            "provider",
            "protocol",
            "endpoint",
            "secret",
            "keyless",
            "organization",
            "model",
            "openrouter_host",
            "check",
            "catalog",
            "batch_endpoints",
        )
        if not active or any(active.get(key) != previous.get(key) for key in keys):
            if persist:
                return None  # A completed save must not overwrite a newer selection.
            raise ValueError(
                "The connection or model changed while checking Batch support. Try again."
            )
        openrouter.validate_endpoints(endpoints)
        if endpoints.get("model") != lookup["model"] or endpoints.get(
            "host"
        ) != active.get("openrouter_host", ""):
            raise ValueError(
                "The Batch endpoints do not match the selected model and host."
            )
        if persist:
            if lookup["model"] != active["model"]:
                raise ValueError("Only the saved model can retain Batch availability.")
            active["batch_endpoints"] = endpoints
            self._write(state, bump=False)
        return endpoints

    def pricing_lookup(
        self, *, connection_id=None, model=None, explicit=False, any_connection=False
    ):
        """Choose an optional public read while the caller holds the app lock.
        With *any_connection*, *connection_id* names a saved connection that
        needn't be the active one, as a model comparison adds models."""
        state = self._read()
        active = self._connection(state, connection_id if any_connection else None)
        if (
            not active
            or active["provider"] != "openrouter"
            or not self.adapter.allow_providers
        ):
            return None
        if connection_id is not None and connection_id != active["id"]:
            raise ValueError("The active connection changed. Reopen Settings.")
        model = (
            active["model"]
            if model is None
            else preferences.text(model, "model ID", required=True)
        )
        if not model:
            return None
        options = active["model_options"].get(model, preferences.DEFAULT_OPTIONS)
        if not explicit and options["pricing"] == "custom":
            return None
        known = self.connection_defaults(active, model)
        if (
            known["inputRate"] is not None
            and known["outputRate"] is not None
            and not known["stale"]
        ):
            return None
        return {
            "connection": {
                key: active.get(key, "")
                for key in (
                    "id",
                    "provider",
                    "protocol",
                    "endpoint",
                    "model",
                    "openrouter_host",
                )
            },
            "model": model,
            "host": active.get("openrouter_host", ""),
            "anyConnection": any_connection,
        }

    def pricing_selection(self, lookup):
        """The connection a lookup read prices for, refusing one that changed
        since; only a model comparison's may be other than the active one."""
        state = self._read()
        active = self._connection(
            state, lookup["connection"]["id"] if lookup["anyConnection"] else None
        )
        if not active or any(
            active.get(key, "") != value for key, value in lookup["connection"].items()
        ):
            raise ValueError(
                "The connection or model changed while reading prices. Try again with the current selection."
            )
        return active

    def retain_prices(self, lookup, prices):
        """A late lookup cannot replace another connection/model's defaults."""
        active = self.pricing_selection(lookup)
        if prices["model"] != lookup["model"] or prices["host"] != lookup["host"]:
            raise ValueError(
                "The returned prices do not match the selected model and host."
            )
        key = (active["id"], lookup["model"], lookup["host"])
        self._openrouter_prices.pop(key, None)
        self._openrouter_prices[key] = (time.monotonic(), deepcopy(prices))
        while len(self._openrouter_prices) > 64:
            self._openrouter_prices.pop(next(iter(self._openrouter_prices)))

    @staticmethod
    def _clear_draft(state, connection_id):
        profiles = (state["draft"] or {}).get("connections", {})
        profiles.pop(connection_id, None)
        state["draft"] = (
            {
                "language": state["values"]["language"],
                "sourceLanguage": state["sourceLanguage"],
                "connections": profiles,
            }
            if profiles
            else None
        )

    def save(self, revision, connection_id, values, model_options):
        state = self._read()
        self._revision(state, revision)
        if connection_id != state["active"]:
            raise ValueError(
                "The active connection changed. Review its preferences before saving."
            )
        self._set_preferences(state, values, model_options)
        self._clear_draft(state, connection_id)
        self._write(state)
        return self.describe()

    def use_model(self, revision, connection_id, model, options=None, check=False):
        """Makes a saved connection the active one and `model` its model,
        with `options` changing that model's options, checked as save checks
        them and written at once, so a refusal switches nothing; `check`
        only checks, so that only a failing disk can refuse the write after."""
        state = self._read()
        self._revision(state, revision)
        if self._pending(state):
            raise ValueError(
                "Save or discard your Settings changes before switching models."
            )
        if not self._configured(self._connection(state, connection_id)):
            raise ValueError("That connection is no longer set up in Settings.")
        state["active"] = connection_id
        saved = self._preferences(state)
        model_options = saved["modelOptions"]
        if options:
            model_options[model] = {
                **(model_options.get(model) or deepcopy(preferences.DEFAULT_OPTIONS)),
                **options,
            }
        self._set_preferences(state, {**saved["values"], "model": model}, model_options)
        self._clear_draft(state, connection_id)
        self._write(state, check=check)
        return None if check else self.describe()

    def _set_preferences(self, state, values, model_options):
        """Sets the active connection's preferences in `state`, refusing
        what Settings can't save."""
        connection = self._connection(state)
        normalized, source = preferences.chosen(
            values, connection=connection is not None
        )
        if (
            connection
            and connection["provider"] == "openrouter"
            and ":batch" in normalized["model"]
        ):
            raise ValueError(
                "Save the base OpenRouter model ID, then choose Batch as the translation method."
            )
        if connection:
            providers.validate_model_name(
                normalized["model"], providers.address(connection)
            )
        configured = preferences.model_options(model_options)
        efforts(connection, state, configured)
        problem = language_pair.problem(source, normalized["language"])
        if problem:
            raise ValueError(problem)
        state["sourceLanguage"] = source
        state["values"]["language"] = normalized["language"]
        if connection:
            connection.update(model=normalized["model"], model_options=configured)
        else:
            state["values"]["model"] = normalized["model"]
            state["model_options"] = configured

    def draft(self, revision, connection_id, values, model_options):
        state = self._read()
        self._revision(state, revision)
        if connection_id != state["active"]:
            raise ValueError(
                "The active connection changed. Reopen Settings before editing its preferences."
            )
        _values, source = preferences.chosen(values, draft=True)
        preferences.model_options(model_options, draft=True)
        if len(json.dumps([values, model_options])) > 100000:
            raise ValueError("Preferences draft is too large.")
        profiles = (state["draft"] or {}).get("connections", {})
        profiles[connection_id] = {
            "model": values["model"],
            "model_options": model_options,
        }
        state["draft"] = {
            "language": values["language"],
            "sourceLanguage": source,
            "connections": profiles,
        }
        # An edit changed back is no draft; keeping it would outlive the saved
        # values it matched.
        if not self._pending(state):
            self._clear_draft(state, connection_id)
        self._write(state, bump=False)
        return {"saved": True}

    def revert(self, revision, connection_id):
        state = self._read()
        self._revision(state, revision)
        if connection_id != state["active"]:
            raise ValueError(
                "The active connection changed. Reopen Settings before reverting."
            )
        self._clear_draft(state, connection_id)
        self._write(state, bump=False)
        return self.describe()

    def select(self, revision, connection_id):
        state = self._read()
        self._revision(state, revision)
        if not self._connection(state, connection_id):
            raise ValueError("Choose a saved connection.")
        state["active"] = connection_id
        self._write(state)
        return self.describe()

    def connection_usage(self, connection_id):
        """Unfinished saved runs that need this connection to resume or collect."""
        from dazedtl.compatibility.preparations import temporary

        connection = self._connection(self._read(), connection_id)
        if connection is None:
            raise ValueError("That saved connection is no longer available.")
        # Live runs block every settings change, so a counted run is one that
        # stopped, failed or was interrupted.
        unfinished = 0
        for identity, job in list(self.adapter.manual.jobs.items()):
            # Estimates and offline runs never call a provider, and unapproved
            # preparations are discarded rather than resumed.
            if (
                job.get("mode") not in {"translate", "batch", "speakers"}
                or job.get("status") in {"complete", "canceled"}
                or temporary(job)
            ):
                continue
            try:
                plan = self.adapter.saved_run_configuration(identity)
            except ValueError, OSError:
                continue
            if plan.get("key_name") == connection["runtime_name"]:
                unfinished += 1
        return {"unfinished": unfinished}

    def remove_connection(self, revision, connection_id, unfinished):
        """Forget a connection and its key; unfinished runs that used it stay saved."""
        state = self._read()
        self._revision(state, revision)
        usage = self.connection_usage(connection_id)
        # The user confirmed a specific count of runs this strands; a change
        # since then needs a new review.
        if type(unfinished) is not int or unfinished != usage["unfinished"]:
            raise ValueError(
                "The runs that used this connection changed. Review the removal again."
            )
        state["connections"] = [
            item for item in state["connections"] if item["id"] != connection_id
        ]
        if state["active"] == connection_id:
            state["active"] = (
                state["connections"][0]["id"] if state["connections"] else ""
            )
        if state["draft"]:
            state["draft"]["connections"].pop(connection_id, None)
        self._write(state)
        # The engine's derived key cache must not keep the removed key.
        self.prepare_engine()
        return self.describe()

    def save_connection(
        self,
        revision,
        provider,
        connection_id="",
        name="",
        secret="",
        endpoint="",
        keyless=False,
        protocol="openai",
        organization="",
        reuse_secret=False,
        openrouter_host=None,
    ):
        state = self._read()
        self._revision(state, revision)
        if (
            not isinstance(provider, str)
            or provider not in providers.PROVIDERS
            or not isinstance(protocol, str)
            or protocol not in providers.PROTOCOLS
        ):
            raise ValueError("Choose a supported provider.")
        if (
            any(not isinstance(value, str) for value in (name, secret, organization))
            or len(name) > 100
            or len(secret) > 16000
            or len(organization) > 200
            or type(keyless) is not bool
            or type(reuse_secret) is not bool
        ):
            raise ValueError("Invalid connection details.")
        old = self._connection(state, connection_id) if connection_id else None
        if connection_id and old is None:
            raise ValueError("That saved connection is no longer available.")
        host = (
            providers.openrouter_host(
                openrouter_host
                if openrouter_host is not None
                else (old or {}).get("openrouter_host", "")
            )
            if provider == "openrouter"
            else ""
        )
        endpoint = providers.endpoint(endpoint)
        if provider != "custom":
            protocol = providers.PROVIDERS[provider]["protocol"]
            endpoint = ""
            # A preset's server takes a key unless it declares none (LM Studio).
            keyless = providers.PROVIDERS[provider].get("keyless", False)
        elif not endpoint or protocol == "anthropic":
            raise ValueError(
                "Enter an OpenAI-compatible server URL. Use the Anthropic provider for its native API."
            )
        # Only OpenAI's API, or a server standing in for it, has organizations.
        if protocol != "openai" or provider not in {"openai", "custom"}:
            organization = ""
        if any(ord(char) < 32 for char in secret + organization):
            raise ValueError(
                "API keys and organization IDs must be single-line values."
            )
        new = {
            "provider": provider,
            "protocol": protocol,
            "endpoint": endpoint,
            "organization": organization.strip(),
            "keyless": keyless,
            "openrouter_host": host,
        }
        same_route = old and providers.route(
            old["protocol"], providers.address(old)
        ) == providers.route(protocol, providers.address(new))
        secret = secret.strip()
        if keyless:
            secret = ""
        elif not secret:
            if (
                old
                and old["secret"]
                and (old["provider"] and same_route or reuse_secret)
            ):
                secret = old["secret"]
            else:
                raise ValueError("Enter the API key for this provider or server.")
        if not secret and not keyless:
            raise ValueError("Enter an API key.")
        name = name.strip()
        used = {
            item["name"].casefold()
            for item in state["connections"]
            if item["id"] != connection_id
        }
        if not name:
            base = providers.connection_name(provider)
            name, suffix = base, 2
            while name.casefold() in used:
                name = f"{base} {suffix}"
                suffix += 1
        if name.casefold() in used and (not old or name != old["name"]):
            raise ValueError("That connection name is already in use.")
        identity = old["id"] if old else uuid.uuid4().hex
        unchanged = (
            old
            and same_route
            and old["secret"] == secret
            and old["keyless"] == keyless
            and old["organization"] == organization.strip()
        )
        record = {
            **new,
            "id": identity,
            "name": name,
            "secret": secret,
            "runtime_name": old["runtime_name"] if old else "connection-" + identity,
            "model": old["model"] if old and same_route else "",
            "model_options": old["model_options"] if old and same_route else {},
            "check": old["check"] if old and unchanged else providers.unchecked(),
            "models": old["models"] if old and unchanged else [],
            **(
                {"catalog": old.get("catalog", {})}
                if unchanged
                and old
                and (provider == "openrouter" or provider in providers.OPENCODE)
                else {}
            ),
            **(
                {"batch_endpoints": old.get("batch_endpoints", {})}
                if unchanged and old and provider == "openrouter"
                else {}
            ),
            **(
                {"efforts": old["efforts"]}
                if unchanged and old and "efforts" in old
                else {}
            ),
            # A check speaks for the server it reached: another address or
            # provider clears it, as the model options it unlocks.
            **(
                {"effort_checks": old["effort_checks"]}
                if old
                and same_route
                and old["provider"] == provider
                and "effort_checks" in old
                else {}
            ),
        }
        state["connections"] = (
            [
                record if item["id"] == identity else item
                for item in state["connections"]
            ]
            if old
            else [*state["connections"], record]
        )
        if old and not same_route and state["draft"]:
            state["draft"]["connections"].pop(identity, None)
        state["active"] = identity
        self._write(state)
        return self.describe()

    def openrouter_hosts(self, model=""):
        if not self.adapter.allow_providers:
            raise ValueError("Host lookup is disabled in offline mode.")
        return providers.openrouter_hosts(model)

    def check_connection(self, revision, connection_id):
        if not self.adapter.allow_providers:
            raise ValueError("Connection checks are disabled in offline mode.")
        state = self._read()
        self._revision(state, revision)
        connection = self._connection(state, connection_id)
        if not self._configured(connection):
            raise ValueError("Choose the provider and save this connection first.")
        result = providers.check(connection)
        current = self._read()
        latest = self._connection(current, connection_id)
        if not latest or any(
            latest.get(key) != connection.get(key)
            for key in (
                "provider",
                "protocol",
                "endpoint",
                "secret",
                "keyless",
                "organization",
                "openrouter_host",
                "model",
            )
        ):
            raise ValueError(
                "The connection changed while checking it. Check it again."
            )
        latest["check"] = result["check"]
        if result["models"] is not None:
            latest["models"] = result["models"]
        if "efforts" in result:
            latest["efforts"] = result["efforts"]
        if "batch_endpoints" in result:
            latest["batch_endpoints"] = result["batch_endpoints"]
        if "catalog" in result:
            latest["catalog"] = result["catalog"]
            # A new authenticated catalog supersedes earlier public quotes.
            self._openrouter_prices = {
                key: value
                for key, value in self._openrouter_prices.items()
                if key[0] != connection_id
            }
        self._write(current, bump=False)
        return self.describe()

    def prepare_engine(self, mode=None, resume=None, pair=None):
        """Writes the engine's settings before an engine action. A new run in
        *mode* passes the new-run checks and freezes its request policy
        (execution.request_policy), translating between the game's language
        *pair* (settings/language_pair); a *resume* keeps everything its run
        froze, so it takes neither and only needs its own connection."""
        if resume is not None and (mode or pair is not None):
            raise TypeError("A resumed run keeps the mode and languages it froze.")
        self.adapter.manual.request_policy = None
        state = self._read()
        active = self._connection(state)
        if mode and active and not self._configured(active):
            raise ValueError(
                "Finish setting up the active connection in Settings before starting a run."
            )
        if mode and active and not active["model"].strip():
            raise ValueError(
                "Choose a model in Settings > Preferences before starting a run."
            )
        if mode in {"translate", "batch"} and not self._configured(active):
            raise ValueError("Save an API connection in Settings before translating.")
        values = self._values(state)
        if pair is not None:
            values = language_pair.frozen(values, pair)
        if not values["model"]:
            values["model"] = state["values"]["model"]
        policy = None
        if mode:
            from .execution import request_policy

            # A Batch whose policy no lookup could read waits for it before
            # anything else is checked or priced (openrouter.frozen).
            policy = request_policy(self, mode)
            if mode == "batch" and not self.translation_defaults()["batch_supported"]:
                raise ValueError(
                    "This connection does not support provider batch jobs."
                )
            values.update(batchsize=policy["entriesPerRequest"])
        vault = {
            "active": active["runtime_name"] if self._configured(active) else "",
            "keys": {
                item["runtime_name"]: {
                    "secret": item["secret"],
                    "endpoint": providers.address(item)
                    if item["provider"]
                    else item["endpoint"],
                    "keyless": item["keyless"],
                }
                for item in state["connections"]
            },
        }
        if resume:
            key_name = resume["key_name"]
            connection = self._frozen_connection(state, key_name)
            # A saved offline test run used no connection; resuming it ends in
            # the run's own refusal, not a connection error.
            if resume["mode"] not in {"estimate", "offline"}:
                if connection is None:
                    raise ValueError(RUN_CONNECTION_REMOVED)
                if not self._configured(connection):
                    raise ValueError(
                        "Configure the saved run's connection in Settings before resuming."
                    )
                frozen = resume["settings"]
                expected = self.adapter.engine_route(
                    frozen["model"], frozen["API_PROVIDER"], frozen["api"]
                )
                actual = self.adapter.engine_route(
                    frozen["model"],
                    connection["protocol"],
                    providers.address(connection),
                )
                if expected != actual or connection["organization"] != frozen.get(
                    "organization", ""
                ):
                    raise ValueError(
                        "This connection's provider, server, or organization changed. Restore the saved run's original connection before resuming."
                    )
                # A run saved before Settings refused such a name.
                providers.validate_model_name(
                    frozen["model"], frozen["api"], created=True
                )
                vault["keys"][key_name]["endpoint"] = frozen["api"]
        self.adapter.manual.request_policy = policy
        self.adapter.install_settings(
            state["revision"], values, state["legacy"]["engines"], vault
        )
