"""Headless-приёмка sprint 1 на уровне интентов.

Текстовая оболочка появится позже; здесь проверяется тот же маршрут, время,
присутствие, покупки и журнал. Сценарий — `docs/SPRINT1.md`, раздел 4.
"""
from __future__ import annotations

from pathlib import Path

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import parse_intent
from engine.loader import PackLoader
from engine.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"
MARKET = "base_dc:loc_market_square"
TAKAHASHI = "base_dc:loc_takahashi_noodles"
DUGOUT = "base_dc:loc_dugout_inn"
NOODLES = "base_dc:item_food_noodles_takashi"

STEPS = [
    {"action": "look"},
    {"action": "talk", "target": "Нат"},
    {"action": "travel", "destination": "рынок"},
    {"action": "travel", "destination": "к Такахаси"},
    {"action": "talk", "target": "робот"},
    {"action": "buy", "item": "лапша"},
    {"action": "consume", "item": "лапша"},
    {"action": "travel", "destination": "рынок"},
    {"action": "travel", "destination": "Скамья"},
    {"action": "talk", "target": "Бобровски"},
    {"action": "buy", "item": "пиво"},
    {"action": "consume", "item": "пиво"},
    {"action": "wait", "minutes": 565},
    {"action": "travel", "destination": "рынок"},
    {"action": "travel", "destination": "редакция"},
    {"action": "talk", "target": "Нат"},
]


def run_flow(registry: Registry, bundle: ConfigBundle) -> tuple[Engine, list[str]]:
    log = EventLog("accept", None)
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        log,
        save_id="accept",
        rng_seed=2285,
    )
    times: list[str] = []
    for payload in STEPS:
        response = engine.handle(parse_intent(payload))
        assert response.ok, (payload, response.error)
        assert not response.terminal
        times.append(engine.state.clock.iso())
    return engine, times


def test_sprint1_headless_acceptance() -> None:
    bundle = BUNDLE
    registry = PackLoader.from_bundle(bundle).load()
    engine, times = run_flow(registry, bundle)
    state = engine.state

    assert times == [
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

    assert state.game_over is None
    assert state.turn == 16
    assert state.player.location == PUBLICK
    assert state.player.caps == 160
    assert state.player.needs.hunger < 60
    assert state.player.needs.thirst < 80
    assert [npc.id for npc in engine.present_npcs()] == ["base_dc:npc_nat_wright"]

    # В 08:00 Нат дома; в 18:00 она снова дома, а в «Скамье» вечерняя смена.
    assert state.player.location == PUBLICK
    kinds = [event.kind for event in engine.log.events]
    assert kinds.count("session_started") == 1
    assert kinds.count("intent_applied") == 16
    assert kinds.count("item_bought") == 2
    assert kinds.count("item_consumed") == 2
    assert kinds.count("travel") == 6
    assert kinds.count("talk") == 4
    assert kinds.count("wait") == 1
    assert "session_ended" not in kinds
    assert "daily_charge" not in kinds
    assert "intent_rejected" not in kinds

    summary = state.snapshot()
    assert summary["game_over"] is None


def test_sprint1_flow_is_repeatable() -> None:
    bundle = BUNDLE
    registry = PackLoader.from_bundle(bundle).load()
    first, _ = run_flow(registry, bundle)
    second, _ = run_flow(registry, bundle)
    assert first.state.snapshot() == second.state.snapshot()
    assert [
        (event.kind, event.payload) for event in first.log.events
    ] == [
        (event.kind, event.payload) for event in second.log.events
    ]


def test_acceptance_presence_milestones() -> None:
    bundle = BUNDLE
    registry = PackLoader.from_bundle(bundle).load()
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("presence", None),
        save_id="presence",
        rng_seed=1,
    )

    assert [npc.id for npc in engine.present_npcs()] == ["base_dc:npc_nat_wright"]
    assert engine.state.player.location == PUBLICK

    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    assert {exit_def.destination for exit_def in engine.available_exits()} == {
        PUBLICK,
        TAKAHASHI,
        DUGOUT,
    }

    engine.handle(parse_intent({"action": "travel", "destination": "Скамья"}))
    assert [npc.id for npc in engine.present_npcs()] == ["base_dc:npc_vadim_bobrov"]

    engine.handle(parse_intent({"action": "wait", "minutes": 597}))
    assert engine.state.clock.iso() == "2285-10-15T18:00"
    assert {npc.id for npc in engine.present_npcs()} == {
        "base_dc:npc_vadim_bobrov",
        "base_dc:npc_yefim_bobrov",
        "base_dc:npc_scarlett",
        "base_dc:npc_travis_miles",
    }

    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "редакция"}))
    assert [npc.id for npc in engine.present_npcs()] == ["base_dc:npc_nat_wright"]
    assert any(item.item_id == NOODLES for item in engine.state.player.inventory) is False
