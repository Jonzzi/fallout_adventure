"""Контракт границы: намерение на входе и ответ движка на выходе.

Парсер (правила сейчас, LLM позже) возвращает только `Intent`. Движок
исполняет только их и возвращает только `EngineResponse`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from engine.state import GameOverState

IntentSource = Literal["player", "rules", "llm", "auto"]


class IntentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _IntentBase(IntentModel):
    source: IntentSource = "player"
    proposed_time_min: int | None = None


class TravelIntent(_IntentBase):
    action: Literal["travel"] = "travel"
    destination: str = Field(min_length=1)


class LookIntent(_IntentBase):
    action: Literal["look"] = "look"


class ExamineIntent(_IntentBase):
    action: Literal["examine"] = "examine"
    target: str = Field(min_length=1)


class TalkIntent(_IntentBase):
    action: Literal["talk"] = "talk"
    target: str = Field(min_length=1)
    topic: str | None = Field(default=None, min_length=1)


class BuyIntent(_IntentBase):
    action: Literal["buy"] = "buy"
    item: str = Field(min_length=1)
    vendor: str | None = Field(default=None, min_length=1)
    quantity: int = Field(default=1, ge=1)


class ConsumeIntent(_IntentBase):
    action: Literal["consume"] = "consume"
    item: str = Field(min_length=1)


class WaitIntent(_IntentBase):
    action: Literal["wait"] = "wait"
    minutes: int = Field(ge=1)


class InventoryIntent(_IntentBase):
    action: Literal["inventory"] = "inventory"


class StatusIntent(_IntentBase):
    action: Literal["status"] = "status"


class HelpIntent(_IntentBase):
    action: Literal["help"] = "help"


Intent = Annotated[
    Union[
        TravelIntent,
        LookIntent,
        ExamineIntent,
        TalkIntent,
        BuyIntent,
        ConsumeIntent,
        WaitIntent,
        InventoryIntent,
        StatusIntent,
        HelpIntent,
    ],
    Field(discriminator="action"),
]

_ADAPTER = TypeAdapter(Intent)


def parse_intent(payload: dict[str, Any]) -> Intent:
    """Валидировать JSON-намерение. Лишние поля и неизвестный action — ошибка."""

    return _ADAPTER.validate_python(payload)


class Change(IntentModel):
    before: Any = None
    after: Any = None


class GameEvent(IntentModel):
    """Запись append-only журнала. Время — игровое, не системное."""

    seq: int = Field(ge=1)
    at: datetime
    kind: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    source: str = Field(default="engine", min_length=1)

    @field_validator("at")
    @classmethod
    def _naive_at(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("время события должно быть без таймзоны")
        return value


class ErrorInfo(IntentModel):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    options: list[str] = Field(default_factory=list)


class EngineResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    action: str = Field(min_length=1)
    narrative: str
    diff: dict[str, Change] = Field(default_factory=dict)
    events: list[GameEvent] = Field(default_factory=list)
    hints: list[str] = Field(default_factory=list)
    error: ErrorInfo | None = None
    terminal: bool = False
    game_over: GameOverState | None = None

    @model_validator(mode="after")
    def _status_contract(self) -> "EngineResponse":
        if self.ok and self.error is not None:
            raise ValueError("успешный ответ не может содержать error")
        if not self.ok and self.error is None:
            raise ValueError("неуспешный ответ обязан содержать error")
        if self.terminal and self.game_over is None:
            raise ValueError("terminal=True требует заполненный game_over")
        if self.game_over is not None and not self.terminal:
            raise ValueError("game_over не может быть без terminal=True")
        return self


__all__ = [
    "BuyIntent",
    "Change",
    "ConsumeIntent",
    "EngineResponse",
    "ErrorInfo",
    "ExamineIntent",
    "GameEvent",
    "HelpIntent",
    "Intent",
    "IntentModel",
    "IntentSource",
    "InventoryIntent",
    "LookIntent",
    "StatusIntent",
    "TalkIntent",
    "TravelIntent",
    "WaitIntent",
    "parse_intent",
]
