"""Состояние игры: полный снапшот и вычисляемые часы.

Единственный писатель — будущий `Engine`. Модели только описывают форму и
инварианты. Расписания, присутствие NPC и содержимое пака здесь не хранятся.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1
SEASONS = ("winter", "spring", "summer", "autumn")


class StateModel(BaseModel):
    """Мутабельная часть состояния: лишние поля и неверные присваивания — ошибка."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class GameClock(BaseModel):
    """Игровое время. Сезон и ночь вычисляются, месяц в коде не хардкодится."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    moment: datetime
    day_start_hour: int = Field(ge=0, le=23)
    night_start_hour: int = Field(ge=0, le=23)
    season_by_month: dict[str, tuple[int, ...]]

    @field_validator("moment")
    @classmethod
    def _naive_moment(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("игровое время должно быть без таймзоны")
        return value

    @field_validator("season_by_month")
    @classmethod
    def _seasons(cls, value: dict[str, tuple[int, ...]]) -> dict[str, tuple[int, ...]]:
        if set(value) != set(SEASONS):
            raise ValueError(f"season_by_month должен содержать ровно {SEASONS}")
        months = [month for season in SEASONS for month in value[season]]
        if sorted(months) != list(range(1, 13)):
            raise ValueError("season_by_month должен покрывать месяцы 1..12 без повторов")
        return value

    @model_validator(mode="after")
    def _day_night(self) -> "GameClock":
        if self.day_start_hour >= self.night_start_hour:
            raise ValueError("day_start_hour должен быть меньше night_start_hour")
        return self

    @property
    def season(self) -> str:
        for season, months in self.season_by_month.items():
            if self.moment.month in months:
                return season
        raise ValueError(f"месяц {self.moment.month} не покрыт season_by_month")

    @property
    def is_night(self) -> bool:
        hour = self.moment.hour
        return hour >= self.night_start_hour or hour < self.day_start_hour

    @property
    def minutes_of_day(self) -> int:
        return self.moment.hour * 60 + self.moment.minute

    def advance(self, minutes: int) -> "GameClock":
        if minutes < 0:
            raise ValueError("время можно двигать только вперёд")
        return self.model_copy(update={"moment": self.moment + timedelta(minutes=minutes)})

    def iso(self) -> str:
        return self.moment.isoformat(timespec="minutes")


class Needs(StateModel):
    """0 = хорошо, 100 = смерть. health инвертирована: 0 = мёртв."""

    hunger: float = Field(ge=0, le=100)
    thirst: float = Field(ge=0, le=100)
    fatigue: float = Field(ge=0, le=100)
    radiation: float = Field(ge=0, le=100)
    health: float = Field(ge=0, le=100)


class InventoryItem(StateModel):
    item_id: str = Field(min_length=1)
    quantity: int = Field(ge=1)

    @field_validator("item_id")
    @classmethod
    def _item_id(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError(f"некорректный ID предмета: {value!r}")
        return value


class PlayerState(StateModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    location: str = Field(min_length=1)
    core_strength: float = Field(ge=0, le=100)
    needs: Needs
    caps: int = Field(ge=0)
    inventory: list[InventoryItem] = Field(default_factory=list)
    equipped: dict[str, str | None] = Field(default_factory=dict)
    outfit_tag: str | None = None
    last_social_at: datetime | None = None

    @field_validator("id", "location")
    @classmethod
    def _identifier(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError(f"некорректный ID: {value!r}")
        return value

    @field_validator("equipped")
    @classmethod
    def _slots(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        for slot, item_id in value.items():
            if not slot or any(ch.isspace() for ch in slot):
                raise ValueError(f"некорректный слот экипировки: {slot!r}")
            if item_id is not None and any(ch.isspace() for ch in item_id):
                raise ValueError(f"некорректный ID экипировки: {item_id!r}")
        return value

    @model_validator(mode="after")
    def _inventory_consistency(self) -> "PlayerState":
        item_ids = [item.item_id for item in self.inventory]
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("инвентарь не должен содержать дубли item_id")
        for slot, item_id in self.equipped.items():
            if item_id is not None and item_id not in item_ids:
                raise ValueError(
                    f"в слоте {slot!r} экипирован предмет {item_id!r}, которого нет в инвентаре"
                )
        return self


class NpcDynamicState(StateModel):
    """Минимум динамики NPC. Расписание и локация живут в реестре."""

    alive: bool = True
    flags: dict[str, bool] = Field(default_factory=dict)


class GameOverState(BaseModel):
    """Терминальный факт. После него состояние не откатывается."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str = Field(min_length=1)
    at: datetime
    epilogue: str | None = None

    @field_validator("at")
    @classmethod
    def _naive_at(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("время смерти должно быть без таймзоны")
        return value


class GameState(StateModel):
    """Полный снапшот. Поля relations/factions/quests — задел, sprint 1 их не пишет."""

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)
    save_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    rng_seed: int = Field(ge=0)
    turn: int = Field(default=0, ge=0)
    clock: GameClock
    player: PlayerState
    world_flags: dict[str, bool] = Field(default_factory=dict)
    npcs: dict[str, NpcDynamicState] = Field(default_factory=dict)
    relations: dict[str, dict[str, float]] = Field(default_factory=dict)
    faction_rep: dict[str, float] = Field(default_factory=dict)
    quests: dict[str, str] = Field(default_factory=dict)
    game_over: GameOverState | None = None

    @field_validator("save_id", "session_id")
    @classmethod
    def _session_id(cls, value: str) -> str:
        if any(ch.isspace() for ch in value):
            raise ValueError(f"некорректный ID сессии/сейва: {value!r}")
        return value

    def snapshot(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_computed_fields=True)


__all__ = [
    "SCHEMA_VERSION",
    "SEASONS",
    "GameClock",
    "GameOverState",
    "GameState",
    "InventoryItem",
    "Needs",
    "NpcDynamicState",
    "PlayerState",
    "StateModel",
]
