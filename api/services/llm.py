"""OpenAI-compatible chat client that returns validated pydantic models."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from api.core.config import settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_STRIP_KEYS = {
    "default",
    "title",
    "examples",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "pattern",
    "format",
}

MAX_COMPLETION_TOKENS = 16000
_active_model: str | None = None
_RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    """Raised when the model call fails after retries or returns unusable output."""


class SchemaRejected(LLMError):
    """The API refused the strict JSON schema; the caller retries in json_object mode."""


def strict_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Convert a pydantic JSON schema into the subset OpenAI strict mode accepts."""
    schema = model_cls.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        node = {k: v for k, v in node.items() if k not in _STRIP_KEYS}
        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties", {})
            node["properties"] = {k: walk(v) for k, v in props.items()}
            node["required"] = list(props.keys())
            node["additionalProperties"] = False
            node.setdefault("type", "object")
        for key in ("items", "anyOf", "oneOf", "allOf"):
            if key in node:
                node[key] = walk(node[key])
        return node

    out = walk(schema)
    if defs:
        out["$defs"] = {name: walk(d) for name, d in defs.items()}
    return out


def _uses_reasoning_params(model: str) -> bool:
    return model.lower().startswith(("gpt-5", "o1", "o3", "o4"))


def _build_payload(model: str, messages: list[dict[str, str]], response_format: dict[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "messages": messages, "max_completion_tokens": MAX_COMPLETION_TOKENS}
    if response_format is not None:
        payload["response_format"] = response_format
    if _uses_reasoning_params(model):
        if settings.reasoning_effort in ("minimal", "low", "medium", "high"):
            payload["reasoning_effort"] = settings.reasoning_effort
    else:
        payload["temperature"] = 0.4
    return payload


def _content_text(data: dict[str, Any], request_id: str) -> str:
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    if message.get("refusal"):
        raise LLMError(f"Model refused the request: {message['refusal']} (request {request_id})")
    if choice.get("finish_reason") == "length":
        raise LLMError(f"Model output was cut off at the token limit (request {request_id}); try again")
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not content:
        raise LLMError(f"Model returned empty content (request {request_id})")
    return str(content)


def _error_info(data: dict[str, Any] | None, body: str) -> tuple[str, str]:
    """(code, message) from an OpenAI-style error body."""
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        err = data["error"]
        return str(err.get("code") or ""), str(err.get("message") or "")[:400]
    return "", body[:400]


async def _post(client: httpx.AsyncClient, payload: dict[str, Any]) -> tuple[int, str, dict[str, Any] | None, str, float]:
    url = f"{settings.base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"}
    started = time.monotonic()
    response = await client.post(url, json=payload, headers=headers)
    try:
        data = response.json()
    except ValueError:
        data = None
    return response.status_code, response.text, data, response.headers.get("x-request-id", ""), time.monotonic() - started


async def _complete(messages: list[dict[str, str]], response_format: dict[str, Any] | None, name: str) -> str:
    global _active_model
    if not settings.openai_api_key:
        raise LLMError("OPENAI_API_KEY is not set on the server")

    model = _active_model or settings.model
    attempts = 0
    backoff = 3.0
    timeout = httpx.Timeout(settings.llm_timeout_s, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        while True:
            attempts += 1
            payload = _build_payload(model, messages, response_format)
            try:
                status, body, data, request_id, latency = await _post(client, payload)
            except httpx.TimeoutException as exc:
                # a generation that ran past the limit is not re-sent: it would take just as long again
                raise LLMError(f"The model did not answer within {int(settings.llm_timeout_s)}s; try again or lower LLM_REASONING_EFFORT") from exc
            except httpx.TransportError as exc:
                if attempts >= 2:
                    raise LLMError(f"Model API unreachable ({exc.__class__.__name__}) after {attempts} attempts") from exc
                await asyncio.sleep(backoff)
                backoff *= 2
                continue

            if status == 200 and data is not None:
                usage = data.get("usage") or {}
                logger.info(
                    "llm ok name=%s model=%s request_id=%s latency_ms=%d prompt_tokens=%s completion_tokens=%s",
                    name, model, request_id, int(latency * 1000), usage.get("prompt_tokens"), usage.get("completion_tokens"),
                )
                _active_model = model
                return _content_text(data, request_id)

            code, message = _error_info(data, body)
            logger.warning("llm error name=%s model=%s status=%s code=%s request_id=%s msg=%s", name, model, status, code, request_id, message[:200])

            if code == "model_not_found" and model != settings.fallback_model:
                logger.warning("model %s not available for this key; falling back to %s", model, settings.fallback_model)
                model = settings.fallback_model
                continue

            if status == 400 and response_format and response_format.get("type") == "json_schema" and (
                "schema" in message.lower() or "response_format" in message.lower()
            ):
                raise SchemaRejected(message)

            if status in _RETRY_STATUSES and attempts < 3:
                retry_after = 0.0
                try:
                    retry_after = float(data.get("retry_after", 0)) if isinstance(data, dict) else 0.0
                except (TypeError, ValueError):
                    retry_after = 0.0
                await asyncio.sleep(max(backoff, retry_after))
                backoff *= 2
                continue

            raise LLMError(f"Model API error {status}{' ' + code if code else ''}: {message} (request {request_id or 'n/a'})")


def extract_json(text: str) -> Any:
    """Parse JSON from model output, tolerating code fences and trailing commas."""
    text = text.strip()
    candidates = [text]
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        candidates.append(fence.group(1))
    brace = re.search(r"\{[\s\S]*\}", text)
    if brace:
        candidates.append(brace.group(0))
    for candidate in candidates:
        for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
            try:
                return json.loads(attempt)
            except json.JSONDecodeError:
                continue
    raise LLMError("Model output was not valid JSON")


async def chat_json(system: str, user: str, model_cls: type[T], name: str) -> T:
    """Ask for a `model_cls` instance. Strict structured output first, json_object fallback, one repair pass."""
    if settings.llm_mock:
        from api.services.llm_fixtures import fixture_for

        await asyncio.sleep(0.6)
        return model_cls.model_validate(fixture_for(name, user))

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    schema = strict_schema(model_cls)
    strict_format = {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}
    try:
        text = await _complete(messages, strict_format, name)
    except SchemaRejected as exc:
        logger.warning("strict schema rejected for %s, retrying in json_object mode: %s", name, str(exc)[:200])
        fallback_messages = copy.deepcopy(messages)
        fallback_messages[1]["content"] += (
            "\n\nReturn a single JSON object that matches this JSON Schema exactly (no extra keys, no prose):\n"
            + json.dumps(schema)
        )
        text = await _complete(fallback_messages, {"type": "json_object"}, name)

    raw = extract_json(text)
    try:
        return model_cls.model_validate(raw)
    except ValidationError as exc:
        logger.warning("validation failed for %s, asking the model to repair: %s", name, str(exc)[:300])
        repair_messages = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "Your JSON failed validation:\n" + str(exc)[:1500] + "\nReturn the corrected JSON object only."},
        ]
        text = await _complete(repair_messages, {"type": "json_object"}, name)
        try:
            return model_cls.model_validate(extract_json(text))
        except ValidationError as exc2:
            raise LLMError(f"Model output did not match the {name} schema: {str(exc2)[:300]}") from exc2


def active_model() -> str:
    """The model that most recently succeeded, or the configured one."""
    if settings.llm_mock:
        return "mock"
    return _active_model or settings.model
