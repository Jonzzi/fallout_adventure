"""HTTP-транспорт без внешних зависимостей.

Клиент не знает, откуда берётся ответ; тесты подменяют транспорт, поэтому
unit-набор Stage 3 не ходит в сеть.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Protocol


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    body: bytes
    headers: Mapping[str, str]

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class TransportError(RuntimeError):
    """Сеть не ответила. `retryable` — подсказка агенту, а не приказ."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        self.retryable = retryable
        super().__init__(message)


class TransportTimeout(TransportError):
    """Таймаут соединения/чтения."""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=True)


class Transport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        payload: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float,
    ) -> HTTPResponse: ...


class UrllibTransport:
    """Минимальный JSON-транспорт поверх stdlib."""

    def request(
        self,
        method: str,
        url: str,
        *,
        payload: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float,
    ) -> HTTPResponse:
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers=dict(headers or {}),
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return HTTPResponse(
                    status=response.status,
                    body=response.read(),
                    headers=dict(response.headers),
                )
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            finally:
                exc.close()
            return HTTPResponse(
                status=exc.code,
                body=body,
                headers=dict(exc.headers or {}),
            )
        except (TimeoutError, socket.timeout) as exc:
            raise TransportTimeout(f"{url}: таймаут {timeout:g} с") from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise TransportTimeout(f"{url}: таймаут {timeout:g} с") from exc
            raise TransportError(f"{url}: {reason}") from exc
        except OSError as exc:
            raise TransportError(f"{url}: {exc}") from exc


def json_body(response: HTTPResponse) -> Any:
    """Разобрать тело ответа; ошибка — TransportError, а не ValueError наружу."""

    try:
        return json.loads(response.text())
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise TransportError(
            f"сервер вернул не JSON (HTTP {response.status}): {exc}",
            retryable=False,
        ) from exc


__all__ = [
    "HTTPResponse",
    "Transport",
    "TransportError",
    "TransportTimeout",
    "UrllibTransport",
    "json_body",
]
