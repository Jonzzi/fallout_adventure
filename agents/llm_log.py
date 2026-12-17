"""Отдельный append-only журнал LLM-вызовов.

Игровой журнал остаётся журналом состояния. Промпты, ответы, usage и latency
пишутся сюда, чтобы отладка Stage 3 не загрязняла `intent_applied`/`game_over`.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.errors import LLMError
from agents.types import LLMRequest, LLMResult


class LLMLogger:
    """Best-effort JSONL. Ошибка записи не должна ронять игру."""

    def __init__(
        self,
        session_id: str,
        path: Path | str | None,
        *,
        enabled: bool = True,
        log_prompts: bool = True,
        max_field_chars: int = 20000,
    ) -> None:
        if not session_id:
            raise ValueError("session_id не может быть пустым")
        if max_field_chars < 1:
            raise ValueError("max_field_chars должен быть положительным")
        self.session_id = session_id
        self.path = Path(path).resolve() if path is not None else None
        self.enabled = enabled
        self.log_prompts = log_prompts
        self.max_field_chars = max_field_chars
        self.events: list[dict[str, Any]] = []
        self.last_error: str | None = None
        self._seq = 0
        self._lock = threading.Lock()
        self._closed = False
        self._fh = None
        if self.enabled and self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self.path.open("a", encoding="utf-8")
            except OSError as exc:
                self.last_error = f"{self.path}: {exc}"
                self._fh = None

    def record(
        self,
        request: LLMRequest,
        *,
        result: LLMResult | None = None,
        error: LLMError | None = None,
        latency_ms: int | None = None,
        model: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        record = {
            "seq": None,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "session_id": self.session_id,
            "agent": request.agent,
            "attempt": request.attempt,
            "prompt_id": request.prompt_id,
            "model": (result.model if result is not None else model) or "",
            "latency_ms": latency_ms if latency_ms is not None else (
                result.latency_ms if result is not None else 0
            ),
            "ok": error is None,
            "error": (
                {"code": error.code, "message": error.message}
                if error is not None
                else None
            ),
            "request": self._request_payload(request),
            "response": self._response_payload(result),
        }
        with self._lock:
            if self._closed:
                return
            self._seq += 1
            record["seq"] = self._seq
            self.events.append(record)
            if self._fh is None:
                return
            try:
                self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._fh.flush()
            except OSError as exc:
                self.last_error = f"{self.path}: {exc}"
                self._fh = None

    def _request_payload(self, request: LLMRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "timeout_s": request.timeout_s,
            "seed": request.seed,
        }
        if self.log_prompts:
            payload["messages"] = [message.as_payload() for message in request.messages]
            payload["schema"] = dict(request.schema) if request.schema is not None else None
        else:
            payload["message_count"] = len(request.messages)
            payload["message_chars"] = sum(len(message.content) for message in request.messages)
            payload["schema_chars"] = (
                len(json.dumps(request.schema, ensure_ascii=False))
                if request.schema is not None
                else 0
            )
        return payload

    def _response_payload(self, result: LLMResult | None) -> dict[str, Any] | None:
        if result is None:
            return None
        if self.log_prompts:
            return {
                "content": _truncate(result.content, self.max_field_chars),
                "reasoning": _truncate(result.reasoning, self.max_field_chars),
                "finish_reason": result.finish_reason,
                "usage": result.usage.as_dict(),
            }
        return {
            "content_chars": len(result.content),
            "reasoning_chars": len(result.reasoning),
            "finish_reason": result.finish_reason,
            "usage": result.usage.as_dict(),
        }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._fh is not None:
                self._fh.close()
                self._fh = None

    def __enter__(self) -> "LLMLogger":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "…[truncated]"


__all__ = ["LLMLogger"]
