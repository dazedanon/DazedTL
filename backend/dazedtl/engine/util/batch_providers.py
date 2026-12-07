"""Provider adapters for asynchronous translation batches.

The translation pipeline consumes one small, provider-neutral shape.  Native
Anthropic uses Message Batches; OpenAI, Gemini, Kimi and Mistral use
OpenAI-compatible JSONL Chat Completions batches.  Gemini intentionally uses the
Google Files API for upload/download because those two operations are not
exposed by Google's OpenAI compatibility layer, and Mistral runs its files as
Batch jobs of its own (_MistralJobs).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Mapping
from urllib.parse import quote

from util import system
from util import extensions
from util.provider_costs import is_claude_model, is_openai_model, on_anthropic_api

# Each provider's own API, where its key goes when no address is set and
# where a Batch recorded without one was sent.
from dazedtl.settings.providers import OWN_APIS


PROVIDER_ANTHROPIC = "anthropic"
PROVIDER_OPENAI = "openai"
PROVIDER_GEMINI = "gemini"
PROVIDER_KIMI = "kimi"
PROVIDER_MISTRAL = "mistral"

# Kimi K3 has no Batch API.
# https://platform.kimi.ai/docs/guide/use-batch-api
KIMI_BATCH_MODELS = frozenset({"kimi-k2.6", "kimi-k2.7-code"})


TERMINAL_OPENAI_STATUSES = frozenset({
    "completed", "failed", "expired", "cancelled",
})


class BatchProviderJobError(RuntimeError):
    """Raised when a provider batch ends without consumable output."""

    def __init__(self, batch_id: str, api_status: str, errors=None) -> None:
        self.batch_id = str(batch_id or "")
        self.api_status = str(api_status or "unknown")
        self.errors = list(errors or [])
        details = "; ".join(
            str(item.get("message") or item.get("code") or "provider error")
            for item in self.errors
        )
        message = f"Batch {self.batch_id or '<unknown>'} ended with status {self.api_status}."
        if details:
            message = f"{message} {details}"
        super().__init__(message)


class BatchNotSendable(RuntimeError):
    """A Batch call refused before anything is sent, such as a new Batch
    (submission_client) or a Gemini Batch's files without google-genai,
    whose message is DazedTL's own: it says what to fix and names no key or
    address, so it reaches the user as written."""


def _route(api_url: str | None, api_provider: str | None) -> tuple[str, str]:
    """A route's server address and protocol, the engine's settings when
    none is given."""
    address = (os.getenv("api", "") if api_url is None else str(api_url or "")).strip()
    provider = (os.getenv("API_PROVIDER", "openai") if api_provider is None
                else str(api_provider or "openai")).strip().lower()
    return address, provider


def on_gemini_api(address: str | None) -> bool:
    """Whether a Gemini request to *address* reaches Google's own API
    (settings/providers on_own_api). The only address a Gemini Batch runs
    at: its files move through Google's own Files API, which no other
    server's address names, with its key (_gemini_files), so a Custom
    Gemini-compatible proxy is offered no Batch (detect_batch_provider) and
    one is refused before its key is sent (require_gemini_api)."""
    from dazedtl.settings.providers import on_own_api

    return on_own_api(PROVIDER_GEMINI, address)


def require_gemini_api(address: str | None) -> None:
    """Refuses a new Gemini Batch at *address* unless it is Google's own
    API (on_gemini_api), before anything is sent."""
    if not on_gemini_api(address):
        raise BatchNotSendable(
            "Gemini Batches move their files through Google's own API, and this "
            "connection's server address is another server. Use Live for this "
            "connection, or a Google Gemini connection for Batches."
        )


@extensions.point
def detect_batch_provider(model: str = "", api_url: str | None = None,
                          api_provider: str | None = None) -> str | None:
    """Return the supported batch backend for the current route."""
    from dazedtl.settings.providers import on_own_api, own_api

    model_l = str(model or "").lower()
    address, provider = _route(api_url, api_provider)

    # Stricter than a Live send's native route (provider_costs.is_claude_native),
    # which also takes a proxy path holding "anthropic": Message Batches need
    # Anthropic's own API.
    if is_claude_model(model) and on_anthropic_api(address):
        return PROVIDER_ANTHROPIC
    # A Gemini-compatible connection elsewhere, such as a Custom proxy, runs
    # Live only (on_gemini_api).
    if (
        provider == PROVIDER_GEMINI and on_gemini_api(address)
        or own_api("gemini", address)
    ):
        return PROVIDER_GEMINI
    if provider == "openai" and own_api("kimi", address):
        return PROVIDER_KIMI if model_l in KIMI_BATCH_MODELS else None
    # Mistral runs Batch jobs on its own API only; a Custom
    # Mistral-compatible server runs Live.
    if provider == PROVIDER_MISTRAL and on_own_api(PROVIDER_MISTRAL, address):
        return PROVIDER_MISTRAL
    if provider == "openai" and on_own_api(PROVIDER_OPENAI, address):
        return PROVIDER_OPENAI
    return None


def live_price_route(model: str = "", api_url: str | None = None,
                     api_provider: str | None = None) -> str:
    """The provider whose cache prices a Guided Live response on this route
    is priced at (provider_costs.usage_cost), and whose usage it reads
    (openai_usage): Anthropic's for a Claude model and OpenAI's for an
    OpenAI model on any host, as OpenRouter passes on their own cache
    prices; a Batch provider's on its own API; Gemini's on any
    Gemini-compatible server, which answers with Gemini's usage, a proxy
    that runs no Batch included; Kimi's on its own API; DeepSeek's where
    its models are billed as on its own API (settings/providers
    deepseek_route); otherwise none, the default rates. A run that froze
    its route's own cache read price, on OpenCode's routes, reads its cache
    at that instead (settings/opencode cache_read_multiple). The current
    route is the engine's settings."""
    from dazedtl.settings.providers import deepseek_route, own_api

    if is_claude_model(model):
        return PROVIDER_ANTHROPIC
    if is_openai_model(model):
        return PROVIDER_OPENAI
    detected = detect_batch_provider(model, api_url, api_provider)
    if detected:
        return detected
    address, provider = _route(api_url, api_provider)
    if provider == PROVIDER_GEMINI:
        return PROVIDER_GEMINI
    if own_api("kimi", address):
        return "kimi"
    if deepseek_route(model, address):
        return "deepseek"
    return ""


@extensions.point
def batch_provider_label(provider: str | None) -> str:
    return {
        PROVIDER_ANTHROPIC: "Anthropic",
        PROVIDER_OPENAI: "OpenAI",
        PROVIDER_GEMINI: "Google Gemini",
        PROVIDER_KIMI: "Kimi",
        PROVIDER_MISTRAL: "Mistral",
    }.get(provider, str(provider or "Provider"))


@extensions.point
def batch_limits(provider: str) -> tuple[int, int]:
    """Return conservative (request count, encoded bytes) limits."""
    if provider == PROVIDER_OPENAI:
        return 50_000, 200 * 1024 * 1024
    if provider == PROVIDER_GEMINI:
        # Gemini JSONL input files may be 2 GB. Stay below that and keep the
        # existing request cap as a conservative client-side split point.
        return 100_000, 1900 * 1024 * 1024
    if provider == PROVIDER_KIMI:
        # Kimi accepts input files up to 100 MB and publishes no request cap,
        # so split like OpenAI below the file limit.
        return 50_000, 95_000_000
    if provider == PROVIDER_MISTRAL:
        # Mistral takes up to a million requests a Batch and files up to
        # 512 MB (https://docs.mistral.ai/api/endpoint/files).
        return 100_000, 450_000_000
    return 100_000, 200 * 1024 * 1024


def _api_key() -> str:
    key = os.getenv("key", "").strip()
    if not key:
        raise RuntimeError("Batch translation requires the 'key' env var (see .env).")
    return key


@extensions.point
def get_client(provider: str, *, api_key: str | None = None,
               api_url: str | None = None, max_retries: int | None = None,
               session: str | None = None):
    """Create the SDK client needed for status/create/cancel operations.

    ``api_key`` and ``api_url`` let isolated workflows (notably model
    evaluations) use several providers without mutating the process-wide
    ``key`` / ``api`` environment selected by the normal Translation page.
    Existing callers keep the environment-backed behavior.

    A key goes only to its own address: the run's key to the run's address,
    and a key given here to the address given with it, never the run's.
    With no address given, an Anthropic key goes to Anthropic's own API, and
    an OpenAI-compatible key, which may belong to any host, is refused, and
    a Gemini, Kimi or Mistral key goes to its provider's own API. A Gemini Batch and
    its files are only at Google's own API (on_gemini_api).

    A client for a gateway's address carries its headers
    (settings/providers gateway_headers): OpenCode's session, ``session``
    or one of the client's own, which its copies (``with_options``) keep.
    """
    if api_key is None:
        key = _api_key()
        address = os.getenv("api", "") if api_url is None else api_url
    else:
        key = str(api_key or "").strip()
        address = api_url or ""
        if (
            not key
            and provider in (PROVIDER_OPENAI, PROVIDER_MISTRAL)
            and address.strip()
        ):
            # OpenAI- and Mistral-compatible local servers commonly require
            # the SDK's key field but do not authenticate it.
            key = "not-needed"
        elif not key:
            raise BatchNotSendable(
                f"{batch_provider_label(provider)} requires an API key. Add one "
                "to this connection in Settings."
            )
    address = str(address or "").strip()
    # Each SDK loads with its first client; importing both took most of a
    # worker's startup, seconds on Windows.
    if provider == PROVIDER_ANTHROPIC:
        options = {} if max_retries is None else {"max_retries": max_retries}
        return anthropic_client(key, address, session=session, **options)
    import openai

    from dazedtl.settings.providers import gateway_headers

    headers = gateway_headers(address, session)
    if provider in (PROVIDER_GEMINI, PROVIDER_KIMI, PROVIDER_MISTRAL):
        from dazedtl.settings.providers import absolute

        # Read as the provider's own API is (own_api), without a scheme as HTTPS.
        kwargs = dict(
            api_key=key,
            base_url=absolute(address) if address else OWN_APIS[provider],
        )
        if max_retries is not None:
            kwargs["max_retries"] = max_retries
        if headers:
            kwargs["default_headers"] = headers
        return openai.OpenAI(**kwargs)
    if provider == PROVIDER_OPENAI:
        if not address and api_key is not None:
            raise BatchNotSendable(
                "This OpenAI-compatible key has no server address saved with it. "
                "Restore its connection in Settings."
            )
        kwargs = {"api_key": key}
        if max_retries is not None:
            kwargs["max_retries"] = max_retries
        if headers:
            kwargs["default_headers"] = headers
        # The run's key with no address set is on OpenAI's own API
        # (detect_batch_provider), the SDK's default.
        if address:
            kwargs["base_url"] = address
        return openai.OpenAI(**kwargs)
    raise ValueError(f"Unsupported batch provider: {provider}")



def anthropic_base_url(address: str | None) -> str:
    """The Anthropic SDK's base URL for a Claude request to *address*:
    Anthropic's own API when none is set, otherwise the address without a
    trailing "/v1", which the SDK adds to each path itself ("/v1/messages"),
    on any host: a proxy serves Anthropic's Messages API at "/v1/messages"
    under its root as Anthropic does, so "https://proxy.example/v1" names
    that root and no server answers "/v1/v1/...". An address without a
    scheme reads as HTTPS (settings/providers absolute).

    The one address rule of every Claude client, the SDK's
    (anthropic_client) and the token count's (claude_tokens.CountClient),
    so none sends where ANTHROPIC_BASE_URL in the environment says instead
    of where its key's address does."""
    from dazedtl.settings.providers import absolute

    base_url = str(address or "").strip().rstrip("/")
    if base_url[-3:].lower() == "/v1":
        base_url = base_url[:-3].rstrip("/")
    return absolute(base_url) if base_url else OWN_APIS[PROVIDER_ANTHROPIC]


def anthropic_client(api_key: str, address: str | None, *,
                     session: str | None = None, **options):
    """The Anthropic SDK client that sends *api_key*'s Claude requests to
    *address* (anthropic_base_url), with a gateway's headers there
    (settings/providers gateway_headers), OpenCode's ``session`` or one of
    its own; *options* are the SDK's, such as max_retries. Every SDK client
    for Claude is made here."""
    import anthropic

    from dazedtl.settings.providers import gateway_headers

    headers = gateway_headers(address, session)
    if headers:
        options["default_headers"] = headers
    return anthropic.Anthropic(
        api_key=api_key, base_url=anthropic_base_url(address), **options
    )


def google_files_client(api_key: str):
    """The google-genai client that sends *api_key*'s requests to Google's
    own Files API; every one is made here. A key is required: none given
    is refused before anything is sent, as get_client refuses it, never
    replaced by the run's, another connection's key. It sends each request
    once: a lost create response is reconciled through the submission
    journal, never repeated under it by the SDK."""
    key = str(api_key or "").strip()
    if not key:
        raise BatchNotSendable(
            f"{batch_provider_label(PROVIDER_GEMINI)} requires an API key. Add one "
            "to this connection in Settings."
        )
    try:
        from google import genai
    except ImportError as exc:
        raise BatchNotSendable(
            "Gemini Batches need the google-genai package, which this DazedTL "
            "install is missing. Reinstall DazedTL, then continue the run."
        ) from exc
    return genai.Client(api_key=key, http_options={"retry_options": {"attempts": 1}})


def submission_client(provider: str, client=None):
    """The client a new Batch of *provider* is created through, *client* or
    the run's (get_client), once all it needs before its first request is
    there: a Gemini Batch's address is Google's own (require_gemini_api) and
    its Files client can be made (google_files_client). Each refusal comes
    before anything is sent, so a caller that records a create as maybe sent
    asks this first, and a refusal leaves its requests unsent. A refusal of
    its own is a BatchNotSendable, which says what to fix."""
    client = client or get_client(provider)
    if provider == PROVIDER_GEMINI:
        require_gemini_api(str(getattr(client, "base_url", "") or ""))
        google_files_client(getattr(client, "api_key", "")).close()
    return client


@contextmanager
def _gemini_files(client):
    """The Google Files client a Gemini Batch moves its JSONL files through,
    with the key of *client*, the Batch's own OpenAI-compatible client, and
    no other, so no caller pairs its files with another key. A new Batch is
    refused before it unless its address is Google's own
    (require_gemini_api), so its key never goes to Google from another
    connection; one already created reads its files there, as it is read
    (batch_client). The client is closed once its files have moved, and
    kept alive until then: google-genai's Client.__del__ closes its HTTP
    transport, so a collected owner fails a download with "Cannot send a
    request, as the client has been closed"."""
    files = google_files_client(getattr(client, "api_key", ""))
    try:
        yield files
    finally:
        files.close()


def batch_client(provider: str, client):
    """The client a Batch already created is read, cancelled and collected
    through, and its refusal clarification sent through as a new Batch:
    *client*, the Batch's own, with its key, at the server the Batch was
    created on. A Gemini Batch exists only at Google's own API, as its input
    file does (_gemini_files), so one whose record names another address,
    such as one sent on a Custom Gemini-compatible proxy before those were
    refused, is followed there, with its own key, which went there with its
    files; any other Batch is at its client's address."""
    if provider != PROVIDER_GEMINI or on_gemini_api(
        str(getattr(client, "base_url", "") or "")
    ):
        return client
    return client.with_options(base_url=OWN_APIS[PROVIDER_GEMINI])


# Mistral's Batch job statuses as OpenAI's Batch statuses, which every caller
# reads: a queued job can be cancelled as a running one can.
# https://docs.mistral.ai/api/endpoint/batch
_MISTRAL_STATUSES = {
    "QUEUED": "in_progress",
    "RUNNING": "in_progress",
    "SUCCESS": "completed",
    "FAILED": "failed",
    "TIMEOUT_EXCEEDED": "expired",
    "CANCELLATION_REQUESTED": "cancelling",
    "CANCELLED": "cancelled",
}


class _MistralJobs:
    """Mistral's Batch jobs (/v1/batch/jobs) through *client*, the OpenAI
    SDK's client at Mistral's API, read as OpenAI's Batches are
    (``client.batches``). Its files move through the same Files API, but a
    job names its input files and model and has statuses and counts of its
    own, which each job here gives in OpenAI's form, so no caller tells the
    two apart. https://docs.mistral.ai/api/endpoint/batch"""

    def __init__(self, client) -> None:
        self.client = client

    def create(self, *, input_file_id: str, endpoint: str,
               completion_window: str, model: str):
        return self._job(self.client.post(
            "/batch/jobs",
            cast_to=object,
            body={
                "input_files": [input_file_id],
                "endpoint": endpoint,
                # One model a job; Mistral's default timeout is 24 hours.
                "model": model,
                "timeout_hours": int(completion_window.removesuffix("h")),
            },
        ))

    def retrieve(self, batch_id: str):
        return self._job(
            self.client.get(f"/batch/jobs/{quote(batch_id, safe='')}", cast_to=object)
        )

    def cancel(self, batch_id: str):
        return self._job(self.client.post(
            f"/batch/jobs/{quote(batch_id, safe='')}/cancel", cast_to=object
        ))

    @staticmethod
    def _job(job) -> SimpleNamespace:
        job = job if isinstance(job, Mapping) else {}
        status = str(job.get("status") or "")

        def count(name):
            value = job.get(name)
            return value if type(value) is int and value >= 0 else 0

        return SimpleNamespace(
            id=job.get("id"),
            status=_MISTRAL_STATUSES.get(status.upper(), status.lower()),
            request_counts=SimpleNamespace(
                total=count("total_requests"),
                completed=count("succeeded_requests"),
                failed=count("failed_requests"),
            ),
            errors={"data": [
                {"message": item.get("message")}
                for item in job.get("errors") or []
                if isinstance(item, Mapping)
            ]},
            output_file_id=job.get("output_file"),
            error_file_id=job.get("error_file"),
        )


def _batches(provider: str, client):
    """The Batches of *provider* through *client*: OpenAI's Batch API, or
    Mistral's jobs in its form (_MistralJobs)."""
    return _MistralJobs(client) if provider == PROVIDER_MISTRAL else client.batches


def _write_jsonl(requests: Iterable[dict]) -> Path:
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".jsonl", delete=False, newline="\n"
    )
    path = Path(handle.name)
    try:
        with handle:
            for request in requests:
                handle.write(json.dumps(request, ensure_ascii=False, separators=(",", ":")))
                handle.write("\n")
    except Exception:
        system.unlink(path, ignore_errors=True)
        raise
    return path


def _gemini_model(model) -> str:
    """Gemini's OpenAI-compatible endpoints name a model without the
    ``models/`` prefix of Google's own API."""
    return str(model or "").removeprefix("models/")


def _openai_batch_body(provider: str, params: dict) -> dict:
    """Materialize one OpenAI-format JSONL body for a provider batch.

    Gemini's live OpenAI compatibility endpoint accepts strict JSON Schema,
    but its batch-file validator currently rejects nested schema ``type``
    fields, so the route's format rule (settings/providers.response_format)
    gives Gemini batches JSON-object mode; the consume pass still performs the
    normal line-count, control-code, and untranslated-content validation.
    """
    body = dict(params)
    extra_body = body.pop("extra_body", None)
    if isinstance(extra_body, dict):
        if provider == PROVIDER_GEMINI:
            # The OpenAI Python SDK merges its outer ``extra_body`` argument
            # into the HTTP body. Gemini then expects its provider extensions
            # under the API field also named ``extra_body``. Canonical live
            # requests therefore contain two levels, while older queued rows
            # may contain only the inner level. Normalize both without ever
            # producing the invalid top-level ``google`` field.
            extensions = extra_body.get("extra_body", extra_body)
            if isinstance(extensions, dict) and extensions:
                body["extra_body"] = extensions
        else:
            body.update(extra_body)

    if provider == PROVIDER_GEMINI:
        body["model"] = _gemini_model(body.get("model"))
        schema = (body.get("response_format") or {}).get("json_schema")
        if schema:
            from dazedtl.settings.providers import response_format

            body["response_format"] = response_format(
                provider,
                "",
                body["model"],
                schema.get("schema"),
                schema.get("name"),
                batch=True,
            )
    return body


@extensions.point
def submit_batch(provider: str, requests: list[dict], *, client=None) -> dict:
    """Submit normalized ``{custom_id, params}`` requests and return metadata."""
    client = submission_client(provider, client)
    if provider == PROVIDER_ANTHROPIC:
        batch = client.messages.batches.create(requests=[
            {"custom_id": item["custom_id"], "params": item["params"]}
            for item in requests
        ])
        return {"id": batch.id}

    rows = []
    for item in requests:
        # Normalize SDK-only transport nesting into the exact raw JSONL body
        # expected by the selected provider.
        body = _openai_batch_body(provider, item["params"])
        # A Mistral line names no method or address, which its job names.
        rows.append({
            "custom_id": item["custom_id"],
            **({} if provider == PROVIDER_MISTRAL
               else {"method": "POST", "url": "/v1/chat/completions"}),
            "body": body,
        })
    path = _write_jsonl(rows)
    try:
        if provider == PROVIDER_GEMINI:
            with _gemini_files(client) as files:
                try:
                    from google.genai import types
                    config = types.UploadFileConfig(
                        display_name=path.name, mime_type="jsonl"
                    )
                except (ImportError, AttributeError):
                    config = {"display_name": path.name, "mime_type": "jsonl"}
                uploaded = files.files.upload(file=str(path), config=config)
            input_file_id = uploaded.name
        else:
            with open(path, "rb") as stream:
                uploaded = client.files.create(file=stream, purpose="batch")
            input_file_id = uploaded.id
        batch = _batches(provider, client).create(
            input_file_id=input_file_id,
            endpoint="/v1/chat/completions",
            completion_window="24h",
            # A Mistral job names its one model, as each OpenAI Batch's
            # requests do (batch_continuation binding).
            **({"model": rows[0]["body"].get("model")}
               if provider == PROVIDER_MISTRAL else {}),
        )
        return {"id": batch.id, "input_file_id": input_file_id}
    finally:
        system.unlink(path, ignore_errors=True)


def _request_counts(batch: Any) -> dict:
    counts = getattr(batch, "request_counts", None)
    if counts is None:
        return {k: 0 for k in ("processing", "succeeded", "errored", "canceled", "expired")}
    if hasattr(counts, "completed") or hasattr(counts, "failed"):
        total = int(getattr(counts, "total", 0) or 0)
        completed = int(getattr(counts, "completed", 0) or 0)
        failed = int(getattr(counts, "failed", 0) or 0)
        return {
            "processing": max(0, total - completed - failed),
            "succeeded": completed,
            "errored": failed,
            "canceled": 0,
            "expired": 0,
        }
    return {
        key: int(getattr(counts, key, 0) or 0)
        for key in ("processing", "succeeded", "errored", "canceled", "expired")
    }


def _batch_errors(batch: Any) -> list[dict]:
    raw_errors = getattr(batch, "errors", None)
    if raw_errors is None and isinstance(batch, Mapping):
        raw_errors = batch.get("errors")
    if raw_errors is None:
        return []
    if isinstance(raw_errors, Mapping):
        items = raw_errors.get("data") or []
    else:
        items = getattr(raw_errors, "data", None) or []

    normalized = []
    for item in items:
        if isinstance(item, Mapping):
            source = item
        else:
            source = {
                "code": getattr(item, "code", None),
                "line": getattr(item, "line", None),
                "message": getattr(item, "message", None),
                "param": getattr(item, "param", None),
            }
        normalized.append({
            "code": source.get("code"),
            "line": source.get("line"),
            "message": source.get("message"),
            "param": source.get("param"),
        })
    return normalized


@extensions.point
def retrieve_batch(provider: str, batch_id: str, *, client=None) -> dict:
    client = batch_client(provider, client or get_client(provider))
    if provider == PROVIDER_ANTHROPIC:
        batch = client.messages.batches.retrieve(batch_id)
        raw_status = getattr(batch, "processing_status", "") or ""
        ended = raw_status == "ended"
    else:
        batch = _batches(provider, client).retrieve(batch_id)
        raw_status = getattr(batch, "status", "") or ""
        ended = raw_status in TERMINAL_OPENAI_STATUSES
    counts = _request_counts(batch)
    if raw_status == "expired" and not counts["expired"]:
        counts["expired"] = counts["processing"]
        counts["processing"] = 0
    elif raw_status == "cancelled" and not counts["canceled"]:
        counts["canceled"] = counts["processing"]
        counts["processing"] = 0
    terminal_failure = raw_status in {"failed", "expired", "cancelled"}
    return {
        "id": batch_id,
        "api_status": raw_status,
        "ended": ended,
        "terminal_failure": terminal_failure,
        "counts": counts,
        "errors": _batch_errors(batch),
        "output_file_id": getattr(batch, "output_file_id", None),
        "error_file_id": getattr(batch, "error_file_id", None),
        "raw": batch,
    }


@extensions.point
def cancel_batch(provider: str, batch_id: str, *, client=None) -> dict:
    client = batch_client(provider, client or get_client(provider))
    if provider == PROVIDER_ANTHROPIC:
        batch = client.messages.batches.cancel(batch_id)
        status = getattr(batch, "processing_status", "canceling") or "canceling"
    else:
        batch = _batches(provider, client).cancel(batch_id)
        status = getattr(batch, "status", "cancelling") or "cancelling"
    return {"id": batch_id, "api_status": status, "raw": batch}


def one_hour_writes(usage: Any) -> int | None:
    """How many of a message's cache writes used the one-hour cache, or None
    when Anthropic's response did not say."""
    split = getattr(usage, "cache_creation", None)
    value = getattr(split, "ephemeral_1h_input_tokens", None)
    return int(value) if isinstance(value, int) else None


def _empty_usage() -> dict:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "thinking_tokens": 0,
    }


def openai_usage(usage: Mapping, provider: str = PROVIDER_OPENAI) -> dict:
    """The billed counts in an OpenAI-shaped response's ``usage``: the prompt
    total with its cache reads and writes, the completion, and Gemini's
    thinking. The one reading of such usage, for Batch results and both
    methods' Live responses (translation._record_live_cost)."""
    prompt = int(
        usage.get("prompt_tokens")
        or usage.get("promptTokens")
        or usage.get("promptTokenCount")
        or 0
    )
    completion = int(
        usage.get("completion_tokens")
        or usage.get("completionTokens")
        or usage.get("candidatesTokenCount")
        or 0
    )
    total = int(
        usage.get("total_tokens")
        or usage.get("totalTokens")
        or usage.get("totalTokenCount")
        or 0
    )
    prompt_details = usage.get("prompt_tokens_details") or usage.get("promptTokensDetails") or {}
    cached = int(
        prompt_details.get("cached_tokens")
        or prompt_details.get("cachedTokens")
        or usage.get("cachedContentTokenCount")
        # Kimi also reports its cache reads beside the prompt total,
        # DeepSeek as its cache hits, and OpenCode's pay-as-you-go API in
        # Anthropic's name, the only field some of its answers carry.
        or usage.get("cached_tokens")
        or usage.get("prompt_cache_hit_tokens")
        or usage.get("cache_read_input_tokens")
        or 0
    )
    # OpenCode reports its cache writes only beside its own counts, by how
    # long each lasts, all in its prompt total; Live prices every write as
    # a five-minute one (translation._record_live_cost).
    opencode = usage.get("opencode")
    tokens = opencode.get("tokens") if isinstance(opencode, Mapping) else None
    opencode_writes = sum(
        value
        for key in ("cache_write_5m", "cache_write_1h")
        if isinstance(tokens, Mapping)
        and type(value := tokens.get(key)) is int
        and value > 0
    )
    cache_write = int(
        prompt_details.get("cache_write_tokens")
        or prompt_details.get("cacheWriteTokens")
        or opencode_writes
    )
    thinking = 0
    if provider == PROVIDER_GEMINI:
        thinking = int(usage.get("thoughtsTokenCount") or 0)
        if not thinking and total:
            # Gemini's OpenAI compatibility response may only expose the
            # inclusive total. The remainder is billed thinking output.
            thinking = max(0, total - prompt - completion)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": cache_write,
        "thinking_tokens": thinking,
    }


@extensions.point
def _openai_result(
    row: dict, provider: str = PROVIDER_OPENAI
) -> tuple[dict | None, str | None]:
    response = row.get("response") or {}
    body = response.get("body") or {}
    if row.get("error") or int(response.get("status_code") or 0) >= 400:
        detail = row.get("error") or body.get("error") or response
        return None, str(detail)[:500]
    choices = body.get("choices") or []
    if not choices:
        return None, "successful response contained no choices"
    message = choices[0].get("message") or {}
    text = message.get("content") or ""
    if isinstance(text, list):
        text = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in text
        )
    # Gemini promises OpenAI-format batch output, but compatibility responses
    # have also used camelCase usage fields. Accept both, plus native Google
    # usageMetadata names, so a successful run cannot silently become $0.00.
    usage = (
        body.get("usage")
        or body.get("usageMetadata")
        or body.get("usage_metadata")
        or {}
    )
    return {"text": text, **openai_usage(usage, provider)}, None


def _download_file_text(provider: str, file_id: str, *, client=None) -> str:
    if not file_id:
        return ""
    if provider == PROVIDER_GEMINI:
        with _gemini_files(client or get_client(provider)) as files:
            data = files.files.download(file=file_id)
        return data.decode("utf-8") if isinstance(data, bytes) else str(data)
    content = client.files.content(file_id)
    text = getattr(content, "text", None)
    if text is not None:
        return text
    data = getattr(content, "content", content)
    return data.decode("utf-8") if isinstance(data, bytes) else str(data)


@extensions.point
def download_results(provider: str, batch_id: str, custom_ids: dict,
                     *, client=None) -> tuple[dict, list, dict]:
    """Return ``(cache-key results, errors, aggregate usage)``."""
    client = batch_client(provider, client or get_client(provider))
    if provider == PROVIDER_ANTHROPIC:
        return _download_anthropic(client, batch_id, custom_ids)

    batch = _batches(provider, client).retrieve(batch_id)
    raw_status = str(getattr(batch, "status", "") or "").lower()
    if raw_status in {"failed", "expired", "cancelled"}:
        raise BatchProviderJobError(batch_id, raw_status, _batch_errors(batch))
    output_id = getattr(batch, "output_file_id", None)
    error_id = getattr(batch, "error_file_id", None)
    if raw_status != "completed":
        raise BatchProviderJobError(
            batch_id,
            raw_status or "unknown",
            [{"message": "The provider batch is not complete."}],
        )
    if custom_ids and not output_id and not error_id:
        raise BatchProviderJobError(
            batch_id,
            raw_status,
            [{"message": "The completed provider batch has no result files."}],
        )
    return read_openai_results(
        provider,
        output_id,
        error_id,
        custom_ids,
        client=client,
    )


def read_openai_results(provider: str, output_id: str | None,
                        error_id: str | None, custom_ids: dict, *,
                        client=None) -> tuple[dict, list, dict]:
    """An OpenAI-compatible Batch's result files as ``(cache-key results,
    errors, aggregate usage)``, whether it completed or was stopped and kept
    its paid rows."""
    results, errors, totals = {}, [], _empty_usage()
    for line in _download_file_text(
        provider, output_id or "", client=client
    ).splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cid = row.get("custom_id")
        key = custom_ids.get(cid)
        if key is None:
            continue
        result, error = _openai_result(row, provider)
        if error:
            errors.append((cid, error))
            continue
        results[key] = result
        totals["input_tokens"] += max(
            0,
            result["prompt_tokens"]
            - result["cache_read_input_tokens"]
            - result["cache_creation_input_tokens"],
        )
        totals["output_tokens"] += result["completion_tokens"]
        totals["cache_read_input_tokens"] += result["cache_read_input_tokens"]
        totals["cache_creation_input_tokens"] += result[
            "cache_creation_input_tokens"
        ]
        totals["thinking_tokens"] += result.get("thinking_tokens", 0)
    for line in _download_file_text(
        provider, error_id or "", client=client
    ).splitlines():
        if line.strip():
            row = json.loads(line)
            errors.append((row.get("custom_id") or "unknown", str(row.get("error") or row)[:500]))
    return results, errors, totals


@extensions.point
def _download_anthropic(client, batch_id: str, custom_ids: dict):
    results, errors, totals = {}, [], _empty_usage()
    for row in client.messages.batches.results(batch_id):
        key = custom_ids.get(row.custom_id)
        if key is None:
            continue
        result = row.result
        if result.type != "succeeded":
            err = getattr(result, "error", None)
            # The provider's error object as Python text, as an OpenAI row's
            # (provider_responses stored_reason reads its message).
            errors.append((
                row.custom_id,
                str(err.model_dump())[:500]
                if hasattr(err, "model_dump")
                else f"{result.type}: {str(err or '')[:400]}",
            ))
            continue
        message = result.message
        text = "".join(getattr(block, "text", "") or "" for block in message.content)
        usage = message.usage
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        thinking = int(getattr(usage, "thinking_tokens", 0) or 0)
        one_hour = one_hour_writes(usage)
        # A response without the split counts as one-hour, the dearer cache.
        one_hour = cw if one_hour is None else one_hour
        results[key] = {
            "text": text,
            "prompt_tokens": inp + cr + cw,
            "completion_tokens": out,
            "cache_read_input_tokens": cr,
            "cache_creation_input_tokens": cw,
            "cache_creation_1h_input_tokens": one_hour,
            **({"thinking_tokens": thinking} if thinking else {}),
        }
        totals["input_tokens"] += inp
        totals["output_tokens"] += out
        totals["cache_read_input_tokens"] += cr
        totals["cache_creation_input_tokens"] += cw
        totals["cache_creation_1h_input_tokens"] = (
            totals.get("cache_creation_1h_input_tokens", 0) + one_hour
        )
        totals["thinking_tokens"] += thinking
    return results, errors, totals


def create_anthropic_message(client, params: dict):
    """Send one live Anthropic request and return the complete message.

    The SDK refuses a non-streaming request whose ``max_tokens`` could run past
    ten minutes (above about 21k), which the default output allowance exceeds.
    Streaming has no such limit and returns the same message.
    """
    with client.messages.stream(**dict(params)) as stream:
        return stream.get_final_message()


# A provider without structured outputs names the response format when it
# rejects a json_schema request with a 400 or, from a validating (FastAPI)
# server, a 422: OpenAI's "'response_format' of type 'json_schema' is not
# supported", DeepSeek's "This response_format type is unavailable", a
# validating server's "Input should be 'text' or 'json_object'" at
# ["body", "response_format", "type"], Gemini's "response_schema".
_RESPONSE_FORMAT_ERROR = re.compile(
    r"json[ _-]?schema|response[ _-]?(?:format|schema)|structured[ _-]outputs?",
    re.IGNORECASE,
)
# "Input should be 'json_schema'", with no other choice after it, says the
# server takes nothing else, so JSON mode would be rejected too.
_JSON_SCHEMA_REQUIRED = re.compile(
    r"input should be ['\"]json_schema['\"](?!,|\s+or\s)", re.IGNORECASE
)
# A validating server's error repeats the request it rejected, response_format
# included, whatever the error is about: a field's "input" in its JSON body,
# pydantic's input_value in its text.
_ECHOED_FIELDS = frozenset({"input", "input_value"})
_ECHOED_INPUT = re.compile(r"input_value=.*?, input_type=\w+\]", re.DOTALL)


def _error_says(value, said: list[str]) -> None:
    if isinstance(value, str):
        # OpenRouter's metadata.raw is the upstream provider's body as text.
        if value.lstrip().startswith(("{", "[")):
            try:
                value = json.loads(value)
            except ValueError:
                pass
            else:
                _error_says(value, said)
                return
        said.append(_ECHOED_INPUT.sub("", value))
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if key not in _ECHOED_FIELDS:
                _error_says(item, said)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _error_says(item, said)
    elif value is not None:
        said.append(str(value))


def _error_text(error: BaseException) -> str:
    """What a provider's *error* says, without the request it echoes back.
    The SDK's own message repeats the whole body, so the body is read when
    there is one."""
    body = getattr(error, "body", None)
    said: list[str] = []
    _error_says(str(error) if body is None else body, said)
    return " ".join(said)


def requires_json_schema(error: BaseException) -> bool:
    """Whether *error* says the server takes only a json_schema response
    format, so neither JSON mode nor no format would be accepted."""
    return bool(_JSON_SCHEMA_REQUIRED.search(_error_text(error)))


def rejects_response_format(error: BaseException) -> bool:
    """Whether a json_schema request's *error* is a rejection of its response
    format, so the request may be sent again in JSON mode (json_object): a 400
    or 422 whose message, not the request it echoes, names the response
    format without saying json_schema is required."""
    if getattr(error, "status_code", None) not in (400, 422):
        return False
    text = _error_text(error)
    return bool(
        _RESPONSE_FORMAT_ERROR.search(text)
        and not _JSON_SCHEMA_REQUIRED.search(text)
    )


def execute_live_request(provider: str, params: dict, *, client=None) -> dict:
    """Execute one evaluator request immediately and normalize text/usage.

    This deliberately returns the same shape as downloaded batch rows so the
    evaluator's validation and scoring path is identical for both transports.
    """
    client = client or get_client(provider)
    if provider == PROVIDER_ANTHROPIC:
        message = create_anthropic_message(client, params)
        usage = message.usage
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cache_write = int(
            getattr(usage, "cache_creation_input_tokens", 0) or 0
        )
        thinking = int(getattr(usage, "thinking_tokens", 0) or 0)
        return {
            "text": "".join(
                getattr(block, "text", "") or "" for block in message.content
            ),
            "prompt_tokens": inp + cached + cache_write,
            "completion_tokens": out,
            "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": cache_write,
            "thinking_tokens": thinking,
        }

    # The SDK takes these as its keyword arguments and merges ``extra_body``
    # into the HTTP body itself, refusing its fields, such as ``thinking`` or
    # OpenRouter's ``provider``, as arguments of their own; a Batch file's
    # body (_openai_batch_body) is that HTTP body instead.
    body = dict(params)
    if provider == PROVIDER_GEMINI:
        body["model"] = _gemini_model(body.get("model"))
    try:
        response = client.chat.completions.create(**body)
    except Exception as exc:
        response_format = body.get("response_format") or {}
        if (
            response_format.get("type") != "json_schema"
            or not rejects_response_format(exc)
        ):
            raise
        # Many OpenAI-compatible local servers implement JSON mode but not
        # strict schemas. Match the normal Translation page's compatibility
        # fallback while keeping the requested output object identical.
        body["response_format"] = {"type": "json_object"}
        response = client.chat.completions.create(**body)

    if hasattr(response, "model_dump"):
        response_body = response.model_dump()
    elif isinstance(response, dict):
        response_body = response
    else:
        choices = getattr(response, "choices", None) or []
        usage = getattr(response, "usage", None)
        response_body = {
            "choices": [{
                "message": {
                    "content": getattr(
                        getattr(choices[0], "message", None), "content", ""
                    )
                }
            }] if choices else [],
            "usage": usage.model_dump() if hasattr(usage, "model_dump") else {
                "prompt_tokens": getattr(usage, "prompt_tokens", 0),
                "completion_tokens": getattr(usage, "completion_tokens", 0),
                "total_tokens": getattr(usage, "total_tokens", 0),
            },
        }
    result, error = _openai_result({
        "response": {"status_code": 200, "body": response_body},
        "error": None,
    }, provider)
    if error or result is None:
        raise RuntimeError(error or "Live API returned no usable response")
    return result
