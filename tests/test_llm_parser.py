"""LLM-парсер на fake-клиенте: без сети, с repair и канонизацией ID."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agents.errors import LLMHTTPError, LLMResponseError, LLMTimeout
from agents.parser_agent import LLMParser
from agents.types import LLMRequest, LLMResult
from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import (
    BuyIntent,
    ExamineIntent,
    InventoryIntent,
    LookIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    WaitIntent,
    parse_intent,
)
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser
from parser.protocol import ParseError

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"
MARKET = "base_dc:loc_market_square"
TAKAHASHI = "base_dc:loc_takahashi_noodles"
NAT = "base_dc:npc_nat_wright"
TAKAHASHI_NPC = "base_dc:npc_takahashi"
VADIM = "base_dc:npc_vadim_bobrov"
NOODLES = "base_dc:item_food_noodles_takashi"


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
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return LLMResult(
        content=content,
        reasoning="reasoning",
        model="fake",
        finish_reason="stop",
    )


def envelope(*intents: dict[str, Any]) -> dict[str, Any]:
    return {"intents": list(intents)}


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
        EventLog("llm-parser", None),
        rng_seed=2285,
    )


def make_parser(
    registry: Registry,
    bundle: ConfigBundle,
    client: FakeClient,
    *,
    config: ConfigBundle | None = None,
) -> LLMParser:
    source = config or bundle
    return LLMParser(client, registry, source.rules, source.llm)


def test_travel_resolves_russian_alias(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(result(envelope({"action": "travel", "destination": "рынок"})))
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("иду на рынок", engine.context())

    assert len(intents) == 1
    assert isinstance(intents[0], TravelIntent)
    assert intents[0].destination == MARKET
    assert intents[0].source == "llm"
    assert len(client.calls) == 1
    assert client.calls[0].agent == "parser"
    assert client.calls[0].attempt == 1
    assert client.calls[0].max_tokens == bundle.llm.parser.max_tokens
    assert client.calls[0].timeout_s == bundle.llm.parser.timeout_s


def test_composite_command_becomes_multiple_intents(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(
            envelope(
                {"action": "travel", "destination": "к Такахаси"},
                {"action": "buy", "item": "лапша", "vendor": "Такахаси", "quantity": 2},
                {"action": "consume", "item": "лапша"},
            )
        )
    )
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("иду к Такахаси, беру две лапши и ем", engine.context())

    assert [intent.action for intent in intents] == ["travel", "buy", "consume"]
    assert isinstance(intents[0], TravelIntent)
    assert intents[0].destination == TAKAHASHI
    assert isinstance(intents[1], BuyIntent)
    assert intents[1].item == NOODLES
    assert intents[1].vendor == TAKAHASHI_NPC
    assert intents[1].quantity == 2


def test_unknown_buy_item_is_preserved_for_localized_engine_error(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(envelope({"action": "buy", "item": "виски", "vendor": "Вадим"}))
    )
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("купить виски у Вадима", engine.context())

    assert len(intents) == 1
    assert isinstance(intents[0], BuyIntent)
    assert intents[0].item == "виски"
    assert intents[0].vendor == VADIM
    assert len(client.calls) == 1

    engine.handle(parse_intent({"action": "travel", "destination": "рынок"}))
    engine.handle(parse_intent({"action": "travel", "destination": "Скамья"}))
    response = engine.handle(intents[0])

    assert not response.ok
    assert response.error is not None
    assert response.error.code == "item_absent"
    assert response.error.message == (
        "Вадим не продаёт «виски». В продаже: Пиво «Скамья запасных»."
    )


def test_talk_topic_is_optional(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(result(envelope({"action": "talk", "target": "Нат"})))
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("поговори с Нат", engine.context())
    assert isinstance(intents[0], TalkIntent)
    assert intents[0].target == NAT
    assert intents[0].topic is None


def test_examine_alias_is_canonicalized(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(result(envelope({"action": "examine", "target": "Нат"})))
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("осмотри Нат", engine.context())
    assert isinstance(intents[0], ExamineIntent)
    assert intents[0].target == NAT


def test_free_actions_skip_the_model(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient()
    parser = make_parser(registry, bundle, client)

    for text, expected in (
        ("статус", StatusIntent),
        ("Статус!", StatusIntent),
        ("инвентарь", InventoryIntent),
    ):
        intents = parser.parse(text, engine.context())
        assert isinstance(intents[0], expected)
        assert intents[0].source == "rules"

    assert client.calls == []


def test_empty_command_is_rejected_before_llm(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient()
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("   ", engine.context())
    assert caught.value.code == "empty_command"
    assert client.calls == []


def test_input_limit_is_enforced_before_llm(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient()
    parser_config = bundle.llm.model_copy(
        update={"parser": bundle.llm.parser.model_copy(update={"max_input_chars": 5})}
    )
    parser = LLMParser(client, registry, bundle.rules, parser_config)

    with pytest.raises(ParseError) as caught:
        parser.parse("длинная команда", engine.context())
    assert caught.value.code == "input_too_long"
    assert client.calls == []


def test_invalid_json_is_repaired(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result("это не JSON"),
        result(envelope({"action": "look"})),
    )
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("осмотреться", engine.context())

    assert isinstance(intents[0], LookIntent)
    assert len(client.calls) == 2
    assert [call.attempt for call in client.calls] == [1, 2]
    repair = client.calls[1].messages[-1].content
    assert "ИСПРАВЛЕННЫЙ" in repair
    assert client.calls[1].messages[-2].role == "assistant"


def test_invalid_twice_fails_without_state_change(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(result("not json"), result("still not json"))
    parser = make_parser(registry, bundle, client)
    before = engine.state

    with pytest.raises(ParseError) as caught:
        parser.parse("осмотреться", engine.context())

    assert caught.value.code == "llm_invalid_response"
    assert len(client.calls) == bundle.llm.provider.max_attempts
    assert engine.state == before


def test_envelope_error_is_returned_as_parse_error(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(
            {
                "intents": [],
                "error": {
                    "code": "unknown_destination",
                    "message": "Такого места нет.",
                    "options": ["Рынок", "Редакция"],
                },
            }
        )
    )
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("на Луну", engine.context())

    assert caught.value.code == "unknown_destination"
    assert caught.value.options == ["идти рынок"]
    assert len(client.calls) == 1


def test_location_options_accept_prepositions_and_declensions(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    parser = make_parser(registry, bundle, FakeClient(result(envelope({"action": "look"}))))
    ctx = engine.context()
    # Из редакции в лапшичную и «Скамью» ведёт один шаг через рынок.
    assert parser._normalize_option("Иду к Такахаси", ctx) == "идти рынок"
    assert parser._normalize_option("идти в Скамью", ctx) == "идти рынок"
    assert parser._normalize_option("travel to market", ctx) == "идти рынок"
    assert parser._normalize_option("идти в редакцию", ctx) is None


def test_envelope_error_options_are_normalized_to_ready_russian_commands(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(
            {
                "intents": [],
                "error": {
                    "code": "llm_unclear",
                    "message": "Непонятно.",
                    "options": [
                        "travel",
                        "look",
                        "talk",
                        "inventory",
                        "Осмотретьсь",
                        "Поговорить с Вадимом",
                        "Посмотреть на предметы",
                        "Иду к Такахаси",
                        "идти в Скамью",
                    ],
                },
            }
        )
    )
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("что-то", engine.context())

    options = caught.value.options
    assert options
    assert not any(
        word in option.lower()
        for option in options
        for word in ("travel", "look", "talk")
    )
    assert "Осмотретьсь" not in options
    assert "осмотреть предметы" not in options
    assert "поговорить с Вадим" not in options
    assert "осмотреться" in options
    assert "идти рынок" in options
    assert "поговорить с Нат" in options
    assert "инвентарь" in options
    assert all(
        RuleCommandParser(registry).parse(option, engine.context()) is not None
        for option in options
    )


def test_envelope_error_without_usable_options_falls_back_to_context(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(
            {
                "intents": [],
                "error": {
                    "code": "unknown_destination",
                    "message": "Такого места нет.",
                    "options": ["teleport", "непонятная команда"],
                },
            }
        )
    )
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("на Луну", engine.context())

    assert caught.value.options == ["поговорить с Нат", "идти рынок"]


def test_unsafe_error_code_is_sanitized(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(
            {
                "intents": [],
                "error": {"code": "Bad Code!", "message": "Непонятно."},
            }
        )
    )
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("что-то", engine.context())
    assert caught.value.code == "llm_unclear"


def test_unknown_id_triggers_repair(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        result(envelope({"action": "travel", "destination": "base_dc:loc_moon"})),
        result(envelope({"action": "travel", "destination": PUBLICK})),
    )
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("иду в редакцию", engine.context())

    assert isinstance(intents[0], TravelIntent)
    assert intents[0].destination == PUBLICK
    assert len(client.calls) == 2


def test_too_many_intents_is_repaired_then_fails(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    many = envelope(*[{"action": "look"} for _ in range(bundle.rules.parser.macro_max_intents + 1)])
    client = FakeClient(result(many), result(many))
    parser = make_parser(registry, bundle, client)

    with pytest.raises(ParseError) as caught:
        parser.parse("осмотреться пять раз", engine.context())
    assert caught.value.code == "llm_invalid_response"
    assert len(client.calls) == bundle.llm.provider.max_attempts


def test_retryable_llm_error_then_success(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(LLMTimeout("slow"), result(envelope({"action": "wait", "minutes": 10})))
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("ждать 10 минут", engine.context())

    assert isinstance(intents[0], WaitIntent)
    assert intents[0].minutes == 10
    assert len(client.calls) == 2


def test_nonretryable_llm_error_is_unavailable(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(LLMHTTPError(401, "no", retryable=False))
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("осмотреться", engine.context())
    assert caught.value.code == "llm_unavailable"
    assert len(client.calls) == 1


def test_invalid_response_exhausts_retries(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    client = FakeClient(
        LLMResponseError("bad", retryable=True),
        LLMResponseError("bad", retryable=True),
    )
    parser = make_parser(registry, bundle, client)
    with pytest.raises(ParseError) as caught:
        parser.parse("осмотреться", engine.context())
    assert caught.value.code == "llm_invalid_response"
    assert len(client.calls) == bundle.llm.provider.max_attempts


def test_markdown_fences_are_stripped(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    content = "```json\n" + json.dumps(envelope({"action": "inventory"})) + "\n```"
    client = FakeClient(result(content))
    parser = make_parser(registry, bundle, client)
    intents = parser.parse("что у меня в сумке", engine.context())
    assert isinstance(intents[0], InventoryIntent)
