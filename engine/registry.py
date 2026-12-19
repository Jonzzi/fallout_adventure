"""Неизменяемые определения контента и реестр пака.

Модуль не читает файлы и не знает про состояние игры. Загрузчик собирает
`Registry` один раз, после чего движок видит только её. Алиасы индексируются
при сборке: один нормализованный алиас не может указывать на две сущности.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1

LocationType = Literal["interior", "exterior", "room", "stall"]
District = Literal["upper_stands", "stands", "lower", "wall", "gates"]
ItemType = Literal["consumable", "clothing", "tool", "weapon", "ammo", "junk"]
Legality = Literal["legal", "restricted", "illegal", "forbidden", "contraband"]
Rarity = Literal["common", "uncommon", "rare", "legendary", "unique"]
EffectKey = Literal["hunger", "thirst", "fatigue", "radiation", "health", "core_strength"]

ID_RE = re.compile(r"^[a-z0-9_]+:(?:loc|npc|item|pc)_[a-z0-9_]+$")
NAME_RE = re.compile(r"^[a-z0-9_]+$")
SVG_RE = re.compile(r"^[a-z0-9_]+\.svg$")
HHMM_RE = re.compile(r"^(?:[01][0-9]|2[0-4]):[0-5][0-9]$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

ScheduleLocation = str | None
NsfwPolicy = Literal["strictly_forbidden", "deferred_to_llm_stage", "not_applicable"]


class RegistryModel(BaseModel):
    """База контентных моделей: лишнее поле — ошибка пака."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )


def normalize_alias(value: str) -> str:
    """Нормализация для поиска: регистр и повторные пробелы не важны."""

    return " ".join(value.casefold().split())


def _check_aliases(value: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(alias.strip() for alias in value)
    if any(not alias for alias in cleaned):
        raise ValueError("алиас не может быть пустым")
    normalized = [normalize_alias(alias) for alias in cleaned]
    if len(set(normalized)) != len(normalized):
        raise ValueError("алиасы не должны дублироваться")
    return cleaned


def _check_nonempty_strings(value: tuple[str, ...]) -> tuple[str, ...]:
    if any(not item for item in value):
        raise ValueError("элемент списка не может быть пустым")
    return value


class ExitDef(RegistryModel):
    destination: str = Field(min_length=1)
    travel_time_min: int = Field(ge=1)
    label: str = Field(min_length=1)
    locked: bool = False


class NpcFixtureDef(RegistryModel):
    """Резидент локации: его группа-якорь живёт в SVG локации."""

    character: str = Field(min_length=1)
    group: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")


class GuestSlotDef(RegistryModel):
    """Точка на полу, куда рендер ставит гостя поверх сцены."""

    id: str = Field(min_length=1, pattern=r"^[a-z0-9_]+$")
    x: int = Field(ge=0, le=800)
    y: int = Field(ge=0, le=600)
    scale: float = Field(gt=0, le=5)


class RecentEventDef(RegistryModel):
    """Событие мира незадолго до старта; источник памяти NPC."""

    id: str = Field(min_length=1)
    at: datetime
    location: str | None = None
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    tags: tuple[str, ...] = ()
    public: bool = False
    known_by: tuple[str, ...] = ()

    _tags = field_validator("tags", "known_by")(_check_nonempty_strings)

    @field_validator("at")
    @classmethod
    def _naive_at(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("время события должно быть без таймзоны")
        return value


class LocationDef(RegistryModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1, pattern=NAME_RE)
    display_name: str = Field(min_length=1)
    type: LocationType
    district: District
    description: str = Field(min_length=1)
    ambient: str = Field(min_length=1)
    svg: str = Field(pattern=SVG_RE)
    exits: tuple[ExitDef, ...] = ()
    aliases: tuple[str, ...] = ()
    npc_fixtures: tuple[NpcFixtureDef, ...] = ()
    guest_slots: tuple[GuestSlotDef, ...] = ()

    _aliases = field_validator("aliases")(_check_aliases)


class ScheduleEntry(RegistryModel):
    start: str = Field(pattern=HHMM_RE)
    end: str = Field(pattern=HHMM_RE)
    location: ScheduleLocation = None
    activity: str = Field(min_length=1)


class CharacterDef(RegistryModel):
    id: str = Field(min_length=1)
    full_name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    age: int | None = Field(default=None, ge=0, le=200)
    age_note: str | None = None
    description: str = Field(min_length=1)
    persona: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()
    sells: tuple[str, ...] = ()
    sprite: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.svg$")
    canon_lock: bool = True
    schedule: tuple[ScheduleEntry, ...] = Field(min_length=1)

    _aliases = field_validator("aliases")(_check_aliases)

    @model_validator(mode="after")
    def _age_note(self) -> "CharacterDef":
        if self.age is None and not self.age_note:
            raise ValueError("для NPC без возраста нужен age_note")
        if self.age is not None and self.age_note is not None:
            raise ValueError("age_note допустим только при age: null")
        return self


class PersonaIdentity(RegistryModel):
    id: str = Field(min_length=1)
    full_name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    age: int | None = Field(default=None, ge=0, le=200)
    age_note: str | None = None
    role: str = Field(min_length=1)


class PersonaPersonality(RegistryModel):
    traits: tuple[str, ...] = Field(min_length=1)
    temperament: str = Field(min_length=1)

    _traits = field_validator("traits")(_check_nonempty_strings)


class PersonaVoice(RegistryModel):
    style: str = Field(min_length=1)
    phrases: tuple[str, ...] = ()

    _phrases = field_validator("phrases")(_check_nonempty_strings)


class PersonaDef(RegistryModel):
    """Богатая персона NPC для диалогового агента."""

    identity: PersonaIdentity
    personality: PersonaPersonality
    values: tuple[str, ...] = Field(min_length=1)
    voice: PersonaVoice
    history: str = Field(min_length=1)
    hooks: tuple[str, ...] = ()
    limits: tuple[str, ...] = ()
    nsfw: NsfwPolicy

    _values = field_validator("values")(_check_nonempty_strings)
    _hooks = field_validator("hooks")(_check_nonempty_strings)
    _limits = field_validator("limits")(_check_nonempty_strings)

    @property
    def id(self) -> str:
        return self.identity.id

    @property
    def full_name(self) -> str:
        return self.identity.full_name

    @property
    def display_name(self) -> str:
        return self.identity.display_name

    @property
    def age(self) -> int | None:
        return self.identity.age

    @property
    def role(self) -> str:
        return self.identity.role


class ItemEffect(RegistryModel):
    hunger: float | None = Field(default=None, ge=-100, le=100)
    thirst: float | None = Field(default=None, ge=-100, le=100)
    fatigue: float | None = Field(default=None, ge=-100, le=100)
    radiation: float | None = Field(default=None, ge=-100, le=100)
    health: float | None = Field(default=None, ge=-100, le=100)
    core_strength: float | None = Field(default=None, ge=-100, le=100)

    @model_validator(mode="after")
    def _not_empty(self) -> "ItemEffect":
        if not self.model_fields_set:
            raise ValueError("on_consume не может быть пустым")
        return self


class ItemDef(RegistryModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1, pattern=NAME_RE)
    display_name: str = Field(min_length=1)
    type: ItemType
    subtype: str = Field(min_length=1)
    description: str = Field(min_length=1)
    consume_text: str | None = None
    weight: float = Field(ge=0)
    value: int = Field(ge=0)
    legality: Legality
    rarity: Rarity
    stackable: bool = False
    consumed_on_use: bool = False
    tradable: bool = True
    outfit_tag: str | None = None
    on_consume: ItemEffect | None = None
    aliases: tuple[str, ...] = ()

    _aliases = field_validator("aliases")(_check_aliases)

    @model_validator(mode="after")
    def _consume_contract(self) -> "ItemDef":
        if self.type == "consumable":
            if not self.consumed_on_use:
                raise ValueError("consumable обязан иметь consumed_on_use: true")
            if self.on_consume is None:
                raise ValueError("consumable обязан иметь on_consume")
        else:
            if self.consumed_on_use:
                raise ValueError("consumed_on_use допустим только для consumable")
            if self.on_consume is not None:
                raise ValueError("on_consume допустим только для consumable")
        if self.consume_text is not None and self.type != "consumable":
            raise ValueError("consume_text допустим только для consumable")
        if self.outfit_tag is not None and self.type != "clothing":
            raise ValueError("outfit_tag допустим только для clothing")
        return self


class PackRequires(RegistryModel):
    core: str = Field(min_length=1)
    packs: tuple[str, ...] = ()


class PackDataPaths(RegistryModel):
    locations: str = Field(min_length=1)
    characters: str = Field(min_length=1)
    items: str = Field(min_length=1)
    recent_events: str | None = None


class PackAssets(RegistryModel):
    svg_dir: str = Field(min_length=1)
    character_svg_dir: str = Field(default="assets/svg/characters", min_length=1)
    style: str = Field(min_length=1)


class PackProvides(RegistryModel):
    locations: tuple[str, ...] = ()
    characters: tuple[str, ...] = ()
    items: tuple[str, ...] = ()
    quests: tuple[str, ...] = ()
    factions: tuple[str, ...] = ()


class PackCounts(RegistryModel):
    locations: int = Field(ge=0)
    characters: int = Field(ge=0)
    items: int = Field(ge=0)


class PackManifest(RegistryModel):
    id: str = Field(min_length=1, pattern=NAME_RE)
    version: str = Field(pattern=SEMVER_RE)
    schema_version: int = Field(ge=1)
    namespace: str = Field(min_length=1, pattern=NAME_RE)
    title: str = Field(min_length=1)
    canon: Literal["canon", "original", "au"]
    description: str = Field(min_length=1)
    requires: PackRequires
    data: PackDataPaths
    assets: PackAssets
    provides: PackProvides
    migrations: tuple[Any, ...] = ()
    counts: PackCounts


class StyleMeta(RegistryModel):
    schema_version: int = Field(ge=1)
    district: District
    style: str = Field(min_length=1)


class FontDef(RegistryModel):
    ui: str = Field(min_length=1)
    display: str = Field(min_length=1)
    min_size: int = Field(ge=1)
    max_size: int = Field(ge=1)

    @model_validator(mode="after")
    def _sizes(self) -> "FontDef":
        if self.min_size > self.max_size:
            raise ValueError("font.min_size не может быть больше max_size")
        return self


class LineDef(RegistryModel):
    widths: tuple[float, ...] = Field(min_length=1)
    default: float = Field(gt=0)
    ink: str = Field(pattern=HEX_COLOR_RE)

    @model_validator(mode="after")
    def _widths(self) -> "LineDef":
        if any(width <= 0 for width in self.widths):
            raise ValueError("line.widths должны быть положительными")
        if self.default not in self.widths:
            raise ValueError("line.default должен входить в line.widths")
        return self


class StyleDef(RegistryModel):
    meta: StyleMeta
    palette: dict[str, str]
    font: FontDef
    line: LineDef

    @field_validator("palette")
    @classmethod
    def _palette(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("палитра не может быть пустой")
        for key, color in value.items():
            if not key or not HEX_COLOR_RE.match(color):
                raise ValueError(f"некорректный цвет палитры {key!r}: {color!r}")
        return value


class RegistryError(ValueError):
    """Реестр нельзя собрать: конфликт определений."""


def _build_alias_index(
    definitions: tuple[LocationDef, ...] | tuple[CharacterDef, ...] | tuple[ItemDef, ...],
) -> Mapping[str, str]:
    index: dict[str, str] = {}
    for definition in definitions:
        primary = getattr(definition, "full_name", None) or definition.name
        names = (primary, definition.display_name, *definition.aliases)
        for name in names:
            key = normalize_alias(name)
            if not key:
                raise RegistryError(f"{definition.id}: пустое имя для индекса")
            existing = index.get(key)
            if existing is not None and existing != definition.id:
                raise RegistryError(
                    f"алиас {name!r} указывает и на {existing}, и на {definition.id}"
                )
            index[key] = definition.id
    return MappingProxyType(index)


@dataclass(frozen=True)
class Registry:
    """Замороженный контент активного среза."""

    pack_id: str
    namespace: str
    locations: Mapping[str, LocationDef]
    characters: Mapping[str, CharacterDef]
    items: Mapping[str, ItemDef]
    location_aliases: Mapping[str, str]
    character_aliases: Mapping[str, str]
    item_aliases: Mapping[str, str]
    active_locations: tuple[str, ...]
    style: StyleDef
    personas: Mapping[str, PersonaDef] = field(
        default_factory=lambda: MappingProxyType({})
    )
    svg_dir: Path = Path()
    character_svg_dir: Path = Path()
    recent_events: tuple[RecentEventDef, ...] = ()

    def find_location(self, reference: str) -> LocationDef | None:
        location_id = reference if reference in self.locations else self.location_aliases.get(
            normalize_alias(reference)
        )
        return self.locations.get(location_id) if location_id is not None else None

    def resolve_location(self, reference: str) -> LocationDef:
        location = self.find_location(reference)
        if location is None:
            raise KeyError(f"неизвестная локация: {reference!r}")
        return location

    def find_character(self, reference: str) -> CharacterDef | None:
        character_id = reference if reference in self.characters else self.character_aliases.get(
            normalize_alias(reference)
        )
        return self.characters.get(character_id) if character_id is not None else None

    def resolve_character(self, reference: str) -> CharacterDef:
        character = self.find_character(reference)
        if character is None:
            raise KeyError(f"неизвестный персонаж: {reference!r}")
        return character

    def find_item(self, reference: str) -> ItemDef | None:
        item_id = reference if reference in self.items else self.item_aliases.get(
            normalize_alias(reference)
        )
        return self.items.get(item_id) if item_id is not None else None

    def resolve_item(self, reference: str) -> ItemDef:
        item = self.find_item(reference)
        if item is None:
            raise KeyError(f"неизвестный предмет: {reference!r}")
        return item

    @property
    def active_location_defs(self) -> tuple[LocationDef, ...]:
        return tuple(self.locations[location_id] for location_id in self.active_locations)


def build_registry(
    manifest: PackManifest,
    locations: tuple[LocationDef, ...],
    characters: tuple[CharacterDef, ...],
    items: tuple[ItemDef, ...],
    style: StyleDef,
    active_locations: tuple[str, ...],
    svg_dir: Path | None = None,
    *,
    character_svg_dir: Path | None = None,
    personas: tuple[PersonaDef, ...] = (),
    recent_events: tuple[RecentEventDef, ...] = (),
) -> Registry:
    """Собрать реестр из уже провалидированных определений."""

    location_map = {location.id: location for location in locations}
    character_map = {character.id: character for character in characters}
    item_map = {item.id: item for item in items}
    persona_map = {persona.id: persona for persona in personas}
    if len(location_map) != len(locations):
        raise RegistryError("дубли ID локаций")
    if len(character_map) != len(characters):
        raise RegistryError("дубли ID персонажей")
    if len(item_map) != len(items):
        raise RegistryError("дубли ID предметов")
    if len(persona_map) != len(personas):
        raise RegistryError("дубли ID персон")
    unknown_personas = sorted(set(persona_map) - set(character_map))
    if unknown_personas:
        raise RegistryError(f"персоны без карточки NPC: {unknown_personas}")
    missing = [location_id for location_id in active_locations if location_id not in location_map]
    if missing:
        raise RegistryError(f"активные локации отсутствуют в паке: {missing}")

    return Registry(
        pack_id=manifest.id,
        namespace=manifest.namespace,
        locations=MappingProxyType(location_map),
        characters=MappingProxyType(character_map),
        items=MappingProxyType(item_map),
        location_aliases=_build_alias_index(locations),
        character_aliases=_build_alias_index(characters),
        item_aliases=_build_alias_index(items),
        active_locations=tuple(active_locations),
        style=style,
        personas=MappingProxyType(persona_map),
        svg_dir=svg_dir if svg_dir is not None else Path(),
        character_svg_dir=character_svg_dir if character_svg_dir is not None else Path(),
        recent_events=recent_events,
    )


__all__ = [
    "CharacterDef",
    "District",
    "EffectKey",
    "ExitDef",
    "GuestSlotDef",
    "ItemDef",
    "ItemEffect",
    "ItemType",
    "Legality",
    "LineDef",
    "LocationDef",
    "LocationType",
    "NpcFixtureDef",
    "PackAssets",
    "PackCounts",
    "PackDataPaths",
    "PackManifest",
    "PackProvides",
    "NsfwPolicy",
    "PackRequires",
    "PersonaDef",
    "PersonaIdentity",
    "PersonaPersonality",
    "PersonaVoice",
    "Rarity",
    "RecentEventDef",
    "Registry",
    "RegistryError",
    "RegistryModel",
    "ScheduleEntry",
    "StyleDef",
    "StyleMeta",
    "build_registry",
    "normalize_alias",
]
