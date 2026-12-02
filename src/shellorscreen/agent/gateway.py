"""Native-tool model API client with bounded retries, refusals, and deadline enforcement."""
from __future__ import annotations

import datetime as dt
import email.utils
import http.client
import json
import random
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from shellorscreen.agent.api_policy import completion_request, record_model_identity


class GatewayStopped(RuntimeError):
    """Permanent configuration or authentication error."""


class GatewayRateLimited(RuntimeError):
    """Rate limit retries exhausted."""


class GatewayRequestRejected(RuntimeError):
    """Upstream rejected this specific request payload."""


class GatewayTransportExhausted(RuntimeError):
    """Consecutive network/transport retries exhausted."""


class GatewayUpstreamError(RuntimeError):
    """Upstream returned an API error body with HTTP 200."""


class GatewaySafetyRejected(RuntimeError):
    """Provider refused the turn for safety reasons."""


class GatewayInvalidThinkingSignature(RuntimeError):
    """Upstream repeatedly rejected a thinking-block signature."""


class GatewayEpisodeDeadline(RuntimeError):
    """The episode's real-time deadline expired during a model request."""


class GatewayEmptyResponse(RuntimeError):
    """Upstream returned an empty response body without output or model metadata."""


class GatewayCredentialLookupFailed(RuntimeError):
    """Transient upstream credential lookup error returned as HTTP 200."""


def empty_completion_response(response: dict[str, Any]) -> bool:
    if response.get("choices") or response.get("model"):
        return False
    usage = response.get("usage")
    if isinstance(usage, dict):
        if any(usage.get(k) not in (None, 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
            return False
    return True


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def retry_after(header: str | None, fallback: float) -> float:
    if not header:
        return fallback
    try:
        return max(0.0, float(header))
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(header)
            return max(0.0, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return fallback


def gateway_rate_limited(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    err = payload.get("error")
    parts = [str(payload.get("message") or ""), str(payload.get("code") or "")]
    if isinstance(err, dict):
        parts.extend(str(err.get(k) or "") for k in ("message", "type", "code"))
    elif err is not None:
        parts.append(str(err))
    text = " ".join(parts).lower()
    return any(p in text for p in ("rate limit exceeded", "rate_limit_exceeded", "too many requests", "throttl"))


def http_error_policy(status: int, details: Any = None) -> str:
    if status == 403 and isinstance(details, dict):
        err = details.get("error")
        code = str((err.get("code") if isinstance(err, dict) else details.get("code")) or "")
        if code == "4001":
            return "request"
    if status in (401, 403, 404):
        return "configuration"
    if status == 421:
        return "retry_new_connection"
    if status == 429:
        return "retry_throttled"
    if status == 400:
        if gateway_rate_limited(details):
            return "retry_throttled"
        return "request"
    if 400 <= status < 500 and status != 408:
        return "request"
    return "retry"


def error_response_body(raw: bytes | None) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.decode("utf-8", errors="replace")
    return {"response_body": text[:4000], "response_bytes": len(raw)}


def save_error_request(event: dict[str, Any], directory: str | Path, prefix: str = "request") -> dict[str, Any]:
    event = dict(event)
    payload = event.pop("request_body", None)
    if payload is not None:
        name = f"{prefix}-attempt-{event.get('attempt', 0)}.json"
        (Path(directory) / name).write_bytes(payload.encode("utf-8"))
        event["request_body_file"] = name
    return event


def limited_chat(*, gateway, messages, max_completion_tokens=2048, tools=None, extra=None,
                 timeout=300., attempts=5, sleep=time.sleep, on_attempt=None, run_attempt_id=None,
                 signature_attempts=None, deadline=None, on_request=None):
    url, body, responses = completion_request(
        gateway=gateway, messages=messages, max_completion_tokens=max_completion_tokens,
        tools=tools, extra=extra)
    if on_request is not None:
        on_request(body)
    payload = json.dumps(body).encode()
    from shellorscreen import provider_native
    from shellorscreen.agent.api_policy import normalize_response
    headers = provider_native.headers(gateway)
    if run_attempt_id:
        headers["X-ShellOrScreen-Run-ID"] = run_attempt_id
    last = "not_attempted"
    new_connection = False
    rate_delay = 5.0
    retry_waited = 0.0
    signature_failures = other_failures = 0
    signature_limit = attempts if signature_attempts is None else signature_attempts
    attempt = 0

    def remaining():
        if deadline is None:
            return float("inf")
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise GatewayEpisodeDeadline("episode real-time deadline expired")
        return seconds

    while True:
        remaining()
        attempt += 1
        began = time.monotonic()
        status, error, response = None, None, None
        transport_error = None
        response_bytes = None
        delay = None
        fatal = False
        request_rejected = False
        rejection_code = None
        upstream_error = None
        safety_rejected = False
        invalid_signature = False
        try:
            request = urllib.request.Request(url, data=payload, headers=headers)
            open_request = urllib.request.build_opener().open if new_connection else urllib.request.urlopen
            new_connection = False
            with open_request(request, timeout=min(timeout, remaining())) as stream:
                status = stream.status
                response_bytes = stream.read()
                raw_response = json.loads(response_bytes)
                if gateway_rate_limited(raw_response):
                    raise GatewayRateLimited("gateway returned a rate-limit error")
                if (raw_response.get("code") == -1001
                        and not raw_response.get("model")
                        and not raw_response.get("output")):
                    raise GatewayCredentialLookupFailed("gateway credential lookup failed")
                if raw_response.get("success") is False or raw_response.get("type") == "error":
                    upstream_error = raw_response.get("error") or raw_response.get("message") or raw_response
                    if isinstance(upstream_error, str):
                        try:
                            upstream_error = json.loads(upstream_error)
                        except ValueError:
                            if upstream_error.startswith('{\\"'):
                                try:
                                    upstream_error = json.loads(json.loads('"' + upstream_error + '"'))
                                except ValueError:
                                    pass
                    detail_error = upstream_error.get("error", {}) if isinstance(upstream_error, dict) else {}
                    if (gateway.get("native_api") == "interactions"
                            and isinstance(detail_error, dict) and detail_error.get("code") == "safety"):
                        safety_rejected = True
                        raise GatewaySafetyRejected(detail_error["message"])
                    detail = json.dumps(upstream_error, ensure_ascii=False)
                    invalid_signature = "Invalid `signature` in `thinking` block" in detail
                    raise GatewayUpstreamError(detail)
                response = normalize_response(raw_response, gateway, responses)
            if not isinstance(response, dict):
                raise ValueError("invalid completion response")
            if empty_completion_response(response):
                raise GatewayEmptyResponse("gateway returned no output or model metadata")
            if not response.get("choices"):
                raise ValueError("invalid completion response")
            response = record_model_identity(response, body["model"])
        except urllib.error.HTTPError as exc:
            status = exc.code
            error = f"http_{status}"
            response_bytes = exc.read()
            delay = retry_after(exc.headers.get("Retry-After"), max(5., min(60., 2. ** attempt)))
            details = None
            if exc.headers.get_content_type() == "application/json" or status == 403:
                try:
                    details = json.loads(response_bytes)
                except (ValueError, OSError):
                    pass
            policy = http_error_policy(status, details)
            if policy == "retry_throttled" and status != 429:
                error = "gateway_rate_limit"
            if status == 403 and policy == "request":
                rejection_code = "4001"
            fatal = policy == "configuration"
            request_rejected = policy == "request"
            new_connection = policy == "retry_new_connection"
            exc.close()
        except Exception as exc:
            error = type(exc).__name__
            if isinstance(exc, (urllib.error.URLError, OSError, http.client.HTTPException)):
                cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                transport_error = {"type": type(cause).__name__,
                                   "errno": getattr(cause, "errno", None),
                                   "message": str(cause)}
                if isinstance(exc, http.client.IncompleteRead):
                    response_bytes = exc.partial
            delay = 0 if isinstance(exc, GatewayEmptyResponse) else min(60., 2. ** attempt)
        finally:
            if on_attempt is not None:
                on_attempt({
                    "attempt": attempt, "status": status, "error": error,
                    **error_response_body(response_bytes),
                    **({"request_url": url, "request_body": payload.decode("utf-8")} if error is not None else {}),
                    **({"rejection_code": rejection_code} if rejection_code else {}),
                    **({"transport_error": transport_error} if transport_error else {}),
                    **({"upstream_error": upstream_error} if upstream_error is not None else {}),
                    "requested_model": body["model"],
                    "served_model": (response or {}).get("model"),
                    "usage": (response or {}).get("usage"),
                    "api_seconds": round(time.monotonic() - began, 6),
                    "retry_wait_seconds": round(retry_waited, 6),
                })
        if error is None:
            return response
        last = error
        if safety_rejected:
            from shellorscreen.provider_refusal import ModelRefusal
            raise ModelRefusal(detail_error["message"], source="interactions", decision="safety")
        remaining()
        if invalid_signature:
            signature_failures += 1
            if signature_failures >= signature_limit:
                raise GatewayInvalidThinkingSignature(
                    f"upstream rejected the thinking signature {signature_failures} times with unchanged request bytes")
            if signature_attempts is not None:
                delay = 2.0
        else:
            other_failures += 1
        if fatal:
            raise GatewayStopped(f"gateway configuration error: {error}")
        if request_rejected:
            raise GatewayRequestRejected(f"gateway rejected this request: {error}")
        if other_failures >= attempts or (signature_attempts is None and attempt >= attempts):
            break
        throttled = status == 429 or error in ("GatewayRateLimited", "gateway_rate_limit")
        if throttled:
            delay = max(delay or 0, rate_delay)
            rate_delay = delay * 2
        if delay:
            retry_wait_started = time.monotonic()
            sleep(min(delay + random.uniform(0, 1), 60., remaining()))
            retry_waited = time.monotonic() - retry_wait_started
        else:
            retry_waited = 0.0
    if last in ("http_429", "GatewayRateLimited", "gateway_rate_limit"):
        raise GatewayRateLimited(f"gateway exhausted {attempts} attempts: {last}")
    if last in ("GatewayEmptyResponse", "GatewayCredentialLookupFailed"):
        raise GatewayEmptyResponse(f"gateway exhausted {attempts} requests; last reply had no output or model metadata")
    cause = f"{transport_error['type']}: {transport_error['message']}" if transport_error is not None else last
    raise GatewayTransportExhausted(f"gateway exhausted {attempts} consecutive requests: {cause}")
