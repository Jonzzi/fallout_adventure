"""JSON-схемы Stage 3: enum'ы только по активному срезу."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.schema import dialogue_schema, narrator_schema, parser_schema
from engine.config import ConfigBundle, load_config_bundle
from engine.loader import PackLoader
from engine.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


@pytest.fixture(scope="module")
def schema(registry: Registry, bundle: ConfigBundle) -> dict:
    return parser_schema(registry, bundle.rules)


def _variants(schema: dict) -> list[dict]:
    return schema["properties"]["intents"]["items"]["oneOf"]


def test_parser_schema_has_all_actions(schema: dict) -> None:
    actions = [variant["properties"]["action"]["const"] for variant in _variants(schema)]
    assert actions == [
        "travel",
        "look",
        "examine",
        "talk",
        "buy",
        "consume",
        "wait",
        "inventory",
        "status",
        "help",
    ]
    assert len(actions) == len(set(actions))


def test_parser_schema_uses_active_enums(
    schema: dict, registry: Registry, bundle: ConfigBundle
) -> None:
    variants = {variant["properties"]["action"]["const"]: variant for variant in _variants(schema)}
    travel = variants["travel"]["properties"]["destination"]["enum"]
    talk = variants["talk"]["properties"]["target"]["enum"]
    buy_item = variants["buy"]["properties"]["item"]
    buy_vendor = variants["buy"]["properties"]["vendor"]["enum"]

    assert travel == sorted(registry.active_locations)
    assert talk == sorted(registry.characters)
    assert "enum" not in buy_item
    assert buy_item["type"] == "string"
    assert buy_item["minLength"] == 1
    assert buy_item["maxLength"] == 200
    assert buy_vendor == sorted(registry.characters)
    assert variants["wait"]["properties"]["minutes"]["maximum"] == (
        bundle.rules.time.wait.max_minutes
    )
    assert schema["properties"]["intents"]["maxItems"] == (
        bundle.rules.parser.macro_max_intents
    )


def test_parser_schema_is_closed(schema: dict) -> None:
    for variant in _variants(schema):
        assert variant["additionalProperties"] is False
        assert "action" in variant["required"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["intents"]
    error = schema["properties"]["error"]
    assert error["additionalProperties"] is False
    assert set(error["required"]) == {"code", "message"}


def test_parser_schema_is_json_serializable(schema: dict) -> None:
    encoded = json.dumps(schema, ensure_ascii=False)
    assert "base_dc:loc_market_square" in encoded
    assert "base_dc:npc_nat_wright" in encoded
    assert "base_dc:item_food_noodles_takashi" in encoded


def test_dialogue_and_narrator_schemas() -> None:
    dialogue = dialogue_schema(400)
    narrator = narrator_schema(600)
    assert dialogue["properties"]["reply"]["maxLength"] == 400
    assert narrator["properties"]["text"]["maxLength"] == 600
    assert dialogue["required"] == ["reply"]
    assert narrator["required"] == ["text"]
