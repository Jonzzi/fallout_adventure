"""Детерминированный парсер: формы команд, падежи, алиасы и ошибки."""
from __future__ import annotations

from pathlib import Path

import pytest

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import (
    BuyIntent,
    ConsumeIntent,
    ExamineIntent,
    HelpIntent,
    InventoryIntent,
    LookIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    WaitIntent,
)
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser
from parser.protocol import ParseError

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
MARKET = "base_dc:loc_market_square"
PUBLICK = "base_dc:loc_publick_occurrences"
TAKAHASHI = "base_dc:loc_takahashi_noodles"
DUGOUT = "base_dc:loc_dugout_inn"
NAT = "base_dc:npc_nat_wright"
TAKAHASHI_NPC = "base_dc:npc_takahashi"
VADIM = "base_dc:npc_vadim_bobrov"
NOODLES = "base_dc:item_food_noodles_takashi"
BEER = "base_dc:item_drink_beer_dugout"
COAT = "base_dc:item_clothes_piper_coat"
PISTOL = "base_dc:item_weapon_10mm_pistol"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


@pytest.fixture(scope="module")
def parser(registry: Registry) -> RuleCommandParser:
    return RuleCommandParser(registry)


def engine_at(registry: Registry, bundle: ConfigBundle, *destinations: str) -> Engine:
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("parser", None),
    )
    for destination in destinations:
        response = engine.handle(
            RuleCommandParser(registry)
            .parse(f"идти {destination}", engine.context())[0]
        )
        assert response.ok, response.error
    return engine


def single(parser: RuleCommandParser, engine: Engine, text: str):
    intents = parser.parse(text, engine.context())
    assert len(intents) == 1
    return intents[0]


# ---------------------------------------------------------------------------
# Осмотр
# ---------------------------------------------------------------------------


def test_look_forms(parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle) -> None:
    engine = engine_at(registry, bundle)
    for text in ("осмотреться", "осмотреть", "LOOK!", "оглядеться", "осмотреться вокруг"):
        assert isinstance(single(parser, engine, text), LookIntent)


def test_examine_resolves_npc_and_inventory_item(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    engine = engine_at(registry, bundle)

    npc = single(parser, engine, "осмотреть Нат")
    assert isinstance(npc, ExamineIntent)
    assert npc.target == NAT

    coat = single(parser, engine, "осмотреть пальто")
    assert isinstance(coat, ExamineIntent)
    assert coat.target == COAT

    room = single(parser, engine, "осмотреть редакцию")
    assert isinstance(room, ExamineIntent)
    assert room.target == PUBLICK


def test_examine_english_look_at(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    engine = engine_at(registry, bundle)
    intent = single(parser, engine, "look at Nat")
    assert isinstance(intent, ExamineIntent)
    assert intent.target == NAT


# ---------------------------------------------------------------------------
# Перемещение
# ---------------------------------------------------------------------------


def test_travel_accepts_prepositions_and_cases(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    at_home = engine_at(registry, bundle)
    market = single(parser, at_home, "идти на рынок")
    assert isinstance(market, TravelIntent)
    assert market.destination == MARKET
    english = single(parser, at_home, "go to market square")
    assert isinstance(english, TravelIntent)
    assert english.destination == MARKET

    at_market = engine_at(registry, bundle, "на рынок")
    for text, destination in (
        ("идти в Скамью", DUGOUT),
        ("идти в редакцию", PUBLICK),
        ("идти в лапшичную", TAKAHASHI),
        ("идти к Такахаси", TAKAHASHI),
        ("go to dugout", DUGOUT),
    ):
        intent = single(parser, at_market, text)
        assert isinstance(intent, TravelIntent)
        assert intent.destination == destination, text


def test_bare_exit_uses_sole_exit(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    assert single(parser, home, "выйти").destination == MARKET

    noodles = engine_at(registry, bundle, "на рынок", "к Такахаси")
    assert single(parser, noodles, "выйти").destination == MARKET


def test_bare_exit_from_hub_requires_destination(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    market = engine_at(registry, bundle, "на рынок")
    with pytest.raises(ParseError) as caught:
        parser.parse("выйти", market.context())
    assert caught.value.code == "destination_required"
    assert len(caught.value.options) == 3
    assert any("Скамью" in option for option in caught.value.options)


def test_travel_reports_unknown_and_no_exit(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as unknown:
        parser.parse("идти на луну", home.context())
    assert unknown.value.code == "unknown_destination"
    assert unknown.value.options == ["Выйти на рынок (Рынок Даймонд-сити)"]

    with pytest.raises(ParseError) as no_exit:
        parser.parse("идти в Скамью", home.context())
    assert no_exit.value.code == "no_exit"
    assert no_exit.value.options == ["Выйти на рынок (Рынок Даймонд-сити)"]


# ---------------------------------------------------------------------------
# Разговор
# ---------------------------------------------------------------------------


def test_talk_resolves_aliases_and_topic(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    intent = single(parser, home, "поговорить с Нат")
    assert isinstance(intent, TalkIntent)
    assert intent.target == NAT
    assert intent.topic is None

    topic = single(parser, home, "поговорить с Нат о печатном станке")
    assert isinstance(topic, TalkIntent)
    assert topic.target == NAT
    assert topic.topic == "печатном станке"

    noodles = engine_at(registry, bundle, "на рынок", "к Такахаси")
    robot = single(parser, noodles, "поговорить с роботом")
    assert isinstance(robot, TalkIntent)
    assert robot.target == TAKAHASHI_NPC


def test_talk_requires_target(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as caught:
        parser.parse("поговорить", home.context())
    assert caught.value.code == "target_required"
    assert caught.value.options == ["Нат"]


# ---------------------------------------------------------------------------
# Торговля и еда
# ---------------------------------------------------------------------------


def test_buy_resolves_item_vendor_and_quantity(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    noodles = engine_at(registry, bundle, "на рынок", "к Такахаси")
    simple = single(parser, noodles, "купить лапшу")
    assert isinstance(simple, BuyIntent)
    assert simple.item == NOODLES
    assert simple.vendor is None
    assert simple.quantity == 1

    two = single(parser, noodles, "купить 2 лапши")
    assert isinstance(two, BuyIntent)
    assert two.item == NOODLES
    assert two.quantity == 2

    suffix = single(parser, noodles, "купить лапшу x2")
    assert isinstance(suffix, BuyIntent)
    assert suffix.item == NOODLES
    assert suffix.quantity == 2

    inn = engine_at(registry, bundle, "на рынок", "в Скамью")
    with_vendor = single(parser, inn, "купить пиво у Вадима")
    assert isinstance(with_vendor, BuyIntent)
    assert with_vendor.item == BEER
    assert with_vendor.vendor == VADIM

    english = single(parser, inn, "buy beer from Vadim")
    assert isinstance(english, BuyIntent)
    assert english.item == BEER
    assert english.vendor == VADIM


def test_buy_requires_item(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    noodles = engine_at(registry, bundle, "на рынок", "к Такахаси")
    with pytest.raises(ParseError) as caught:
        parser.parse("купить", noodles.context())
    assert caught.value.code == "item_required"
    assert caught.value.options == ["Лапша Такахаси"]


def test_consume_resolves_item(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    for text, item_id in (
        ("съесть лапшу", NOODLES),
        ("выпить пиво", BEER),
        ("использовать стимпак", None),
        ("eat noodles", NOODLES),
        ("drink beer", BEER),
    ):
        intent = single(parser, home, text)
        assert isinstance(intent, ConsumeIntent)
        if item_id is not None:
            assert intent.item == item_id
        else:
            assert intent.item == "стимпак"


def test_consume_reports_inventory_options(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as caught:
        parser.parse("съесть", home.context())
    assert caught.value.code == "item_required"
    assert any("Пальто" in option or "пальто" in option for option in caught.value.options)


# ---------------------------------------------------------------------------
# Время и сервисные команды
# ---------------------------------------------------------------------------


def test_wait_units(parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle) -> None:
    home = engine_at(registry, bundle)
    for text, minutes in (
        ("ждать 30 минут", 30),
        ("ждать 1 час", 60),
        ("ждать 2 часа", 120),
        ("wait 15", 15),
        ("wait 2 hours", 120),
    ):
        intent = single(parser, home, text)
        assert isinstance(intent, WaitIntent)
        assert intent.minutes == minutes


def test_invalid_wait_and_quantity(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as wait:
        parser.parse("ждать 0 минут", home.context())
    assert wait.value.code == "invalid_wait"

    with pytest.raises(ParseError) as unit:
        parser.parse("ждать 5 вёдер", home.context())
    assert unit.value.code == "invalid_wait"

    at_noodles = engine_at(registry, bundle, "на рынок", "к Такахаси")
    with pytest.raises(ParseError) as quantity:
        parser.parse("купить 0 лапши", at_noodles.context())
    assert quantity.value.code == "invalid_quantity"


def test_service_commands(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    assert isinstance(single(parser, home, "инвентарь"), InventoryIntent)
    assert isinstance(single(parser, home, "сумка"), InventoryIntent)
    assert isinstance(single(parser, home, "inventory"), InventoryIntent)
    assert isinstance(single(parser, home, "статус"), StatusIntent)
    assert isinstance(single(parser, home, "status"), StatusIntent)
    assert isinstance(single(parser, home, "помощь"), HelpIntent)
    assert isinstance(single(parser, home, "?"), HelpIntent)
    assert isinstance(single(parser, home, "help"), HelpIntent)


# ---------------------------------------------------------------------------
# Макросы и ошибки
# ---------------------------------------------------------------------------


def test_macro_splits_on_semicolon_and_newline(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    intents = parser.parse("осмотреться; инвентарь\nстатус", home.context())
    assert [intent.action for intent in intents] == ["look", "inventory", "status"]


def test_unknown_and_empty_commands(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as unknown:
        parser.parse("прыгнуть", home.context())
    assert unknown.value.code == "unknown_command"
    assert "осмотреться" in unknown.value.options

    with pytest.raises(ParseError) as empty:
        parser.parse("   ;\n  ", home.context())
    assert empty.value.code == "empty_command"


def test_parse_error_converts_to_error_info(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    with pytest.raises(ParseError) as caught:
        parser.parse("идти на луну", home.context())
    info = caught.value.as_error_info()
    assert info.code == "unknown_destination"
    assert info.options == ["Выйти на рынок (Рынок Даймонд-сити)"]
    assert info.message in str(caught.value)


def test_parser_does_not_change_engine_state(
    parser: RuleCommandParser, registry: Registry, bundle: ConfigBundle
) -> None:
    home = engine_at(registry, bundle)
    before = home.state.snapshot()
    with pytest.raises(ParseError):
        parser.parse("идти на луну", home.context())
    assert home.state.snapshot() == before
    assert home.state.turn == 0
