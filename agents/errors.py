"""Ошибки LLM-слоя: данные для UI, а не traceback."""
from __future__ import annotations


class LLMError(RuntimeError):
    """Провайдер или ответ модели не годятся для игры."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        if not code:
            raise ValueError("код ошибки LLM не может быть пустым")
        if not message:
            raise ValueError("сообщение ошибки LLM не может быть пустым")
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)


class LLMUnavailable(LLMError):
    """Сервер недоступен или ответил не по контракту."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__("llm_unavailable", message, retryable=retryable)


class LLMTimeout(LLMError):
    """Вызов не уложился в таймаут."""

    def __init__(self, message: str) -> None:
        super().__init__("llm_timeout", message, retryable=True)


class LLMHTTPError(LLMError):
    """HTTP-статус, который не является успешным."""

    def __init__(self, status: int, message: str, *, retryable: bool = False) -> None:
        self.status = status
        super().__init__("llm_http_error", message, retryable=retryable)


class LLMResponseError(LLMError):
    """Ответ получен, но его нельзя использовать."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__("llm_invalid_response", message, retryable=retryable)


class LLMProtocolError(LLMResponseError):
    """Ответ не соответствует OpenAI-совместимой форме."""


__all__ = [
    "LLMError",
    "LLMHTTPError",
    "LLMProtocolError",
    "LLMResponseError",
    "LLMTimeout",
    "LLMUnavailable",
]
