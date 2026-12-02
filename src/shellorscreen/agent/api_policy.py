#!/usr/bin/env python3
"""OpenAI-compatible and native-provider request normalization for ShellOrScreen."""
from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from shellorscreen.paths import ROOT
from shellorscreen import native_actions  # noqa: E402

TOKENS_PER_SCREENSHOT = 2340  # measured 2026-09-18; see the module docstring
DEFAULT_TPM = 1_000_000
DEFAULT_RPM = 500

KNOWN_GATEWAYS, KNOWN_ROUTE_IDS = {}, {}

NATIVE_API_BY_MODEL = {
    "gpt-6.1-sol": "responses",
    "gpt-6.1-sol-2026-09-29": "responses",
    "gpt-5.6-terra": "responses",
    "gpt-5.6-terra-2026-07-09": "responses",
    "gpt-5.4": "chat_completions",
    "gpt-5.4-2026-03-05": "chat_completions",
    "gpt-5": "chat_completions",
    "gpt-5-2025-08-07": "chat_completions",
    "gpt-5-mini": "chat_completions",
    "gpt-5-mini-2025-08-07": "chat_completions",
    "gpt-4.1-mini": "chat_completions",
    "gpt-4.1-mini-2025-04-14": "chat_completions",
}
ENDPOINT_PROVIDERS = {"openai-compatible", "vllm"}


class GatewayError(RuntimeError):
    pass


def native_api_format(gateway: dict[str, Any]) -> str:
    """Endpoint configs can override the known model's native tool format."""
    model = gateway["model"].removeprefix("openai/")
    value = gateway.get("native_api", NATIVE_API_BY_MODEL.get(model, "responses"))
    if value not in {"responses", "chat_completions", "messages", "interactions"}:
        raise GatewayError("native_api must be responses, chat_completions, messages or interactions")
    return value


def load_gateway(name_or_path: str, *, repo_root: Path | None = None) -> dict[str, Any]:
    """Load an OpenAI-compatible endpoint by known name or config path.

    A name resolves through KNOWN_GATEWAYS relative to this repository's parent,
    so a key never has to be pasted onto a command line or into a shell history.
    New endpoint files name their provider and the environment variable that
    holds the key.  Provide keys via ``api_key_env`` rather than inline in config files.
    """
    root = repo_root or ROOT
    known = KNOWN_GATEWAYS.get(name_or_path)
    raw, wire_name = known if known else (name_or_path, None)
    path = Path(raw)
    if not path.is_absolute():
        path = (root / raw).resolve()
    if not path.is_file():
        raise GatewayError(f"no gateway config at {path}")
    cfg = json.loads(path.read_text())
    route_id = KNOWN_ROUTE_IDS.get(name_or_path)
    if route_id:
        cfg = next((row for row in cfg.get("routes", []) if row.get("id") == route_id), {})
    missing = [k for k in ("base_url",) if not cfg.get(k)]
    if missing:
        raise GatewayError(f"{path} is missing {missing}")
    provider = cfg.get("provider")
    if known is not None:
        provider = provider or "openai-compatible"
    elif provider is None and cfg.get("api_key"):
        # Compatibility with legacy endpoint configuration files.
        provider = "vllm" if is_vllm(cfg["base_url"]) else "openai-compatible"
    elif provider not in ENDPOINT_PROVIDERS:
        raise GatewayError(f"{path} provider must be one of {sorted(ENDPOINT_PROVIDERS)}")
    key_env = cfg.get("api_key_env")
    inline_key = cfg.get("api_key")
    if key_env is not None:
        if not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
            raise GatewayError(f"{path} api_key_env is not an environment-variable name")
        if inline_key:
            raise GatewayError(f"{path} must not set both api_key and api_key_env")
        api_key = os.environ.get(key_env)
        if not api_key:
            raise GatewayError(f"environment variable {key_env} named by {path} is unset or empty")
        credential_source = f"env:{key_env}"
    elif inline_key:
        api_key = inline_key
        credential_source = "config-file"
    else:
        raise GatewayError(f"{path} is missing api_key_env")
    model = wire_name or cfg.get("model")
    if not model:
        cands = cfg.get("candidates") or []
        if name_or_path in cands:
            model = name_or_path
        elif len(cands) == 1:
            model = cands[0]
        else:
            raise GatewayError(
                f"{path} declares no model and {len(cands)} candidates; name one"
            )
    sampling = cfg.get("sampling")
    if known is None and "sampling" not in cfg:
        raise GatewayError(f"{path} is an endpoint file but declares no sampling")
    if sampling != "server-default" and sampling is not None and not isinstance(sampling, dict):
        raise GatewayError(f"{path} sampling must be 'server-default' or an object")
    native_cfg = {"model": model}
    if "native_api" in cfg:
        native_cfg["native_api"] = cfg["native_api"]
    return {"base_url": cfg["base_url"], "model": model, "api_key": api_key,
            "native_api": native_api_format(native_cfg),
            "sampling": sampling, "source": name_or_path, "config_path": str(path),
            "known_gateway": known is not None, "provider": provider,
            "api_key_env": key_env, "credential_source": credential_source}


def is_vllm(base_url: str) -> bool:
    """Whether `base_url` is our own server, so the per-step token probe applies.

    `read_metric_counter` reads vLLM's own /metrics counters and already returns
    None on any failure, so a gateway degrades to missing token counts rather
    than an error. It still costs two HTTP round trips per step against a host
    that will 404 them, which on a public endpoint is latency for nothing.
    """
    host = base_url.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return host in ("127.0.0.1", "localhost", "0.0.0.0") or host.startswith("10.")


def call_budget(*, image_max: int, tpm: int = DEFAULT_TPM,
                rpm: int = DEFAULT_RPM) -> dict[str, float]:
    """Calls per minute this budget allows, and which limit binds.

    Stated as a function rather than a comment because the answer changes with
    `image_max`, and `image_max` is the one budget a caller might lower to make
    the gateway path affordable.
    """
    per_call = image_max * TOKENS_PER_SCREENSHOT
    by_tokens = tpm / per_call if per_call else float("inf")
    return {
        "prompt_tokens_per_call": per_call,
        "calls_per_minute_by_tokens": by_tokens,
        "calls_per_minute_by_requests": float(rpm),
        "calls_per_minute": min(by_tokens, rpm),
        "binding_limit": "tokens" if by_tokens < rpm else "requests",
    }


def completion_request(*, gateway, messages, max_completion_tokens=2048, tools=None, extra=None):
    """Build either native wire format from the runner's chat-format history."""
    from shellorscreen import provider_native
    if native_api_format(gateway) in provider_native.APIS:
        params = dict(extra or {})
        maximum = params.pop('max_tokens', params.pop('max_completion_tokens', max_completion_tokens))
        return provider_native.request(gateway, messages, tools, maximum, params)
    native = tools is not None
    responses = native and native_api_format(gateway) == "responses"
    # Keep empty assistant replies unchanged in history, but avoid the
    # upstream gateway rewriting an empty string to null on the wire.
    wire_messages = [
        {**message, "content": " "}
        if message.get("role") == "assistant" and message.get("content") in (None, "")
        else message
        for message in messages
    ]
    request_extra = dict(extra or {})
    if native:
        maximum = request_extra.pop("max_tokens", request_extra.pop(
            "max_completion_tokens", max_completion_tokens))
        if responses:
            body = {"model": gateway["model"],
                    "input": native_actions.responses_input(wire_messages),
                    "store": False,
                    "include": ["reasoning.encrypted_content"],
                    "max_output_tokens": maximum,
                    "tools": native_actions.responses_tools(tools or [])}
        else:
            body = {"model": gateway["model"], "messages": wire_messages,
                    "max_completion_tokens": maximum, "tools": tools}
        body.update(request_extra)
        body["parallel_tool_calls"] = False
    else:
        body = {"model": gateway["model"], "messages": wire_messages,
                "max_completion_tokens": max_completion_tokens}
        body.update(request_extra)
    url = gateway["base_url"].rstrip("/") + ("/responses" if responses else "/chat/completions")
    return url, body, responses


def normalize_response(payload, gateway, responses=False):
    from shellorscreen import provider_native
    api = native_api_format(gateway)
    if api in provider_native.APIS: return provider_native.normalize(payload, api)
    return native_actions.normalize_responses_response(payload) if responses else payload


def record_model_identity(response, requested_model):
    """Retain the provider's identity verbatim, including deployment aliases."""
    return {**response, "requested_model": requested_model, "served_model": response.get("model")}


def chat(
    *,
    gateway: dict[str, str],
    messages: list[dict[str, Any]],
    max_completion_tokens: int = 2048,
    tools: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
    timeout: float = 300.0,
    attempts: int = 5,
    sleep: Any = time.sleep,
) -> dict[str, Any]:
    """One chat completion, retrying the errors a gateway has and vLLM does not.

    429 and 5xx are retried with exponential backoff and jitter; 4xx other than
    429 are raised immediately, because CONFIG_ROUTE_NOT_FOUND (this key has not
    been granted this model) and CONFIG_MODEL_NOT_FOUND (no such model here) are
    configuration, and retrying them wastes a run's time to reach the same
    answer.

    ``extra`` is merged into the request body last, so a caller can pin the
    sampling parameters a comparison depends on -- temperature, top_p, and on
    vLLM the flat ``enable_thinking`` that OSWorld's own QwenAgent sends. These
    are not defaults here because they must be *stated* by whoever is comparing
    branches: two branches that differ in sampling are not two surfaces.
    """
    url, body, responses = completion_request(
        gateway=gateway, messages=messages, max_completion_tokens=max_completion_tokens,
        tools=tools, extra=extra)
    payload = json.dumps(body).encode()
    from shellorscreen import provider_native
    headers = provider_native.headers(gateway)
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read().decode("utf-8", "replace"))
                result = normalize_response(result, gateway, responses)
                return record_model_identity(result, body["model"])
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            if exc.code != 429 and exc.code < 500:
                raise GatewayError(f"{exc.code} {detail}") from exc
            last = GatewayError(f"{exc.code} {detail}")
        except Exception as exc:  # transport
            last = exc
        if attempt < attempts - 1:
            sleep(min(60.0, 2.0 ** attempt) * (1.0 + random.random() * 0.25))
    raise GatewayError(f"gave up after {attempts} attempts: {last}")


def probe(gateway: dict[str, str]) -> dict[str, Any]:
    """Whether this gateway answers right now. Used before committing a batch."""
    started = time.perf_counter()
    try:
        out = chat(gateway=gateway,
                   messages=[{"role": "user", "content": "Say OK"}],
                   max_completion_tokens=8, attempts=1)
    except GatewayError as exc:
        return {"model": gateway["model"], "ok": False, "error": str(exc)}
    return {
        "model": gateway["model"],
        "ok": True,
        "seconds": round(time.perf_counter() - started, 2),
        "reply": out["choices"][0]["message"].get("content"),
    }
