"""Типы запроса/ответа LLM, не зависящие от транспорта и UI."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

MessageRole = str
FinishReason = str


@dataclass(frozen=True)
class LLMMessage:
    role: MessageRole
    content: str

    def as_payload(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class LLMRequest:
    """Один вызов модели. Схема уже собрана под активный срез."""

    messages: tuple[LLMMessage, ...]
    max_tokens: int
    timeout_s: float
    schema: Mapping[str, Any] | None = None
    temperature: float = 0.0
    seed: int = 0
    agent: str = "parser"
    attempt: int = 1
    prompt_id: str | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("LLM-запрос не может быть пустым")
        if self.max_tokens < 1:
            raise ValueError("max_tokens должен быть положительным")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s должен быть положительным")


@dataclass(frozen=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any] | None) -> "LLMUsage":
        if not isinstance(payload, Mapping):
            return cls()
        return cls(
            prompt_tokens=_int(payload.get("prompt_tokens")),
            completion_tokens=_int(payload.get("completion_tokens")),
            total_tokens=_int(payload.get("total_tokens")),
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class LLMResult:
    content: str
    reasoning: str
    model: str
    finish_reason: str
    usage: LLMUsage = field(default_factory=LLMUsage)
    latency_ms: int = 0
    status: int = 200


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


__all__ = [
    "FinishReason",
    "LLMMessage",
    "LLMRequest",
    "LLMResult",
    "LLMUsage",
    "MessageRole",
]
