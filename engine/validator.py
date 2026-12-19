"""Валидация контент-пака и активного среза.

Валидатор не пишет состояние и не читает файлы, кроме SVG и персон, которые
обязан проверить. Ошибки собираются списком: загрузчик не начинает игру, пока
список не пуст.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Sequence, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from engine.config import Rules, Settings
from engine.registry import (
    SCHEMA_VERSION,
    CharacterDef,
    ItemDef,
    LocationDef,
    PackManifest,
    PersonaDef,
    RecentEventDef,
    StyleDef,
    normalize_alias,
)
from engine.schedules import presence_at, validate_schedule

SVG_FORBIDDEN_TAGS = {
    "animate",
    "animatemotion",
    "animatetransform",
    "foreignobject",
    "image",
    "script",
    "style",
}
SVG_VIEWBOX = "0 0 800 600"
SPRITE_VIEWBOX = "0 0 200 400"
SPRITE_FORBIDDEN_TAGS = SVG_FORBIDDEN_TAGS | {
    "defs",
    "lineargradient",
    "radialgradient",
    "clippath",
    "mask",
    "pattern",
    "filter",
    "text",
    "tspan",
    "textpath",
    "use",
    "symbol",
    "marker",
}
SPRITE_SHAPE_TAGS = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class SourceRow:
    line: int
    data: Any


@dataclass(frozen=True)
class SourceList:
    file: str
    rows: tuple[SourceRow, ...]

    def __len__(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class ValidationIssue:
    file: str
    line: int | None
    field: str
    message: str

    def __str__(self) -> str:
        location = self.file if self.line is None else f"{self.file}:{self.line}"
        if self.field:
            return f"{location}: {self.field}: {self.message}"
        return f"{location}: {self.message}"


@dataclass(frozen=True)
class ValidatedPack:
    manifest: PackManifest
    locations: tuple[LocationDef, ...]
    characters: tuple[CharacterDef, ...]
    items: tuple[ItemDef, ...]
    style: StyleDef
    personas: tuple[PersonaDef, ...] = ()
    recent_events: tuple[RecentEventDef, ...] = ()


class _Issues:
    def __init__(self) -> None:
        self.items: list[ValidationIssue] = []

    def add(
        self,
        file: str,
        line: int | None,
        field: str,
        message: str,
    ) -> None:
        self.items.append(ValidationIssue(file=file, line=line, field=field, message=message))


def resolve_inside(base: Path, relative: str) -> Path:
    """Разрешить путь внутри каталога пака, запретив выход наружу."""

    candidate = Path(relative)
    if candidate.is_absolute():
        raise ValueError(f"абсолютный путь запрещён: {relative!r}")
    resolved_base = base.resolve()
    resolved = (resolved_base / candidate).resolve()
    if resolved != resolved_base and resolved_base not in resolved.parents:
        raise ValueError(f"путь выходит за каталог пака: {relative!r}")
    return resolved


def _field(label: str, index: int, *parts: str) -> str:
    suffix = "".join(f"[{part}]" if part.isdigit() else f".{part}" for part in parts)
    return f"{label}[{index}]{suffix}"


def _validate_rows(
    model: type[T],
    source: SourceList,
    label: str,
    issues: _Issues,
) -> tuple[T, ...]:
    result: list[T] = []
    for index, row in enumerate(source.rows):
        if not isinstance(row.data, dict):
            issues.add(
                source.file,
                row.line,
                _field(label, index),
                "ожидался YAML-объект",
            )
            continue
        try:
            result.append(model.model_validate(row.data))
        except ValidationError as exc:
            for error in exc.errors():
                location = ".".join(str(part) for part in error["loc"])
                issues.add(
                    source.file,
                    row.line,
                    _field(label, index, location) if location else _field(label, index),
                    str(error["msg"]),
                )
    return tuple(result)


def _check_manifest(
    manifest: PackManifest,
    settings: Settings,
    locations: Sequence[LocationDef],
    characters: Sequence[CharacterDef],
    items: Sequence[ItemDef],
    issues: _Issues,
) -> None:
    file = "manifest.yaml"
    if manifest.schema_version != SCHEMA_VERSION:
        issues.add(file, None, "schema_version", f"поддерживается только {SCHEMA_VERSION}")
    if manifest.id != settings.game.pack:
        issues.add(file, None, "id", f"пак {manifest.id!r} не совпадает с settings.game.pack")
    if manifest.namespace != manifest.id:
        issues.add(file, None, "namespace", "namespace должен совпадать с id пака")
    if manifest.requires.packs:
        issues.add(file, None, "requires.packs", "в sprint 1 пак не зависит от других паков")
    if manifest.provides.quests:
        issues.add(file, None, "provides.quests", "квесты выключены в sprint 1")
    if manifest.provides.factions:
        issues.add(file, None, "provides.factions", "фракции выключены в sprint 1")

    actual = {
        "locations": {location.id for location in locations},
        "characters": {character.id for character in characters},
        "items": {item.id for item in items},
    }
    declared = {
        "locations": set(manifest.provides.locations),
        "characters": set(manifest.provides.characters),
        "items": set(manifest.provides.items),
    }
    for kind in ("locations", "characters", "items"):
        provided = getattr(manifest.provides, kind)
        if len(set(provided)) != len(provided):
            issues.add(file, None, f"provides.{kind}", "список не должен содержать дубли")
    for kind, ids in actual.items():
        if ids != declared[kind]:
            issues.add(
                file,
                None,
                f"provides.{kind}",
                f"манифест и данные расходятся: только в манифесте "
                f"{sorted(declared[kind] - ids)}, только в данных {sorted(ids - declared[kind])}",
            )
        count = getattr(manifest.counts, kind)
        if count != len(ids):
            issues.add(
                file,
                None,
                f"counts.{kind}",
                f"указано {count}, фактически {len(ids)}",
            )


def _check_ids(
    definitions: Sequence[LocationDef | CharacterDef | ItemDef],
    kind: str,
    source: SourceList,
    namespace: str,
    label: str,
    issues: _Issues,
) -> dict[str, int]:
    prefix = f"{namespace}:{kind}_"
    pattern = re.compile(rf"^{re.escape(prefix)}[a-z0-9_]+$")
    lines: dict[str, int] = {}
    for index, (definition, row) in enumerate(zip(definitions, source.rows)):
        if not pattern.match(definition.id):
            issues.add(
                source.file,
                row.line,
                _field(label, index, "id"),
                f"ID должен начинаться с {prefix!r}",
            )
        if definition.id in lines:
            issues.add(
                source.file,
                row.line,
                _field(label, index, "id"),
                f"дублирующийся ID {definition.id!r}",
            )
        else:
            lines[definition.id] = row.line
    return lines


def _check_aliases(
    definitions: Sequence[LocationDef | CharacterDef | ItemDef],
    source: SourceList,
    label: str,
    all_ids: set[str],
    issues: _Issues,
) -> None:
    seen: dict[str, str] = {}
    for index, (definition, row) in enumerate(zip(definitions, source.rows)):
        primary = getattr(definition, "full_name", None) or definition.name
        names = (primary, definition.display_name, *definition.aliases)
        for name in names:
            key = normalize_alias(name)
            if not key:
                issues.add(
                    source.file,
                    row.line,
                    _field(label, index, "aliases"),
                    "пустое имя",
                )
                continue
            if key in all_ids and key != definition.id:
                issues.add(
                    source.file,
                    row.line,
                    _field(label, index, "aliases"),
                    f"имя {name!r} совпадает с каноническим ID",
                )
            owner = seen.get(key)
            if owner is not None and owner != definition.id:
                issues.add(
                    source.file,
                    row.line,
                    _field(label, index, "aliases"),
                    f"имя {name!r} уже занято {owner}",
                )
            else:
                seen[key] = definition.id


def _check_location_graph(
    locations: Sequence[LocationDef],
    source: SourceList,
    start_location: str,
    active: set[str],
    issues: _Issues,
) -> None:
    by_id = {location.id: location for location in locations}
    for index, (location, row) in enumerate(zip(locations, source.rows)):
        destinations: set[str] = set()
        for exit_index, edge in enumerate(location.exits):
            field = _field("locations", index, "exits", str(exit_index))
            if edge.destination == location.id:
                issues.add(source.file, row.line, f"{field}.destination", "self-loop запрещён")
            if edge.destination in destinations:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.destination",
                    f"дублирующийся выход в {edge.destination}",
                )
            destinations.add(edge.destination)
            if edge.locked:
                issues.add(source.file, row.line, f"{field}.locked", "locked: true не используется")
            target = by_id.get(edge.destination)
            if target is None:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.destination",
                    f"неизвестная локация {edge.destination!r}",
                )
                continue
            if edge.destination not in active:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.destination",
                    "выход ведёт за пределы активного среза",
                )
            if location.type == "interior" and target.type == "interior":
                issues.add(
                    source.file,
                    row.line,
                    field,
                    "прямой переход интерьер→интерьер запрещён",
                )
            back = next((item for item in target.exits if item.destination == location.id), None)
            if back is None:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.destination",
                    f"нет обратного выхода из {target.id}",
                )
            elif back.travel_time_min != edge.travel_time_min:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.travel_time_min",
                    f"время не совпадает с обратным выходом "
                    f"({edge.travel_time_min} ≠ {back.travel_time_min})",
                )

    if start_location not in by_id:
        return
    reached = {start_location}
    frontier = [start_location]
    while frontier:
        current = by_id[frontier.pop()]
        for edge in current.exits:
            if edge.destination in by_id and edge.destination not in reached:
                reached.add(edge.destination)
                frontier.append(edge.destination)
    for index, (location, row) in enumerate(zip(locations, source.rows)):
        if location.id in active and location.id not in reached:
            issues.add(
                source.file,
                row.line,
                _field("locations", index, "exits"),
                "локация недостижима от старта",
            )


def _check_svg(
    location: LocationDef,
    index: int,
    row_line: int,
    file: str,
    pack_dir: Path,
    manifest: PackManifest,
    issues: _Issues,
) -> None:
    try:
        svg_dir = resolve_inside(pack_dir, manifest.assets.svg_dir)
    except ValueError as exc:
        issues.add("manifest.yaml", None, "assets.svg_dir", str(exc))
        return
    path = svg_dir / location.svg
    if not path.is_file():
        issues.add(file, row_line, _field("locations", index, "svg"), f"файл не найден: {path}")
        return
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        issues.add(file, row_line, _field("locations", index, "svg"), f"XML не парсится: {exc}")
        return

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    if local(root.tag) != "svg":
        issues.add(file, row_line, _field("locations", index, "svg"), "корень не <svg>")
    if root.get("viewBox") != SVG_VIEWBOX:
        issues.add(
            file,
            row_line,
            _field("locations", index, "svg"),
            f"viewBox должен быть {SVG_VIEWBOX!r}",
        )
    forbidden: set[str] = set()
    external: set[str] = set()
    for element in root.iter():
        tag = local(element.tag)
        if tag in SVG_FORBIDDEN_TAGS:
            forbidden.add(tag)
        for attribute in element.attrib:
            name = attribute.rsplit("}", 1)[-1].lower()
            if name.startswith("on"):
                external.add(f"обработчик {name}")
            if name == "href":
                external.add("ссылка href")
    for tag in sorted(forbidden):
        issues.add(file, row_line, _field("locations", index, "svg"), f"запрещённый элемент <{tag}>")
    for detail in sorted(external):
        issues.add(file, row_line, _field("locations", index, "svg"), f"запрещено: {detail}")


def _check_character_sprites(
    manifest: PackManifest,
    characters: Sequence[CharacterDef],
    source: SourceList,
    pack_dir: Path,
    issues: _Issues,
) -> None:
    try:
        sprite_dir = resolve_inside(pack_dir, manifest.assets.character_svg_dir)
    except ValueError as exc:
        issues.add("manifest.yaml", None, "assets.character_svg_dir", str(exc))
        return
    for index, (character, row) in enumerate(zip(characters, source.rows)):
        field = _field("characters", index, "sprite")
        if character.sprite is None:
            issues.add(source.file, row.line, field, "не задан sprite персонажа")
            continue
        path = sprite_dir / character.sprite
        if not path.is_file():
            issues.add(source.file, row.line, field, f"файл не найден: {path}")
            continue
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as exc:
            issues.add(source.file, row.line, field, f"XML не парсится: {exc}")
            continue
        _check_sprite_root(root, source.file, row.line, field, issues)


def _check_sprite_root(
    root: ET.Element,
    file: str,
    row_line: int,
    field: str,
    issues: _Issues,
) -> None:
    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    if local(root.tag) != "svg":
        issues.add(file, row_line, field, "корень не <svg>")
    if root.get("viewBox") != SPRITE_VIEWBOX:
        issues.add(file, row_line, field, f"viewBox должен быть {SPRITE_VIEWBOX!r}")
    forbidden: set[str] = set()
    for element in root.iter():
        tag = local(element.tag)
        if tag in SPRITE_FORBIDDEN_TAGS:
            forbidden.add(tag)
        for attribute, value in element.attrib.items():
            name = attribute.rsplit("}", 1)[-1].lower()
            if name == "id":
                forbidden.add("id")
            elif name == "href":
                forbidden.add("href")
            elif name.startswith("on"):
                forbidden.add(f"обработчик {name}")
            if "url(" in str(value).casefold():
                forbidden.add("url(...)")
    for tag in sorted(forbidden):
        issues.add(file, row_line, field, f"запрещено: {tag}")
    if not any(local(element.tag) in SPRITE_SHAPE_TAGS for element in root.iter()):
        issues.add(file, row_line, field, "спрайт пуст: нет фигур")


def _check_location_npcs(
    locations: Sequence[LocationDef],
    source: SourceList,
    characters: Sequence[CharacterDef],
    manifest: PackManifest,
    pack_dir: Path,
    issues: _Issues,
) -> None:
    character_map = {character.id: character for character in characters}
    try:
        svg_dir = resolve_inside(pack_dir, manifest.assets.svg_dir)
    except ValueError:
        return
    for index, (location, row) in enumerate(zip(locations, source.rows)):
        base_field = _field("locations", index)
        path = svg_dir / location.svg
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            continue
        groups: dict[str, ET.Element] = {}
        for element in root.iter():
            group_id = element.get("id")
            if group_id:
                groups.setdefault(group_id, element)
        actors = next(
            (element for element in root.iter() if element.get("id") == "scene-actors"),
            None,
        )
        actor_elements = (
            {id(element) for element in actors.iter()} if actors is not None else set()
        )
        if location.npc_fixtures and actors is None:
            issues.add(
                source.file,
                row.line,
                f"{base_field}.npc_fixtures",
                "в SVG нет слоя scene-actors",
            )
        fixture_ids: set[str] = set()
        group_ids: set[str] = set()
        for f_index, fixture in enumerate(location.npc_fixtures):
            field = f"{base_field}.npc_fixtures[{f_index}]"
            if fixture.group in group_ids:
                issues.add(
                    source.file,
                    row.line,
                    field,
                    f"дублирующаяся группа {fixture.group!r}",
                )
            group_ids.add(fixture.group)
            character = character_map.get(fixture.character)
            if character is None:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.character",
                    f"неизвестный персонаж {fixture.character!r}",
                )
                continue
            if fixture.character in fixture_ids:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.character",
                    f"персонаж {fixture.character!r} уже назначен резидентом",
                )
            fixture_ids.add(fixture.character)
            if not any(entry.location == location.id for entry in character.schedule):
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.character",
                    "у персонажа нет расписания в этой локации",
                )
            group = groups.get(fixture.group)
            if group is None:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.group",
                    f"группа {fixture.group!r} не найдена в SVG",
                )
                continue
            if id(group) not in actor_elements:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.group",
                    "группа должна лежать внутри scene-actors",
                )
            if group.get("data-sprite") != character.sprite:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.group",
                    f"data-sprite должен быть {character.sprite!r}",
                )
        slot_ids: set[str] = set()
        for s_index, slot in enumerate(location.guest_slots):
            field = f"{base_field}.guest_slots[{s_index}]"
            if slot.id in slot_ids:
                issues.add(
                    source.file,
                    row.line,
                    f"{field}.id",
                    f"дублирующийся слот {slot.id!r}",
                )
            slot_ids.add(slot.id)
        max_guests = 0
        for minute in range(1440):
            count = sum(
                1
                for character in characters
                if character.id not in fixture_ids
                and presence_at(character, minute) == location.id
            )
            if count > max_guests:
                max_guests = count
        if max_guests > len(location.guest_slots):
            issues.add(
                source.file,
                row.line,
                f"{base_field}.guest_slots",
                f"слотов {len(location.guest_slots)}, а одновременно гостей до {max_guests}",
            )


def _check_recent_events(
    events: Sequence[RecentEventDef],
    source: SourceList,
    rules: Rules,
    namespace: str,
    locations: dict[str, LocationDef],
    characters: dict[str, CharacterDef],
    issues: _Issues,
) -> None:
    file = source.file
    start = rules.start.moment
    earliest = start - timedelta(days=rules.history.recent_days)
    pattern = re.compile(rf"^{re.escape(namespace)}:event_[a-z0-9_]+$")
    seen: set[str] = set()
    for index, (event, row) in enumerate(zip(events, source.rows)):
        field = _field("recent_events", index)
        if event.id in seen:
            issues.add(file, row.line, f"{field}.id", f"дублирующийся ID {event.id!r}")
        seen.add(event.id)
        if not pattern.match(event.id):
            issues.add(
                file,
                row.line,
                f"{field}.id",
                f"ID должен начинаться с {namespace}:event_",
            )
        if event.at >= start:
            issues.add(
                file,
                row.line,
                f"{field}.at",
                "событие должно быть раньше старта игры",
            )
        elif event.at < earliest:
            issues.add(
                file,
                row.line,
                f"{field}.at",
                f"событие старше {rules.history.recent_days} дней до старта",
            )
        if event.location is not None and event.location not in locations:
            issues.add(
                file,
                row.line,
                f"{field}.location",
                f"неизвестная локация {event.location!r}",
            )
        for k_index, character_id in enumerate(event.known_by):
            if character_id not in characters:
                issues.add(
                    file,
                    row.line,
                    f"{field}.known_by[{k_index}]",
                    f"неизвестный персонаж {character_id!r}",
                )
        if not event.public and not event.known_by:
            issues.add(
                file,
                row.line,
                f"{field}.known_by",
                "событие не public и никто о нём не знает",
            )


def _check_character(
    character: CharacterDef,
    index: int,
    row_line: int,
    pack_dir: Path,
    locations: dict[str, LocationDef],
    items: dict[str, ItemDef],
    active: set[str],
    issues: _Issues,
) -> None:
    file = "data/characters.yaml"
    schedule_problems = validate_schedule(character.schedule)
    for problem in schedule_problems:
        issues.add(file, row_line, _field("characters", index, "schedule"), problem)
    has_place = False
    for entry_index, entry in enumerate(character.schedule):
        if entry.location is None:
            continue
        if entry.location not in locations:
            issues.add(
                file,
                row_line,
                _field("characters", index, "schedule", str(entry_index), "location"),
                f"неизвестная локация {entry.location!r}",
            )
        elif entry.location not in active:
            issues.add(
                file,
                row_line,
                _field("characters", index, "schedule", str(entry_index), "location"),
                "локация вне активного среза",
            )
        else:
            has_place = True
    if not has_place:
        issues.add(file, row_line, _field("characters", index, "schedule"), "NPC нигде не присутствует")

    seen_items: set[str] = set()
    for item_index, item_id in enumerate(character.sells):
        if item_id in seen_items:
            issues.add(
                file,
                row_line,
                _field("characters", index, "sells", str(item_index)),
                f"дублирующийся товар {item_id!r}",
            )
        seen_items.add(item_id)
        item = items.get(item_id)
        if item is None:
            issues.add(
                file,
                row_line,
                _field("characters", index, "sells", str(item_index)),
                f"неизвестный предмет {item_id!r}",
            )
        elif not item.tradable:
            issues.add(
                file,
                row_line,
                _field("characters", index, "sells", str(item_index)),
                f"предмет {item_id!r} нельзя продавать",
            )

    if character.id == "base_dc:npc_nat_wright" and character.age != 12:
        issues.add(
            file,
            row_line,
            _field("characters", index, "age"),
            "канон-лок: Нат 12 лет",
        )


def _load_persona(
    character: CharacterDef,
    index: int,
    row_line: int,
    pack_dir: Path,
    issues: _Issues,
) -> PersonaDef | None:
    """Прочитать и проверить персону NPC; вернуть модель для реестра."""

    file = "data/characters.yaml"
    path_field = _field("characters", index, "persona")
    try:
        persona_path = resolve_inside(pack_dir, character.persona)
    except ValueError as exc:
        issues.add(file, row_line, path_field, str(exc))
        return None
    if not persona_path.is_file():
        issues.add(file, row_line, path_field, f"файл не найден: {persona_path}")
        return None
    try:
        raw = yaml.safe_load(persona_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        issues.add(file, row_line, path_field, f"персона не читается: {exc}")
        return None
    if not isinstance(raw, dict):
        issues.add(file, row_line, path_field, "ожидался YAML-объект персоны")
        return None
    try:
        persona = PersonaDef.model_validate(raw)
    except ValidationError as exc:
        for error in exc.errors():
            location = ".".join(str(part) for part in error["loc"])
            field_name = f"{path_field}.{location}" if location else path_field
            issues.add(file, row_line, field_name, error["msg"])
        return None
    if persona.identity.id != character.id:
        issues.add(
            file,
            row_line,
            path_field,
            "identity.id персоны не совпадает с карточкой",
        )
    if persona.identity.age != character.age:
        issues.add(
            file,
            row_line,
            path_field,
            "identity.age персоны не совпадает с карточкой",
        )
    age = persona.identity.age
    if age is not None and age < 18 and persona.nsfw != "strictly_forbidden":
        issues.add(
            file,
            row_line,
            f"{path_field}.nsfw",
            "для несовершеннолетнего NPC nsfw должен быть strictly_forbidden",
        )
    if character.id == "base_dc:npc_nat_wright" and persona.nsfw != "strictly_forbidden":
        issues.add(
            file,
            row_line,
            f"{path_field}.nsfw",
            "канон-лок: для Нат nsfw должен быть strictly_forbidden",
        )
    return persona


def _check_item(
    item: ItemDef,
    index: int,
    row_line: int,
    issues: _Issues,
) -> None:
    file = "data/items.yaml"
    if item.on_consume is None:
        return
    for need in ("hunger", "thirst", "fatigue", "radiation"):
        value = getattr(item.on_consume, need)
        if value is not None and value > 0:
            issues.add(
                file,
                row_line,
                _field("items", index, "on_consume", need),
                "нужда растёт 0→100, еда и питьё должны уменьшать значение",
            )


def _check_reachability(
    items: Sequence[ItemDef],
    items_source: SourceList,
    characters: Sequence[CharacterDef],
    rules: Rules,
    issues: _Issues,
) -> None:
    reachable = {entry.item_id for entry in rules.inventory.starting_kit}
    reachable.update(item_id for character in characters for item_id in character.sells)
    for index, (item, row) in enumerate(zip(items, items_source.rows)):
        if item.id not in reachable:
            issues.add(
                items_source.file,
                row.line,
                _field("items", index),
                f"предмет {item.id!r} недоступен: нет в стартовом ките "
                "и ни у кого не продаётся",
            )


def _check_start_kit(
    rules: Rules,
    items: dict[str, ItemDef],
    locations: dict[str, LocationDef],
    active: set[str],
    issues: _Issues,
) -> None:
    file = "config/rules.yaml"
    if rules.start.location not in active:
        issues.add(file, None, "start.location", "стартовая локация вне активного среза")
    if rules.start.location not in locations:
        issues.add(file, None, "start.location", f"неизвестная локация {rules.start.location!r}")
    for index, entry in enumerate(rules.inventory.starting_kit):
        item = items.get(entry.item_id)
        if item is None:
            issues.add(
                file,
                None,
                f"inventory.starting_kit[{index}].item_id",
                f"неизвестный предмет {entry.item_id!r}",
            )
            continue
        if entry.equipped and item.type != "clothing":
            issues.add(
                file,
                None,
                f"inventory.starting_kit[{index}].equipped",
                "экипировать можно только clothing",
            )


def validate_pack(
    manifest: PackManifest,
    locations_source: SourceList,
    characters_source: SourceList,
    items_source: SourceList,
    style: StyleDef,
    settings: Settings,
    rules: Rules,
    pack_dir: Path,
    recent_events_source: SourceList | None = None,
) -> tuple[ValidatedPack | None, list[ValidationIssue]]:
    """Проверить пак целиком. Пустой список ошибок — единственный успех."""

    issues = _Issues()
    locations = _validate_rows(LocationDef, locations_source, "locations", issues)
    characters = _validate_rows(CharacterDef, characters_source, "characters", issues)
    items = _validate_rows(ItemDef, items_source, "items", issues)
    if recent_events_source is not None:
        recent_events = _validate_rows(
            RecentEventDef, recent_events_source, "recent_events", issues
        )
    else:
        recent_events = ()
    if issues.items:
        return None, issues.items

    _check_manifest(manifest, settings, locations, characters, items, issues)
    if style.meta.schema_version != SCHEMA_VERSION:
        issues.add(
            "assets/style.yaml",
            None,
            "meta.schema_version",
            f"поддерживается только {SCHEMA_VERSION}",
        )

    namespace = manifest.namespace
    all_ids = {entity.id for entity in (*locations, *characters, *items)}
    location_lines = _check_ids(locations, "loc", locations_source, namespace, "locations", issues)
    _check_ids(characters, "npc", characters_source, namespace, "characters", issues)
    _check_ids(items, "item", items_source, namespace, "items", issues)
    _check_aliases(locations, locations_source, "locations", all_ids, issues)
    _check_aliases(characters, characters_source, "characters", all_ids, issues)
    _check_aliases(items, items_source, "items", all_ids, issues)

    active = set(settings.sprint.locations)
    declared_locations = {location.id for location in locations}
    if declared_locations != active:
        for index, location in enumerate(locations):
            if location.id not in active:
                issues.add(
                    locations_source.file,
                    location_lines.get(location.id),
                    f"locations[{index}]",
                    "локация вне активного среза",
                )
        for location_id in sorted(active - declared_locations):
            issues.add(
                "config/settings.yaml",
                None,
                "sprint.locations",
                f"локация {location_id!r} отсутствует в паке",
            )

    _check_location_graph(locations, locations_source, rules.start.location, active, issues)
    for index, (location, row) in enumerate(zip(locations, locations_source.rows)):
        _check_svg(
            location,
            index,
            row.line,
            locations_source.file,
            pack_dir,
            manifest,
            issues,
        )

    location_map = {location.id: location for location in locations}
    item_map = {item.id: item for item in items}
    personas: list[PersonaDef] = []
    for index, (character, row) in enumerate(zip(characters, characters_source.rows)):
        _check_character(
            character,
            index,
            row.line,
            pack_dir,
            location_map,
            item_map,
            active,
            issues,
        )
        persona = _load_persona(character, index, row.line, pack_dir, issues)
        if persona is not None:
            personas.append(persona)
    for index, (item, row) in enumerate(zip(items, items_source.rows)):
        _check_item(item, index, row.line, issues)

    _check_location_npcs(locations, locations_source, characters, manifest, pack_dir, issues)
    _check_character_sprites(manifest, characters, characters_source, pack_dir, issues)
    if recent_events_source is not None:
        _check_recent_events(
            recent_events,
            recent_events_source,
            rules,
            manifest.namespace,
            location_map,
            {character.id: character for character in characters},
            issues,
        )

    _check_reachability(items, items_source, characters, rules, issues)
    _check_start_kit(rules, item_map, location_map, active, issues)

    if issues.items:
        return None, issues.items
    validated = ValidatedPack(
        manifest=manifest,
        locations=locations,
        characters=characters,
        items=items,
        style=style,
        personas=tuple(personas),
        recent_events=tuple(recent_events),
    )
    return validated, []


__all__ = [
    "SourceList",
    "SourceRow",
    "ValidatedPack",
    "ValidationIssue",
    "resolve_inside",
    "validate_pack",
]
