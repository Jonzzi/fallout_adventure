"""Конфиг Stage 3: llm.yaml валидируется до старта игры."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from engine.config import ConfigBundle, LLMConfig, load_config_bundle, load_llm

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "llm.yaml"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return load_config_bundle(ROOT)


def _data() -> dict:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def test_bundle_loads_llm(bundle: ConfigBundle) -> None:
    llm = bundle.llm
    assert llm.meta.schema_version == 1
    assert llm.provider.base_url == "http://10.22.219.41:9931/v1"
    assert llm.provider.model == "llama_cpp_local"
    assert llm.provider.api_key_env is None
    assert llm.provider.max_attempts == 2
    assert llm.provider.structured_output == "json_schema"
    assert llm.parser.max_input_chars == 2000
    assert llm.parser.max_tokens == 1024
    assert llm.parser.timeout_s == 45
    assert llm.dialogue.enabled is True
    assert llm.dialogue.max_tokens == 2048
    assert llm.dialogue.timeout_s == 45
    assert llm.narrator.enabled is False
    assert llm.narrator.max_tokens == 1024
    assert llm.narrator.timeout_s == 30
    assert llm.narrator.actions == ("look", "travel", "wait")
    assert llm.logging.prompts is True


def test_llm_is_part_of_bundle(bundle: ConfigBundle) -> None:
    assert isinstance(bundle.llm, LLMConfig)


def test_base_url_is_normalized() -> None:
    data = _data()
    data["provider"]["base_url"] = "http://127.0.0.1:9931/v1/"
    llm = LLMConfig.model_validate(data)
    assert llm.provider.base_url == "http://127.0.0.1:9931/v1"


def test_bad_base_url_fails() -> None:
    data = _data()
    data["provider"]["base_url"] = "127.0.0.1:9931"
    with pytest.raises(ValidationError, match="http"):
        LLMConfig.model_validate(data)


def test_bad_api_key_env_fails() -> None:
    data = _data()
    data["provider"]["api_key_env"] = "fa-llm-key"
    with pytest.raises(ValidationError, match="UPPER_SNAKE"):
        LLMConfig.model_validate(data)


def test_unknown_llm_field_fails() -> None:
    data = _data()
    data["provider"]["typo"] = True
    with pytest.raises(ValidationError, match="typo"):
        LLMConfig.model_validate(data)


def test_shared_provider_limits_are_gone() -> None:
    data = _data()
    data["provider"]["max_tokens"] = 2048
    data["provider"]["timeout_s"] = 120
    with pytest.raises(ValidationError):
        LLMConfig.model_validate(data)


@pytest.mark.parametrize(
    ("agent", "field", "value"),
    [
        ("parser", "max_tokens", 1),
        ("parser", "timeout_s", 0),
        ("dialogue", "max_tokens", 9000),
        ("dialogue", "timeout_s", 601),
        ("narrator", "max_tokens", 1),
        ("narrator", "timeout_s", 0),
    ],
)
def test_agent_limits_are_validated(agent: str, field: str, value: int) -> None:
    data = _data()
    data[agent][field] = value
    with pytest.raises(ValidationError):
        LLMConfig.model_validate(data)


def test_unknown_narrator_action_fails() -> None:
    data = _data()
    data["narrator"]["actions"] = ["look", "fly"]
    with pytest.raises(ValidationError, match="нарратор"):
        LLMConfig.model_validate(data)


def test_max_attempts_bounds() -> None:
    data = _data()
    data["provider"]["max_attempts"] = 6
    with pytest.raises(ValidationError):
        LLMConfig.model_validate(data)


def test_load_llm_reports_file(tmp_path: Path) -> None:
    path = tmp_path / "llm.yaml"
    path.write_text("meta: {schema_version: 1}\n", encoding="utf-8")
    with pytest.raises(Exception, match="llm.yaml"):
        load_llm(path)
