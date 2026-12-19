"""JSON-схемы структурированного вывода.

Схема — не единственная защита: агенты повторно проверяют ID по реестру.
Ограничение enum'ами не даёт модели выдумать локацию/NPC/предмет даже при
слабом следовании инструкциям.
"""
from __future__ import annotations

from typing import Any

from engine.config import Rules
from engine.registry import Registry


def _object(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _action(
    name: str,
    properties: dict[str, Any] | None = None,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    props: dict[str, Any] = {"action": {"const": name}}
    if properties:
        props.update(properties)
    return _object(props, ("action", *required))


def parser_schema(registry: Registry, rules: Rules) -> dict[str, Any]:
    """Схема ответа parser-агента: 10 действий + envelope ошибки."""

    locations = sorted(registry.active_locations)
    npcs = sorted(registry.characters)
    items = sorted(registry.items)
    max_intents = rules.parser.macro_max_intents
    max_wait = rules.time.wait.max_minutes
    variants = [
        _action(
            "travel",
            {"destination": {"type": "string", "enum": locations}},
            ("destination",),
        ),
        _action("look"),
        _action(
            "examine",
            {"target": {"type": "string", "minLength": 1, "maxLength": 200}},
            ("target",),
        ),
        _action(
            "talk",
            {
                "target": {"type": "string", "enum": npcs},
                "topic": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            ("target",),
        ),
        _action(
            "buy",
            {
                "item": {"type": "string", "minLength": 1, "maxLength": 200},
                "vendor": {"type": "string", "enum": npcs},
                "quantity": {"type": "integer", "minimum": 1, "maximum": 99},
            },
            ("item",),
        ),
        _action(
            "consume",
            {"item": {"type": "string", "enum": items}},
            ("item",),
        ),
        _action(
            "wait",
            {"minutes": {"type": "integer", "minimum": 1, "maximum": max_wait}},
            ("minutes",),
        ),
        _action("inventory"),
        _action("status"),
        _action("help"),
    ]
    error = _object(
        {
            "code": {"type": "string", "minLength": 1, "maxLength": 40},
            "message": {"type": "string", "minLength": 1, "maxLength": 300},
            "options": {
                "type": "array",
                "items": {"type": "string", "maxLength": 80},
                "maxItems": 6,
            },
        },
        ("code", "message"),
    )
    return _object(
        {
            "intents": {
                "type": "array",
                "items": {"oneOf": variants},
                "maxItems": max_intents,
            },
            "error": error,
        },
        ("intents",),
    )


def dialogue_schema(max_chars: int) -> dict[str, Any]:
    return _object(
        {"reply": {"type": "string", "minLength": 1, "maxLength": max_chars}},
        ("reply",),
    )


def narrator_schema(max_chars: int) -> dict[str, Any]:
    return _object(
        {"text": {"type": "string", "minLength": 1, "maxLength": max_chars}},
        ("text",),
    )


__all__ = ["dialogue_schema", "narrator_schema", "parser_schema"]
