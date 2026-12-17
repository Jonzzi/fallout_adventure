"""Контракт границы: интенты, события и ответ движка."""
from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from engine.intents import (
    BuyIntent,
    Change,
    ConsumeIntent,
    EngineResponse,
    ErrorInfo,
    ExamineIntent,
    GameEvent,
    HelpIntent,
    InventoryIntent,
    LookIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    WaitIntent,
    parse_intent,
)
from engine.state import GameOverState

NOW = datetime(2285, 10, 15, 8, 0)


# ---------------------------------------------------------------------------
# Интенты
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"action": "travel", "destination": "base_dc:loc_market_square"}, TravelIntent),
        ({"action": "look"}, LookIntent),
        ({"action": "examine", "target": "печатный станок"}, ExamineIntent),
        ({"action": "talk", "target": "Нат"}, TalkIntent),
        ({"action": "buy", "item": "лапша"}, BuyIntent),
        ({"action": "consume", "item": "пиво"}, ConsumeIntent),
        ({"action": "wait", "minutes": 60}, WaitIntent),
        ({"action": "inventory"}, InventoryIntent),
        ({"action": "status"}, StatusIntent),
        ({"action": "help"}, HelpIntent),
    ],
)
def test_parse_each_intent(payload: dict, expected: type) -> None:
    intent = parse_intent(payload)
    assert isinstance(intent, expected)
    assert intent.source == "player"
    assert intent.proposed_time_min is None


def test_intent_defaults_and_optional_fields() -> None:
    buy = parse_intent({"action": "buy", "item": "лапша", "quantity": 2})
    assert buy.quantity == 2
    assert buy.vendor is None
    talk = parse_intent({"action": "talk", "target": "Нат", "topic": "газета"})
    assert talk.topic == "газета"
    llm = parse_intent(
        {"action": "wait", "minutes": 30, "source": "llm", "proposed_time_min": 25}
    )
    assert llm.source == "llm"
    assert llm.proposed_time_min == 25


def test_intent_unknown_action_is_rejected() -> None:
    with pytest.raises(ValidationError, match="action"):
        parse_intent({"action": "fly", "destination": "луна"})


def test_intent_missing_required_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        parse_intent({"action": "travel"})
    with pytest.raises(ValidationError):
        parse_intent({"action": "buy", "item": ""})


def test_intent_extra_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="typo"):
        parse_intent({"action": "look", "typo": True})


def test_intent_bounds() -> None:
    for payload in (
        {"action": "wait", "minutes": 0},
        {"action": "wait", "minutes": -5},
        {"action": "buy", "item": "лапша", "quantity": 0},
    ):
        with pytest.raises(ValidationError):
            parse_intent(payload)


def test_intent_is_frozen() -> None:
    intent = parse_intent({"action": "look"})
    with pytest.raises(ValidationError):
        intent.source = "llm"  # type: ignore[misc]


def test_unknown_source_is_rejected() -> None:
    with pytest.raises(ValidationError, match="source"):
        parse_intent({"action": "look", "source": "script"})


# ---------------------------------------------------------------------------
# События и ответ
# ---------------------------------------------------------------------------


def test_game_event_requires_naive_game_time() -> None:
    event = GameEvent(seq=1, at=NOW, kind="session_started")
    assert event.payload == {}
    assert event.source == "engine"
    with pytest.raises(ValidationError, match="таймзоны"):
        GameEvent(seq=1, at=NOW.astimezone(), kind="session_started")
    with pytest.raises(ValidationError):
        GameEvent(seq=0, at=NOW, kind="session_started")


def test_change_holds_before_after() -> None:
    change = Change(before=200, after=175)
    assert change.before == 200
    assert change.after == 175
    dumped = change.model_dump()
    assert dumped == {"before": 200, "after": 175}


def test_ok_response_cannot_carry_error() -> None:
    with pytest.raises(ValidationError, match="успешный"):
        EngineResponse(
            ok=True,
            action="look",
            narrative="Пусто.",
            error=ErrorInfo(code="no_exit", message="Нет выхода."),
        )


def test_failed_response_requires_error() -> None:
    with pytest.raises(ValidationError, match="обязан"):
        EngineResponse(ok=False, action="travel", narrative="Не вышло.")


def test_terminal_requires_game_over_and_vice_versa() -> None:
    over = GameOverState(reason="hunger", at=NOW, epilogue="Конец.")
    with pytest.raises(ValidationError, match="terminal=True"):
        EngineResponse(ok=True, action="wait", narrative="...", terminal=True)
    with pytest.raises(ValidationError, match="terminal=True"):
        EngineResponse(
            ok=True, action="wait", narrative="...", game_over=over
        )
    response = EngineResponse(
        ok=True,
        action="wait",
        narrative="Пайпер потеряла сознание.",
        terminal=True,
        game_over=over,
    )
    assert response.terminal is True
    assert response.game_over is not None


def test_session_ended_response_is_valid() -> None:
    over = GameOverState(reason="thirst", at=NOW, epilogue="Тишина.")
    response = EngineResponse(
        ok=False,
        action="travel",
        narrative="Пайпер уже мертва.",
        error=ErrorInfo(code="session_ended", message="Сессия завершена."),
        terminal=True,
        game_over=over,
    )
    assert response.ok is False
    assert response.error is not None
    assert response.error.code == "session_ended"
    assert response.game_over is over


def test_response_is_frozen_and_forbids_extra() -> None:
    response = EngineResponse(ok=True, action="look", narrative="Тихо.")
    with pytest.raises(ValidationError):
        response.ok = False  # type: ignore[misc]
    with pytest.raises(ValidationError, match="typo"):
        EngineResponse(ok=True, action="look", narrative="Тихо.", typo=True)
    with pytest.raises(ValidationError):
        EngineResponse(ok=True, action="", narrative="Тихо.")


def test_error_info_options_are_grounded() -> None:
    error = ErrorInfo(
        code="npc_absent",
        message="Вадима здесь нет.",
        options=["идти в «Даг-аут»", "ждать"],
    )
    assert error.options == ["идти в «Даг-аут»", "ждать"]
    assert error.code == "npc_absent"
