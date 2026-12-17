"""Контракт состояния: часы, нужды, игрок, снапшот и терминальный факт."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from engine.config import ConfigBundle, load_config_bundle
from engine.state import (
    GameClock,
    GameOverState,
    GameState,
    InventoryItem,
    Needs,
    NpcDynamicState,
    PlayerState,
)

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
COAT = "base_dc:item_clothes_piper_coat"
HAT = "base_dc:item_clothes_hat_newsboy"
NOT_OWNED = "base_dc:item_10mm_pistol"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


def make_clock(bundle: ConfigBundle, moment: datetime | None = None) -> GameClock:
    time = bundle.rules.time
    return GameClock(
        moment=moment or bundle.rules.start.moment,
        day_start_hour=time.day_start_hour,
        night_start_hour=time.night_start_hour,
        season_by_month=time.season_by_month,
    )


def make_needs(bundle: ConfigBundle) -> Needs:
    return Needs(**bundle.rules.start.needs.model_dump())


def make_player(bundle: ConfigBundle, **overrides) -> PlayerState:
    data = {
        "id": bundle.settings.game.player_id,
        "name": "Пайпер Райт",
        "location": bundle.rules.start.location,
        "core_strength": bundle.rules.start.core_strength,
        "needs": make_needs(bundle),
        "caps": bundle.economy.start_caps,
        "inventory": [
            {"item_id": COAT, "quantity": 1},
            {"item_id": HAT, "quantity": 1},
        ],
        "equipped": {"outfit": COAT, "head": HAT},
        "outfit_tag": "press",
        "last_social_at": bundle.rules.start.moment,
    }
    data.update(overrides)
    return PlayerState.model_validate(data)


def make_state(bundle: ConfigBundle, **overrides) -> GameState:
    data = {
        "save_id": "save-1",
        "session_id": "session-1",
        "rng_seed": 12345,
        "clock": make_clock(bundle),
        "player": make_player(bundle),
        "world_flags": {"press_working": False},
        "npcs": {"base_dc:npc_nat_wright": {"alive": True, "flags": {}}},
    }
    data.update(overrides)
    return GameState.model_validate(data)


# ---------------------------------------------------------------------------
# GameClock
# ---------------------------------------------------------------------------


def test_clock_seasons_and_night(bundle: ConfigBundle) -> None:
    clock = make_clock(bundle, datetime(2285, 1, 10, 8, 0))
    assert clock.season == "winter"
    assert make_clock(bundle, datetime(2285, 4, 10, 8, 0)).season == "spring"
    assert make_clock(bundle, datetime(2285, 7, 10, 8, 0)).season == "summer"
    assert clock.season_by_month[clock.season]  # сезон пришёл из конфига, не из кода

    assert make_clock(bundle, datetime(2285, 10, 15, 5, 59)).is_night
    assert not make_clock(bundle, datetime(2285, 10, 15, 6, 0)).is_night
    assert not make_clock(bundle, datetime(2285, 10, 15, 19, 59)).is_night
    assert make_clock(bundle, datetime(2285, 10, 15, 20, 0)).is_night


def test_clock_advance_crosses_midnight(bundle: ConfigBundle) -> None:
    clock = make_clock(bundle, datetime(2285, 10, 15, 23, 50))
    later = clock.advance(20)
    assert later.moment == datetime(2285, 10, 16, 0, 10)
    assert clock.moment == datetime(2285, 10, 15, 23, 50)
    assert later.minutes_of_day == 10
    assert later.iso() == "2285-10-16T00:10"
    with pytest.raises(ValidationError):
        clock.moment = datetime(2285, 10, 16, 0, 0)  # type: ignore[misc]
    with pytest.raises(ValueError, match="вперёд"):
        clock.advance(-1)


def test_clock_rejects_bad_calendar(bundle: ConfigBundle) -> None:
    time = bundle.rules.time
    with pytest.raises(ValidationError, match="season_by_month"):
        GameClock(
            moment=bundle.rules.start.moment,
            day_start_hour=time.day_start_hour,
            night_start_hour=time.night_start_hour,
            season_by_month={"winter": [12, 1, 2]},
        )
    with pytest.raises(ValidationError, match="1..12"):
        GameClock(
            moment=bundle.rules.start.moment,
            day_start_hour=time.day_start_hour,
            night_start_hour=time.night_start_hour,
            season_by_month={
                "winter": (12, 1, 2),
                "spring": (3, 4, 5),
                "summer": (6, 7, 8),
                "autumn": (9, 10, 11, 11),
            },
        )
    with pytest.raises(ValidationError, match="day_start_hour"):
        GameClock(
            moment=bundle.rules.start.moment,
            day_start_hour=20,
            night_start_hour=20,
            season_by_month=time.season_by_month,
        )
    with pytest.raises(ValidationError, match="таймзоны"):
        GameClock(
            moment=datetime(2285, 10, 15, 8, 0).astimezone(),
            day_start_hour=time.day_start_hour,
            night_start_hour=time.night_start_hour,
            season_by_month=time.season_by_month,
        )


# ---------------------------------------------------------------------------
# Needs / PlayerState
# ---------------------------------------------------------------------------


def test_needs_bounds_and_assignment(bundle: ConfigBundle) -> None:
    needs = make_needs(bundle)
    assert needs.hunger == 20
    needs.hunger = 100
    with pytest.raises(ValidationError):
        needs.hunger = 100.1
    with pytest.raises(ValidationError):
        Needs(hunger=-1, thirst=0, fatigue=0, radiation=0, health=100)
    with pytest.raises(ValidationError):
        Needs(hunger=0, thirst=0, fatigue=0, radiation=101, health=100)


def test_player_inventory_must_be_unique(bundle: ConfigBundle) -> None:
    with pytest.raises(ValidationError, match="дубли"):
        make_player(
            bundle,
            inventory=[
                {"item_id": COAT, "quantity": 1},
                {"item_id": COAT, "quantity": 2},
            ],
            equipped={},
        )


def test_player_equipped_item_must_exist(bundle: ConfigBundle) -> None:
    with pytest.raises(ValidationError, match="нет в инвентаре"):
        make_player(bundle, equipped={"outfit": NOT_OWNED})


def test_player_limits_and_assignment(bundle: ConfigBundle) -> None:
    with pytest.raises(ValidationError):
        make_player(bundle, caps=-1)
    with pytest.raises(ValidationError):
        make_player(bundle, core_strength=101)

    player = make_player(bundle)
    with pytest.raises(ValidationError):
        player.caps = -1
    with pytest.raises(ValidationError):
        player.core_strength = 101


def test_player_allows_empty_equipment_value(bundle: ConfigBundle) -> None:
    player = make_player(bundle, equipped={"outfit": None, "head": HAT})
    assert player.equipped["outfit"] is None


def test_start_values_come_from_config(bundle: ConfigBundle) -> None:
    player = make_player(bundle)
    assert player.id == "base_dc:pc_piper"
    assert player.location == "base_dc:loc_publick_occurrences"
    assert player.core_strength == 100
    assert player.needs.hunger == 20
    assert player.needs.thirst == 15
    assert player.needs.fatigue == 10
    assert player.needs.radiation == 0
    assert player.needs.health == 100
    assert player.caps == 200
    assert player.last_social_at is not None


# ---------------------------------------------------------------------------
# GameState
# ---------------------------------------------------------------------------


def test_game_state_snapshot_roundtrips(bundle: ConfigBundle) -> None:
    state = make_state(bundle)
    snapshot = state.snapshot()
    assert snapshot["player"]["location"] == "base_dc:loc_publick_occurrences"
    assert "season" not in snapshot["clock"]
    restored = GameState.model_validate(snapshot)
    assert restored == state
    assert restored.snapshot() == snapshot


def test_game_state_extra_field_is_rejected(bundle: ConfigBundle) -> None:
    with pytest.raises(ValidationError, match="typo"):
        make_state(bundle, typo=True)


def test_game_state_assignment_is_validated(bundle: ConfigBundle) -> None:
    state = make_state(bundle)
    with pytest.raises(ValidationError):
        state.turn = -1
    with pytest.raises(ValidationError):
        state.player.caps = -5


def test_game_over_is_terminal_fact(bundle: ConfigBundle) -> None:
    over = GameOverState(
        reason="hunger",
        at=datetime(2285, 10, 15, 9, 0),
        epilogue="Пайпер не успела поесть.",
    )
    state = make_state(bundle, game_over=over)
    assert state.game_over is not None
    assert state.snapshot()["game_over"]["reason"] == "hunger"
    with pytest.raises(ValidationError):
        over.reason = "thirst"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="таймзоны"):
        GameOverState(reason="thirst", at=datetime(2285, 10, 15, 9, 0).astimezone())


def test_npc_dynamic_state_is_minimal(bundle: ConfigBundle) -> None:
    npc = NpcDynamicState(alive=False, flags={"met": True})
    state = make_state(bundle, npcs={"base_dc:npc_nat_wright": npc})
    assert state.npcs["base_dc:npc_nat_wright"].alive is False
    with pytest.raises(ValidationError):
        NpcDynamicState(location="base_dc:loc_market_square")
