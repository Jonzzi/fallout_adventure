"""Диагностика запуска: отчёт, отказ LLM и CLI без сети."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import main as cli
import tools.preflight as preflight
from agents.errors import LLMUnavailable, LLMError

ROOT = Path(__file__).resolve().parents[1]


class HealthyClient:
    def __init__(self, config) -> None:
        self.config = config
        self.base_url = config.base_url

    def health(self) -> str:
        return self.config.model


class DeadClient:
    def __init__(self, config) -> None:
        self.config = config
        self.base_url = config.base_url

    def health(self) -> str:
        raise LLMUnavailable("провайдер не отвечает")


class ModelMissingClient:
    def __init__(self, config) -> None:
        self.config = config
        self.base_url = config.base_url

    def health(self) -> str:
        raise LLMError("llm_model_missing", "модель не найдена")


def _names(report: preflight.Report) -> dict[str, preflight.CheckResult]:
    return {check.name: check for check in report.checks}


def test_preflight_reports_ready_without_network() -> None:
    report = preflight.run_preflight(
        ROOT,
        client_factory=HealthyClient,
        check_display=False,
        check_cairo=False,
    )
    checks = _names(report)
    assert report.exit_code == 0
    assert report.errors == []
    assert checks["Python"].status == "ok"
    assert checks["Зависимости"].status == "ok"
    assert checks["Конфиги"].status == "ok"
    assert checks["Пак"].status == "ok"
    assert checks["Пак"].detail == "base_dc: локаций 4, NPC 6, предметов 8"
    assert checks["Стартовая подсказка"].status == "ok"
    assert checks["LLM"].status == "ok"
    assert "llama_cpp_local" in checks["LLM"].detail
    assert "parser 45 с/1024" in checks["LLM"].detail
    assert "dialogue 45 с/2048" in checks["LLM"].detail
    assert "narrator 30 с/1024" in checks["LLM"].detail
    assert "попыток 2" in checks["LLM"].detail
    assert checks["Журналы"].status == "ok"

    text = preflight.render_report(report)
    assert "[OK] LLM" in text
    assert "можно запускать" in text


def test_preflight_svg_check_renders_scenes_with_sprites() -> None:
    report = preflight.run_preflight(
        ROOT,
        client_factory=HealthyClient,
        check_display=False,
        check_cairo=True,
    )
    checks = _names(report)
    assert checks["SVG"].status == "ok"
    assert "4 локаций" in checks["SVG"].detail


def test_preflight_fails_clearly_when_llm_is_down() -> None:
    report = preflight.run_preflight(
        ROOT,
        client_factory=DeadClient,
        check_display=False,
        check_cairo=False,
    )
    checks = _names(report)
    assert report.exit_code == 2
    assert checks["LLM"].status == "fail"
    assert "llm_unavailable" in checks["LLM"].detail
    text = preflight.render_report(report)
    assert "[FAIL] LLM" in text
    assert "блокирующих ошибок" in text
    assert "Traceback" not in text


def test_preflight_reports_model_missing() -> None:
    report = preflight.run_preflight(
        ROOT,
        client_factory=ModelMissingClient,
        check_display=False,
        check_cairo=False,
    )
    llm = _names(report)["LLM"]
    assert llm.status == "fail"
    assert "llm_model_missing" in llm.detail


def test_preflight_cli_skips_checks_and_outputs_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = preflight.main(
        [
            "--root",
            str(ROOT),
            "--skip-llm",
            "--no-display",
            "--no-cairo",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["errors"] == 0
    statuses = {item["name"]: item["status"] for item in payload["checks"]}
    assert statuses["LLM"] == "warn"
    assert statuses["Дисплей"] == "warn"
    assert statuses["SVG"] == "warn"
    assert statuses["Пак"] == "ok"


def test_main_diagnose_passes_no_llm_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_diagnose(argv: list[str]) -> int:
        seen.append(list(argv))
        return 7

    monkeypatch.setattr(preflight, "main", fake_diagnose)
    code = cli.main(["--root", str(ROOT), "--diagnose", "--no-llm"])
    assert code == 7
    assert seen == [["--root", str(ROOT), "--skip-llm"]]


def test_main_diagnose_checks_llm_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_diagnose(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(preflight, "main", fake_diagnose)
    assert cli.main(["--root", str(ROOT), "--diagnose"]) == 0
    assert seen == [["--root", str(ROOT)]]
