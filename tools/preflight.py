#!/usr/bin/env python3
"""Диагностика запуска: окружение, пак, LLM, дисплей, SVG (resvg-py) и журналы.

Запуск: `.venv/bin/python tools/preflight.py` или `python main.py --diagnose`.
Проверка не создаёт игровую сессию и не меняет состояние; при ошибке возвращает
код 2, чтобы лаунчер не открывал окно с заведомо сломанной конфигурацией.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

from agents.client import OpenAICompatClient  # noqa: E402
from agents.errors import LLMError  # noqa: E402
from engine.config import ConfigBundle, ConfigError, load_config_bundle  # noqa: E402
from engine.loader import PackLoadError, PackLoader  # noqa: E402
from engine.registry import Registry  # noqa: E402

CheckStatus = Literal["ok", "warn", "fail"]
_STATUS_LABEL = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}
_DEPENDENCIES = (
    ("pygame", "pygame-ce"),
    ("pydantic", "pydantic"),
    ("yaml", "PyYAML"),
    ("resvg_py", "resvg-py"),
)
_FONT_FAMILIES = ("dejavusans", "liberationsans", "notosans", "arial")


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status != "fail"

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


@dataclass
class Report:
    checks: list[CheckResult] = field(default_factory=list)

    def add(self, name: str, status: CheckStatus, detail: str = "") -> None:
        self.checks.append(CheckResult(name=name, status=status, detail=detail))

    @property
    def errors(self) -> list[CheckResult]:
        return [check for check in self.checks if check.status == "fail"]

    @property
    def warnings(self) -> list[CheckResult]:
        return [check for check in self.checks if check.status == "warn"]

    @property
    def exit_code(self) -> int:
        return 2 if self.errors else 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": not self.errors,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "checks": [check.as_dict() for check in self.checks],
        }


def render_report(report: Report) -> str:
    lines = ["Fallout Adventure — диагностика запуска"]
    for check in report.checks:
        label = _STATUS_LABEL[check.status]
        lines.append(f"[{label}] {check.name}" + (f": {check.detail}" if check.detail else ""))
    lines.append("")
    if report.errors:
        lines.append(
            f"ИТОГ: {len(report.errors)} блокирующих ошибок; "
            "исправь их до запуска игры."
        )
    elif report.warnings:
        lines.append(
            f"ИТОГ: можно запускать, но есть предупреждения ({len(report.warnings)})."
        )
    else:
        lines.append("ИТОГ: всё готово к плейтесту.")
    return "\n".join(lines)


def run_preflight(
    root: Path | str = ROOT,
    *,
    client_factory: Callable[[Any], Any] | None = None,
    check_llm: bool = True,
    check_display: bool = True,
    check_svg: bool = True,
    check_cairo: bool | None = None,
) -> Report:
    """Собрать отчёт. Сетевой вызов — только health() LLM, если check_llm."""

    if check_cairo is False:
        check_svg = False
    report = Report()
    root = Path(root).resolve()

    version = platform.python_version()
    if sys.version_info[:2] == (3, 11):
        report.add("Python", "ok", f"{version} ({sys.executable})")
    elif sys.version_info[:2] < (3, 11):
        report.add("Python", "fail", f"{version}: нужен Python 3.11")
    else:
        report.add(
            "Python",
            "warn",
            f"{version}: проект зафиксирован на Python 3.11 ({sys.executable})",
        )

    missing: list[str] = []
    for module_name, label in _DEPENDENCIES:
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - диагностика показывает любую причину
            missing.append(f"{label}: {_short(exc)}")
    if missing:
        report.add("Зависимости", "fail", "; ".join(missing))
    else:
        report.add("Зависимости", "ok", ", ".join(label for _, label in _DEPENDENCIES))

    try:
        bundle = load_config_bundle(root)
    except ConfigError as exc:
        report.add("Конфиги", "fail", f"{exc.path}: {exc.detail}")
        return report
    except Exception as exc:  # noqa: BLE001
        report.add("Конфиги", "fail", _short(exc))
        return report
    report.add(
        "Конфиги",
        "ok",
        f"пак {bundle.settings.game.pack}, схема {bundle.settings.meta.schema_version}",
    )

    try:
        registry = PackLoader.from_bundle(bundle).load()
    except PackLoadError as exc:
        report.add("Пак", "fail", _short(exc))
        return report
    except Exception as exc:  # noqa: BLE001
        report.add("Пак", "fail", _short(exc))
        return report
    report.add(
        "Пак",
        "ok",
        f"{registry.pack_id}: локаций {len(registry.locations)}, "
        f"NPC {len(registry.characters)}, предметов {len(registry.items)}",
    )

    start = bundle.rules.start
    if start.intro and start.goal:
        report.add("Стартовая подсказка", "ok", "intro и goal заданы в rules.yaml")
    else:
        report.add(
            "Стартовая подсказка",
            "warn",
            "в rules.start нет intro/goal: игрок не увидит, что делать",
        )

    if not check_llm:
        report.add("LLM", "warn", "проверка пропущена (--skip-llm)")
    elif not bundle.settings.features.llm:
        report.add("LLM", "warn", "features.llm выключен: обычный запуск будет без LLM")
    else:
        factory = client_factory or OpenAICompatClient
        try:
            client = factory(bundle.llm.provider)
            model = client.health()
            base = getattr(client, "base_url", bundle.llm.provider.base_url)
            limits = (
                f"parser {bundle.llm.parser.timeout_s} с/{bundle.llm.parser.max_tokens}, "
                f"dialogue {bundle.llm.dialogue.timeout_s} с/{bundle.llm.dialogue.max_tokens}, "
                f"narrator {bundle.llm.narrator.timeout_s} с/{bundle.llm.narrator.max_tokens}"
            )
            report.add(
                "LLM",
                "ok",
                f"{model} @ {base} ({limits}; попыток "
                f"{bundle.llm.provider.max_attempts})",
            )
        except LLMError as exc:
            report.add("LLM", "fail", f"[{exc.code}] {exc.message}")
        except Exception as exc:  # noqa: BLE001
            report.add("LLM", "fail", _short(exc))

    if check_display:
        _check_display(report, bundle)
    else:
        report.add("Дисплей", "warn", "проверка пропущена (--no-display)")

    if check_svg:
        _check_svg(report, registry)
    else:
        report.add("SVG", "warn", "проверка пропущена (--no-svg)")

    try:
        logs_dir = bundle.logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=logs_dir, prefix=".preflight-", delete=True
        ) as handle:
            handle.write(b"ok")
            handle.flush()
        report.add("Журналы", "ok", f"каталог доступен для записи: {logs_dir}")
    except OSError as exc:
        report.add("Журналы", "fail", f"{bundle.logs_dir}: {exc}")

    return report


def _check_display(report: Report, bundle: ConfigBundle) -> None:
    try:
        import pygame

        from ui.layout import fit_window_size
    except Exception as exc:  # noqa: BLE001
        report.add("Дисплей", "fail", f"pygame/ui не импортируются: {_short(exc)}")
        return

    pygame_was_init = pygame.display.get_init()
    try:
        if not pygame_was_init:
            pygame.display.init()
        desktop_sizes = pygame.display.get_desktop_sizes()
        desktop = tuple(desktop_sizes[0]) if desktop_sizes else None
        if desktop is None:
            report.add("Дисплей", "warn", "не удалось определить размер рабочего стола")
        else:
            window = fit_window_size(
                tuple(bundle.settings.window.default_size),
                tuple(bundle.settings.window.min_size),
                tuple(bundle.settings.window.max_size),
                desktop,
            )
            min_w, min_h = bundle.settings.window.min_size
            detail = (
                f"дисплей {desktop[0]}×{desktop[1]}, "
                f"окно {window[0]}×{window[1]}"
            )
            if desktop[0] < min_w or desktop[1] < min_h:
                report.add(
                    "Дисплей",
                    "warn",
                    detail
                    + f"; дисплей меньше минимального окна {min_w}×{min_h}",
                )
            else:
                report.add("Дисплей", "ok", detail)

        if not pygame.font.get_init():
            pygame.font.init()
        found = [
            family
            for family in _FONT_FAMILIES
            if pygame.font.match_font(family) is not None
        ]
        if found:
            report.add("Шрифты", "ok", f"найден кириллический шрифт: {found[0]}")
        else:
            report.add(
                "Шрифты",
                "warn",
                "DejaVu/Liberation/Noto/Arial не найдены: кириллица может не отрисоваться",
            )
    except Exception as exc:  # noqa: BLE001 - нет DISPLAY не должен ронять диагностику
        report.add("Дисплей", "warn", f"не проверен (нет дисплея?): {_short(exc)}")
    finally:
        if not pygame_was_init and pygame.display.get_init():
            pygame.display.quit()


def _check_svg(report: Report, registry: Registry) -> None:
    try:
        from ui.render import SceneRenderer

        renderer = SceneRenderer(
            registry.svg_dir,
            character_svg_dir=registry.character_svg_dir,
        )
        present = tuple(
            sorted(registry.characters.values(), key=lambda item: item.id)
        )
        for location in sorted(
            registry.locations.values(), key=lambda item: item.id
        ):
            for night in (False, True):
                surface = renderer.render(location, (160, 120), night, present)
                if surface.get_size() != (160, 120):
                    raise ValueError(
                        f"{location.svg}: неожиданный размер {surface.get_size()}"
                    )
                if renderer.last_error is not None:
                    raise ValueError(renderer.last_error)
        sprites: list[str] = []
        for character in sorted(
            registry.characters.values(), key=lambda item: item.id
        ):
            if not character.sprite:
                continue
            surface = renderer.render_sprite(character.sprite, (100, 200))
            if surface is None or surface.get_size() != (100, 200):
                raise ValueError(
                    renderer.last_error
                    or f"{character.id}: спрайт {character.sprite} не отрисован"
                )
            sprites.append(character.sprite)
        report.add(
            "SVG",
            "ok",
            f"сцены ({len(registry.locations)} локаций) и спрайты "
            f"({len(sprites)}) растеризуются через resvg-py",
        )
    except Exception as exc:  # noqa: BLE001
        report.add(
            "SVG",
            "warn",
            f"SVG-сцена недоступна ({_short(exc)}); будет placeholder",
        )


def _short(value: object, limit: int = 500) -> str:
    text = " ".join(str(value).split())
    if not text:
        text = type(value).__name__
    return text if len(text) <= limit else text[:limit] + "…"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Диагностика окружения Fallout Adventure")
    parser.add_argument("--root", type=Path, default=ROOT, help="корень проекта")
    parser.add_argument("--skip-llm", action="store_true", help="не проверять LLM")
    parser.add_argument("--no-display", action="store_true", help="не проверять дисплей")
    parser.add_argument("--no-svg", action="store_true", help="не проверять SVG/resvg-py")
    parser.add_argument(
        "--no-cairo",
        dest="no_svg",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--json", action="store_true", help="вывести отчёт в JSON")
    args = parser.parse_args(argv)
    report = run_preflight(
        args.root,
        check_llm=not args.skip_llm,
        check_display=not args.no_display,
        check_svg=not args.no_svg,
    )
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        print(render_report(report))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "CheckResult",
    "Report",
    "main",
    "render_report",
    "run_preflight",
]
