"""Read-only срез хода для парсера и UI.

Контекст собирает движок; парсер и интерфейс не имеют права его менять.
Присутствие NPC и выходы — вычисляемые факты, а не поля состояния.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine.registry import CharacterDef, ExitDef, LocationDef
from engine.state import InventoryItem


class TurnContext(BaseModel):
    """То, что видит парсер: только чтение, без ссылок на живое состояние."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    location: LocationDef
    exits: list[ExitDef]
    present_npcs: list[CharacterDef]
    inventory: list[InventoryItem]
    caps: int = Field(ge=0)
    moment: datetime
    turn: int = Field(default=0, ge=0)
    game_over: bool = False

    @field_validator("moment")
    @classmethod
    def _naive_moment(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("контекст хода использует время без таймзоны")
        return value


__all__ = ["TurnContext"]
