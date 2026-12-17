"""Текст для игрока: человекочитаемые ошибки и последствия хода.

Машинные коды ошибок остаются в `ErrorInfo`/журнале; в UI и headless они не
показываются. Форматирование diff не меняет состояние и не знает балансных
чисел — только переводит срез движка в понятные строки.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from engine.intents import Change
from engine.registry import Registry

GAME_OVER_REASONS = {
    "health_zero": "здоровье",
    "need_lethal": "нужда",
    "core_zero": "Стержень",
}

_WORLD_FLAG_LABELS = {
    "press_working": "Печатный станок",
    "home_plate_owned": "Home Plate",
    "nat_underfed": "Нат недоедает",
}

_NEED_LABELS = {
    "needs.hunger": "Голод",
    "needs.thirst": "Жажда",
    "needs.fatigue": "Усталость",
    "needs.radiation": "Радиация",
    "needs.health": "Здоровье",
}


class ErrorLike(Protocol):
    code: str
    message: str
    options: Sequence[str]


def format_error(error: ErrorLike) -> str:
    """Текст ошибки без технического кода, с подсказками одной строкой."""

    message = " ".join(str(error.message).split())
    if not message:
        message = "Команда не выполнена."
    options: list[str] = []
    for option in error.options:
        text = " ".join(str(option).split())
        if text and text not in options:
            options.append(text)
    if not options:
        return message
    return f"{message}\nПодсказка: " + "; ".join(options)


def format_diff(registry: Registry, diff: Mapping[str, Change]) -> str | None:
    """Свернуть `EngineResponse.diff` в строку «Последствия: ...»."""

    if not diff:
        return None
    parts: list[str] = []
    if "location" in diff:
        change = diff["location"]
        parts.append(
            "Место: "
            + _location_name(registry, change.before)
            + " → "
            + _location_name(registry, change.after)
        )
    if "time" in diff:
        change = diff["time"]
        parts.append("Время: " + _time_pair(change.before, change.after))
    for key, label in _NEED_LABELS.items():
        if key in diff:
            change = diff[key]
            parts.append(
                f"{label}: {_number(change.before)} → {_number(change.after)}"
            )
    if "core_strength" in diff:
        change = diff["core_strength"]
        parts.append(
            "Стержень: "
            + f"{_number(change.before)} → {_number(change.after)}"
        )
    if "caps" in diff:
        change = diff["caps"]
        parts.append(
            f"Крышки: {_number(change.before)} → {_number(change.after)}"
        )
    if "inventory" in diff:
        change = diff["inventory"]
        inventory = _inventory_part(registry, change.before, change.after)
        if inventory:
            parts.append(inventory)
    if "world_flags" in diff:
        change = diff["world_flags"]
        flags = _flags_part(change.before, change.after)
        if flags:
            parts.append(flags)
    if "game_over" in diff:
        change = diff["game_over"]
        if change.after is not None:
            reason = GAME_OVER_REASONS.get(str(change.after), str(change.after))
            parts.append(f"Финал: {reason}")
    if not parts:
        return None
    return "Последствия: " + "; ".join(parts)


def _location_name(registry: Registry, value: object) -> str:
    if value is None:
        return "—"
    location = registry.locations.get(str(value))
    return location.display_name if location is not None else str(value)


def _time_pair(before: object, after: object) -> str:
    left = _parse_moment(before)
    right = _parse_moment(after)
    if left is None or right is None:
        return f"{_text(before)} → {_text(after)}"
    if left.date() == right.date():
        return f"{left:%H:%M} → {right:%H:%M}"
    if left.year == right.year:
        return f"{left:%d.%m %H:%M} → {right:%d.%m %H:%M}"
    return f"{left:%d.%m.%Y %H:%M} → {right:%d.%m.%Y %H:%M}"


def _parse_moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _inventory_part(
    registry: Registry, before: object, after: object
) -> str | None:
    left = before if isinstance(before, Mapping) else {}
    right = after if isinstance(after, Mapping) else {}
    deltas: list[str] = []
    for item_id in sorted({str(key) for key in left} | {str(key) for key in right}):
        try:
            delta = int(right.get(item_id, 0)) - int(left.get(item_id, 0))
        except (TypeError, ValueError):
            continue
        if delta == 0:
            continue
        item = registry.items.get(item_id)
        name = item.display_name if item is not None else item_id
        sign = "+" if delta > 0 else "−"
        deltas.append(f"{sign} {name} ×{abs(delta)}")
    if not deltas:
        return None
    return "Инвентарь: " + ", ".join(deltas)


def _flags_part(before: object, after: object) -> str | None:
    left = before if isinstance(before, Mapping) else {}
    right = after if isinstance(after, Mapping) else {}
    changes: list[str] = []
    for key in sorted({str(key) for key in left} | {str(key) for key in right}):
        if left.get(key) == right.get(key):
            continue
        label = _WORLD_FLAG_LABELS.get(key, key)
        changes.append(
            f"{label}: {_flag_value(left.get(key))} → {_flag_value(right.get(key))}"
        )
    if not changes:
        return None
    return "Флаги мира: " + ", ".join(changes)


def _flag_value(value: object) -> str:
    if isinstance(value, bool):
        return "да" if value else "нет"
    return _text(value)


def _number(value: object) -> str:
    if isinstance(value, bool):
        return _text(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.1f}".rstrip("0").rstrip(".")
    return _text(value)


def _text(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    return str(value)


__all__ = ["GAME_OVER_REASONS", "ErrorLike", "format_diff", "format_error"]
