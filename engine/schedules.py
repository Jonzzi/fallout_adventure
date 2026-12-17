"""Расписания NPC: разбор HH:MM, покрытие суток и присутствие.

Присутствие не хранится в состоянии. Оно вычисляется из карточки NPC на
запрошенный момент. Полуинтервал `[start, end)`; `end < start` означает
переход через полночь.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, time

from engine.registry import CharacterDef, ScheduleEntry

MINUTES_PER_DAY = 1440


def parse_hhmm(value: str) -> int:
    """Разобрать `"HH:MM"` в минуты от полуночи. `"24:00"` допустим как конец."""

    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ValueError(f"ожидалось время HH:MM, получено {value!r}")
    hours_text, minutes_text = value[:2], value[3:]
    if not (hours_text.isdigit() and minutes_text.isdigit()):
        raise ValueError(f"ожидалось время HH:MM, получено {value!r}")
    hours, minutes = int(hours_text), int(minutes_text)
    if hours == 24 and minutes == 0:
        return MINUTES_PER_DAY
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"время вне диапазона 00:00..24:00: {value!r}")
    return hours * 60 + minutes


def format_hhmm(value: int) -> str:
    """Обратное преобразование минут в `"HH:MM"`."""

    if not 0 <= value <= MINUTES_PER_DAY:
        raise ValueError(f"минуты вне диапазона 0..1440: {value!r}")
    hours, minutes = divmod(value, 60)
    return f"{hours:02d}:{minutes:02d}"


def minute_of_day(moment: datetime | time | int) -> int:
    if isinstance(moment, int):
        if not 0 <= moment < MINUTES_PER_DAY:
            raise ValueError(f"минута суток вне диапазона 0..1439: {moment!r}")
        return moment
    if isinstance(moment, datetime):
        moment = moment.time()
    if isinstance(moment, time):
        return moment.hour * 60 + moment.minute
    raise TypeError(f"ожидался datetime/time/int, получено {type(moment).__name__}")


def _span(entry: ScheduleEntry) -> tuple[int, int]:
    start = parse_hhmm(entry.start)
    end = parse_hhmm(entry.end)
    if start == MINUTES_PER_DAY:
        raise ValueError(f"start не может быть 24:00: {entry.start!r}")
    if start == end:
        raise ValueError(f"пустой интервал {entry.start}..{entry.end}")
    return start, end


def _covered_minutes(start: int, end: int) -> range | tuple[range, range]:
    if start < end:
        return range(start, end)
    return (range(start, MINUTES_PER_DAY), range(0, end))


def _ranges(minutes: Sequence[int]) -> list[str]:
    if not minutes:
        return []
    result: list[str] = []
    start = previous = minutes[0]
    for minute in minutes[1:]:
        if minute == previous + 1:
            previous = minute
            continue
        result.append(_format_range(start, previous + 1))
        start = previous = minute
    result.append(_format_range(start, previous + 1))
    return result


def _format_range(start: int, end: int) -> str:
    return f"{format_hhmm(start)}..{format_hhmm(end)}"


def validate_schedule(schedule: Sequence[ScheduleEntry]) -> list[str]:
    """Проверить покрытие суток и отсутствие пересечений."""

    issues: list[str] = []
    spans: list[tuple[int, int]] = []
    for index, entry in enumerate(schedule):
        try:
            start, end = _span(entry)
        except ValueError as exc:
            issues.append(f"запись {index}: {exc}")
            continue
        spans.append((start, end))

    occupancy = [0] * MINUTES_PER_DAY
    for start, end in spans:
        covered = _covered_minutes(start, end)
        groups = covered if isinstance(covered, tuple) else (covered,)
        for group in groups:
            for minute in group:
                occupancy[minute] += 1

    overlaps = [minute for minute, count in enumerate(occupancy) if count > 1]
    gaps = [minute for minute, count in enumerate(occupancy) if count == 0]
    if overlaps:
        issues.append("пересечение записей: " + ", ".join(_ranges(overlaps)))
    if gaps:
        issues.append("расписание не покрывает: " + ", ".join(_ranges(gaps)))
    return issues


def covers_day(schedule: Sequence[ScheduleEntry]) -> bool:
    return not validate_schedule(schedule)


def entry_at(schedule: Sequence[ScheduleEntry], moment: datetime | time | int) -> ScheduleEntry | None:
    """Найти запись, действующую в момент. Первая подходящая — результат."""

    minute = minute_of_day(moment)
    for entry in schedule:
        try:
            start, end = _span(entry)
        except ValueError:
            continue
        if start < end:
            if start <= minute < end:
                return entry
        elif minute >= start or minute < end:
            return entry
    return None


def presence_at(character: CharacterDef, moment: datetime | time | int) -> str | None:
    entry = entry_at(character.schedule, moment)
    return entry.location if entry is not None else None


def is_present_at(
    character: CharacterDef, moment: datetime | time | int, location_id: str
) -> bool:
    return presence_at(character, moment) == location_id


def present_characters(
    characters: Iterable[CharacterDef],
    moment: datetime | time | int,
    location_id: str,
) -> tuple[CharacterDef, ...]:
    return tuple(
        character
        for character in characters
        if is_present_at(character, moment, location_id)
    )


__all__ = [
    "MINUTES_PER_DAY",
    "covers_day",
    "entry_at",
    "format_hhmm",
    "is_present_at",
    "minute_of_day",
    "parse_hhmm",
    "presence_at",
    "present_characters",
    "validate_schedule",
]
