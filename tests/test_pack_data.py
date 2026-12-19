"""Структурные проверки контент-пака base_dc (гейт C2).

Это ещё не рантайм-валидатор: тест не импортирует движок и не проверяет
игровые правила. Его задача — не пустить в C3 битые YAML, мёртвые ссылки,
неreciprocal-выходы, дыры в расписаниях и SVG с запрещёнными элементами.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "data/packs/base_dc"
SETTINGS = ROOT / "config/settings.yaml"
RULES = ROOT / "config/rules.yaml"

EXPECTED_LOCATIONS = {
    "base_dc:loc_publick_occurrences",
    "base_dc:loc_market_square",
    "base_dc:loc_takahashi_noodles",
    "base_dc:loc_dugout_inn",
}
EXPECTED_NPCS = {
    "base_dc:npc_nat_wright",
    "base_dc:npc_takahashi",
    "base_dc:npc_vadim_bobrov",
    "base_dc:npc_yefim_bobrov",
    "base_dc:npc_scarlett",
    "base_dc:npc_travis_miles",
}
EXPECTED_ITEMS = {
    "base_dc:item_clothes_piper_coat",
    "base_dc:item_clothes_hat_newsboy",
    "base_dc:item_tool_notepad",
    "base_dc:item_tool_pen",
    "base_dc:item_weapon_10mm_pistol",
    "base_dc:item_ammo_10mm",
    "base_dc:item_food_noodles_takashi",
    "base_dc:item_drink_beer_dugout",
}
NEED_EFFECT_KEYS = {"hunger", "thirst", "fatigue", "radiation", "health", "core_strength"}
SVG_FORBIDDEN_TAGS = {"animate", "animateMotion", "animateTransform", "script", "style", "image", "foreignObject"}
LOCATION_FORBIDDEN_KEYS = {
    "npcs_present",
    "npcs",
    "schedule",
    "schedules",
    "containers",
    "items_present",
    "vendors",
    "secrets",
    "clues",
    "parent_location",
    "svg_spec",
    "view",
    "travel_time",
}
ID_RE = re.compile(r"^base_dc:(loc|npc|item)_[a-z0-9_]+$")


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def manifest() -> dict:
    return load_yaml(PACK / "manifest.yaml")


@pytest.fixture(scope="module")
def locations() -> list[dict]:
    return load_yaml(PACK / "data/locations.yaml")


@pytest.fixture(scope="module")
def characters() -> list[dict]:
    return load_yaml(PACK / "data/characters.yaml")


@pytest.fixture(scope="module")
def items() -> list[dict]:
    return load_yaml(PACK / "data/items.yaml")


@pytest.fixture(scope="module")
def settings() -> dict:
    return load_yaml(SETTINGS)


@pytest.fixture(scope="module")
def rules() -> dict:
    return load_yaml(RULES)


def by_id(rows: list[dict]) -> dict[str, dict]:
    return {row["id"]: row for row in rows}


def minutes(value: str) -> int:
    hours, mins = (int(part) for part in value.split(":"))
    assert 0 <= hours <= 24 and 0 <= mins < 60
    total = hours * 60 + mins
    assert 0 <= total <= 1440
    return total


# ---------------------------------------------------------------------------
# Манифест и активный срез
# ---------------------------------------------------------------------------


def test_manifest_declares_only_the_slice(manifest: dict) -> None:
    assert manifest["id"] == "base_dc"
    assert manifest["namespace"] == "base_dc"
    assert manifest["schema_version"] == 1
    assert "sprint_scope" not in manifest
    assert "sprint" not in manifest
    assert manifest["counts"] == {"locations": 4, "characters": 6, "items": 8}
    assert manifest["provides"]["quests"] == []
    assert manifest["provides"]["factions"] == []


def test_manifest_paths_exist(manifest: dict) -> None:
    for path in manifest["data"].values():
        assert (PACK / path).is_file(), path
    assert (PACK / manifest["assets"]["style"]).is_file()
    assert (PACK / manifest["assets"]["svg_dir"]).is_dir()


def test_provides_matches_actual(
    manifest: dict, locations: list[dict], characters: list[dict], items: list[dict]
) -> None:
    assert set(manifest["provides"]["locations"]) == {row["id"] for row in locations}
    assert set(manifest["provides"]["characters"]) == {row["id"] for row in characters}
    assert set(manifest["provides"]["items"]) == {row["id"] for row in items}
    assert manifest["counts"]["locations"] == len(locations)
    assert manifest["counts"]["characters"] == len(characters)
    assert manifest["counts"]["items"] == len(items)


def test_active_slice_is_single_source(settings: dict, locations: list[dict]) -> None:
    active = tuple(settings["sprint"]["locations"])
    assert set(active) == EXPECTED_LOCATIONS
    assert active == tuple(loc["id"] for loc in locations)


# ---------------------------------------------------------------------------
# Локации и выходы
# ---------------------------------------------------------------------------


def test_location_ids_and_static_fields(locations: list[dict]) -> None:
    assert len(locations) == 4
    assert {loc["id"] for loc in locations} == EXPECTED_LOCATIONS
    assert len({loc["id"] for loc in locations}) == len(locations)
    for loc in locations:
        assert ID_RE.match(loc["id"]), loc["id"]
        assert set(loc) <= {
            "id",
            "name",
            "display_name",
            "type",
            "district",
            "description",
            "ambient",
            "svg",
            "exits",
            "aliases",
            "npc_fixtures",
            "guest_slots",
        }
        assert not (set(loc) & LOCATION_FORBIDDEN_KEYS), loc["id"]
        assert loc["type"] in {"interior", "exterior", "room", "stall"}
        assert loc["district"] in {"upper_stands", "stands", "lower", "wall", "gates"}
        assert loc["description"].strip()
        assert loc["ambient"].strip()
        assert loc["svg"].endswith(".svg")


def test_exits_are_reciprocal(locations: list[dict]) -> None:
    graph = {loc["id"]: {edge["destination"]: edge for edge in loc["exits"]} for loc in locations}
    for source, edges in graph.items():
        for destination, edge in edges.items():
            assert destination in graph, (source, destination)
            assert destination != source, source
            assert edge["travel_time_min"] >= 1
            assert edge["locked"] is False
            back = graph[destination].get(source)
            assert back is not None, (source, destination)
            assert back["travel_time_min"] == edge["travel_time_min"], (source, destination)
    assert set(graph["base_dc:loc_market_square"]) == {
        "base_dc:loc_publick_occurrences",
        "base_dc:loc_takahashi_noodles",
        "base_dc:loc_dugout_inn",
    }
    assert len(graph["base_dc:loc_publick_occurrences"]) == 1
    assert len(graph["base_dc:loc_takahashi_noodles"]) == 1
    assert len(graph["base_dc:loc_dugout_inn"]) == 1


def test_market_has_no_old_vendor_duplicates(locations: list[dict]) -> None:
    market = by_id(locations)["base_dc:loc_market_square"]
    text = market["description"].lower()
    for forbidden in ("такахаси", "шен", "водоразбор", "водная точка", "лапша"):
        assert forbidden not in text, forbidden


# ---------------------------------------------------------------------------
# NPC, расписания, персоны
# ---------------------------------------------------------------------------


def test_character_ids_and_canon_locks(characters: list[dict]) -> None:
    assert len(characters) == 6
    assert {row["id"] for row in characters} == EXPECTED_NPCS
    for row in characters:
        assert ID_RE.match(row["id"]), row["id"]
        assert row["canon_lock"] is True
        assert isinstance(row["sells"], list)
        assert row["description"].strip()
        assert row["age"] is None or isinstance(row["age"], int)

    nat = by_id(characters)["base_dc:npc_nat_wright"]
    assert nat["age"] == 12
    assert "Бобровски" in by_id(characters)["base_dc:npc_vadim_bobrov"]["aliases"]
    assert "робот" in by_id(characters)["base_dc:npc_takahashi"]["aliases"]
    assert by_id(characters)["base_dc:npc_takahashi"]["age"] is None
    assert by_id(characters)["base_dc:npc_takahashi"]["age_note"]


def test_schedules_cover_24_hours_without_holes(characters: list[dict], settings: dict) -> None:
    active = set(settings["sprint"]["locations"])
    for row in characters:
        schedule = row["schedule"]
        assert schedule, row["id"]
        intervals = []
        for entry in schedule:
            start = minutes(entry["start"])
            end = minutes(entry["end"])
            assert end > start, (row["id"], entry)
            location = entry["location"]
            assert location is None or location in active, (row["id"], location)
            intervals.append((start, end))
        intervals.sort()
        assert intervals[0][0] == 0, row["id"]
        assert intervals[-1][1] == 1440, row["id"]
        for previous, current in zip(intervals, intervals[1:]):
            assert previous[1] == current[0], (row["id"], previous, current)


def test_presence_at_acceptance_times(characters: list[dict]) -> None:
    index = by_id(characters)

    def at(npc_id: str, moment: str) -> str | None:
        value = minutes(moment)
        for entry in index[npc_id]["schedule"]:
            start = minutes(entry["start"])
            end = minutes(entry["end"])
            if start <= value < end:
                return entry["location"]
        raise AssertionError((npc_id, moment))

    assert at("base_dc:npc_nat_wright", "08:00") == "base_dc:loc_publick_occurrences"
    assert at("base_dc:npc_nat_wright", "18:00") == "base_dc:loc_publick_occurrences"
    assert at("base_dc:npc_nat_wright", "09:00") == "base_dc:loc_market_square"
    assert at("base_dc:npc_takahashi", "08:00") == "base_dc:loc_takahashi_noodles"
    assert at("base_dc:npc_vadim_bobrov", "08:00") == "base_dc:loc_dugout_inn"
    assert at("base_dc:npc_vadim_bobrov", "18:00") == "base_dc:loc_dugout_inn"
    assert at("base_dc:npc_scarlett", "18:00") == "base_dc:loc_dugout_inn"
    assert at("base_dc:npc_travis_miles", "18:00") == "base_dc:loc_dugout_inn"
    assert at("base_dc:npc_travis_miles", "22:00") is None


def test_sells_resolve(characters: list[dict], items: list[dict]) -> None:
    item_ids = {item["id"] for item in items}
    for row in characters:
        for item_id in row["sells"]:
            assert item_id in item_ids, (row["id"], item_id)
    sellers = {row["id"]: set(row["sells"]) for row in characters}
    assert sellers["base_dc:npc_takahashi"] == {"base_dc:item_food_noodles_takashi"}
    assert sellers["base_dc:npc_vadim_bobrov"] == {"base_dc:item_drink_beer_dugout"}


def test_personas_exist_and_agree(characters: list[dict]) -> None:
    for row in characters:
        persona_path = PACK / row["persona"]
        assert persona_path.is_file(), persona_path
        persona = load_yaml(persona_path)
        assert isinstance(persona, dict)
        for key in ("identity", "personality", "values", "voice", "history", "hooks", "limits", "nsfw"):
            assert key in persona, (row["id"], key)
        assert persona["identity"]["id"] == row["id"]
        assert persona["identity"]["age"] == row["age"]

    nat_persona = load_yaml(PACK / by_id(characters)["base_dc:npc_nat_wright"]["persona"])
    assert nat_persona["nsfw"] == "strictly_forbidden"
    assert any("ребёнок" in line.lower() for line in nat_persona["limits"])


# ---------------------------------------------------------------------------
# Предметы
# ---------------------------------------------------------------------------


def test_item_ids_and_required_fields(items: list[dict]) -> None:
    assert len(items) == 8
    assert {item["id"] for item in items} == EXPECTED_ITEMS
    assert len({item["id"] for item in items}) == len(items)
    for item in items:
        assert ID_RE.match(item["id"]), item["id"]
        assert re.match(r"^[a-z0-9_]+$", item["name"]), item["name"]
        assert item["display_name"].strip()
        assert item["type"] in {"consumable", "clothing", "tool", "weapon", "ammo", "junk"}
        assert item["legality"] in {"legal", "restricted", "illegal", "forbidden", "contraband"}
        assert item["weight"] >= 0
        assert item["value"] >= 0
        assert item["tradable"] in {True, False}


def test_consumable_effects_are_signed(items: list[dict]) -> None:
    index = by_id(items)
    for item in items:
        effects = item.get("on_consume")
        if item["type"] == "consumable":
            assert item["consumed_on_use"] is True
            assert effects, item["id"]
            assert set(effects) <= NEED_EFFECT_KEYS
            for need in ("hunger", "thirst", "fatigue", "radiation"):
                if need in effects:
                    assert effects[need] <= 0, (item["id"], need)
            assert "core_strength" in effects
        else:
            assert not effects, item["id"]
            assert item["consumed_on_use"] is False
        assert "special_temp" not in item
        assert "condition" not in item
        assert item["outfit_tag"] is None or isinstance(item["outfit_tag"], str)

    noodles = index["base_dc:item_food_noodles_takashi"]
    beer = index["base_dc:item_drink_beer_dugout"]
    assert noodles["value"] == 25
    assert noodles["on_consume"]["hunger"] == -30
    assert noodles["on_consume"]["core_strength"] == 5
    assert beer["value"] == 15
    assert beer["on_consume"]["thirst"] == -15
    assert beer["on_consume"]["core_strength"] == 8
    assert index["base_dc:item_clothes_piper_coat"]["outfit_tag"] == "press"
    assert index["base_dc:item_clothes_hat_newsboy"]["outfit_tag"] == "press"


def test_starting_kit_resolves(items: list[dict], rules: dict) -> None:
    item_ids = {item["id"] for item in items}
    kit = rules["inventory"]["starting_kit"]
    assert len(kit) == 6
    assert len({entry["item_id"] for entry in kit}) == len(kit)
    for entry in kit:
        assert entry["item_id"] in item_ids, entry
        assert entry["quantity"] >= 1
    equipped = {entry["item_id"] for entry in kit if entry.get("equipped")}
    assert equipped == {
        "base_dc:item_clothes_piper_coat",
        "base_dc:item_clothes_hat_newsboy",
    }


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------


def test_svg_files_parse_and_follow_contract(locations: list[dict]) -> None:
    svg_dir = PACK / "assets/svg/locations"
    for loc in locations:
        svg_path = svg_dir / loc["svg"]
        assert svg_path.is_file(), svg_path
        tree = ET.parse(svg_path)
        root = tree.getroot()
        assert root.tag.endswith("svg")
        assert root.get("viewBox") == "0 0 800 600"
        for element in root.iter():
            tag = element.tag.rsplit("}", 1)[-1]
            assert tag not in SVG_FORBIDDEN_TAGS, (svg_path, tag)
            for attr in element.attrib:
                if attr.rsplit("}", 1)[-1].lower().startswith("on"):
                    pytest.fail(f"{svg_path}: обработчик {attr}")
                if attr.rsplit("}", 1)[-1] == "href":
                    pytest.fail(f"{svg_path}: внешняя ссылка {attr}")


def test_descriptions_do_not_hardcode_npcs(locations: list[dict]) -> None:
    for loc in locations:
        for name in ("Такахаси", "Вадим", "Ефим", "Скарлетт", "Трэвис", "Нат"):
            assert name not in loc["description"], (loc["id"], name)
