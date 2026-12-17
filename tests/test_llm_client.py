"""Клиент провайдера: контракт OpenAI-compatible без сети."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agents.client import OpenAICompatClient
from agents.errors import (
    LLMError,
    LLMHTTPError,
    LLMProtocolError,
    LLMResponseError,
    LLMTimeout,
    LLMUnavailable,
)
from agents.llm_log import LLMLogger
from agents.transport import HTTPResponse, TransportError, TransportTimeout
from agents.types import LLMMessage, LLMRequest
from engine.config import LLMProviderConfig, load_llm

ROOT = Path(__file__).resolve().parents[1]
BASE_PROVIDER = load_llm(ROOT / "config" / "llm.yaml").provider
PROVIDER = BASE_PROVIDER.model_copy(update={"health_check": False})
HEALTH_PROVIDER = BASE_PROVIDER.model_copy(update={"health_check": True})


class FakeTransport:
    def __init__(self, *responses: HTTPResponse | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float,
    ) -> HTTPResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "payload": payload,
                "headers": headers,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("FakeTransport: нет заготовленного ответа")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _json_response(payload: object, status: int = 200) -> HTTPResponse:
    return HTTPResponse(
        status=status,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def _chat(
    content: str = '{"ok": true}',
    *,
    finish_reason: str = "stop",
    reasoning: str = "think",
    usage: dict[str, int] | None = None,
) -> HTTPResponse:
    return _json_response(
        {
            "model": "llama_cpp_local",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": content,
                        "reasoning_content": reasoning,
                    },
                    "finish_reason": finish_reason,
                }
            ],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )


def _request(
    schema: dict[str, Any] | None = None,
    *,
    max_tokens: int = 1024,
    timeout_s: float = 45,
) -> LLMRequest:
    return LLMRequest(
        messages=(
            LLMMessage("system", "system"),
            LLMMessage("user", "user"),
        ),
        schema=schema,
        temperature=0.0,
        max_tokens=max_tokens,
        timeout_s=timeout_s,
        seed=2285,
        agent="parser",
        attempt=1,
        prompt_id="parser.v1",
    )


def test_health_returns_model() -> None:
    transport = FakeTransport(
        _json_response({"object": "list", "data": [{"id": "llama_cpp_local"}]})
    )
    client = OpenAICompatClient(HEALTH_PROVIDER, transport=transport, environ={})
    assert client.health() == "llama_cpp_local"
    call = transport.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://10.22.219.41:9931/v1/models"
    assert call["timeout"] == 5


def test_health_missing_model() -> None:
    transport = FakeTransport(
        _json_response({"object": "list", "data": [{"id": "other"}]})
    )
    client = OpenAICompatClient(HEALTH_PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMError, match="отсутствует") as caught:
        client.health()
    assert caught.value.code == "llm_model_missing"
    assert "other" in caught.value.message


def test_health_http_error() -> None:
    transport = FakeTransport(HTTPResponse(503, b"down", {}))
    client = OpenAICompatClient(HEALTH_PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMUnavailable, match="503"):
        client.health()


def test_health_can_be_disabled() -> None:
    transport = FakeTransport()
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    assert client.health() == "llama_cpp_local"
    assert transport.calls == []


def test_complete_builds_json_schema_request() -> None:
    transport = FakeTransport(_chat())
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    result = client.complete(_request({"type": "object"}))

    assert result.content == '{"ok": true}'
    assert result.reasoning == "think"
    assert result.finish_reason == "stop"
    assert result.usage.total_tokens == 15
    call = transport.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://10.22.219.41:9931/v1/chat/completions"
    assert call["timeout"] == 45
    payload = call["payload"]
    assert payload["model"] == "llama_cpp_local"
    assert payload["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]
    assert payload["temperature"] == 0.0
    assert payload["max_tokens"] == 1024
    assert payload["seed"] == 2285
    assert payload["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "fallout_response",
            "strict": True,
            "schema": {"type": "object"},
        },
    }


def test_complete_json_object_mode() -> None:
    transport = FakeTransport(_chat())
    config = PROVIDER.model_copy(update={"structured_output": "json_object"})
    client = OpenAICompatClient(config, transport=transport, environ={})
    client.complete(_request({"type": "object"}))
    assert transport.calls[0]["payload"]["response_format"] == {"type": "json_object"}


def test_empty_content_is_rejected() -> None:
    transport = FakeTransport(_chat(""))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMResponseError, match="пустой"):
        client.complete(_request())


def test_truncated_content_is_retryable() -> None:
    transport = FakeTransport(_chat('{"intents": [', finish_reason="length"))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMResponseError, match="обрезал") as caught:
        client.complete(_request())
    assert caught.value.retryable is True


def test_http_5xx_is_retryable() -> None:
    transport = FakeTransport(HTTPResponse(503, b"busy", {}))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMHTTPError) as caught:
        client.complete(_request())
    assert caught.value.status == 503
    assert caught.value.retryable is True


def test_http_4xx_is_not_retryable() -> None:
    transport = FakeTransport(HTTPResponse(401, b"no", {}))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMHTTPError) as caught:
        client.complete(_request())
    assert caught.value.retryable is False


def test_timeout_and_max_tokens_come_from_request() -> None:
    transport = FakeTransport(_chat(), _chat())
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    client.complete(_request(max_tokens=768, timeout_s=12))
    client.complete(_request(max_tokens=1536, timeout_s=90))
    assert transport.calls[0]["timeout"] == 12
    assert transport.calls[0]["payload"]["max_tokens"] == 768
    assert transport.calls[1]["timeout"] == 90
    assert transport.calls[1]["payload"]["max_tokens"] == 1536


def test_request_rejects_nonpositive_timeout() -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        _request(timeout_s=0)


def test_transport_timeout_maps_to_llm_timeout() -> None:
    transport = FakeTransport(TransportTimeout("slow"))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMTimeout, match="за 45 с"):
        client.complete(_request())


def test_transport_error_maps_to_unavailable() -> None:
    transport = FakeTransport(TransportError("down"))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMUnavailable):
        client.complete(_request())


def test_non_json_body_is_protocol_error() -> None:
    transport = FakeTransport(HTTPResponse(200, b"not json", {}))
    client = OpenAICompatClient(PROVIDER, transport=transport, environ={})
    with pytest.raises(LLMProtocolError):
        client.complete(_request())


def test_api_key_comes_from_env() -> None:
    transport = FakeTransport(_chat())
    config = PROVIDER.model_copy(update={"api_key_env": "FA_LLM_API_KEY"})
    client = OpenAICompatClient(
        config,
        transport=transport,
        environ={"FA_LLM_API_KEY": "secret"},
    )
    client.complete(_request())
    assert transport.calls[0]["headers"]["Authorization"] == "Bearer secret"


def test_missing_api_key_is_error() -> None:
    config = PROVIDER.model_copy(update={"api_key_env": "FA_LLM_API_KEY"})
    client = OpenAICompatClient(config, transport=FakeTransport(), environ={})
    with pytest.raises(LLMError, match="FA_LLM_API_KEY") as caught:
        client.complete(_request())
    assert caught.value.code == "llm_missing_api_key"


def test_env_overrides_url_and_model() -> None:
    transport = FakeTransport(_chat())
    client = OpenAICompatClient(
        PROVIDER,
        transport=transport,
        environ={
            "FA_LLM_URL": "http://127.0.0.1:9000/v1/",
            "FA_LLM_MODEL": "other_model",
        },
    )
    assert client.base_url == "http://127.0.0.1:9000/v1"
    assert client.model == "other_model"
    client.complete(_request())
    payload = transport.calls[0]["payload"]
    assert payload["model"] == "other_model"
    assert transport.calls[0]["url"] == "http://127.0.0.1:9000/v1/chat/completions"


def test_logger_records_prompts(tmp_path: Path) -> None:
    path = tmp_path / "session-llm.jsonl"
    logger = LLMLogger("session", path, log_prompts=True)
    transport = FakeTransport(_chat())
    client = OpenAICompatClient(PROVIDER, transport=transport, logger=logger, environ={})
    try:
        client.complete(_request({"type": "object"}))
    finally:
        logger.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["agent"] == "parser"
    assert record["ok"] is True
    assert record["request"]["messages"][0]["content"] == "system"
    assert record["response"]["content"] == '{"ok": true}'
    assert record["response"]["usage"]["total_tokens"] == 15


def test_logger_can_hide_prompt_text(tmp_path: Path) -> None:
    path = tmp_path / "session-llm.jsonl"
    logger = LLMLogger("session", path, log_prompts=False)
    transport = FakeTransport(_chat())
    client = OpenAICompatClient(PROVIDER, transport=transport, logger=logger, environ={})
    try:
        client.complete(_request({"type": "object"}))
    finally:
        logger.close()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert "messages" not in record["request"]
    assert record["request"]["message_chars"] == len("system") + len("user")
    assert "content" not in record["response"]
    assert record["response"]["content_chars"] == len('{"ok": true}')


def test_logger_records_error(tmp_path: Path) -> None:
    path = tmp_path / "session-llm.jsonl"
    logger = LLMLogger("session", path)
    transport = FakeTransport(TransportError("down"))
    client = OpenAICompatClient(PROVIDER, transport=transport, logger=logger, environ={})
    try:
        with pytest.raises(LLMUnavailable):
            client.complete(_request())
    finally:
        logger.close()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["ok"] is False
    assert record["error"]["code"] == "llm_unavailable"
    assert record["response"] is None


def test_logger_disabled_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "session-llm.jsonl"
    logger = LLMLogger("session", path, enabled=False)
    transport = FakeTransport(_chat())
    client = OpenAICompatClient(PROVIDER, transport=transport, logger=logger, environ={})
    try:
        client.complete(_request())
    finally:
        logger.close()
    assert not path.exists()
    assert logger.events == []


def test_logger_truncates_long_fields(tmp_path: Path) -> None:
    path = tmp_path / "session-llm.jsonl"
    logger = LLMLogger("session", path, max_field_chars=10)
    transport = FakeTransport(_chat(content="x" * 50, reasoning="y" * 50))
    client = OpenAICompatClient(PROVIDER, transport=transport, logger=logger, environ={})
    try:
        client.complete(_request())
    finally:
        logger.close()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["response"]["content"].startswith("x" * 10)
    assert "truncated" in record["response"]["content"]
    assert record["response"]["reasoning"].startswith("y" * 10)
