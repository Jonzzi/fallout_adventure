"""Ядро: транзакции, время, торговля, смерть и журнал."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from engine.config import ConfigBundle, HistoryConfig, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import parse_intent
from engine.loader import PackLoader
from engine.registry import Registry
from engine.state import GameState

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
MARKET = "base_dc:loc_market_square"
PUBLICK = "base_dc:loc_publick_occurrences"
TAKAHASHI = "base_dc:loc_takahashi_noodles"
DUGOUT = "base_dc:loc_dugout_inn"
NOODLES = "base_dc:item_food_noodles_takashi"
BEER = "base_dc:item_drink_beer_dugout"
COAT = "base_dc:item_clothes_piper_coat"
HAT = "base_dc:item_clothes_hat_newsboy"
PISTOL = "base_dc:item_weapon_10mm_pistol"
NAT = "base_dc:npc_nat_wright"
VADIM = "base_dc:npc_vadim_bobrov"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


def new_engine(
    registry: Registry,
    bundle: ConfigBundle,
    log: EventLog | None = None,
) -> Engine:
    return Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        log or EventLog("test", None),
        save_id="save-test",
        rng_seed=7,
    )


def engine_from_state(
    registry: Registry,
    bundle: ConfigBundle,
    state: GameState,
    log: EventLog | None = None,
) -> Engine:
    return Engine(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        state,
        log or EventLog("test", None),
    )


def with_start_state(registry: Registry, bundle: ConfigBundle, mutate) -> tuple[Engine, GameState]:
    base = new_engine(registry, bundle)
    state = base.state_copy()
    mutate(state)
    return engine_from_state(registry, bundle, state), state


# ---------------------------------------------------------------------------
# Сборка и контекст
# ---------------------------------------------------------------------------


def test_create_initializes_start_state(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    state = engine.state

    assert state.player.name == "Пайпер Райт"
    assert state.player.id == "base_dc:pc_piper"
    assert state.player.location == PUBLICK
    assert state.clock.iso() == "2285-10-15T08:00"
    assert state.player.caps == 200
    assert state.player.core_strength == 100
    assert state.player.needs.hunger == 20
    assert state.player.needs.thirst == 15
    assert state.player.needs.fatigue == 10
    assert state.player.needs.health == 100
    assert state.player.last_social_at == state.clock.moment
    assert state.game_over is None
    assert state.turn == 0

    inventory = {item.item_id: item.quantity for item in state.player.inventory}
    assert inventory[COAT] == 1
    assert inventory[HAT] == 1
    assert inventory["base_dc:item_ammo_10mm"] == 12
    assert state.player.equipped["outfit"] == COAT
    assert state.player.equipped["head"] == HAT
    assert state.player.outfit_tag == "press"

    assert state.world_flags["press_working"] is False
    assert state.world_flags["home_plate_owned"] is False
    assert state.world_flags["nat_underfed"] is False
    assert set(state.npcs) == set(registry.characters)

    assert [event.kind for event in engine.log.events] == ["session_started"]
    started = engine.log.events[0]
    assert started.payload["pack"] == "base_dc"
    assert started.payload["location"] == PUBLICK


def test_context_is_a_read_snapshot(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    context = engine.context()

    assert context.location.id == PUBLICK
    assert [exit_def.destination for exit_def in context.exits] == [MARKET]
    assert [npc.id for npc in context.present_npcs] == ["base_dc:npc_nat_wright"]
    assert context.caps == 200
    assert context.moment == engine.state.clock.moment
    assert context.game_over is False

    context.inventory[0].quantity = 99
    context.exits.clear()
    assert engine.state.player.inventory[0].quantity == 1
    assert len(engine.available_exits()) == 1


def test_state_property_returns_copy(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    copy = engine.state
    copy.player.caps = 1
    copy.player.location = MARKET
    assert engine.state.player.caps == 200
    assert engine.state.player.location == PUBLICK


# ---------------------------------------------------------------------------
# Осмотр и перемещение
# ---------------------------------------------------------------------------


def test_look_describes_location_and_broken_press(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "look"}))

    assert response.ok
    assert not response.terminal
    assert "Редакция" in response.narrative
    assert "Здесь: Нат." in response.narrative
    assert "станок молчит" in response.narrative
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert engine.state.turn == 1
    assert response.diff["time"].after == "2285-10-15T08:01"
    assert [event.kind for event in response.events] == ["intent_applied"]


def test_describe_current_does_not_spend_time(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    text = engine.describe_current()

    assert "Редакция" in text
    assert "Здесь: Нат." in text
    assert "станок молчит" in text
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert engine.state.turn == 0
    assert [event.kind for event in engine.log.events] == ["session_started"]


def test_travel_uses_exit_time_and_relative_exits(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)

    first = engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    assert first.ok
    assert engine.state.player.location == MARKET
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert "Рынок Даймонд-сити" in first.narrative
    assert {exit_def.destination for exit_def in engine.available_exits()} == {
        PUBLICK,
        TAKAHASHI,
        DUGOUT,
    }

    second = engine.handle(parse_intent({"action": "travel", "destination": "Скамья"}))
    assert second.ok
    assert engine.state.player.location == DUGOUT
    assert engine.state.clock.iso() == "2285-10-15T08:03"
    assert [event.kind for event in second.events] == ["intent_applied", "travel"]
    assert second.events[-1].payload["cost_min"] == 2


def test_invalid_travel_rejects_whole_macro(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    before = engine.state.snapshot()
    response = engine.handle_many(
        [
            parse_intent({"action": "look"}),
            parse_intent({"action": "travel", "destination": "Скамья"}),
        ]
    )

    assert not response.ok
    assert response.error is not None
    assert response.error.code == "no_exit"
    assert response.error.options == ["Выйти на рынок (Рынок Даймонд-сити)"]
    assert engine.state.snapshot() == before
    assert engine.state.turn == 0
    assert [event.kind for event in engine.log.events] == [
        "session_started",
        "intent_rejected",
    ]


def test_unknown_destination_is_reported(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "travel", "destination": "луна"}))
    assert not response.ok
    assert response.error.code == "unknown_destination"
    assert response.error.options == ["Выйти на рынок (Рынок Даймонд-сити)"]
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_examine_present_npc_and_absent_item(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    npc = engine.handle(parse_intent({"action": "examine", "target": "Нат"}))
    assert npc.ok
    assert "Двенадцатилетняя разносчица газет" in npc.narrative
    assert npc.narrative.count("Сейчас:") == 1

    missing = engine.handle(parse_intent({"action": "examine", "target": "лапша"}))
    assert not missing.ok
    assert missing.error.code == "unknown_target"
    assert "Нат" in missing.error.options


def test_inventory_lists_equipment_without_spending_time(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "inventory"}))
    assert response.ok
    assert "пальто" in response.narrative.lower()
    assert "одежда" in response.narrative
    assert "Крышки: 200" in response.narrative
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert engine.state.turn == 1


# ---------------------------------------------------------------------------
# Разговор, покупка, употребление
# ---------------------------------------------------------------------------


def test_talk_resolves_alias_and_updates_last_social(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "к Такахаси"}))
    response = engine.handle(parse_intent({"action": "talk", "target": "робот"}))

    assert response.ok
    assert "Такахаси" in response.narrative
    assert engine.state.player.last_social_at == datetime(2285, 10, 15, 8, 2)
    assert response.events[-1].kind == "talk"
    assert response.events[-1].payload["target"] == "base_dc:npc_takahashi"


def test_talk_to_absent_npc_is_rejected(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "talk", "target": "Бобровски"}))
    assert not response.ok
    assert response.error.code == "npc_absent"
    assert response.error.options == ["Нат"]
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_buy_and_consume_stack(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "к Такахаси"}))

    bought = engine.handle(
        parse_intent({"action": "buy", "item": "лапша", "quantity": 2})
    )
    assert bought.ok
    assert engine.state.player.caps == 150
    assert bought.events[-1].kind == "item_bought"
    assert bought.events[-1].payload["price"] == 50
    stack = next(
        item for item in engine.state.player.inventory if item.item_id == NOODLES
    )
    assert stack.quantity == 2

    consumed = engine.handle(parse_intent({"action": "consume", "item": "лапша"}))
    assert consumed.ok
    assert engine.state.player.needs.hunger < 1
    assert consumed.events[-1].kind == "item_consumed"
    stack = next(
        item for item in engine.state.player.inventory if item.item_id == NOODLES
    )
    assert stack.quantity == 1

    engine.handle(parse_intent({"action": "consume", "item": "лапша"}))
    assert all(item.item_id != NOODLES for item in engine.state.player.inventory)


def test_buy_errors(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "к Такахаси"}))

    beer = engine.handle(parse_intent({"action": "buy", "item": "пиво"}))
    assert not beer.ok
    assert beer.error.code == "not_for_sale"
    assert "Лапша Такахаси" in beer.error.options

    unknown = engine.handle(parse_intent({"action": "buy", "item": "стимпак"}))
    assert not unknown.ok
    assert unknown.error.code == "item_absent"

    expensive = engine.handle(
        parse_intent({"action": "buy", "item": "лапша", "quantity": 9})
    )
    assert not expensive.ok
    assert expensive.error.code == "not_enough_caps"
    assert engine.state.player.caps == 200


def test_buy_errors_are_localized_by_location_and_vendor(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)

    unknown = engine.handle(parse_intent({"action": "buy", "item": "виски"}))
    assert not unknown.ok
    assert unknown.error is not None
    assert unknown.error.code == "item_absent"
    assert unknown.error.message == (
        "Редакция «Общественные события»: не продают «виски»."
    )
    assert unknown.error.options == []

    beer_here = engine.handle(parse_intent({"action": "buy", "item": "пиво"}))
    assert not beer_here.ok
    assert beer_here.error is not None
    assert beer_here.error.code == "not_for_sale"
    assert beer_here.error.message == (
        "Редакция «Общественные события»: не продают "
        "«Пиво «Скамья запасных»»."
    )
    assert beer_here.error.options == []

    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    market = engine.handle(parse_intent({"action": "buy", "item": "виски"}))
    assert not market.ok
    assert market.error is not None
    assert market.error.code == "item_absent"
    assert market.error.message == "Рынок Даймонд-сити: не продают «виски»."
    assert market.error.options == []

    engine.handle(parse_intent({"action": "travel", "destination": "к Такахаси"}))
    beer = engine.handle(parse_intent({"action": "buy", "item": "пиво"}))
    assert not beer.ok
    assert beer.error is not None
    assert beer.error.code == "not_for_sale"
    assert beer.error.message == (
        "Такахаси не продаёт «Пиво «Скамья запасных»». "
        "В продаже: Лапша Такахаси."
    )
    assert beer.error.options == ["Лапша Такахаси"]

    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "Скамья"}))
    whiskey = engine.handle(parse_intent({"action": "buy", "item": "виски"}))
    assert not whiskey.ok
    assert whiskey.error is not None
    assert whiskey.error.code == "item_absent"
    assert whiskey.error.message == (
        "Вадим не продаёт «виски». В продаже: Пиво «Скамья запасных»."
    )
    assert whiskey.error.options == ["Пиво «Скамья запасных»"]


def test_recent_events_filter_public_private_and_npc_audience(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)

    public = engine.recent_events()
    assert [row["id"] for row in public] == [
        "base_dc:event_press_broke",
        "base_dc:event_brahmin_caravan_late",
        "base_dc:event_beer_price_up",
        "base_dc:event_market_generator",
    ]
    assert all("summary" in row and "tags" in row for row in public)

    nat = engine.recent_events(NAT)
    assert {row["id"] for row in nat} == {
        "base_dc:event_press_broke",
        "base_dc:event_brahmin_caravan_late",
        "base_dc:event_beer_price_up",
        "base_dc:event_nat_record_sales",
        "base_dc:event_market_generator",
    }
    assert "base_dc:event_travis_radio_slip" not in {
        row["id"] for row in nat
    }

    vadim = engine.recent_events(VADIM)
    assert len(vadim) == 8
    assert {row["id"] for row in vadim} == {
        "base_dc:event_press_broke",
        "base_dc:event_brahmin_caravan_late",
        "base_dc:event_noodle_fight",
        "base_dc:event_scarlett_customer",
        "base_dc:event_beer_price_up",
        "base_dc:event_nat_record_sales",
        "base_dc:event_travis_radio_slip",
        "base_dc:event_market_generator",
    }


def test_recent_events_respect_window_and_limit(
    registry: Registry, bundle: ConfigBundle
) -> None:
    window_rules = bundle.rules.model_copy(
        update={
            "history": HistoryConfig(
                recent_days=5, max_events=8, max_exchanges=6
            )
        }
    )
    window_engine = Engine.create(
        registry,
        bundle.settings,
        window_rules,
        bundle.economy,
        EventLog("history-window", None),
        rng_seed=1,
    )
    assert [row["id"] for row in window_engine.recent_events()] == [
        "base_dc:event_beer_price_up",
        "base_dc:event_market_generator",
    ]

    limit_rules = bundle.rules.model_copy(
        update={
            "history": HistoryConfig(
                recent_days=14, max_events=3, max_exchanges=6
            )
        }
    )
    limit_engine = Engine.create(
        registry,
        bundle.settings,
        limit_rules,
        bundle.economy,
        EventLog("history-limit", None),
        rng_seed=1,
    )
    assert [row["id"] for row in limit_engine.recent_events()] == [
        "base_dc:event_brahmin_caravan_late",
        "base_dc:event_beer_price_up",
        "base_dc:event_market_generator",
    ]


def test_record_dialogue_appends_event_and_feeds_memory(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    before = engine.state_copy()

    event = engine.record_dialogue(
        NAT, "Нат", "поговорить с Нат", "Привет, Пайпер!"
    )

    assert event.kind == "dialogue"
    assert event.source == "dialogue"
    assert event.at == engine.state.clock.moment
    assert event.payload == {
        "target": NAT,
        "speaker": "Нат",
        "player_text": "поговорить с Нат",
        "text": "Привет, Пайпер!",
        "location": PUBLICK,
    }
    assert engine.state == before
    assert engine.dialogue_history() == [event.payload]
    assert engine.dialogue_history(NAT) == [event.payload]
    assert engine.dialogue_history(VADIM) == []
    assert engine.dialogue_history(limit=0) == []

    memory = engine.dialogue_memory(NAT)
    assert memory["recent_events"] == engine.recent_events(NAT)
    assert memory["dialogue_history"] == [event.payload]


def test_dialogue_history_returns_last_exchanges(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    for index in range(7):
        engine.record_dialogue(
            NAT,
            "Нат",
            f"реплика {index}",
            f"ответ {index}",
        )
    engine.record_dialogue(VADIM, "Вадим", "поговорить с Вадимом", "Здравствуй.")

    assert [
        row["player_text"] for row in engine.dialogue_history()
    ] == [
        "реплика 2",
        "реплика 3",
        "реплика 4",
        "реплика 5",
        "реплика 6",
        "поговорить с Вадимом",
    ]
    assert [row["text"] for row in engine.dialogue_history(NAT)] == [
        "ответ 1",
        "ответ 2",
        "ответ 3",
        "ответ 4",
        "ответ 5",
        "ответ 6",
    ]
    assert [
        row["player_text"] for row in engine.dialogue_history(limit=2)
    ] == ["реплика 6", "поговорить с Вадимом"]


def test_consume_errors(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    pistol = engine.handle(parse_intent({"action": "consume", "item": "пистолет"}))
    assert not pistol.ok
    assert pistol.error.code == "not_consumable"

    missing = engine.handle(parse_intent({"action": "consume", "item": "лапша"}))
    assert not missing.ok
    assert missing.error.code == "item_absent"


# ---------------------------------------------------------------------------
# Время, макросы, отказы
# ---------------------------------------------------------------------------


def test_wait_ticks_needs(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "wait", "minutes": 60}))

    assert response.ok
    assert engine.state.clock.iso() == "2285-10-15T09:00"
    assert engine.state.player.needs.hunger == pytest.approx(24.0)
    assert engine.state.player.needs.thirst == pytest.approx(21.0)
    assert engine.state.player.needs.fatigue == pytest.approx(13.0)
    assert engine.state.turn == 1
    assert response.diff["needs.hunger"].before == 20.0
    assert response.diff["needs.hunger"].after == 24.0


def test_wait_limit_is_rejected(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(parse_intent({"action": "wait", "minutes": 1441}))
    assert not response.ok
    assert response.error.code == "invalid_wait"
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert engine.state.turn == 0


def test_empty_macro_does_not_consume_turn(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle_many([])
    assert not response.ok
    assert response.error.code == "empty_macro"
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert [event.kind for event in engine.log.events] == [
        "session_started",
        "intent_rejected",
    ]


def test_macro_too_long_is_rejected(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    look = parse_intent({"action": "look"})
    response = engine.handle_many([look] * 5)
    assert not response.ok
    assert response.error.code == "macro_too_long"
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_successful_macro_increments_turn_once(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle_many(
        [parse_intent({"action": "look"}), parse_intent({"action": "inventory"})]
    )
    assert response.ok
    assert response.action == "look+inventory"
    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert [event.kind for event in response.events] == [
        "intent_applied",
        "intent_applied",
    ]


def test_proposed_time_is_clamped(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    response = engine.handle(
        parse_intent({"action": "look", "proposed_time_min": -5})
    )
    assert response.ok
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert engine.state.turn == 1


def test_free_actions_do_not_spend_time(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    for payload in (
        {"action": "status"},
        {"action": "help"},
        {"action": "inventory", "proposed_time_min": 30},
    ):
        before = engine.state.clock.iso()
        response = engine.handle(parse_intent(payload))
        assert response.ok
        assert engine.state.clock.iso() == before


# ---------------------------------------------------------------------------
# Смерть и терминал
# ---------------------------------------------------------------------------


def test_death_commits_immediately_and_blocks_gameplay(
    registry: Registry, bundle: ConfigBundle
) -> None:
    def mutate(state: GameState) -> None:
        state.player.needs.hunger = 99.9
        state.player.needs.thirst = 0
        state.player.needs.fatigue = 0

    engine, _ = with_start_state(registry, bundle, mutate)
    response = engine.handle(parse_intent({"action": "wait", "minutes": 30}))

    assert response.ok
    assert response.terminal
    assert response.game_over is not None
    assert response.game_over.reason == "need_lethal"
    assert response.game_over.epilogue
    assert engine.state.game_over is not None
    assert engine.state.player.needs.hunger == 100
    assert engine.state.turn == 1
    assert [event.kind for event in response.events][-2:] == [
        "game_over",
        "session_ended",
    ]

    ended_at = engine.state.clock.iso()
    blocked = engine.handle(parse_intent({"action": "look"}))
    assert not blocked.ok
    assert blocked.error.code == "session_ended"
    assert blocked.terminal
    assert blocked.game_over.reason == "need_lethal"
    assert engine.state.clock.iso() == ended_at
    assert engine.state.turn == 1

    allowed = engine.handle(parse_intent({"action": "status"}))
    assert allowed.ok
    assert allowed.terminal
    assert allowed.game_over.reason == "need_lethal"
    assert engine.state.clock.iso() == ended_at
    assert engine.state.turn == 1


def test_death_at_midnight_happens_before_charges(
    registry: Registry, bundle: ConfigBundle
) -> None:
    def mutate(state: GameState) -> None:
        state.player.needs.hunger = 99.9
        state.player.needs.thirst = 0
        state.player.needs.fatigue = 0
        state.clock = state.clock.model_copy(
            update={"moment": datetime(2285, 10, 15, 23, 50)}
        )

    engine, _ = with_start_state(registry, bundle, mutate)
    log = engine.log
    response = engine.handle(parse_intent({"action": "wait", "minutes": 10}))

    assert response.ok
    assert response.terminal
    assert response.game_over.reason == "need_lethal"
    assert engine.state.clock.iso() == "2285-10-16T00:00"
    assert engine.state.player.caps == 200
    kinds = [event.kind for event in log.events]
    assert "game_over" in kinds
    assert "daily_charge" not in kinds
    assert "session_ended" in kinds


# ---------------------------------------------------------------------------
# Сутки и списания
# ---------------------------------------------------------------------------


def test_new_day_charges_and_continues(registry: Registry, bundle: ConfigBundle) -> None:
    def mutate(state: GameState) -> None:
        state.player.needs.hunger = 0
        state.player.needs.thirst = 0
        state.player.needs.fatigue = 0
        state.clock = state.clock.model_copy(
            update={"moment": datetime(2285, 10, 15, 23, 0)}
        )

    engine, _ = with_start_state(registry, bundle, mutate)
    log = engine.log
    response = engine.handle(parse_intent({"action": "wait", "minutes": 120}))

    assert response.ok
    assert not response.terminal
    assert engine.state.clock.iso() == "2285-10-16T01:00"
    assert engine.state.player.caps == 180
    assert engine.state.world_flags["nat_underfed"] is False
    kinds = [event.kind for event in log.events]
    assert "day_started" in kinds
    charge = next(event for event in log.events if event.kind == "daily_charge")
    assert charge.payload == {"due": 20, "paid": 20, "caps": 180}


def test_shortfall_sets_flag_and_drains_core(
    registry: Registry, bundle: ConfigBundle
) -> None:
    def mutate(state: GameState) -> None:
        state.player.needs.hunger = 0
        state.player.needs.thirst = 0
        state.player.needs.fatigue = 0
        state.player.caps = 5
        state.clock = state.clock.model_copy(
            update={"moment": datetime(2285, 10, 15, 23, 0)}
        )

    engine, _ = with_start_state(registry, bundle, mutate)
    response = engine.handle(parse_intent({"action": "wait", "minutes": 60}))

    assert response.ok
    assert not response.terminal
    assert engine.state.player.caps == 0
    assert engine.state.world_flags["nat_underfed"] is True
    assert engine.state.player.core_strength == pytest.approx(92.0)
    shortfall = next(
        event for event in engine.log.events if event.kind == "shortfall"
    )
    assert shortfall.payload["core_delta"] == -8.0


# ---------------------------------------------------------------------------
# Журнал
# ---------------------------------------------------------------------------


def test_jsonl_flag_disables_file(
    registry: Registry, bundle: ConfigBundle, tmp_path: Path
) -> None:
    logs_dir = tmp_path / "logs"
    settings = bundle.settings.model_copy(
        update={
            "paths": bundle.settings.paths.model_copy(
                update={"logs_dir": logs_dir}
            ),
            "logging": bundle.settings.logging.model_copy(update={"jsonl": False}),
        }
    )
    engine = Engine.create(registry, settings, bundle.rules, bundle.economy)
    assert engine.log.path is None
    assert not logs_dir.exists()
    assert len(engine.log) == 1


def test_jsonl_flag_enables_file(
    registry: Registry, bundle: ConfigBundle, tmp_path: Path
) -> None:
    logs_dir = tmp_path / "logs"
    settings = bundle.settings.model_copy(
        update={
            "paths": bundle.settings.paths.model_copy(
                update={"logs_dir": logs_dir}
            ),
            "logging": bundle.settings.logging.model_copy(update={"jsonl": True}),
        }
    )
    engine = Engine.create(registry, settings, bundle.rules, bundle.economy)
    assert engine.log.path is not None
    assert engine.log.path.exists()
    assert engine.log.path.name.startswith("session-")
    engine.log.close()
    assert engine.log.path.read_text(encoding="utf-8").count("\n") == 1
