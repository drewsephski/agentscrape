"""Shared OpenRouter HTTP client for the staging pipeline.

One pooled ``requests.Session``, a token-bucket rate limiter, retry with
exponential backoff and full jitter, cost accounting, and a 24h disk cache
for image-edit capability checks.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import random
import sys
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

BASE_URL = "https://openrouter.ai/api/v1"
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 240
TIMEOUT = (CONNECT_TIMEOUT_S, READ_TIMEOUT_S)
MAX_ATTEMPTS = 5
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 60.0
EDIT_CACHE_TTL_S = 24 * 60 * 60
BODY_SNIPPET_CHARS = 300
COSTS_PATH = Path(os.getenv("OR_COSTS_PATH", "costs.jsonl"))
EDIT_CACHE_PATH = Path(os.getenv("OR_EDIT_CACHE", ".or_edit_cache.json"))
LOG_PATH = Path(os.getenv("OR_LOG_PATH", "pipeline.log"))

_session: requests.Session | None = None
_session_lock = threading.Lock()
_limiter: TokenBucket | None = None
_limiter_lock = threading.Lock()
_cost_lock = threading.Lock()
_cache_lock = threading.Lock()
_log_configured = False
_log_lock = threading.Lock()
_tls = threading.local()
# One id per run. run.sh exports OR_RUN_ID so vision and stage share a budget.
RUN_ID = os.getenv("OR_RUN_ID") or f"{int(time.time())}-{os.getpid()}"
# Charged when a paid response omits its cost, so the budget still advances.
UNKNOWN_COST_USD = {"generate": 0.10, "describe": 0.01}
_chat_params_lock = threading.Lock()
_chat_params_cache: dict[str, list[str]] | None = None
_image_params_lock = threading.Lock()
_image_params_cache: dict[str, dict[str, Any]] = {}


class OpenRouterError(RuntimeError):
    """Raised when an OpenRouter call fails.

    Every instance carries the model id, HTTP status (or 0 for transport
    failures), and the first 300 characters of the response body.
    """

    def __init__(
        self,
        message: str,
        *,
        model: str,
        status: int,
        body: str,
    ) -> None:
        snippet = (body or "")[:BODY_SNIPPET_CHARS]
        self.model = model
        self.status = status
        self.body = snippet
        super().__init__(
            f"{message} model={model} status={status} body={snippet!r}"
        )


class SpendCapExceeded(OpenRouterError):
    """Raised when the run budget or the 24-hour cap is used up."""


class TokenBucket:
    """Thread-safe token bucket. ``rate`` is tokens (requests) per second."""

    def __init__(self, rate: float, capacity: float | None = None) -> None:
        if rate <= 0:
            raise ValueError(f"OR_MAX_RPS must be > 0, got {rate}")
        self.rate = rate
        self.capacity = capacity if capacity is not None else max(rate, 1.0)
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until one token is available, then consume it."""
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self.updated
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                self.updated = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_s = (1.0 - self.tokens) / self.rate
            time.sleep(wait_s)


def _api_key() -> str:
    key = os.environ.get("OR_API_KEY", "").strip()
    if not key:
        raise OpenRouterError(
            "OR_API_KEY is required",
            model="-",
            status=0,
            body="missing OR_API_KEY",
        )
    return key


def _max_rps() -> float:
    raw = os.getenv("OR_MAX_RPS", "2")
    try:
        return float(raw)
    except ValueError as exc:
        raise OpenRouterError(
            f"OR_MAX_RPS must be a number, got {raw!r}",
            model="-",
            status=0,
            body=raw,
        ) from exc


def _limit(name: str, default: str) -> float:
    """Read a spending limit. Limits cannot be disabled, only raised."""
    raw = os.getenv(name, "").strip() or default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not 0 < value < float("inf"):
        raise OpenRouterError(
            f"{name} must be a number greater than 0, got {raw!r}",
            model="-", status=0, body=raw,
        )
    return value


def _log_level() -> int:
    name = os.getenv("LOG_LEVEL", "INFO").upper()
    return getattr(logging, name, logging.INFO)


def _configure_logging() -> logging.Logger:
    global _log_configured
    logger = logging.getLogger("pipeline")
    with _log_lock:
        if _log_configured:
            logger.setLevel(_log_level())
            return logger
        logger.setLevel(_log_level())
        logger.propagate = False
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"
        )
        file_handler = RotatingFileHandler(
            LOG_PATH,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        logger.handlers.clear()
        logger.addHandler(file_handler)
        logger.addHandler(stream_handler)
        _log_configured = True
        return logger


log = _configure_logging()


def _get_session() -> requests.Session:
    global _session
    with _session_lock:
        if _session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            session.headers.update(
                {
                    "Authorization": f"Bearer {_api_key()}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://github.com/agentscrape",
                    "X-Title": "agentscrape",
                }
            )
            _session = session
        return _session


def _get_limiter() -> TokenBucket:
    global _limiter
    with _limiter_lock:
        if _limiter is None:
            _limiter = TokenBucket(_max_rps())
        return _limiter


def _snippet(text: str) -> str:
    return (text or "")[:BODY_SNIPPET_CHARS]


def _retry_after_seconds(response: requests.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    raw = raw.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        delay = (when - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delay)
    except (TypeError, ValueError, OverflowError):
        return None


def _full_jitter_delay(attempt: int) -> float:
    ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * (2 ** attempt))
    return random.uniform(0.0, ceiling)


def _raise_http(
    message: str,
    *,
    model: str,
    status: int,
    body: str,
) -> None:
    raise OpenRouterError(message, model=model, status=status, body=body)


def _request(
    method: str,
    url: str,
    *,
    model: str,
    json_body: dict[str, Any] | None = None,
    auth: bool = True,
) -> requests.Response:
    """Issue one HTTP call with rate limiting and retries.

    Retries 429/500/502/503/504 and connection errors, up to 5 attempts.
    Honours ``Retry-After``. Does not retry 400 or 401.
    """
    session = _get_session() if auth else requests.Session()
    last_error: Exception | None = None
    last_status = 0
    last_body = ""

    for attempt in range(MAX_ATTEMPTS):
        _get_limiter().acquire()
        try:
            response = session.request(
                method,
                url,
                json=json_body,
                timeout=TIMEOUT,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = exc
            last_status = 0
            last_body = str(exc)
            log.warning(
                "transport error attempt=%s/%s model=%s url=%s err=%s",
                attempt + 1,
                MAX_ATTEMPTS,
                model,
                url,
                exc,
            )
            if attempt + 1 >= MAX_ATTEMPTS:
                break
            time.sleep(_full_jitter_delay(attempt))
            continue

        last_status = response.status_code
        last_body = response.text or ""

        if response.status_code < 400:
            return response

        retryable = response.status_code in RETRY_STATUSES
        should_retry_header = response.headers.get("X-Should-Retry", "").lower()
        if should_retry_header == "false":
            retryable = False

        log.warning(
            "http error attempt=%s/%s model=%s status=%s retryable=%s body=%s",
            attempt + 1,
            MAX_ATTEMPTS,
            model,
            response.status_code,
            retryable,
            _snippet(last_body),
        )

        if not retryable or attempt + 1 >= MAX_ATTEMPTS:
            _raise_http(
                "OpenRouter request failed",
                model=model,
                status=response.status_code,
                body=last_body,
            )

        delay = _retry_after_seconds(response)
        if delay is None:
            delay = _full_jitter_delay(attempt)
        time.sleep(delay)

    raise OpenRouterError(
        f"OpenRouter request failed after {MAX_ATTEMPTS} attempts: {last_error}",
        model=model,
        status=last_status,
        body=last_body,
    )


def _parse_json(response: requests.Response, *, model: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise OpenRouterError(
            "OpenRouter returned non-JSON",
            model=model,
            status=response.status_code,
            body=response.text or "",
        ) from exc
    if not isinstance(payload, dict):
        raise OpenRouterError(
            "OpenRouter returned a non-object JSON payload",
            model=model,
            status=response.status_code,
            body=response.text or "",
        )
    if payload.get("error"):
        raise OpenRouterError(
            "OpenRouter returned an error object",
            model=model,
            status=response.status_code,
            body=response.text or "",
        )
    return payload


def _record_cost(payload: dict[str, Any], *, model: str, operation: str) -> float:
    """Append one call to costs.jsonl and return its cost.

    The call has already been paid for, so a missing cost is estimated high
    rather than raised, which would throw the result away.
    """
    usage = payload.get("usage")
    try:
        cost = float(usage["cost"])  # type: ignore[index]
    except (TypeError, KeyError, ValueError):
        cost = UNKNOWN_COST_USD[operation]
        log.warning("usage.cost missing for %s model=%s; assuming %.2f", operation, model, cost)
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "run": RUN_ID,
        "model": model,
        "operation": operation,
        "cost": cost,
    }
    with _cost_lock:
        with COSTS_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    _tls.cost = cost
    log.debug("cost operation=%s model=%s cost=%.6f", operation, model, cost)
    return cost


def _spend() -> tuple[float, float]:
    """Return (this run, last 24 hours) spend from costs.jsonl."""
    run = day = 0.0
    if not COSTS_PATH.exists():
        return run, day
    cutoff = datetime.now(timezone.utc).timestamp() - 24 * 60 * 60
    with _cost_lock, COSTS_PATH.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                cost = float(row["cost"])
                stamp = datetime.fromisoformat(row["timestamp"]).timestamp()
            except (KeyError, TypeError, ValueError) as exc:
                raise OpenRouterError(
                    f"costs.jsonl line {line_no} is unreadable",
                    model="-", status=0, body=line,
                ) from exc
            if row.get("run") == RUN_ID:
                run += cost
            if stamp >= cutoff:
                day += cost
    return run, day


def total_spend() -> float:
    """Return what this run has spent so far."""
    return _spend()[0]


def last_cost() -> float:
    """Return the cost of the most recent call on this thread."""
    return float(getattr(_tls, "cost", 0.0) or 0.0)


def clear_cost() -> None:
    """Forget the last cost, so a call that never bills is not counted twice."""
    _tls.cost = 0.0


def _cap_message() -> str | None:
    run, day = _spend()
    budget, cap = _limit("OR_RUN_BUDGET", "3"), _limit("OR_SPEND_CAP", "10")
    if run >= budget:
        return f"run budget used: ${run:.2f} of ${budget:.2f} (OR_RUN_BUDGET)"
    if day >= cap:
        return f"24-hour cap used: ${day:.2f} of ${cap:.2f} (OR_SPEND_CAP)"
    return None


def spend_cap_reached() -> bool:
    """Return True if the run budget or the 24-hour cap is used up."""
    return _cap_message() is not None


def _ensure_under_cap(*, model: str) -> None:
    _tls.cost = 0.0  # A failed call must not report the previous call's cost.
    message = _cap_message()
    if message:
        raise SpendCapExceeded(message, model=model, status=0, body="")


def _default_stage_model() -> str:
    return os.getenv("STAGE_MODEL", "black-forest-labs/flux-3-1-image")


def _default_vision_model() -> str:
    return os.getenv("VISION_MODEL", "qwen/qwen3-vl-30b-a3b-instruct")


def _compose_prompt(prompt: str, negative_prompt: str) -> str:
    prompt = (prompt or "").strip()
    negative_prompt = (negative_prompt or "").strip()
    if not negative_prompt:
        return prompt
    # OpenRouter's Image API has no negative_prompt field.
    return f"{prompt}\n\nAvoid: {negative_prompt}"


def _decode_image_bytes(item: dict[str, Any], *, model: str, status: int, body: str) -> bytes:
    b64 = item.get("b64_json")
    if isinstance(b64, str) and b64:
        if "," in b64 and b64.startswith("data:"):
            b64 = b64.split(",", 1)[1]
        try:
            return base64.b64decode(b64)
        except (ValueError, TypeError) as exc:
            raise OpenRouterError(
                "data[0].b64_json is not valid base64",
                model=model,
                status=status,
                body=body,
            ) from exc

    url = item.get("url")
    if isinstance(url, str) and url:
        download = _get_session().get(url, timeout=TIMEOUT)
        if download.status_code >= 400:
            raise OpenRouterError(
                "failed to download generated image URL",
                model=model,
                status=download.status_code,
                body=download.text or "",
            )
        return download.content

    raise OpenRouterError(
        "image response contained neither b64_json nor url",
        model=model,
        status=status,
        body=body,
    )


def generate(
    prompt: str,
    negative_prompt: str,
    ref_url: str | None = None,
    aspect_ratio: str = "4:3",
    resolution: str = "1K",
    model: str | None = None,
    seed: int | None = None,
) -> bytes:
    """Edit or generate an image and return raw image bytes.

    When ``ref_url`` is set, the source photo is sent in ``input_references``.
    OpenAI's ``image`` field is not used: OpenRouter ignores it and redraws
    from text alone.
    """
    chosen = model or _default_stage_model()
    _ensure_under_cap(model=chosen)

    if ref_url and not supports_edit(chosen):
        raise OpenRouterError(
            "model does not advertise input_references; refusing to edit",
            model=chosen,
            status=0,
            body="supports_edit=false",
        )

    body: dict[str, Any] = {
        "model": chosen,
        "prompt": _compose_prompt(prompt, negative_prompt),
        "n": 1,
        "response_format": "b64_json",
    }
    # Models differ in what they accept, and an unknown parameter can be a 400.
    wanted = {"aspect_ratio": aspect_ratio, "resolution": resolution,
              "output_format": "jpeg", "quality": "high", "seed": seed}
    advertised = _advertised_image_params(chosen)
    for name, value in wanted.items():
        if value is None:
            continue
        if name in advertised or (not advertised and name in ("aspect_ratio", "resolution", "output_format")):
            body[name] = value
        else:
            log.debug("model=%s does not advertise %s; omitting it", chosen, name)
    if ref_url:
        # Live OpenAPI requires type=image_url on each ContentPartImage.
        body["input_references"] = [
            {"type": "image_url", "image_url": {"url": ref_url}}
        ]

    log.info(
        "generate model=%s edit=%s aspect_ratio=%s resolution=%s",
        chosen,
        bool(ref_url),
        aspect_ratio,
        resolution,
    )
    response = _request(
        "POST",
        f"{BASE_URL}/images",
        model=chosen,
        json_body=body,
    )
    payload = _parse_json(response, model=chosen)
    _record_cost(
        payload,
        model=chosen,
        operation="generate",
    )

    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise OpenRouterError(
            "image response missing data[0]",
            model=chosen,
            status=response.status_code,
            body=response.text or "",
        )
    image_bytes = _decode_image_bytes(
        data[0],
        model=chosen,
        status=response.status_code,
        body=response.text or "",
    )
    if not image_bytes:
        raise OpenRouterError(
            "decoded image was empty",
            model=chosen,
            status=response.status_code,
            body=response.text or "",
        )
    return image_bytes


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in {"text", "output_text"}:
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def _extract_json_object(text: str, *, model: str, status: int, body: str) -> dict[str, Any]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise OpenRouterError(
            "vision reply contained no JSON object",
            model=model,
            status=status,
            body=body,
        )
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise OpenRouterError(
            "vision reply JSON failed to parse",
            model=model,
            status=status,
            body=body,
        ) from exc
    if not isinstance(parsed, dict):
        raise OpenRouterError(
            "vision reply JSON was not an object",
            model=model,
            status=status,
            body=body,
        )
    return parsed


def _chat_supported_parameters(model: str) -> list[str]:
    """Return catalog ``supported_parameters`` for a chat/vision model."""
    global _chat_params_cache
    with _chat_params_lock:
        if _chat_params_cache is None:
            cache: dict[str, list[str]] = {}
            for row in list_models():
                mid = row.get("id")
                params = row.get("supported_parameters") or []
                if isinstance(mid, str) and isinstance(params, list):
                    cache[mid] = [p for p in params if isinstance(p, str)]
            _chat_params_cache = cache
        return list(_chat_params_cache.get(model, []))


def _image_supported_parameters(model: str) -> dict[str, Any]:
    """Return the union of image-endpoint ``supported_parameters`` for ``model``."""
    with _image_params_lock:
        cached = _image_params_cache.get(model)
        if cached is not None:
            return dict(cached)

    author, slug = _split_model_id(model)
    url = f"{BASE_URL}/images/models/{quote(author, safe='')}/{quote(slug, safe=':')}/endpoints"
    response = _request("GET", url, model=model)
    payload = _parse_json(response, model=model)
    endpoints = payload.get("endpoints")
    union: dict[str, Any] = {}
    if isinstance(endpoints, list):
        for endpoint in endpoints:
            if not isinstance(endpoint, dict):
                continue
            params = endpoint.get("supported_parameters")
            if isinstance(params, dict):
                union.update(params)
    with _image_params_lock:
        _image_params_cache[model] = union
    return dict(union)


def _advertised_image_params(model: str) -> dict[str, Any]:
    """Return the model's image parameters, or {} when they cannot be read."""
    try:
        return _image_supported_parameters(model)
    except OpenRouterError:
        log.warning("could not read image parameters for model=%s", model)
        return {}


def supported_aspect_ratios(model: str) -> list[str]:
    """Return advertised ``aspect_ratio`` enum values for ``model``.

    ``auto`` is omitted: callers must pick a concrete ratio from the source
    photo. An empty list means the endpoint did not advertise the parameter.
    """
    try:
        params = _image_supported_parameters(model)
    except OpenRouterError:
        log.warning("could not read aspect ratios for model=%s", model)
        return []
    spec = params.get("aspect_ratio")
    values: list[Any]
    if isinstance(spec, dict):
        raw = spec.get("values")
        values = raw if isinstance(raw, list) else []
    elif isinstance(spec, list):
        values = spec
    else:
        values = []
    ratios: list[str] = []
    for value in values:
        if isinstance(value, str) and value and value != "auto":
            ratios.append(value)
    return ratios


def describe(
    image_url: str | list[str],
    system: str,
    user: str,
    response_format: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Send one or more images to a vision model and return the parsed JSON.

    Images may be https or data URLs.

    ``response_format`` may be ``\"json_object\"``. When omitted, json_object
    is used if the model advertises ``response_format``; otherwise the
    existing JSON extractor is used.
    """
    chosen = model or _default_vision_model()
    images = [image_url] if isinstance(image_url, str) else list(image_url)
    _ensure_under_cap(model=chosen)
    wanted = response_format
    if wanted is None and "response_format" in _chat_supported_parameters(chosen):
        wanted = "json_object"
    if wanted and "response_format" not in _chat_supported_parameters(chosen):
        log.info("model=%s does not advertise response_format; using extractor", chosen)
        wanted = None

    body: dict[str, Any] = {
        "model": chosen,
        "temperature": 0.1,
        "max_tokens": 3000,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user},
                    *({"type": "image_url", "image_url": {"url": u}} for u in images),
                ],
            },
        ],
    }
    if wanted == "json_object":
        body["response_format"] = {"type": "json_object"}
    log.debug("describe model=%s response_format=%s", chosen, wanted)
    try:
        response = _request(
            "POST",
            f"{BASE_URL}/chat/completions",
            model=chosen,
            json_body=body,
        )
    except OpenRouterError as exc:
        if wanted == "json_object" and exc.status == 400:
            log.warning("json_object rejected by model=%s; retrying without it", chosen)
            body.pop("response_format", None)
            response = _request(
                "POST",
                f"{BASE_URL}/chat/completions",
                model=chosen,
                json_body=body,
            )
        else:
            raise
    payload = _parse_json(response, model=chosen)
    _record_cost(
        payload,
        model=chosen,
        operation="describe",
    )

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise OpenRouterError(
            "vision response missing choices[0]",
            model=chosen,
            status=response.status_code,
            body=response.text or "",
        )
    choice0 = choices[0] if isinstance(choices[0], dict) else {}
    if choice0.get("error"):
        raise OpenRouterError(
            "vision choice contained an error",
            model=chosen,
            status=response.status_code,
            body=response.text or "",
        )
    message = choice0.get("message") if isinstance(choice0.get("message"), dict) else {}
    text = _message_text(message.get("content"))
    if not text.strip():
        raise OpenRouterError(
            "vision response had empty message content",
            model=chosen,
            status=response.status_code,
            body=response.text or "",
        )
    return _extract_json_object(
        text,
        model=chosen,
        status=response.status_code,
        body=response.text or "",
    )


def list_models(*, output_modalities: str | None = None) -> list[dict[str, Any]]:
    """Return the OpenRouter model catalog, optionally filtered by modality."""
    url = f"{BASE_URL}/models"
    if output_modalities:
        url = f"{url}?output_modalities={quote(output_modalities)}"
    response = _request("GET", url, model="-")
    payload = _parse_json(response, model="-")
    data = payload.get("data")
    if not isinstance(data, list):
        raise OpenRouterError(
            "models response missing data array",
            model="-",
            status=response.status_code,
            body=response.text or "",
        )
    return [row for row in data if isinstance(row, dict)]


def model_exists(model: str) -> bool:
    """Return True if ``model`` appears in the live chat/vision catalog."""
    ids = {row.get("id") for row in list_models()}
    if model in ids:
        return True
    ids_all = {row.get("id") for row in list_models(output_modalities="all")}
    return model in ids_all


def _split_model_id(model: str) -> tuple[str, str]:
    if "/" not in model:
        raise OpenRouterError(
            "model id must be author/slug",
            model=model,
            status=0,
            body=model,
        )
    author, slug = model.split("/", 1)
    if not author or not slug:
        raise OpenRouterError(
            "model id must be author/slug",
            model=model,
            status=0,
            body=model,
        )
    return author, slug


def _params_include_input_references(supported: Any) -> bool:
    if isinstance(supported, dict):
        return "input_references" in supported
    if isinstance(supported, list):
        return "input_references" in supported
    return False


def _load_edit_cache() -> dict[str, Any]:
    if not EDIT_CACHE_PATH.exists():
        return {}
    try:
        payload = json.loads(EDIT_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OpenRouterError(
            "edit capability cache is unreadable",
            model="-",
            status=0,
            body=str(exc),
        ) from exc
    if not isinstance(payload, dict):
        raise OpenRouterError(
            "edit capability cache is not an object",
            model="-",
            status=0,
            body=EDIT_CACHE_PATH.read_text(encoding="utf-8"),
        )
    return payload


def _save_edit_cache(cache: dict[str, Any]) -> None:
    tmp = EDIT_CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(EDIT_CACHE_PATH)


def supports_edit(model: str) -> bool:
    """Return True if any endpoint for ``model`` accepts ``input_references``.

    Uses ``GET /api/v1/images/models/{author}/{slug}/endpoints``. The chat
    route ``GET /api/v1/models/{author}/{slug}/endpoints`` lists LLM
    parameters only and never includes ``input_references``. Results are
    cached on disk for 24 hours.
    """
    now = time.time()
    with _cache_lock:
        cache = _load_edit_cache()
        entry = cache.get(model)
        if isinstance(entry, dict):
            checked_at = entry.get("checked_at")
            supported = entry.get("supports_edit")
            if (
                isinstance(checked_at, (int, float))
                and isinstance(supported, bool)
                and now - float(checked_at) < EDIT_CACHE_TTL_S
            ):
                return supported

    author, slug = _split_model_id(model)
    url = f"{BASE_URL}/images/models/{quote(author, safe='')}/{quote(slug, safe=':')}/endpoints"
    response = _request("GET", url, model=model)
    payload = _parse_json(response, model=model)
    endpoints = payload.get("endpoints")
    if not isinstance(endpoints, list):
        raise OpenRouterError(
            "image endpoints response missing endpoints array",
            model=model,
            status=response.status_code,
            body=response.text or "",
        )

    supported = False
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        if _params_include_input_references(endpoint.get("supported_parameters")):
            supported = True
            break

    with _cache_lock:
        cache = _load_edit_cache()
        cache[model] = {"checked_at": now, "supports_edit": supported}
        _save_edit_cache(cache)

    log.info("supports_edit model=%s result=%s", model, supported)
    return supported
