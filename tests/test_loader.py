"""Загрузчик боевого пака и отказы на испорченном контенте."""
from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from engine.config import (
    ConfigBundle,
    InventoryConfig,
    StartingKitEntry,
    load_config_bundle,
)
from engine.loader import PackLoadError, PackLoader, PackValidationError
from engine.registry import normalize_alias
from engine.schedules import presence_at, present_characters

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "data/packs/base_dc"
BUNDLE = load_config_bundle(ROOT)


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle):
    return PackLoader.from_bundle(bundle).load()


def test_live_pack_loads_complete_slice(registry) -> None:
    assert registry.pack_id == "base_dc"
    assert registry.namespace == "base_dc"
    assert registry.active_locations == (
        "base_dc:loc_publick_occurrences",
        "base_dc:loc_market_square",
        "base_dc:loc_takahashi_noodles",
        "base_dc:loc_dugout_inn",
    )
    assert len(registry.locations) == 4
    assert len(registry.characters) == 6
    assert len(registry.items) == 8
    assert registry.style.line.default == 2.0
    assert registry.style.palette["ink"] == "#1a1a1a"
    assert registry.svg_dir == (PACK / "assets/svg/locations").resolve()
    assert registry.svg_dir.is_dir()


def test_aliases_resolve_in_registry(registry) -> None:
    assert registry.resolve_location("рынок").id == "base_dc:loc_market_square"
    assert registry.resolve_location("Скамья запасных").id == "base_dc:loc_dugout_inn"
    assert registry.resolve_character("Бобровски").id == "base_dc:npc_vadim_bobrov"
    assert registry.resolve_character("робот").id == "base_dc:npc_takahashi"
    assert registry.resolve_item("лапша").id == "base_dc:item_food_noodles_takashi"
    assert registry.resolve_item("пиво").id == "base_dc:item_drink_beer_dugout"
    assert normalize_alias("  Нат ") == "нат"


def test_presence_follows_schedule(registry) -> None:
    morning = datetime(2285, 10, 15, 8, 0)
    evening = datetime(2285, 10, 15, 18, 0)
    nat = registry.resolve_character("Нат")
    assert presence_at(nat, morning) == "base_dc:loc_publick_occurrences"
    assert presence_at(nat, evening) == "base_dc:loc_publick_occurrences"
    assert presence_at(nat, 12 * 60) == "base_dc:loc_market_square"
    assert present_characters(
        registry.characters.values(), morning, "base_dc:loc_publick_occurrences"
    ) == (nat,)
    at_eighteen = present_characters(
        registry.characters.values(), evening, "base_dc:loc_dugout_inn"
    )
    assert {npc.id for npc in at_eighteen} == {
        "base_dc:npc_vadim_bobrov",
        "base_dc:npc_yefim_bobrov",
        "base_dc:npc_scarlett",
        "base_dc:npc_travis_miles",
    }


def test_start_state_resolves(registry, bundle: ConfigBundle) -> None:
    assert registry.resolve_location(bundle.rules.start.location).id == bundle.rules.start.location
    for entry in bundle.rules.inventory.starting_kit:
        assert registry.resolve_item(entry.item_id).id == entry.item_id


# ---------------------------------------------------------------------------
# Испорченный пак: каждая ошибка должна остановить загрузку
# ---------------------------------------------------------------------------


def _copy_pack(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "data/packs/base_dc"
    shutil.copytree(PACK, target)
    return tmp_path / "data/packs", target


def _load(packs_root: Path, bundle: ConfigBundle, rules=None):
    return PackLoader(
        settings=bundle.settings,
        rules=rules or bundle.rules,
        packs_root=packs_root,
    ).load()


def _edit_yaml(path: Path, edit) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def test_missing_exit_destination_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    _edit_yaml(
        pack / "data/locations.yaml",
        lambda data: data[1]["exits"][0].__setitem__(
            "destination", "base_dc:loc_missing"
        ),
    )
    with pytest.raises(PackValidationError, match="неизвестная локация") as error:
        _load(packs_root, bundle)
    assert any("loc_missing" in str(issue) for issue in error.value.issues)


def test_broken_reciprocity_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)

    def remove_publick_exit(data: list[dict]) -> None:
        publick = next(row for row in data if row["id"] == "base_dc:loc_publick_occurrences")
        publick["exits"] = []

    _edit_yaml(pack / "data/locations.yaml", remove_publick_exit)
    with pytest.raises(PackValidationError, match="нет обратного выхода") as error:
        _load(packs_root, bundle)
    assert any("недостижима" in str(issue) for issue in error.value.issues)


def test_schedule_gap_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)

    def break_nat(data: list[dict]) -> None:
        nat = next(row for row in data if row["id"] == "base_dc:npc_nat_wright")
        nat["schedule"][0]["end"] = "08:00"

    _edit_yaml(pack / "data/characters.yaml", break_nat)
    with pytest.raises(PackValidationError, match="не покрывает") as error:
        _load(packs_root, bundle)
    assert any("08:00" in str(issue) for issue in error.value.issues)


def test_animated_svg_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    svg = pack / "assets/svg/locations/publick_occurrences.svg"
    svg.write_text(
        svg.read_text(encoding="utf-8").replace(
            "</svg>",
            '  <animate attributeName="opacity" values="0;1;0" dur="1s"/>\n</svg>',
        ),
        encoding="utf-8",
    )
    with pytest.raises(PackValidationError, match="animate") as error:
        _load(packs_root, bundle)
    assert any("svg" in issue.field for issue in error.value.issues)


def test_unreachable_item_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)

    def remove_beer_sales(data: list[dict]) -> None:
        vadim = next(row for row in data if row["id"] == "base_dc:npc_vadim_bobrov")
        vadim["sells"] = []

    _edit_yaml(pack / "data/characters.yaml", remove_beer_sales)
    with pytest.raises(PackValidationError, match="недоступен") as error:
        _load(packs_root, bundle)
    assert any("beer" in str(issue) for issue in error.value.issues)


def test_unknown_starting_item_is_rejected(bundle: ConfigBundle) -> None:
    kit = tuple(bundle.rules.inventory.starting_kit) + (
        StartingKitEntry(item_id="base_dc:item_missing"),
    )
    rules = bundle.rules.model_copy(
        update={"inventory": InventoryConfig(starting_kit=kit)}
    )
    with pytest.raises(PackValidationError, match="неизвестный предмет") as error:
        _load(ROOT / "data/packs", bundle, rules=rules)
    assert any("item_missing" in str(issue) for issue in error.value.issues)


def test_duplicate_yaml_key_is_rejected(tmp_path: Path, bundle: ConfigBundle) -> None:
    packs_root, pack = _copy_pack(tmp_path)
    manifest = pack / "manifest.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + '\nid: "other_pack"\n',
        encoding="utf-8",
    )
    with pytest.raises(PackLoadError, match="дублирующийся ключ"):
        _load(packs_root, bundle)


def test_missing_pack_directory_fails(tmp_path: Path, bundle: ConfigBundle) -> None:
    with pytest.raises(PackLoadError, match="каталог пака"):
        _load(tmp_path / "data/packs", bundle)


def test_validate_pack_cli() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/validate_pack.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "OK base_dc" in result.stdout
