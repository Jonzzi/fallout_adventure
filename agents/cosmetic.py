"""Общий JSON-цикл косметических агентов: проверка и repair без записи состояния."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, TypeVar

from pydantic import ValidationError

from agents.client import LLMClient
from agents.errors import LLMError
from agents.types import LLMMessage, LLMRequest

T = TypeVar("T")

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s+")


class ReplyError(RuntimeError):
    """Ответ модели не прошёл проверку; его можно попробовать починить."""


def strip_json_fences(content: str) -> str:
    return _FENCE_RE.sub("", content.strip()).strip()


def first_validation_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"])
    message = str(error["msg"])
    return f"{location}: {message}" if location else message


def short_text(value: str, limit: int) -> str:
    value = _SPACES_RE.sub(" ", value).strip()
    return value if len(value) <= limit else value[:limit] + "…"


def complete_json(
    client: LLMClient,
    *,
    messages: tuple[LLMMessage, ...],
    schema: dict[str, Any],
    temperature: float,
    max_tokens: int,
    timeout_s: float,
    seed: int,
    agent: str,
    prompt_id: str,
    max_attempts: int,
    validate: Callable[[str], T],
) -> T | None:
    """Вызвать модель, проверить JSON и при ошибке один/несколько раз починить."""

    base = messages
    for attempt in range(1, max_attempts + 1):
        request = LLMRequest(
            messages=messages,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            seed=seed,
            agent=agent,
            attempt=attempt,
            prompt_id=prompt_id,
        )
        try:
            result = client.complete(request)
        except LLMError as exc:
            if exc.retryable and attempt < max_attempts:
                continue
            return None
        try:
            return validate(result.content)
        except ReplyError as exc:
            if attempt >= max_attempts:
                return None
            messages = base + (
                LLMMessage("assistant", short_text(result.content, 4000)),
                LLMMessage(
                    "user",
                    f"Предыдущий ответ не прошёл проверку: {short_text(str(exc), 600)}.\n"
                    "Верни ИСПРАВЛЕННЫЙ JSON по той же схеме. Без markdown и пояснений.",
                ),
            )
    return None


def parse_json_object(content: str) -> dict[str, Any]:
    text = strip_json_fences(content)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReplyError(f"невалидный JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ReplyError("ожидался JSON-объект")
    return payload


__all__ = [
    "ReplyError",
    "complete_json",
    "first_validation_error",
    "parse_json_object",
    "short_text",
    "strip_json_fences",
]
