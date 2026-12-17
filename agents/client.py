"""OpenAI-совместимый клиент.

Один вызов — один HTTP-запрос. Retry/repair живут в агентах: клиент не знает,
почему ответ может быть невалидным. Транспорт подменяем, сеть в unit-тестах не
используется.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Mapping, Protocol

from agents.errors import (
    LLMError,
    LLMHTTPError,
    LLMProtocolError,
    LLMResponseError,
    LLMTimeout,
    LLMUnavailable,
)
from agents.llm_log import LLMLogger
from agents.transport import (
    HTTPResponse,
    Transport,
    TransportError,
    TransportTimeout,
    UrllibTransport,
)
from agents.types import LLMMessage, LLMRequest, LLMResult, LLMUsage
from engine.config import LLMProviderConfig

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class LLMClient(Protocol):
    def complete(self, request: LLMRequest) -> LLMResult: ...

    def health(self) -> str: ...


class OpenAICompatClient:
    """Клиент `/v1/models` и `/v1/chat/completions`."""

    def __init__(
        self,
        config: LLMProviderConfig,
        *,
        transport: Transport | None = None,
        logger: LLMLogger | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.transport = transport or UrllibTransport()
        self.logger = logger
        self.environ = environ if environ is not None else os.environ
        self.base_url = self._resolve_base_url()
        self.model = self.environ.get("FA_LLM_MODEL", config.model).strip() or config.model

    def _resolve_base_url(self) -> str:
        value = self.environ.get("FA_LLM_URL", self.config.base_url).strip().rstrip("/")
        if not (value.startswith("http://") or value.startswith("https://")):
            raise ValueError("FA_LLM_URL должен начинаться с http:// или https://")
        return value

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.config.api_key_env:
            key = self.environ.get(self.config.api_key_env, "").strip()
            if not key:
                raise LLMError(
                    "llm_missing_api_key",
                    f"Не задана переменная окружения {self.config.api_key_env}.",
                )
            headers["Authorization"] = f"Bearer {key}"
        return headers

    # ------------------------------------------------------------------ health
    def health(self) -> str:
        """Быстрый fail-fast на старте. Возвращает фактическую модель."""

        if not self.config.health_check:
            return self.model
        try:
            response = self.transport.request(
                "GET",
                self._url("models"),
                headers=self._headers(),
                timeout=float(self.config.startup_timeout_s),
            )
        except TransportTimeout as exc:
            raise LLMTimeout(f"LLM не ответил за {self.config.startup_timeout_s} с: {exc}") from exc
        except TransportError as exc:
            raise LLMUnavailable(f"LLM недоступен: {exc}") from exc
        except LLMError:
            raise
        if response.status != 200:
            raise LLMUnavailable(
                f"LLM ответил HTTP {response.status}: {_short(response.text())}"
            )
        try:
            payload = json.loads(response.text())
        except json.JSONDecodeError as exc:
            raise LLMUnavailable(f"LLM вернул не JSON в /models: {exc}") from exc
        models = _model_ids(payload)
        if not models:
            raise LLMUnavailable("LLM не вернул список моделей в /models.")
        if self.model not in models:
            raise LLMError(
                "llm_model_missing",
                f"Модель {self.model!r} отсутствует на сервере. Доступны: "
                + ", ".join(models),
            )
        return self.model

    # ------------------------------------------------------------------ complete
    def complete(self, request: LLMRequest) -> LLMResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [message.as_payload() for message in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "seed": request.seed,
        }
        if request.schema is not None:
            if self.config.structured_output == "json_schema":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "fallout_response",
                        "strict": True,
                        "schema": dict(request.schema),
                    },
                }
            else:
                payload["response_format"] = {"type": "json_object"}

        started = time.perf_counter()
        try:
            response = self.transport.request(
                "POST",
                self._url("chat/completions"),
                payload=payload,
                headers=self._headers(),
                timeout=float(request.timeout_s),
            )
        except TransportTimeout as exc:
            latency = _elapsed_ms(started)
            error = LLMTimeout(
                f"LLM не ответил за {request.timeout_s:g} с: {exc}"
            )
            self._log_error(request, error, latency)
            raise error from exc
        except TransportError as exc:
            latency = _elapsed_ms(started)
            error = LLMUnavailable(f"LLM недоступен: {exc}", retryable=exc.retryable)
            self._log_error(request, error, latency)
            raise error from exc
        except LLMError as exc:
            latency = _elapsed_ms(started)
            self._log_error(request, exc, latency)
            raise
        latency = _elapsed_ms(started)

        if response.status != 200:
            error = LLMHTTPError(
                response.status,
                f"LLM ответил HTTP {response.status}: {_short(response.text())}",
                retryable=response.status in _RETRYABLE_STATUS,
            )
            self._log_error(request, error, latency)
            raise error

        try:
            result = self._parse_response(response, latency)
        except LLMError as exc:
            self._log_error(request, exc, latency)
            raise
        if not result.content.strip():
            error = LLMResponseError(
                "LLM вернул пустой content"
                + (" (ответ обрезан по max_tokens)." if result.finish_reason == "length" else "."),
                retryable=result.finish_reason == "length",
            )
            self._log_error(request, error, latency, result=result)
            raise error
        if result.finish_reason == "length":
            error = LLMResponseError(
                "LLM обрезал ответ по max_tokens; JSON неполный.",
                retryable=True,
            )
            self._log_error(request, error, latency, result=result)
            raise error
        if result.finish_reason == "content_filter":
            error = LLMResponseError("LLM остановлен content filter.")
            self._log_error(request, error, latency, result=result)
            raise error

        if self.logger is not None:
            self.logger.record(request, result=result, latency_ms=latency, model=result.model)
        return result

    def _parse_response(self, response: HTTPResponse, latency_ms: int) -> LLMResult:
        try:
            payload = json.loads(response.text())
        except json.JSONDecodeError as exc:
            raise LLMProtocolError(f"LLM вернул не JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise LLMProtocolError("LLM вернул JSON не объектом.")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMProtocolError("В ответе LLM нет choices.")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise LLMProtocolError("choice в ответе LLM имеет неверный тип.")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMProtocolError("В ответе LLM нет message.")
        content = message.get("content")
        if not isinstance(content, str):
            content = ""
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        if not isinstance(reasoning, str):
            reasoning = ""
        finish_reason = choice.get("finish_reason")
        if not isinstance(finish_reason, str):
            finish_reason = ""
        model = payload.get("model")
        if not isinstance(model, str) or not model:
            model = self.model
        return LLMResult(
            content=content,
            reasoning=reasoning,
            model=model,
            finish_reason=finish_reason,
            usage=LLMUsage.from_payload(payload.get("usage")),
            latency_ms=latency_ms,
            status=response.status,
        )

    def _log_error(
        self,
        request: LLMRequest,
        error: LLMError,
        latency_ms: int,
        *,
        result: LLMResult | None = None,
    ) -> None:
        if self.logger is not None:
            self.logger.record(
                request,
                result=result,
                error=error,
                latency_ms=latency_ms,
                model=(result.model if result is not None else self.model),
            )


def _elapsed_ms(started: float) -> int:
    return int(round((time.perf_counter() - started) * 1000))


def _short(value: str, limit: int = 500) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit] + "…"


def _model_ids(payload: object) -> list[str]:
    if not isinstance(payload, dict):
        return []
    ids: list[str] = []
    data = payload.get("data")
    if isinstance(data, list):
        for entry in data:
            if not isinstance(entry, dict):
                continue
            for key in ("id", "model", "name"):
                value = entry.get(key)
                if isinstance(value, str) and value and value not in ids:
                    ids.append(value)
                    break
    models = payload.get("models")
    if isinstance(models, list):
        for entry in models:
            if not isinstance(entry, dict):
                continue
            for key in ("id", "model", "name"):
                value = entry.get(key)
                if isinstance(value, str) and value and value not in ids:
                    ids.append(value)
                    break
    return ids


__all__ = ["LLMClient", "OpenAICompatClient"]
