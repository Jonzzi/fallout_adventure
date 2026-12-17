"""Расписания: разбор, покрытие, переход через полночь и присутствие."""
from __future__ import annotations

from datetime import datetime, time

import pytest

from engine.registry import CharacterDef, ScheduleEntry
from engine.schedules import (
    covers_day,
    entry_at,
    format_hhmm,
    is_present_at,
    parse_hhmm,
    presence_at,
    present_characters,
    validate_schedule,
)


def entry(start: str, end: str, location: str | None, activity: str = "тест") -> ScheduleEntry:
    return ScheduleEntry(start=start, end=end, location=location, activity=activity)


def character(schedule: tuple[ScheduleEntry, ...]) -> CharacterDef:
    return CharacterDef.model_validate(
        {
            "id": "base_dc:npc_test",
            "full_name": "Тестовый Персонаж",
            "display_name": "Тест",
            "role": "тест",
            "age": 30,
            "description": "Описание.",
            "persona": "personas/test.yaml",
            "sells": [],
            "canon_lock": True,
            "schedule": [
                {
                    "start": item.start,
                    "end": item.end,
                    "location": item.location,
                    "activity": item.activity,
                }
                for item in schedule
            ],
        }
    )


@pytest.mark.parametrize(
    ("value", "minutes"),
    [("00:00", 0), ("08:00", 480), ("23:59", 1439), ("24:00", 1440)],
)
def test_parse_hhmm(value: str, minutes: int) -> None:
    assert parse_hhmm(value) == minutes
    assert format_hhmm(minutes) == value


@pytest.mark.parametrize("value", ["8:00", "24:01", "24:10", "12:60", "12", "ab:cd", "25:00"])
def test_parse_hhmm_rejects_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        parse_hhmm(value)


def test_full_day_is_valid() -> None:
    schedule = (
        entry("00:00", "09:00", None),
        entry("09:00", "18:00", "base_dc:loc_market_square"),
        entry("18:00", "24:00", None),
    )
    assert validate_schedule(schedule) == []
    assert covers_day(schedule)


def test_schedule_gap_is_reported() -> None:
    schedule = (
        entry("00:00", "08:00", None),
        entry("09:00", "24:00", None),
    )
    issues = validate_schedule(schedule)
    assert any("не покрывает" in issue for issue in issues)
    assert not covers_day(schedule)


def test_schedule_overlap_is_reported() -> None:
    schedule = (
        entry("00:00", "13:00", None),
        entry("12:00", "24:00", None),
    )
    issues = validate_schedule(schedule)
    assert any("пересечение" in issue for issue in issues)


def test_overnight_entry_covers_midnight() -> None:
    schedule = (
        entry("22:00", "06:00", "base_dc:loc_dugout_inn"),
        entry("06:00", "22:00", None),
    )
    assert validate_schedule(schedule) == []
    npc = character(schedule)
    assert presence_at(npc, 23 * 60) == "base_dc:loc_dugout_inn"
    assert presence_at(npc, 2 * 60) == "base_dc:loc_dugout_inn"
    assert presence_at(npc, 12 * 60) is None
    assert presence_at(npc, time(22, 0)) == "base_dc:loc_dugout_inn"
    assert presence_at(npc, datetime(2285, 10, 15, 5, 59)) == "base_dc:loc_dugout_inn"


def test_entry_at_uses_half_open_interval() -> None:
    early = entry("00:00", "09:00", None, "дома")
    later = entry("09:00", "24:00", "base_dc:loc_market_square", "на рынке")
    assert entry_at((early, later), 8 * 60 + 59) is early
    assert entry_at((early, later), 9 * 60) is later
    assert entry_at((early, later), 0) is early


def test_present_characters_filters_location() -> None:
    first = character((entry("00:00", "24:00", "base_dc:loc_market_square"),))
    second = character((entry("00:00", "24:00", None),))
    second = second.model_copy(update={"id": "base_dc:npc_other", "full_name": "Другой"})
    result = present_characters((first, second), 8 * 60, "base_dc:loc_market_square")
    assert result == (first,)
    assert is_present_at(first, 8 * 60, "base_dc:loc_market_square")
    assert not is_present_at(second, 8 * 60, "base_dc:loc_market_square")
