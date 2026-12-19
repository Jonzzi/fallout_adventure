"""Детерминированный grounding для LLM.

Никакого RAG: активный срез мал, поэтому в контекст попадает весь набор
локаций/NPC/предметов с каноническими ID и алиасами. Порядок фиксирован по ID,
чтобы промпты и тесты были воспроизводимы.
"""
from __future__ import annotations

from typing import Any

from engine.context import TurnContext
from engine.registry import CharacterDef, Registry
from engine.schedules import present_characters
from engine.state import GameState
from engine.config import Rules

_MAX_DESCRIPTION = 700


def _season(rules: Rules, month: int) -> str:
    return rules.time.season_for_month(month)


def _day_part(rules: Rules, hour: int) -> str:
    if hour >= rules.time.night_start_hour or hour < rules.time.day_start_hour:
        return "night"
    return "day"


def _character_row(character: CharacterDef, *, present: bool | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": character.id,
        "name": character.display_name,
        "role": character.role,
        "aliases": list(character.aliases),
        "sells": list(character.sells),
    }
    if present is not None:
        row["present"] = present
    return row


def parser_grounding(registry: Registry, ctx: TurnContext, rules: Rules) -> dict[str, Any]:
    """Полный, но компактный срез для parser-агента."""

    present_ids = {character.id for character in ctx.present_npcs}
    locations = [
        {
            "id": location.id,
            "name": location.display_name,
            "type": location.type,
            "aliases": list(location.aliases),
        }
        for location in sorted(
            registry.active_location_defs,
            key=lambda item: item.id,
        )
    ]
    npcs = [
        _character_row(character, present=character.id in present_ids)
        for character in sorted(registry.characters.values(), key=lambda item: item.id)
    ]
    items = [
        {
            "id": item.id,
            "name": item.display_name,
            "type": item.type,
            "aliases": list(item.aliases),
        }
        for item in sorted(registry.items.values(), key=lambda item: item.id)
    ]
    return {
        "time": ctx.moment.isoformat(timespec="minutes"),
        "season": _season(rules, ctx.moment.month),
        "day_part": _day_part(rules, ctx.moment.hour),
        "location": {
            "id": ctx.location.id,
            "name": ctx.location.display_name,
            "type": ctx.location.type,
        },
        "exits": [
            {
                "id": exit_def.destination,
                "name": registry.locations[exit_def.destination].display_name
                if exit_def.destination in registry.locations
                else exit_def.destination,
                "label": exit_def.label,
                "travel_time_min": exit_def.travel_time_min,
                "locked": exit_def.locked,
            }
            for exit_def in ctx.exits
        ],
        "present": [
            {"id": npc.id, "name": npc.display_name, "role": npc.role}
            for npc in sorted(ctx.present_npcs, key=lambda item: item.id)
        ],
        "inventory": [
            {
                "id": stack.item_id,
                "name": registry.items[stack.item_id].display_name
                if stack.item_id in registry.items
                else stack.item_id,
                "quantity": stack.quantity,
            }
            for stack in sorted(ctx.inventory, key=lambda item: item.item_id)
        ],
        "caps": ctx.caps,
        "locations": locations,
        "npcs": npcs,
        "items": items,
        "limits": {
            "max_intents": rules.parser.macro_max_intents,
            "max_wait_minutes": rules.time.wait.max_minutes,
        },
        "game_over": ctx.game_over,
    }


def scene_grounding(
    registry: Registry,
    state: GameState,
    rules: Rules,
    *,
    include_description: bool = True,
) -> dict[str, Any]:
    """Сцена после хода: для диалога и нарратора."""

    location = registry.locations.get(state.player.location)
    location_id = state.player.location
    present = present_characters(
        registry.characters.values(),
        state.clock.moment,
        location_id,
    )
    payload: dict[str, Any] = {
        "time": state.clock.moment.isoformat(timespec="minutes"),
        "season": _season(rules, state.clock.moment.month),
        "day_part": _day_part(rules, state.clock.moment.hour),
        "location": {
            "id": location_id,
            "name": location.display_name if location is not None else location_id,
            "type": location.type if location is not None else "unknown",
        },
        "present": [
            {"id": npc.id, "name": npc.display_name, "role": npc.role}
            for npc in sorted(present, key=lambda item: item.id)
        ],
        "inventory": [
            {
                "id": stack.item_id,
                "name": registry.items[stack.item_id].display_name
                if stack.item_id in registry.items
                else stack.item_id,
                "quantity": stack.quantity,
            }
            for stack in sorted(state.player.inventory, key=lambda item: item.item_id)
        ],
        "caps": state.player.caps,
        "world_flags": dict(sorted(state.world_flags.items())),
        "game_over": state.game_over is not None,
    }
    if include_description and location is not None:
        payload["location"]["description"] = location.description.strip()[:_MAX_DESCRIPTION]
    return payload


def dialogue_grounding(
    registry: Registry,
    state: GameState,
    rules: Rules,
    npc: CharacterDef,
    *,
    recent_events: list[dict[str, Any]] | None = None,
    dialogue_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Сцена, суженная до собеседника. Чужие товары/цены сюда не попадают."""

    payload = scene_grounding(registry, state, rules)
    payload["npc"] = {
        "id": npc.id,
        "name": npc.display_name,
        "role": npc.role,
    }
    if npc.sells:
        stock = []
        for item_id in npc.sells:
            item = registry.items.get(item_id)
            if item is None:
                continue
            stock.append(
                {
                    "id": item.id,
                    "name": item.display_name,
                    "price": item.value,
                    "type": item.type,
                }
            )
        payload["npc"]["sells"] = stock
    if recent_events:
        payload["recent_events"] = recent_events
    if dialogue_history:
        payload["dialogue_history"] = dialogue_history
    return payload


def narrator_grounding(
    registry: Registry,
    state: GameState,
    rules: Rules,
    *,
    action: str,
    diff: dict[str, Any],
    engine_narrative: str,
) -> dict[str, Any]:
    """Материал для нарратора: diff и сцена после хода, без всего реестра."""

    payload = scene_grounding(registry, state, rules)
    payload["action"] = action
    payload["diff"] = diff
    payload["engine_narrative"] = engine_narrative.strip()[:1500]
    return payload


__all__ = [
    "dialogue_grounding",
    "narrator_grounding",
    "parser_grounding",
    "scene_grounding",
]
