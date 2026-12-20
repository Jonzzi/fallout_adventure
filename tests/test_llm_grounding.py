"""Grounding Stage 3: только активный срез, детерминированный порядок."""
from __future__ import annotations

from pathlib import Path

import pytest

from agents.grounding import (
    dialogue_grounding,
    narrator_grounding,
    parser_grounding,
    scene_grounding,
)
from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import Change
from engine.loader import PackLoader
from engine.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"
MARKET = "base_dc:loc_market_square"
NAT = "base_dc:npc_nat_wright"
VADIM = "base_dc:npc_vadim_bobrov"
BEER = "base_dc:item_drink_beer_dugout"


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
        EventLog("llm-ground", None),
        rng_seed=2285,
    )


def test_parser_grounding_covers_active_slice(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    ground = parser_grounding(registry, engine.context(), bundle.rules)

    assert ground["time"] == "2285-10-15T08:00"
    assert ground["season"] == "autumn"
    assert ground["day_part"] == "day"
    assert ground["location"]["id"] == PUBLICK
    assert [exit_row["id"] for exit_row in ground["exits"]] == [MARKET]
    assert [npc["id"] for npc in ground["present"]] == [NAT]
    assert ground["caps"] == 200
    assert ground["game_over"] is False

    assert [row["id"] for row in ground["locations"]] == sorted(registry.active_locations)
    assert [row["id"] for row in ground["npcs"]] == sorted(registry.characters)
    assert [row["id"] for row in ground["items"]] == sorted(registry.items)
    assert len(ground["locations"]) == 4
    assert len(ground["npcs"]) == 6
    assert len(ground["items"]) == 8

    assert all(row["aliases"] for row in ground["locations"])
    assert all("sells" in row for row in ground["npcs"])
    assert all("aliases" in row for row in ground["items"])
    assert ground["limits"] == {
        "max_intents": bundle.rules.parser.macro_max_intents,
        "max_wait_minutes": bundle.rules.time.wait.max_minutes,
    }


def test_parser_grounding_is_json_and_sorted(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    import json

    ground = parser_grounding(registry, engine.context(), bundle.rules)
    encoded = json.dumps(ground, ensure_ascii=False, sort_keys=True)
    assert "base_dc:loc_publick_occurrences" in encoded
    assert [row["id"] for row in ground["locations"]] == sorted(
        row["id"] for row in ground["locations"]
    )


def test_scene_grounding_has_scene_but_not_registry(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    scene = scene_grounding(registry, engine.state, bundle.rules)

    assert scene["location"]["id"] == PUBLICK
    assert scene["location"]["description"]
    assert [npc["id"] for npc in scene["present"]] == [NAT]
    assert scene["caps"] == 200
    assert scene["player_name"] == "Пайпер Райт"
    assert "locations" not in scene
    assert "npcs" not in scene
    assert "items" not in scene
    assert "world_flags" in scene
    assert scene["game_over"] is False


def test_dialogue_grounding_narrows_to_npc(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    vadim = registry.characters[VADIM]
    ground = dialogue_grounding(registry, engine.state, bundle.rules, vadim)

    assert ground["npc"]["id"] == VADIM
    assert ground["npc"]["name"] == vadim.display_name
    assert ground["player_name"] == "Пайпер Райт"
    assert [row["id"] for row in ground["npc"]["sells"]] == [BEER]
    assert ground["npc"]["sells"][0]["price"] == registry.items[BEER].value
    # Чужие товары и цены не попадают в диалоговый контекст.
    assert "locations" not in ground
    assert "items" not in ground
    assert "npcs" not in ground


def test_dialogue_grounding_without_stock(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    nat = registry.characters[NAT]
    ground = dialogue_grounding(registry, engine.state, bundle.rules, nat)
    assert ground["npc"]["id"] == NAT
    assert ground["npc"]["sells"] == []


def test_narrator_grounding_gets_diff_and_text(
    engine: Engine, registry: Registry, bundle: ConfigBundle
) -> None:
    ground = narrator_grounding(
        registry,
        engine.state,
        bundle.rules,
        action="look",
        diff={"time": Change(before="08:00", after="08:01").model_dump()},
        engine_narrative="  Пайпер осматривается.  ",
    )
    assert ground["action"] == "look"
    assert ground["diff"]["time"]["after"] == "08:01"
    assert ground["engine_narrative"] == "Пайпер осматривается."
    assert ground["location"]["id"] == PUBLICK
