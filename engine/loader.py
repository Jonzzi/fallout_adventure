"""Загрузка контент-пака: YAML → валидация → замороженный реестр.

Загрузчик читает только пути из манифеста. Он не сканирует каталоги «на удачу»
и не пропускает ошибку YAML. Любая проблема — `PackLoadError`, игра не стартует.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from engine.config import ConfigBundle, Rules, Settings
from engine.registry import (
    PackManifest,
    Registry,
    StyleDef,
    build_registry,
)
from engine.validator import (
    SourceList,
    SourceRow,
    ValidationIssue,
    resolve_inside,
    validate_pack,
)


class PackLoadError(RuntimeError):
    """Пак не загружен: ошибка файла, схемы или валидации."""

    def __init__(self, path: Path | str, detail: str) -> None:
        self.path = Path(path)
        self.detail = detail
        super().__init__(f"{path}: {detail}")


class PackValidationError(PackLoadError):
    """Содержимое пака не прошло смысловую валидацию."""

    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        first = issues[0].file if issues else "manifest.yaml"
        detail = "пак не прошёл валидацию:\n" + "\n".join(f"- {issue}" for issue in issues)
        super().__init__(first, detail)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader, который не прощает дубли ключей в одном mapping."""


def _construct_mapping(
    loader: _UniqueKeyLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"найден дублирующийся ключ {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PackLoadError(path, f"не удалось прочитать: {exc}") from exc


def _load_yaml(path: Path) -> Any:
    try:
        return yaml.load(_read_text(path), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise PackLoadError(path, f"невалидный YAML: {exc}") from exc


def _load_mapping(path: Path) -> dict[str, Any]:
    data = _load_yaml(path)
    if not isinstance(data, dict):
        raise PackLoadError(path, "ожидался YAML-объект")
    return data


def _load_source_list(path: Path, file_label: str) -> SourceList:
    text = _read_text(path)
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        raise PackLoadError(path, f"невалидный YAML: {exc}") from exc
    if not isinstance(data, list):
        raise PackLoadError(path, "ожидался YAML-список")
    if not isinstance(node, yaml.SequenceNode):
        raise PackLoadError(path, "ожидался список верхнего уровня")
    if len(node.value) != len(data):
        raise PackLoadError(path, "не удалось сопоставить строки YAML")
    rows = tuple(
        SourceRow(line=child.start_mark.line + 1, data=value)
        for child, value in zip(node.value, data)
    )
    return SourceList(file=file_label, rows=rows)


def _model_error(path: Path, exc: ValidationError) -> PackLoadError:
    details = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"])
        details.append(f"{location}: {error['msg']}" if location else str(error["msg"]))
    return PackLoadError(path, "ошибка схемы:\n" + "\n".join(details))


class PackLoader:
    def __init__(self, settings: Settings, rules: Rules, packs_root: Path) -> None:
        self.settings = settings
        self.rules = rules
        self.packs_root = packs_root.resolve()
        self.pack_dir = (self.packs_root / settings.game.pack).resolve()

    @classmethod
    def from_bundle(cls, bundle: ConfigBundle) -> "PackLoader":
        return cls(
            settings=bundle.settings,
            rules=bundle.rules,
            packs_root=bundle.root / bundle.settings.paths.packs_dir,
        )

    def _inside(self, relative: str) -> Path:
        try:
            return resolve_inside(self.pack_dir, relative)
        except ValueError as exc:
            raise PackLoadError(self.pack_dir, str(exc)) from exc

    def _load_manifest(self) -> PackManifest:
        if not self.pack_dir.is_dir():
            raise PackLoadError(self.pack_dir, "каталог пака не найден")
        path = self.pack_dir / "manifest.yaml"
        data = _load_mapping(path)
        try:
            manifest = PackManifest.model_validate(data)
        except ValidationError as exc:
            raise _model_error(path, exc) from exc
        return manifest

    def _load_style(self, manifest: PackManifest) -> StyleDef:
        path = self._inside(manifest.assets.style)
        data = _load_mapping(path)
        try:
            return StyleDef.model_validate(data)
        except ValidationError as exc:
            raise _model_error(path, exc) from exc

    def load(self) -> Registry:
        manifest = self._load_manifest()
        style = self._load_style(manifest)
        locations = _load_source_list(
            self._inside(manifest.data.locations),
            manifest.data.locations,
        )
        characters = _load_source_list(
            self._inside(manifest.data.characters),
            manifest.data.characters,
        )
        items = _load_source_list(
            self._inside(manifest.data.items),
            manifest.data.items,
        )
        recent_events = None
        if manifest.data.recent_events is not None:
            recent_events = _load_source_list(
                self._inside(manifest.data.recent_events),
                manifest.data.recent_events,
            )
        validated, issues = validate_pack(
            manifest=manifest,
            locations_source=locations,
            characters_source=characters,
            items_source=items,
            style=style,
            settings=self.settings,
            rules=self.rules,
            pack_dir=self.pack_dir,
            recent_events_source=recent_events,
        )
        if issues:
            raise PackValidationError(issues)
        assert validated is not None
        return build_registry(
            manifest=validated.manifest,
            locations=validated.locations,
            characters=validated.characters,
            items=validated.items,
            style=validated.style,
            active_locations=self.settings.sprint.locations,
            svg_dir=self._inside(manifest.assets.svg_dir),
            character_svg_dir=self._inside(manifest.assets.character_svg_dir),
            personas=validated.personas,
            recent_events=validated.recent_events,
        )


def load_pack(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


__all__ = [
    "PackLoadError",
    "PackLoader",
    "PackValidationError",
    "load_pack",
]
