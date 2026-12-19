#!/usr/bin/env python3
"""Точка входа Fallout Adventure: окно pygame или headless-цикл."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from agents.client import OpenAICompatClient  # noqa: E402
from agents.dialogue_agent import LLMDialogue  # noqa: E402
from agents.errors import LLMError  # noqa: E402
from agents.llm_log import LLMLogger  # noqa: E402
from agents.narrator_agent import LLMNarrator  # noqa: E402
from agents.parser_agent import LLMParser  # noqa: E402
from agents.turn import DialogueAgent, NarratorAgent, TurnService  # noqa: E402
from engine.config import ConfigBundle, ConfigError, Settings, load_config_bundle  # noqa: E402
from engine.core import Engine  # noqa: E402
from engine.event_log import EventLogError  # noqa: E402
from engine.loader import (  # noqa: E402
    PackLoadError,
    PackLoader,
    PackValidationError,
)
from engine.registry import Registry  # noqa: E402
from parser.command_parser import RuleCommandParser  # noqa: E402
from parser.protocol import CommandParser, ParseError  # noqa: E402
from ui.presentation import format_error  # noqa: E402


def build_engine(
    bundle: ConfigBundle,
    *,
    seed: int | None = None,
    jsonl: bool | None = None,
) -> tuple[Registry, Settings, Engine]:
    """Собрать пак и движок; журнал пишется в абсолютный `bundle.logs_dir`."""

    settings = bundle.settings.model_copy(
        update={
            "paths": bundle.settings.paths.model_copy(
                update={"logs_dir": bundle.logs_dir}
            ),
            "logging": bundle.settings.logging.model_copy(
                update={"jsonl": bundle.settings.logging.jsonl if jsonl is None else jsonl}
            ),
        }
    )
    loader = PackLoader.from_bundle(bundle)
    registry = loader.load()
    engine = Engine.create(
        registry,
        settings,
        bundle.rules,
        bundle.economy,
        rng_seed=seed,
    )
    return registry, settings, engine


def build_llm_logger(
    bundle: ConfigBundle,
    engine: Engine,
    *,
    enabled: bool = True,
) -> LLMLogger:
    """Отдельный журнал LLM рядом с игровым. Ключи сюда не попадают."""

    logging = bundle.llm.logging
    active = enabled and logging.enabled
    path = None
    if active and engine.log.path is not None:
        path = engine.log.path.with_name(f"{engine.log.path.stem}-llm.jsonl")
    return LLMLogger(
        engine.log.session_id,
        path,
        enabled=active,
        log_prompts=logging.prompts,
        max_field_chars=logging.max_field_chars,
    )


def build_parser(
    bundle: ConfigBundle,
    registry: Registry,
    *,
    use_llm: bool,
    client: OpenAICompatClient | None = None,
) -> CommandParser:
    """Выбрать парсер. LLM-режим требует доступного провайдера."""

    if not use_llm:
        return RuleCommandParser(registry)
    if client is None:
        client = OpenAICompatClient(bundle.llm.provider)
    return LLMParser(client, registry, bundle.rules, bundle.llm)


def build_cosmetic_agents(
    bundle: ConfigBundle,
    registry: Registry,
    *,
    use_llm: bool,
    client: OpenAICompatClient | None = None,
    engine: Engine | None = None,
) -> tuple[NarratorAgent | None, DialogueAgent | None]:
    """Собрать нарратора и диалогового агента по флагам `config/llm.yaml`."""

    if not use_llm:
        return None, None
    if client is None:
        client = OpenAICompatClient(bundle.llm.provider)
    narrator: NarratorAgent | None = None
    dialogue: DialogueAgent | None = None
    if bundle.llm.narrator.enabled:
        narrator = LLMNarrator(client, registry, bundle.rules, bundle.llm)
    if bundle.llm.dialogue.enabled:
        history_provider = engine.dialogue_memory if engine is not None else None
        dialogue = LLMDialogue(
            client,
            registry,
            bundle.rules,
            bundle.llm,
            history_provider=history_provider,
        )
    return narrator, dialogue


def run_headless(
    engine: Engine,
    parser: CommandParser,
    *,
    narrator: NarratorAgent | None = None,
    dialogue: DialogueAgent | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> int:
    service = TurnService(
        parser,
        engine,
        narrator=narrator,
        dialogue=dialogue,
    )
    output_fn(engine.describe_current())
    output_fn("")
    while True:
        try:
            text = input_fn("› ")
        except (EOFError, KeyboardInterrupt):
            output_fn("")
            return 0
        if text.strip() in {":q", "quit", "exit"}:
            return 0
        result = service.run(text)
        if result.plan.error is not None:
            output_fn(format_error(result.plan.error))
            output_fn("")
            continue
        response = result.response
        assert response is not None
        if response.narrative:
            output_fn(response.narrative)
        if result.embellishment is not None:
            if result.embellishment.dialogue:
                speaker = result.embellishment.speaker
                line = result.embellishment.dialogue
                output_fn(f"{speaker}: {line}" if speaker else line)
            if result.embellishment.narration:
                output_fn(result.embellishment.narration)
        if not response.ok and response.error is not None:
            output_fn(format_error(response.error))
        if response.terminal:
            output_fn("")
            output_fn("КОНЕЦ ИСТОРИИ")
            if response.game_over is not None and response.game_over.epilogue:
                output_fn(response.game_over.epilogue)
            if engine.log.path is not None:
                target = engine.log.path.with_name(
                    f"{engine.log.path.stem}-final.jsonl"
                )
                try:
                    engine.log.dump(target)
                except EventLogError as exc:
                    output_fn(f"Не удалось сохранить копию журнала: {exc}")
                else:
                    output_fn(f"Копия журнала: {target}")
                output_fn(f"Журнал: {engine.log.path}")
            return 0
        state = engine.state
        location = engine.registry.locations[state.player.location]
        output_fn(
            f"[{state.clock.iso()} · {location.display_name} · "
            f"крышки {state.player.caps} · ход {state.turn}]"
        )
        output_fn("")


def run_parse_only(
    engine: Engine,
    parser: CommandParser,
    text: str | None,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    error_fn: Callable[[str], None] | None = None,
) -> int:
    """Разобрать команду без применения. Без TEXT — REPL до :q/EOF."""

    if error_fn is None:
        def error_fn(message: str) -> None:
            print(message, file=sys.stderr)

    if text:
        return 0 if _parse_once(engine, parser, text, output_fn, error_fn) else 1

    while True:
        try:
            line = input_fn("parse› ")
        except (EOFError, KeyboardInterrupt):
            output_fn("")
            return 0
        if line.strip() in {":q", "quit", "exit"}:
            return 0
        if not line.strip():
            continue
        _parse_once(engine, parser, line, output_fn, error_fn)


def _parse_once(
    engine: Engine,
    parser: CommandParser,
    text: str,
    output_fn: Callable[[str], None],
    error_fn: Callable[[str], None],
) -> bool:
    try:
        intents = parser.parse(text, engine.context())
    except ParseError as exc:
        error_fn(format_error(exc))
        return False
    output_fn(
        json.dumps(
            [intent.model_dump(mode="json") for intent in intents],
            ensure_ascii=False,
            indent=2,
        )
    )
    return True


def run_ui(
    engine: Engine,
    settings: Settings,
    night_alpha: float,
    parser: CommandParser,
    *,
    narrator: NarratorAgent | None = None,
    dialogue: DialogueAgent | None = None,
) -> int:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    try:
        import pygame
    except ImportError as exc:
        print(f"pygame недоступен: {exc}", file=sys.stderr)
        return 2

    from ui.app import App
    from ui.layout import fit_window_size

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
        if desktop is not None and window_size != tuple(settings.window.default_size):
            print(
                f"ОКНО: {window_size[0]}×{window_size[1]} "
                f"(дисплей {desktop[0]}×{desktop[1]})",
                file=sys.stderr,
            )
        screen = pygame.display.set_mode(window_size, pygame.RESIZABLE)
        pygame.display.set_caption(settings.window.title)
        app = App(
            engine,
            parser,
            settings,
            screen,
            night_alpha=night_alpha,
            narrator=narrator,
            dialogue=dialogue,
        )
        app.run()
    except pygame.error as exc:
        print(f"ОШИБКА ОКНА: {exc}", file=sys.stderr)
        return 2
    finally:
        pygame.quit()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fallout Adventure, sprint 1")
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="корень проекта (по умолчанию — каталог репозитория)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="текстовый цикл без окна pygame",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="проверить окружение, пак и LLM, не запуская игру",
    )
    llm_group = parser.add_mutually_exclusive_group()
    llm_group.add_argument(
        "--llm",
        dest="llm",
        action="store_true",
        default=None,
        help="использовать LLM-парсер (по умолчанию — features.llm)",
    )
    llm_group.add_argument(
        "--no-llm",
        dest="llm",
        action="store_false",
        help="детерминированный парсер; только для разработки и тестов",
    )
    parser.add_argument(
        "--parse-only",
        nargs="?",
        const="",
        default=None,
        metavar="TEXT",
        help="разобрать TEXT и вывести интенты, не применяя их; без TEXT — REPL",
    )
    parser.add_argument("--seed", type=int, default=None, help="фиксированный seed")
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="не писать JSONL, даже если settings.logging.jsonl включён",
    )
    args = parser.parse_args(argv)

    if args.diagnose:
        from tools.preflight import main as diagnose_main

        diagnose_argv = ["--root", str(args.root)]
        if args.llm is False:
            diagnose_argv.append("--skip-llm")
        return diagnose_main(diagnose_argv)

    try:
        bundle = load_config_bundle(args.root)
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        registry, settings, engine = build_engine(
            bundle,
            seed=args.seed,
            jsonl=False if args.no_log else None,
        )
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2
    except PackValidationError as exc:
        print(f"PACK INVALID: {bundle.settings.game.pack} ({bundle.pack_dir})", file=sys.stderr)
        for issue in exc.issues:
            print(f"  {issue}", file=sys.stderr)
        return 1
    except PackLoadError as exc:
        print(f"PACK ERROR: {exc}", file=sys.stderr)
        return 1
    except EventLogError as exc:
        print(f"LOG ERROR: {exc}", file=sys.stderr)
        return 2

    use_llm = bundle.settings.features.llm if args.llm is None else args.llm
    llm_logger = build_llm_logger(bundle, engine, enabled=use_llm and not args.no_log)
    try:
        client = None
        if use_llm:
            client = OpenAICompatClient(bundle.llm.provider, logger=llm_logger)
            try:
                model = client.health()
            except LLMError as exc:
                print(f"LLM ERROR [{exc.code}]: {exc.message}", file=sys.stderr)
                return 2
            print(f"LLM: {model} @ {client.base_url}", file=sys.stderr)

        command_parser = build_parser(
            bundle,
            registry,
            use_llm=use_llm,
            client=client,
        )
        if args.parse_only is not None:
            return run_parse_only(engine, command_parser, args.parse_only or None)
        narrator, dialogue = build_cosmetic_agents(
            bundle,
            registry,
            use_llm=use_llm,
            client=client,
            engine=engine,
        )
        if args.headless:
            return run_headless(
                engine,
                command_parser,
                narrator=narrator,
                dialogue=dialogue,
            )
        return run_ui(
            engine,
            settings,
            bundle.rules.time.night_alpha,
            command_parser,
            narrator=narrator,
            dialogue=dialogue,
        )
    finally:
        llm_logger.close()
        engine.log.close()


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "build_cosmetic_agents",
    "build_engine",
    "build_llm_logger",
    "build_parser",
    "main",
    "run_headless",
    "run_parse_only",
    "run_ui",
]
