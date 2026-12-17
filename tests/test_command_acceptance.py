"""Headless-приёмка sprint 1 через текст, а не через собранные вручную интенты."""
from __future__ import annotations

from pathlib import Path

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser
from parser.protocol import ParseError

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"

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


def new_engine(registry: Registry, bundle: ConfigBundle) -> Engine:
    return Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("text-accept", None),
        save_id="text-accept",
        rng_seed=2285,
    )


def run_flow(registry: Registry, bundle: ConfigBundle) -> tuple[Engine, list[str], list[str]]:
    engine = new_engine(registry, bundle)
    parser = RuleCommandParser(registry)
    times: list[str] = []
    narratives: list[str] = []
    for command in COMMANDS:
        intents = parser.parse(command, engine.context())
        assert len(intents) == 1, command
        response = engine.handle_many(intents)
        assert response.ok, (command, response.error)
        assert not response.terminal, command
        times.append(engine.state.clock.iso())
        narratives.append(response.narrative)
    return engine, times, narratives


def test_text_acceptance_route() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine, times, narratives = run_flow(registry, BUNDLE)
    state = engine.state

    assert times == EXPECTED_TIMES
    assert "станок молчит" in narratives[0]
    assert "Нат" in narratives[1]
    assert "Такахаси" in narratives[4]
    assert "Куплено" in narratives[5]
    assert "Пар ударяет" in narratives[6]
    assert "Вадим" in narratives[9]
    assert "Куплено" in narratives[10]
    assert "Тёплая горечь" in narratives[11]

    assert state.game_over is None
    assert state.turn == 16
    assert state.player.location == PUBLICK
    assert state.player.caps == 160
    assert state.player.needs.hunger < 60
    assert state.player.needs.thirst < 80
    assert [npc.id for npc in engine.present_npcs()] == ["base_dc:npc_nat_wright"]

    kinds = [event.kind for event in engine.log.events]
    assert kinds.count("session_started") == 1
    assert kinds.count("intent_applied") == 16
    assert kinds.count("item_bought") == 2
    assert kinds.count("item_consumed") == 2
    assert kinds.count("travel") == 6
    assert kinds.count("talk") == 4
    assert kinds.count("wait") == 1
    assert "session_ended" not in kinds
    assert "intent_rejected" not in kinds


def test_text_macro_is_one_transaction() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine = new_engine(registry, BUNDLE)
    parser = RuleCommandParser(registry)

    intents = parser.parse("осмотреться; поговорить с Нат", engine.context())
    assert [intent.action for intent in intents] == ["look", "talk"]
    response = engine.handle_many(intents)

    assert response.ok
    assert response.action == "look+talk"
    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:06"
    assert [event.kind for event in response.events] == [
        "intent_applied",
        "intent_applied",
        "talk",
    ]


def test_overlong_text_macro_is_rejected_by_engine() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine = new_engine(registry, BUNDLE)
    parser = RuleCommandParser(registry)

    intents = parser.parse(
        "осмотреться; инвентарь; статус; помощь; осмотреться",
        engine.context(),
    )
    assert len(intents) == 5
    response = engine.handle_many(intents)

    assert not response.ok
    assert response.error.code == "macro_too_long"
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_parser_reject_leaves_state_untouched() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine = new_engine(registry, BUNDLE)
    parser = RuleCommandParser(registry)
    before = engine.state.snapshot()

    try:
        parser.parse("идти в Скамью", engine.context())
    except ParseError as exc:
        assert exc.code == "no_exit"
    else:  # pragma: no cover - сценарий обязан упасть
        raise AssertionError("ожидалась ошибка парсера")

    assert engine.state.snapshot() == before
    assert engine.state.turn == 0
    assert [event.kind for event in engine.log.events] == ["session_started"]


def test_text_status_after_death_is_allowed() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine = new_engine(registry, BUNDLE)
    parser = RuleCommandParser(registry)

    death = engine.handle_many(parser.parse("ждать 1440 минут", engine.context()))
    assert death.ok
    assert death.terminal
    assert death.game_over is not None

    blocked = engine.handle_many(parser.parse("осмотреться", engine.context()))
    assert not blocked.ok
    assert blocked.error.code == "session_ended"
    assert blocked.terminal

    allowed = engine.handle_many(parser.parse("статус", engine.context()))
    assert allowed.ok
    assert allowed.terminal
    assert allowed.game_over.reason == death.game_over.reason
