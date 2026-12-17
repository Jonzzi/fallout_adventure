"""Контракты типизированных конфигов.

Тесты намеренно не запускают движок и не читают боевой пак: это гейт C1.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from engine.config import (
    ConfigBundle,
    ConfigError,
    Economy,
    Rules,
    Settings,
    load_config_bundle,
    load_settings,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return load_config_bundle(ROOT)


def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_bundle_loads(bundle: ConfigBundle) -> None:
    assert bundle.settings.meta.project == "Fallout Adventure"
    assert bundle.settings.game.pack == "base_dc"
    assert bundle.settings.game.player_id == "base_dc:pc_piper"
    assert bundle.settings.game.player_name == "Пайпер Райт"
    assert bundle.root == ROOT


def test_active_slice_has_single_source(bundle: ConfigBundle) -> None:
    assert bundle.settings.sprint.locations == (
        "base_dc:loc_publick_occurrences",
        "base_dc:loc_market_square",
        "base_dc:loc_takahashi_noodles",
        "base_dc:loc_dugout_inn",
    )
    assert bundle.rules.start.location in bundle.settings.sprint.locations
    assert "sprint_scope" not in _yaml(CONFIG_DIR / "settings.yaml")


def test_start_state(bundle: ConfigBundle) -> None:
    start = bundle.rules.start
    assert start.moment.isoformat() == "2285-10-15T08:00:00"
    assert start.core_strength == 100
    assert start.needs.hunger == 20
    assert start.needs.thirst == 15
    assert start.needs.fatigue == 10
    assert start.needs.radiation == 0
    assert start.needs.health == 100
    assert bundle.economy.start_caps == 200


def test_starting_kit_is_unique(bundle: ConfigBundle) -> None:
    kit = bundle.rules.inventory.starting_kit
    ids = [entry.item_id for entry in kit]
    assert len(kit) == 6
    assert len(ids) == len(set(ids))
    assert [entry.item_id for entry in kit if entry.equipped] == [
        "base_dc:item_clothes_piper_coat",
        "base_dc:item_clothes_hat_newsboy",
    ]
    assert bundle.rules.shortfall.nat_underfed.core_strength_per_day == -8


def test_stage3_features_are_enabled(bundle: ConfigBundle) -> None:
    flags = bundle.settings.features
    assert flags.llm is True
    immature = {
        "dice",
        "quests",
        "ledger",
        "factions",
        "combat",
        "saves",
        "containers",
        "encumbrance",
        "addiction",
        "special_temp",
    }
    assert immature == set(flags.model_dump()) - {"llm"}
    assert not any(getattr(flags, name) for name in immature)


def test_economy_invariant(bundle: ConfigBundle) -> None:
    economy = bundle.economy
    assert economy.net_per_issue == pytest.approx(480.0)
    assert economy.net_per_day == pytest.approx(68.5714285714)
    assert economy.mandatory_daily == pytest.approx(38.0)
    assert economy.operational_daily == pytest.approx(21.4285714286)
    assert economy.margin_per_day == pytest.approx(9.1428571428)
    assert economy.crisis_days == pytest.approx(5.2631578947)


def test_season_from_month(bundle: ConfigBundle) -> None:
    time = bundle.rules.time
    assert time.season_for_month(1) == "winter"
    assert time.season_for_month(4) == "spring"
    assert time.season_for_month(7) == "summer"
    assert time.season_for_month(10) == "autumn"


def test_unknown_field_in_settings_fails(tmp_path: Path) -> None:
    data = _yaml(CONFIG_DIR / "settings.yaml")
    data["typo"] = True
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError, match="typo"):
        load_settings(path)


def test_duplicate_locations_fail() -> None:
    data = _yaml(CONFIG_DIR / "settings.yaml")
    data["sprint"]["locations"].append(data["sprint"]["locations"][0])
    with pytest.raises(ValidationError, match="дублироваться"):
        Settings.model_validate(data)


def test_invalid_start_date_fails() -> None:
    data = _yaml(CONFIG_DIR / "rules.yaml")
    data["start"]["day"] = 32
    with pytest.raises(ValidationError):
        Rules.model_validate(data)


def test_schedule_coverage_is_not_a_config_rule() -> None:
    # Конфиг задаёт диапазоны, но не расписания NPC: это контракт пака.
    assert "schedule" not in _yaml(CONFIG_DIR / "rules.yaml")


def test_start_must_be_active(bundle: ConfigBundle) -> None:
    start = bundle.rules.start.model_copy(update={"location": "base_dc:loc_colonial_taphouse"})
    rules = bundle.rules.model_copy(update={"start": start})
    with pytest.raises(ValidationError, match="стартовая локация"):
        ConfigBundle(
            settings=bundle.settings,
            rules=rules,
            economy=bundle.economy,
            llm=bundle.llm,
            root=bundle.root,
        )


def test_start_has_onboarding_text(bundle: ConfigBundle) -> None:
    start = bundle.rules.start
    assert start.intro and "осмотреться" in start.intro
    assert start.goal and "Проживи день" in start.goal


def test_window_bounds(bundle: ConfigBundle) -> None:
    window = bundle.settings.window
    assert window.min_size == (1024, 640)
    assert window.max_size == (1920, 1200)
    assert (
        window.min_size[0] <= window.default_size[0] <= window.max_size[0]
        and window.min_size[1] <= window.default_size[1] <= window.max_size[1]
    )


def test_economy_refuses_loss_making_config() -> None:
    data = copy.deepcopy(_yaml(CONFIG_DIR / "economy.yaml"))
    data["newspaper"]["income"]["net_per_copy"] = 0
    data["newspaper"]["income"]["ad_slots"] = 0
    data["newspaper"]["income"]["ad_price"] = 0
    with pytest.raises(ValidationError, match="убыточна"):
        Economy.model_validate(data)
