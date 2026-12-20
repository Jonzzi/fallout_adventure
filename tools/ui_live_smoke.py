#!/usr/bin/env python3
"""Живой smoke окна: App + потоковые вызовы + реальный LLM-провайдер.

Запуск: `.venv/bin/python tools/ui_live_smoke.py`
Окно создаётся через SDL dummy, чтобы прогон работал и без рабочего стола;
проверяются настоящие pygame-surface, шрифты, SVG, worker-потоки, блокировка
ввода, пауза, выход и оба журнала. Сеть нужна только этому скрипту.

Код возврата: 0 — окно и маршрут прошли, 1 — поведение не сошлось, 2 — LLM/конфиг.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402

from agents.client import OpenAICompatClient  # noqa: E402
from agents.errors import LLMError  # noqa: E402
from engine.config import ConfigError, load_config_bundle  # noqa: E402
from engine.loader import PackLoadError  # noqa: E402
from main import build_cosmetic_agents, build_engine, build_llm_logger, build_parser  # noqa: E402
from ui.app import App  # noqa: E402
from ui.layout import fit_window_size  # noqa: E402

NAT = "base_dc:npc_nat_wright"
TAKAHASHI = "base_dc:npc_takahashi"
# (команда, действие, время, говорящий, как завершить диалог, уже в диалоге)
ROUTE = [
    ("осмотреться", "look", "2285-10-15T08:01", None, None, False),
    ("поговорить с Нат", "talk", "2285-10-15T08:06", NAT, None, False),
    ("Что нового, Нат?", "talk", "2285-10-15T08:11", NAT, "button", True),
    ("идти на рынок", "travel", "2285-10-15T08:12", None, None, False),
    ("идти к Такахаси", "travel", "2285-10-15T08:13", None, None, False),
    ("поговорить с роботом", "talk", "2285-10-15T08:18", TAKAHASHI, "esc", False),
    ("купить лапшу", "buy", "2285-10-15T08:20", None, None, False),
    ("съесть лапшу", "consume", "2285-10-15T08:25", None, None, False),
    ("ждать 575 минут", "wait", "2285-10-15T18:00", None, None, False),
]


def _fail(message: str) -> None:
    print(f"UI LIVE FAIL: {message}")
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Живой UI-прогон Fallout Adventure")
    parser.add_argument("--root", type=Path, default=ROOT, help="корень проекта")
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="таймаут одного хода, с",
    )
    args = parser.parse_args(argv)

    try:
        bundle = load_config_bundle(args.root)
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        registry, settings, engine = build_engine(bundle, seed=2285)
    except PackLoadError as exc:
        print(f"PACK ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"START ERROR: {exc}", file=sys.stderr)
        return 2

    llm_logger = build_llm_logger(bundle, engine, enabled=True)
    client = OpenAICompatClient(bundle.llm.provider, logger=llm_logger)
    try:
        try:
            model = client.health()
        except LLMError as exc:
            print(f"LLM ERROR [{exc.code}]: {exc.message}", file=sys.stderr)
            return 2
        print(f"LLM: {model} @ {client.base_url}")

        command_parser = build_parser(
            bundle, registry, use_llm=True, client=client
        )
        narrator, dialogue = build_cosmetic_agents(
            bundle, registry, use_llm=True, client=client, engine=engine
        )
        if narrator is not None or dialogue is None:
            print(
                "CONFIG ERROR: для UI-smoke нужны narrator.enabled=false "
                "и dialogue.enabled=true",
                file=sys.stderr,
            )
            return 2

        try:
            pygame.display.init()
            pygame.font.init()
            desktop_sizes = pygame.display.get_desktop_sizes()
            desktop = tuple(desktop_sizes[0]) if desktop_sizes else None
            window_size = fit_window_size(
                tuple(settings.window.default_size),
                tuple(settings.window.min_size),
                tuple(settings.window.max_size),
                desktop,
            )
            screen = pygame.display.set_mode(window_size, pygame.RESIZABLE)
            pygame.display.set_caption(settings.window.title)
        except pygame.error as exc:
            print(f"DISPLAY ERROR: {exc}", file=sys.stderr)
            return 2
        print(
            f"DISPLAY: {window_size[0]}×{window_size[1]} "
            f"(desktop {desktop[0]}×{desktop[1]})"
            if desktop
            else f"DISPLAY: {window_size[0]}×{window_size[1]}"
        )

        app = App(
            engine,
            command_parser,
            settings,
            screen,
            night_alpha=bundle.rules.time.night_alpha,
            narrator=narrator,
            dialogue=dialogue,
        )
        app.draw()
        if app.entries[0][0] != "system" or app.entries[1][0] != "scene":
            _fail("стартовая хроника не показывает подсказку и сцену")
        if app.renderer.last_error is not None:
            _fail(f"SVG-сцена недоступна на старте: {app.renderer.last_error}")
        print("START OK: подсказка и сцена отрисованы, turn=0")

        for command, action, expected_time, speaker_id, end_mode, in_dialogue in ROUTE:
            if (app.dialogue_target is not None) != in_dialogue:
                _fail(
                    f"неверный диалоговый режим перед командой {command!r}: "
                    f"target={app.dialogue_target!r}"
                )
            turn_before = engine.state.turn
            started = time.perf_counter()
            if not app.submit(command):
                _fail(f"ввод отклонён до вызова: {command!r}")
            if not app.busy:
                _fail(f"ход не ушёл в worker: {command!r}")
            banner = app._input_banner()
            if banner is None or not banner.startswith("Модель думает…"):
                _fail(f"нет баннера ожидания: {command!r}: {banner!r}")
            if app.submit("статус"):
                _fail(f"ввод не заблокирован во время вызова: {command!r}")
            app.draw()
            if action != "talk" and engine.state.turn != turn_before:
                _fail(f"состояние изменилось до готовности worker: {command!r}")

            app.wait_for_idle(timeout=args.timeout)
            elapsed = time.perf_counter() - started
            response = app.last_response
            if response is None:
                _fail(f"нет ответа движка: {command!r}: {app.entries[-1]}")
            if not response.ok:
                _fail(f"отказ движка: {command!r}: {response.error}")
            if response.action != action:
                _fail(
                    f"действие {response.action!r} вместо {action!r}: {command!r}"
                )
            actual_time = engine.state.clock.iso()
            if actual_time != expected_time:
                _fail(
                    f"время {actual_time} вместо {expected_time}: {command!r}"
                )
            if speaker_id is not None:
                if app.last_dialogue is None:
                    _fail(f"нет живой реплики NPC: {command!r}")
                speaker, line = app.last_dialogue
                expected_speaker = registry.characters[speaker_id].display_name
                if speaker != expected_speaker:
                    _fail(
                        f"говорящий {speaker!r} вместо {expected_speaker!r}: {command!r}"
                    )
                if not line.strip() or "base_dc:" in line:
                    _fail(f"некорректная реплика NPC: {command!r}: {line!r}")
                if app.dialogue_target != speaker_id:
                    _fail(f"не открыт диалоговый режим: {command!r}")
            elif app.dialogue_target is not None:
                _fail(f"диалог не завершён после хода: {command!r}")
            if speaker_id is not None:
                print(
                    f"{elapsed:5.1f}s OK {command!r} -> {action} "
                    f"{actual_time} | {speaker}: {line[:80]}"
                )
            else:
                print(
                    f"{elapsed:5.1f}s OK {command!r} -> {action} "
                    f"{actual_time} caps={engine.state.player.caps}"
                )
            app.draw()
            if end_mode == "button":
                if "end_dialogue" not in app.buttons:
                    _fail(f"нет кнопки завершения диалога: {command!r}")
                end_pos = app.buttons["end_dialogue"].center
                app.handle_event(
                    pygame.event.Event(
                        pygame.MOUSEBUTTONDOWN, button=1, pos=end_pos
                    )
                )
                if app.dialogue_target is not None:
                    _fail(f"кнопка не завершила диалог: {command!r}")
                app.draw()
            elif end_mode == "esc":
                app.handle_event(
                    pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE)
                )
                if app.dialogue_target is not None or app.paused:
                    _fail(f"Esc не завершил диалог: {command!r}")
                app.draw()

        state = engine.state
        checks = [
            ("время", state.clock.iso(), "2285-10-15T18:00"),
            ("ход", state.turn, len(ROUTE)),
            ("крышки", state.player.caps, 175),
            ("локация", state.player.location, "base_dc:loc_takahashi_noodles"),
            ("игра не окончена", state.game_over, None),
        ]
        for label, actual, expected in checks:
            if actual != expected:
                _fail(f"финал: {label} = {actual!r}, ожидалось {expected!r}")
        print("ROUTE OK: финальное состояние совпало")

        # Экран «Статус» по F3 открывается поверх и закрывается Esc.
        app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_F3))
        if not app.show_status:
            _fail("F3 не открыл экран «Статус»")
        app.draw()
        if app.buttons:
            _fail(f"на экране «Статус» лишние кнопки: {set(app.buttons)}")
        app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
        if app.show_status or app.paused:
            _fail("Esc не закрыл «Статус» без паузы")
        app.draw()
        print("STATUS OK: F3/Esc")

        # Проверка resize на 1366×768 и повторная отрисовка.
        app.resize((1366, 768))
        app.draw()
        if app.layout.size != (1366, 768) or app.renderer.last_error is not None:
            _fail(
                f"resize: {app.layout.size}, svg error={app.renderer.last_error}"
            )
        print("RESIZE OK: 1366×768")

        # Пауза и выход через кнопки модалки.
        app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
        if not app.paused:
            _fail("Esc не открыл паузу")
        app.draw()
        if set(app.buttons) != {"resume", "quit"}:
            _fail(f"кнопки паузы: {set(app.buttons)}")
        if app.submit("осмотреться"):
            _fail("ввод не заблокирован на паузе")
        resume = app.buttons["resume"].center
        app.handle_event(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=resume)
        )
        if app.paused:
            _fail("кнопка «Продолжить» не сняла паузу")
        app.draw()

        app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
        app.draw()
        quit_button = app.buttons["quit"].center
        app.handle_event(
            pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=quit_button)
        )
        if not app.exit_requested:
            _fail("кнопка «Выйти» не завершила приложение")
        print("PAUSE/EXIT OK")
        log_path = engine.log.path
        llm_path = llm_logger.path
    finally:
        llm_logger.close()
        engine.log.close()
        pygame.quit()

    if log_path is None or not log_path.exists():
        _fail("игровой журнал не создан")
    if llm_path is None or not llm_path.exists():
        _fail("LLM-журнал не создан")
    game_lines = len(log_path.read_text(encoding="utf-8").splitlines())
    llm_lines = len(llm_path.read_text(encoding="utf-8").splitlines())
    if game_lines == 0 or llm_lines == 0:
        _fail(f"пустые журналы: game={game_lines}, llm={llm_lines}")
    print(f"LOGS OK: {log_path.name} ({game_lines} строк), "
          f"{llm_path.name} ({llm_lines} строк)")
    print("UI LIVE SMOKE ПРОЙДЕН")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
