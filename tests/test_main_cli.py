"""CLI Stage 3: выбор парсера, parse-only и fail-fast без провайдера."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import main as cli
from agents.errors import LLMUnavailable


ROOT = Path(__file__).resolve().parents[1]


def test_parse_only_with_rules_parser(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        ["--root", str(ROOT), "--no-llm", "--no-log", "--parse-only", "осмотреться"]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload[0]["action"] == "look"
    assert payload[0]["source"] == "player"


def test_parse_only_reports_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        [
            "--root",
            str(ROOT),
            "--no-llm",
            "--no-log",
            "--parse-only",
            "телепортируй меня на Луну",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Не понимаю команду" in captured.err
    assert "Подсказка:" in captured.err
    assert "unknown_command" not in captured.err


def test_default_mode_requires_llm(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class DownClient:
        def __init__(self, config, *, logger=None) -> None:
            self.config = config
            self.logger = logger
            self.base_url = config.base_url

        def health(self) -> str:
            raise LLMUnavailable("провайдер не отвечает")

    monkeypatch.setattr(cli, "OpenAICompatClient", DownClient)
    code = cli.main(["--root", str(ROOT), "--no-log", "--parse-only", "статус"])
    captured = capsys.readouterr()
    assert code == 2
    assert "LLM ERROR [llm_unavailable]" in captured.err
    assert "Traceback" not in captured.err


def test_llm_startup_failure_is_clean(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class DownClient:
        def __init__(self, config, *, logger=None) -> None:
            self.config = config
            self.logger = logger
            self.base_url = config.base_url

        def health(self) -> str:
            raise LLMUnavailable("провайдер не отвечает")

    monkeypatch.setattr(cli, "OpenAICompatClient", DownClient)
    code = cli.main(["--root", str(ROOT), "--llm", "--no-log", "--parse-only", "статус"])
    captured = capsys.readouterr()
    assert code == 2
    assert "LLM ERROR [llm_unavailable]" in captured.err
    assert "Traceback" not in captured.err


def test_llm_and_no_llm_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--root", str(ROOT), "--llm", "--no-llm", "--no-log"])
    assert caught.value.code == 2


def test_build_cosmetic_agents_respects_llm_flag() -> None:
    from agents.dialogue_agent import LLMDialogue
    from engine.config import load_config_bundle
    from engine.loader import PackLoader

    bundle = load_config_bundle(ROOT)
    registry = PackLoader.from_bundle(bundle).load()
    assert cli.build_cosmetic_agents(bundle, registry, use_llm=False) == (None, None)

    fake_client = object()
    narrator, dialogue = cli.build_cosmetic_agents(
        bundle,
        registry,
        use_llm=True,
        client=fake_client,
    )
    assert narrator is None
    assert isinstance(dialogue, LLMDialogue)
    assert dialogue.client is fake_client


def test_build_llm_logger_uses_separate_file(tmp_path: Path) -> None:
    from engine.config import load_config_bundle
    from engine.core import Engine
    from engine.event_log import EventLog
    from engine.loader import PackLoader

    bundle = load_config_bundle(ROOT)
    registry = PackLoader.from_bundle(bundle).load()
    game_path = tmp_path / "session-abc.jsonl"
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("abc", game_path),
        rng_seed=2285,
    )
    try:
        logger = cli.build_llm_logger(bundle, engine)
        try:
            assert logger.path == tmp_path / "session-abc-llm.jsonl"
            assert logger.path != engine.log.path
            assert logger.enabled is True
            assert logger.session_id == engine.log.session_id
        finally:
            logger.close()

        disabled = cli.build_llm_logger(bundle, engine, enabled=False)
        assert disabled.enabled is False
        disabled.close()
    finally:
        engine.log.close()
