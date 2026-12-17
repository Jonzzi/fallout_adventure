"""Человекочитаемые ошибки и последствия хода: без технических кодов в UI."""
from __future__ import annotations

from pathlib import Path

import pytest

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import Change, ErrorInfo
from engine.loader import PackLoader
from engine.registry import Registry
from main import run_headless
from parser.command_parser import RuleCommandParser
from ui.presentation import format_diff, format_error

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"
MARKET = "base_dc:loc_market_square"
NOODLES = "base_dc:item_food_noodles_takashi"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


def test_format_error_hides_machine_code_and_keeps_options() -> None:
    error = ErrorInfo(
        code="no_exit",
        message="Отсюда нет пути в «Скамью запасных».",
        options=["Выйти на рынок (Рынок Даймонд-сити)", "Выйти на рынок (Рынок Даймонд-сити)"],
    )
    text = format_error(error)
    assert text.startswith("Отсюда нет пути")
    assert "no_exit" not in text
    assert "[" not in text
    assert text.count("Выйти на рынок") == 1
    assert "Подсказка:" in text


def test_format_diff_renders_all_visible_changes(registry: Registry) -> None:
    diff = {
        "location": Change(before=PUBLICK, after=MARKET),
        "time": Change(before="2285-10-15T23:59", after="2285-10-16T00:01"),
        "turn": Change(before=0, after=1),
        "core_strength": Change(before=100.0, after=95.0),
        "needs.hunger": Change(before=20.0, after=24.0),
        "needs.thirst": Change(before=15.0, after=18.0),
        "needs.fatigue": Change(before=10.0, after=12.5),
        "needs.radiation": Change(before=0.0, after=1.0),
        "needs.health": Change(before=100.0, after=90.0),
        "caps": Change(before=200, after=175),
        "inventory": Change(before={}, after={NOODLES: 1}),
        "world_flags": Change(before={"press_working": False}, after={"press_working": True}),
        "game_over": Change(before=None, after="need_lethal"),
    }
    text = format_diff(registry, diff)
    assert text is not None
    assert text.startswith("Последствия:")
    assert "Место: Редакция «Общественные события» → Рынок Даймонд-сити" in text
    assert "Время: 15.10 23:59 → 16.10 00:01" in text
    assert "Стержень: 100 → 95" in text
    assert "Голод: 20 → 24" in text
    assert "Жажда: 15 → 18" in text
    assert "Усталость: 10 → 12.5" in text
    assert "Радиация: 0 → 1" in text
    assert "Здоровье: 100 → 90" in text
    assert "Крышки: 200 → 175" in text
    assert "Инвентарь: + Лапша Такахаси ×1" in text
    assert "Печатный станок: нет → да" in text
    assert "Финал: нужда" in text
    assert "turn" not in text
    assert "base_dc:" not in text


def test_format_diff_hides_turn_only_and_handles_removal(registry: Registry) -> None:
    assert format_diff(registry, {}) is None
    assert format_diff(registry, {"turn": Change(before=1, after=2)}) is None
    text = format_diff(
        registry,
        {
            "time": Change(before="2285-10-15T08:00", after="2285-10-15T08:05"),
            "inventory": Change(before={NOODLES: 2}, after={NOODLES: 1}),
        },
    )
    assert text is not None
    assert "Время: 08:00 → 08:05" in text
    assert "Инвентарь: − Лапша Такахаси ×1" in text


def test_headless_errors_are_human_readable() -> None:
    registry = PackLoader.from_bundle(BUNDLE).load()
    engine = Engine.create(
        registry,
        BUNDLE.settings,
        BUNDLE.rules,
        BUNDLE.economy,
        EventLog("presentation", None),
        rng_seed=2285,
    )
    replies = iter(["идти в Скамью", ":q"])
    lines: list[str] = []
    code = run_headless(
        engine,
        RuleCommandParser(registry),
        input_fn=lambda prompt: next(replies),
        output_fn=lines.append,
    )
    assert code == 0
    joined = "\n".join(lines)
    assert "нет пути" in joined
    assert "Подсказка:" in joined
    assert "no_exit" not in joined
    assert "Ошибка [" not in joined
