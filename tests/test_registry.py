"""Реестр: неизменяемость, алиасы и типы определений."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from engine.registry import (
    CharacterDef,
    ItemDef,
    LocationDef,
    PackManifest,
    RegistryError,
    StyleDef,
    build_registry,
    normalize_alias,
)


def location(location_id: str, **overrides):
    data = {
        "id": location_id,
        "name": location_id.split(":")[-1].removeprefix("loc_"),
        "display_name": "Тестовая локация",
        "type": "interior",
        "district": "lower",
        "description": "Описание.",
        "ambient": "Тишина.",
        "svg": "test.svg",
        "exits": [],
        "aliases": [],
    }
    data.update(overrides)
    return LocationDef.model_validate(data)


def character(character_id: str, **overrides):
    data = {
        "id": character_id,
        "full_name": "Тестовый Персонаж",
        "display_name": "Тест",
        "role": "тестовая роль",
        "age": 30,
        "description": "Описание.",
        "persona": "personas/test.yaml",
        "aliases": [],
        "sells": [],
        "canon_lock": True,
        "schedule": [
            {"start": "00:00", "end": "24:00", "location": None, "activity": "за кадром"}
        ],
    }
    data.update(overrides)
    return CharacterDef.model_validate(data)


def item(item_id: str, **overrides):
    data = {
        "id": item_id,
        "name": item_id.split(":")[-1].removeprefix("item_"),
        "display_name": "Тестовый предмет",
        "type": "junk",
        "subtype": "test",
        "description": "Описание.",
        "weight": 1.0,
        "value": 1,
        "legality": "legal",
        "rarity": "common",
        "stackable": False,
        "consumed_on_use": False,
        "tradable": True,
        "outfit_tag": None,
        "aliases": [],
    }
    data.update(overrides)
    return ItemDef.model_validate(data)


def manifest() -> PackManifest:
    return PackManifest.model_validate(
        {
            "id": "base_dc",
            "version": "0.1.0",
            "schema_version": 1,
            "namespace": "base_dc",
            "title": "Тест",
            "canon": "canon",
            "description": "Тест.",
            "requires": {"core": ">=0.1,<1", "packs": []},
            "data": {
                "locations": "data/locations.yaml",
                "characters": "data/characters.yaml",
                "items": "data/items.yaml",
            },
            "assets": {"svg_dir": "assets/svg/locations", "style": "assets/style.yaml"},
            "provides": {
                "locations": ["base_dc:loc_test"],
                "characters": ["base_dc:npc_test"],
                "items": ["base_dc:item_test"],
                "quests": [],
                "factions": [],
            },
            "migrations": [],
            "counts": {"locations": 1, "characters": 1, "items": 1},
        }
    )


def style() -> StyleDef:
    return StyleDef.model_validate(
        {
            "meta": {"schema_version": 1, "district": "lower", "style": "тест"},
            "palette": {"ink": "#1a1a1a"},
            "font": {"ui": "sans-serif", "display": "sans-serif", "min_size": 10, "max_size": 20},
            "line": {"widths": [1.0, 2.0], "default": 2.0, "ink": "#1a1a1a"},
        }
    )


def test_alias_normalization() -> None:
    assert normalize_alias("  Скамья   Запасных ") == "скамья запасных"


def test_registry_resolves_names_aliases_and_ids() -> None:
    loc = location(
        "base_dc:loc_market_square",
        name="market_square",
        display_name="Рынок",
        aliases=("площадь",),
    )
    npc = character("base_dc:npc_test", aliases=("Бобровски",))
    thing = item("base_dc:item_test", aliases=("штука",))
    registry = build_registry(
        manifest(),
        (loc,),
        (npc,),
        (thing,),
        style(),
        ("base_dc:loc_market_square",),
    )
    assert registry.resolve_location("рынок") is loc
    assert registry.resolve_location("РЫНОК") is loc
    assert registry.resolve_location("base_dc:loc_market_square") is loc
    assert registry.find_location("нет такой") is None
    assert registry.resolve_character("бобровски") is npc
    assert registry.resolve_character("тестовый персонаж") is npc
    assert registry.resolve_item("штука") is thing
    assert registry.active_location_defs == (loc,)


def test_registry_requires_active_locations() -> None:
    with pytest.raises(RegistryError, match="активные локации"):
        build_registry(
            manifest(),
            (location("base_dc:loc_other"),),
            (character("base_dc:npc_test"),),
            (item("base_dc:item_test"),),
            style(),
            ("base_dc:loc_test",),
        )


def test_alias_collision_is_rejected() -> None:
    first = location("base_dc:loc_a", aliases=("общая",))
    second = location("base_dc:loc_b", display_name="Общая")
    with pytest.raises(RegistryError, match="указывает"):
        build_registry(
            manifest(),
            (first, second),
            (character("base_dc:npc_test"),),
            (item("base_dc:item_test"),),
            style(),
            ("base_dc:loc_a", "base_dc:loc_b"),
        )


def test_registry_is_immutable() -> None:
    registry = build_registry(
        manifest(),
        (location("base_dc:loc_test"),),
        (character("base_dc:npc_test"),),
        (item("base_dc:item_test"),),
        style(),
        ("base_dc:loc_test",),
    )
    with pytest.raises(TypeError):
        registry.locations["base_dc:loc_other"] = location("base_dc:loc_other")  # type: ignore[index]


def test_unknown_model_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="npcs_present"):
        location("base_dc:loc_test", npcs_present=["base_dc:npc_test"])


def test_consumable_requires_effects() -> None:
    with pytest.raises(ValidationError, match="on_consume"):
        item("base_dc:item_food", type="consumable", consumed_on_use=True)


def test_non_consumable_cannot_have_effects() -> None:
    with pytest.raises(ValidationError, match="on_consume"):
        item("base_dc:item_test", on_consume={"hunger": -5})


def test_age_null_requires_note() -> None:
    with pytest.raises(ValidationError, match="age_note"):
        character("base_dc:npc_test", age=None)
