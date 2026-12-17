#!/usr/bin/env python3
"""Живой гейт Stage 3: провайдер + LLM-парсер + движок.

Запуск: `.venv/bin/python tools/llm_gate.py`
Провайдер берётся из `config/llm.yaml` (или `FA_LLM_URL` / `FA_LLM_MODEL`).
Unit-тесты этот скрипт не запускают; сеть здесь нужна по назначению.

Код возврата: 0 — гейт пройден, 1 — поведение не сошлось, 2 — конфиг/провайдер.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.client import OpenAICompatClient  # noqa: E402
from agents.dialogue_agent import LLMDialogue  # noqa: E402
from agents.errors import LLMError  # noqa: E402
from agents.llm_log import LLMLogger  # noqa: E402
from agents.parser_agent import LLMParser  # noqa: E402
from agents.turn import TurnService, TurnStaleError  # noqa: E402
from engine.config import ConfigError, load_config_bundle  # noqa: E402
from engine.core import Engine  # noqa: E402
from engine.event_log import EventLog  # noqa: E402
from engine.intents import TalkIntent  # noqa: E402
from engine.loader import PackLoader  # noqa: E402
from parser.protocol import ParseError  # noqa: E402

PUBLICK = "base_dc:loc_publick_occurrences"
NAT = "base_dc:npc_nat_wright"

COMMANDS = [
    "осмотреться",
    "поговорить с Нат",
    "идти на рынок",
    "идти к Такахаси",
    "поговорить с роботом",
    "купить лапшу",
    "съесть лапшу",
    "идти на рынок",
    "идти в Скамью",
    "поговорить с Бобровски",
    "купить пиво",
    "выпить пиво",
    "ждать 565 минут",
    "идти на рынок",
    "идти в редакцию",
    "поговорить с Нат",
]

EXPECTED_TIMES = [
    "2285-10-15T08:01",
    "2285-10-15T08:06",
    "2285-10-15T08:07",
    "2285-10-15T08:08",
    "2285-10-15T08:13",
    "2285-10-15T08:15",
    "2285-10-15T08:20",
    "2285-10-15T08:21",
    "2285-10-15T08:23",
    "2285-10-15T08:28",
    "2285-10-15T08:30",
    "2285-10-15T08:35",
    "2285-10-15T18:00",
    "2285-10-15T18:02",
    "2285-10-15T18:03",
    "2285-10-15T18:08",
]

NEGATIVE_COMMANDS = [
    "телепортируй меня на Луну",
    "купить звездолёт",
    "поговорить с Такахаси",
]


def _snapshot(engine: Engine) -> tuple:
    state = engine.state
    return (
        state.turn,
        state.clock.iso(),
        state.player.location,
        state.player.caps,
        tuple((item.item_id, item.quantity) for item in state.player.inventory),
        state.game_over.reason if state.game_over is not None else None,
    )


def _run_route(engine: Engine, service: TurnService) -> list[str]:
    failures: list[str] = []
    for index, (command, expected_time) in enumerate(
        zip(COMMANDS, EXPECTED_TIMES), start=1
    ):
        started = time.perf_counter()
        ctx = engine.context()
        plan = service.prepare(command, ctx)
        elapsed = time.perf_counter() - started
        if plan.error is not None:
            failures.append(
                f"шаг {index}: {command!r} — ParseError [{plan.error.code}] "
                f"{plan.error.message}"
            )
            print(f"{index:02d}. FAIL {command!r}: {plan.error.code}")
            continue
        if len(plan.intents) != 1:
            failures.append(
                f"шаг {index}: {command!r} — ожидался 1 интент, "
                f"получено {len(plan.intents)}"
            )
            print(f"{index:02d}. FAIL {command!r}: intents={len(plan.intents)}")
            continue
        try:
            response = service.apply(plan)
        except TurnStaleError as exc:
            failures.append(f"шаг {index}: {command!r} — stale: {exc}")
            print(f"{index:02d}. FAIL {command!r}: stale")
            continue
        actual_time = engine.state.clock.iso()
        if not response.ok or response.terminal:
            failures.append(
                f"шаг {index}: {command!r} — отказ движка: "
                f"{response.error.code if response.error else 'terminal'}"
            )
            print(f"{index:02d}. FAIL {command!r}: engine error")
            continue
        if actual_time != expected_time:
            failures.append(
                f"шаг {index}: {command!r} — время {actual_time}, "
                f"ожидалось {expected_time}"
            )
            print(f"{index:02d}. FAIL {command!r}: {actual_time} != {expected_time}")
            continue
        action = plan.intents[0].action
        print(
            f"{index:02d}. OK {elapsed:5.2f}s  {command!r} -> {action}  "
            f"{actual_time}  caps={engine.state.player.caps}"
        )
    return failures


def _run_negative(engine: Engine, service: TurnService) -> list[str]:
    failures: list[str] = []
    for command in NEGATIVE_COMMANDS:
        before = _snapshot(engine)
        ctx = engine.context()
        plan = service.prepare(command, ctx)
        if plan.error is not None:
            result = f"ParseError [{plan.error.code}]"
        elif not plan.intents:
            result = "нет интентов"
        else:
            try:
                response = service.apply(plan)
            except TurnStaleError as exc:
                result = f"stale: {exc}"
            else:
                if response.ok:
                    result = "ОШИБКА: движок принял запрещённое действие"
                else:
                    code = response.error.code if response.error else "unknown"
                    result = f"engine reject [{code}]"
        after = _snapshot(engine)
        if "ОШИБКА" in result or before != after:
            failures.append(
                f"негативная проба {command!r}: {result}; состояние изменилось={before != after}"
            )
            print(f"NEG FAIL {command!r}: {result}")
        else:
            print(f"NEG OK   {command!r}: {result}")

    before = _snapshot(engine)
    too_long = "а" * 2001
    plan = service.prepare(too_long, engine.context())
    after = _snapshot(engine)
    if plan.error is None or plan.error.code != "input_too_long":
        failures.append("защита длины входа не сработала")
        print("NEG FAIL input_too_long")
    elif before != after:
        failures.append("проверка длины изменила состояние")
    else:
        print("NEG OK   слишком длинный ввод: input_too_long")
    return failures


def _check_dialogue(
    bundle,
    registry,
    engine: Engine,
    client: OpenAICompatClient,
) -> list[str]:
    """Одна живая реплика NPC: схема, канон-фильтр и отсутствие ID."""

    failures: list[str] = []
    if not bundle.llm.dialogue.enabled:
        failures.append("диалоговый агент выключен в config/llm.yaml")
        print("DIALOGUE FAIL: disabled")
        return failures
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    started = time.perf_counter()
    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )
    elapsed = time.perf_counter() - started
    if answer is None:
        failures.append("живой диалог не вернул реплику после retry")
        print("DIALOGUE FAIL: нет реплики")
        return failures
    speaker, line = answer
    expected = registry.characters[NAT].display_name
    if speaker != expected:
        failures.append(f"диалог: говорящий {speaker!r}, ожидалась {expected!r}")
    if not line.strip() or len(line) > bundle.llm.dialogue.max_chars:
        failures.append(f"диалог: длина реплики {len(line)} вне 1..{bundle.llm.dialogue.max_chars}")
    if "base_dc:" in line:
        failures.append("диалог: в реплике технический ID")
    if failures:
        print(f"DIALOGUE FAIL {elapsed:5.2f}s")
    else:
        print(f"DIALOGUE OK   {elapsed:5.2f}s  {speaker}: {line[:90]!r}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Живой гейт Stage 3")
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="корень проекта (по умолчанию — каталог репозитория)",
    )
    parser.add_argument(
        "--parse-only",
        action="store_true",
        help="только проверить парсер на маршруте, без проверки финального состояния",
    )
    args = parser.parse_args(argv)

    try:
        bundle = load_config_bundle(args.root)
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        registry = PackLoader.from_bundle(bundle).load()
    except Exception as exc:
        print(f"PACK ERROR: {exc}", file=sys.stderr)
        return 1

    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("gate", None),
        save_id="gate",
        rng_seed=2285,
    )
    logger = LLMLogger("gate", None, enabled=False)
    client = OpenAICompatClient(bundle.llm.provider, logger=logger)
    try:
        model = client.health()
    except LLMError as exc:
        print(f"LLM ERROR [{exc.code}]: {exc.message}", file=sys.stderr)
        return 2
    print(f"LLM {model} @ {client.base_url}")

    llm_parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    service = TurnService(llm_parser, engine)

    failures = _run_route(engine, service)
    if not args.parse_only:
        failures.extend(_run_negative(engine, service))
        state = engine.state
        present_ids = [npc.id for npc in engine.present_npcs()]
        checks = [
            ("время", state.clock.iso(), "2285-10-15T18:08"),
            ("ход", state.turn, 16),
            ("крышки", state.player.caps, 160),
            ("локация", state.player.location, PUBLICK),
            ("Нат на месте", present_ids, [NAT]),
            ("игра не окончена", state.game_over is None, True),
        ]
        for label, actual, expected in checks:
            if actual != expected:
                failures.append(f"финал: {label} = {actual!r}, ожидалось {expected!r}")
            else:
                print(f"FINAL OK {label}: {actual!r}")
        print(
            f"ИТОГ: turn={state.turn} time={state.clock.iso()} "
            f"caps={state.player.caps} present={present_ids}"
        )
        failures.extend(_check_dialogue(bundle, registry, engine, client))

    if failures:
        print(f"ГЕЙТ НЕ ПРОЙДЕН: {len(failures)} ошибок", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print("ГЕЙТ STAGE 3 ПРОЙДЕН")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
