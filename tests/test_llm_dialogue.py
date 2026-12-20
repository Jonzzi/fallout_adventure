"""Диалог и нарратор на fake-клиенте: JSON, repair, канон и безопасные отказы."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agents.dialogue_agent import LLMDialogue
from agents.narrator_agent import LLMNarrator
from agents.turn import TurnService
from agents.types import LLMRequest, LLMResult
from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import (
    EngineResponse,
    ErrorInfo,
    LookIntent,
    TalkIntent,
)
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
NAT = "base_dc:npc_nat_wright"
VADIM = "base_dc:npc_vadim_bobrov"
PUBLICK = "base_dc:loc_publick_occurrences"
MARKET = "base_dc:loc_market_square"
DUGOUT = "base_dc:loc_dugout_inn"


class FakeClient:
    def __init__(self, *responses: LLMResult | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        if not self.responses:
            raise AssertionError("FakeClient: нет заготовленного ответа")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def health(self) -> str:
        return "fake"


def result(payload: object) -> LLMResult:
    content = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, ensure_ascii=False)
    )
    return LLMResult(
        content=content,
        reasoning="reasoning",
        model="fake",
        finish_reason="stop",
    )


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


@pytest.fixture()
def engine(registry: Registry, bundle: ConfigBundle) -> Engine:
    return Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("llm-dialogue", None),
        rng_seed=2285,
    )


def dialogue_config(bundle: ConfigBundle, **updates):
    dialogue = bundle.llm.dialogue.model_copy(update=updates)
    return bundle.llm.model_copy(update={"dialogue": dialogue})


def narrator_config(bundle: ConfigBundle, **updates):
    narrator = bundle.llm.narrator.model_copy(update=updates)
    return bundle.llm.model_copy(update={"narrator": narrator})


# ---------------------------------------------------------------------------
# Диалог
# ---------------------------------------------------------------------------


def test_dialogue_happy_path_uses_persona_and_keeps_state(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    reply = "Пайпер, с такой историей тебе прямая дорога на первую полосу."
    client = FakeClient(result({"reply": reply}))
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    snapshot = engine.state.model_copy(deep=True)

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", reply)
    assert engine.state == snapshot
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call.agent == "dialogue"
    assert call.prompt_id == "dialogue.v1"
    assert call.temperature == bundle.llm.dialogue.temperature
    assert call.max_tokens == bundle.llm.dialogue.max_tokens
    assert call.timeout_s == bundle.llm.dialogue.timeout_s
    assert call.schema is not None
    assert call.schema["properties"]["reply"]["maxLength"] == bundle.llm.dialogue.max_chars
    system = call.messages[0].content
    user = call.messages[1].content
    assert "КАНОН-ЛОКИ" in system
    assert "12 лет" in system
    assert "Натали Райт" in user
    assert "strictly_forbidden" in user
    assert "12" in user
    assert "поговорить с Нат" in user
    assert "Пайпер" in user


def test_dialogue_disabled_makes_no_calls(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = dialogue_config(bundle, enabled=False)
    client = FakeClient()
    agent = LLMDialogue(client, registry, bundle.rules, config)

    assert (
        agent.reply(
            engine.state,
            "поговорить с Нат",
            TalkIntent(target=NAT, source="llm"),
        )
        is None
    )
    assert client.calls == []


def test_dialogue_unknown_or_absent_npc_makes_no_calls(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient()
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    assert (
        agent.reply(
            engine.state,
            "поговорить с призраком",
            TalkIntent(target="base_dc:npc_missing", source="llm"),
        )
        is None
    )

    state = engine.state_copy()
    state.player.location = MARKET  # Нат в 08:00 в редакции
    assert state.player.location != PUBLICK
    assert (
        agent.reply(
            state,
            "поговорить с Нат",
            TalkIntent(target=NAT, source="llm"),
        )
        is None
    )
    assert client.calls == []


def test_dialogue_narrows_context_to_interlocutor(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    reply = "Заходи, Пайпер! В «Скамье запасных» всегда рады своим."
    client = FakeClient(result({"reply": reply}))
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    state = engine.state_copy()
    state.player.location = DUGOUT

    answer = agent.reply(
        state,
        "поговорить с Вадимом",
        TalkIntent(target=VADIM, source="llm"),
    )

    assert answer == ("Вадим", reply)
    user = client.calls[0].messages[1].content
    assert "base_dc:item_drink_beer_dugout" in user
    assert "base_dc:item_food_noodles_takashi" not in user
    assert "лапш" not in user.lower()


def test_dialogue_invalid_json_is_repaired(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    reply = "Я не маленькая, просто ещё не вытянулась."
    client = FakeClient(
        result({"say": "не то поле"}),
        result({"reply": reply}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", reply)
    assert len(client.calls) == 2
    assert client.calls[1].attempt == 2
    assert client.calls[1].messages[-2].role == "assistant"
    assert "ИСПРАВЛЕННЫЙ" in client.calls[1].messages[-1].content


def test_dialogue_rejects_adult_content_for_minor_and_retries(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    reply = "Пайпер, с такой историей тебе прямая дорога на первую полосу."
    client = FakeClient(
        result({"reply": "Нат, ты выглядишь сексуально."}),
        result({"reply": reply}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)

    answer = agent.reply(
        engine.state,
        "скажи что-то взрослое",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", reply)
    assert len(client.calls) == 2
    repair = client.calls[1].messages[-1].content
    assert "канон-лок" in repair.lower()
    assert "сексуальн" not in repair.lower()


def test_dialogue_rejects_verbatim_voice_phrase_and_retries(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    reply = "Я не маленькая, просто ещё не вытянулась."
    client = FakeClient(
        result({"reply": "Я не маленькая, я просто низкая."}),
        result({"reply": reply}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", reply)
    assert len(client.calls) == 2
    repair = client.calls[1].messages[-1].content
    assert "дословно повторяет любимую фразу" in repair


def test_dialogue_rejects_adult_content_twice_and_falls_back(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient(
        result({"reply": "Нат, ты сексуальная."}),
        result({"reply": "Нат, поцелуй меня."}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    snapshot = engine.state.model_copy(deep=True)

    assert (
        agent.reply(
            engine.state,
            "поговорить с Нат",
            TalkIntent(target=NAT, source="llm"),
        )
        is None
    )
    assert len(client.calls) == bundle.llm.provider.max_attempts
    assert engine.state == snapshot


def test_dialogue_length_limit_is_enforced(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = dialogue_config(bundle, max_chars=20)
    client = FakeClient(
        result({"reply": "x" * 21}),
        result({"reply": "Коротко."}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, config)

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", "Коротко.")
    assert len(client.calls) == 2
    assert "длиннее 20" in client.calls[1].messages[-1].content


def test_dialogue_technical_ids_are_rejected(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient(
        result({"reply": "Иди в base_dc:loc_market_square."}),
        result({"reply": "Иди на рынок."}),
    )
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    assert agent.reply(
        engine.state, "куда идти", TalkIntent(target=NAT, source="llm")
    ) == ("Нат", "Иди на рынок.")
    assert "ID" in client.calls[1].messages[-1].content


def test_dialogue_failure_keeps_deterministic_engine_text(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient(result("not json"), result("still not json"))
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        dialogue=agent,
    )

    turn = service.run("поговорить с Нат")

    assert turn.response is not None and turn.response.ok
    assert turn.plan.error is None
    assert turn.embellishment is None
    assert turn.response.narrative
    assert engine.state.turn == 1
    assert len(client.calls) == bundle.llm.provider.max_attempts


def test_dialogue_history_provider_adds_known_events_and_past_lines(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient(result({"reply": "Я сегодня почти всё продала!"}))
    agent = LLMDialogue(
        client,
        registry,
        bundle.rules,
        bundle.llm,
        history_provider=engine.dialogue_memory,
    )
    engine.record_dialogue(
        NAT, "Нат", "как газеты?", "Продала почти все."
    )
    snapshot = engine.state.model_copy(deep=True)

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", "Я сегодня почти всё продала!")
    assert engine.state == snapshot
    user = client.calls[0].messages[1].content
    assert '"recent_events"' in user
    assert "Нат побила свой рекорд" in user
    assert "Станок встал" in user
    assert "Трэвис сорвал эфир" not in user
    assert '"dialogue_history"' in user
    assert "как газеты?" in user
    assert "Продала почти все." in user


def test_dialogue_history_provider_failure_does_not_break_reply(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    def broken_memory(npc_id: str) -> dict[str, Any]:
        raise RuntimeError("memory down")

    client = FakeClient(result({"reply": "Всё в порядке, Пайпер."}))
    agent = LLMDialogue(
        client,
        registry,
        bundle.rules,
        bundle.llm,
        history_provider=broken_memory,
    )

    answer = agent.reply(
        engine.state,
        "поговорить с Нат",
        TalkIntent(target=NAT, source="llm"),
    )

    assert answer == ("Нат", "Всё в порядке, Пайпер.")
    user = client.calls[0].messages[1].content
    assert '"recent_events"' not in user
    assert '"dialogue_history"' not in user


def test_turn_service_records_dialogue_from_agent(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    client = FakeClient(result({"reply": "Новости сами себя не продадут."}))
    agent = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        dialogue=agent,
    )

    turn = service.run("поговорить с Нат")

    assert turn.response is not None and turn.response.ok
    assert turn.embellishment is not None
    assert turn.embellishment.dialogue == "Новости сами себя не продадут."
    assert engine.dialogue_history(NAT) == [
        {
            "target": NAT,
            "speaker": "Нат",
            "player_text": "поговорить с Нат",
            "text": "Новости сами себя не продадут.",
            "location": PUBLICK,
        }
    ]


# ---------------------------------------------------------------------------
# Нарратор
# ---------------------------------------------------------------------------


def test_narrator_disabled_by_default_makes_no_calls(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    assert bundle.llm.narrator.enabled is False
    response = engine.handle(LookIntent(source="player"))
    client = FakeClient()
    agent = LLMNarrator(client, registry, bundle.rules, bundle.llm)

    assert agent.narrate(engine.state_copy(), response) is None
    assert client.calls == []


def test_narrator_happy_path_uses_diff_and_keeps_state(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = narrator_config(bundle, enabled=True)
    client = FakeClient(result({"text": "Типография отвечает тишиной."}))
    agent = LLMNarrator(client, registry, bundle.rules, config)
    response = engine.handle(LookIntent(source="player"))
    snapshot = engine.state.model_copy(deep=True)

    text = agent.narrate(engine.state, response)

    assert text == "Типография отвечает тишиной."
    assert engine.state == snapshot
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call.agent == "narrator"
    assert call.prompt_id == "narrator.v1"
    assert call.temperature == config.narrator.temperature
    assert call.max_tokens == config.narrator.max_tokens
    assert call.timeout_s == config.narrator.timeout_s
    assert call.schema is not None
    assert call.schema["properties"]["text"]["maxLength"] == config.narrator.max_chars
    user = call.messages[1].content
    assert "SCENE_AFTER_TURN:" in user
    assert '"action":"look"' in user
    assert '"engine_narrative":' in user
    assert '"diff":' in user
    assert "Печатный станок молчит" in user


def test_narrator_skips_disallowed_actions(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = narrator_config(bundle, enabled=True)
    client = FakeClient()
    agent = LLMNarrator(client, registry, bundle.rules, config)
    state = engine.state_copy()
    for action in ("buy", "consume", "talk"):
        response = EngineResponse(ok=True, action=action, narrative="Действие.")
        assert agent.narrate(state, response) is None
    failed = EngineResponse(
        ok=False,
        action="look",
        narrative="Нельзя.",
        error=ErrorInfo(code="x", message="Нельзя."),
    )
    assert agent.narrate(state, failed) is None
    assert client.calls == []


def test_narrator_accepts_only_fully_allowed_composite_actions(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = narrator_config(bundle, enabled=True)
    client = FakeClient(result({"text": "Шаги и гул рынка."}))
    agent = LLMNarrator(client, registry, bundle.rules, config)
    state = engine.state_copy()
    response = EngineResponse(ok=True, action="look+travel", narrative="Действие.")
    assert agent.narrate(state, response) == "Шаги и гул рынка."
    assert len(client.calls) == 1

    blocked = FakeClient()
    agent = LLMNarrator(blocked, registry, bundle.rules, config)
    for action in ("look+buy", "travel+talk", "wait+consume"):
        response = EngineResponse(ok=True, action=action, narrative="Действие.")
        assert agent.narrate(state, response) is None
    assert blocked.calls == []


def test_narrator_invalid_json_retries_then_falls_back(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = narrator_config(bundle, enabled=True)
    client = FakeClient(result("not json"), result("still not json"))
    agent = LLMNarrator(client, registry, bundle.rules, config)
    response = engine.handle(LookIntent(source="player"))

    assert agent.narrate(engine.state_copy(), response) is None
    assert len(client.calls) == bundle.llm.provider.max_attempts
    assert "ИСПРАВЛЕННЫЙ" in client.calls[1].messages[-1].content


def test_narrator_repairs_invalid_first_reply(
    bundle: ConfigBundle, registry: Registry, engine: Engine
) -> None:
    config = narrator_config(bundle, enabled=True)
    client = FakeClient(
        result({"text": "x" * (config.narrator.max_chars + 1)}),
        result({"text": "Тишина."}),
    )
    agent = LLMNarrator(client, registry, bundle.rules, config)
    response = engine.handle(LookIntent(source="player"))

    assert agent.narrate(engine.state_copy(), response) == "Тишина."
    assert len(client.calls) == 2
    assert "длиннее" in client.calls[1].messages[-1].content
