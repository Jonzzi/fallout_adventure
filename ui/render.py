"""SVG-сцена → pygame.Surface через resvg-py: резиденты в слое сцены, гости поверх, ночь фильтром."""
from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Sequence

import pygame

from engine.registry import CharacterDef, LocationDef
from ui.theme import Color

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)


def _svg_to_png(
    *,
    width: int,
    height: int,
    svg_string: str | None = None,
    svg_path: Path | None = None,
) -> bytes:
    """Растеризовать SVG в PNG-байты без системного libcairo."""

    import resvg_py

    kwargs: dict[str, object] = {"width": int(width), "height": int(height)}
    if svg_string is not None:
        kwargs["svg_string"] = svg_string
    elif svg_path is not None:
        kwargs["svg_path"] = str(svg_path)
    else:
        raise ValueError("не передан SVG")
    png = resvg_py.svg_to_bytes(**kwargs)
    if not png:
        raise ValueError("resvg-py вернул пустой PNG")
    if not isinstance(png, (bytes, bytearray, memoryview)):
        raise TypeError(f"resvg-py вернул {type(png).__name__} вместо PNG-байтов")
    return bytes(png)


class SceneRenderer:
    """Растеризует SVG локации, встраивает резидентов и накладывает гостей.

    Резиденты (NPC с schedule в этой локации) живут в самом SVG в группе
    `scene-actors`: рендер вкладывает спрайт в якорь `npc-*` до растеризации,
    поэтому мебель из `scene-front` честно перекрывает их. Гости ставятся
    поверх готовой сцены в `guest_slots`. Ночь — фильтр поверх всего кадра.
    """

    def __init__(
        self,
        svg_dir: Path,
        *,
        character_svg_dir: Path | None = None,
        night_color: Color = (11, 26, 42),
        night_alpha: int = 90,
        background: Color = (20, 20, 18),
        border: Color = (74, 70, 58),
        text: Color = (210, 200, 170),
    ) -> None:
        self.svg_dir = Path(svg_dir)
        self.character_svg_dir = (
            Path(character_svg_dir)
            if character_svg_dir is not None
            else self.svg_dir.parent / "characters"
        )
        self.night_color = night_color
        self.night_alpha = max(0, min(255, int(night_alpha)))
        self.background = background
        self.border = border
        self.text = text
        self.last_error: str | None = None
        self._cache: dict[
            tuple[str, tuple[int, int], bool, tuple[str, ...]], pygame.Surface
        ] = {}
        self._cache_errors: dict[
            tuple[str, tuple[int, int], bool, tuple[str, ...]], str | None
        ] = {}
        self._sprite_cache: dict[
            tuple[str, int, int], tuple[pygame.Surface | None, str | None]
        ] = {}

    def render(
        self,
        location: LocationDef,
        size: tuple[int, int],
        night: bool,
        present_npcs: Sequence[CharacterDef] = (),
    ) -> pygame.Surface:
        width, height = max(1, int(size[0])), max(1, int(size[1]))
        present = tuple(sorted(present_npcs, key=lambda npc: npc.id))
        key = (
            location.svg,
            (width, height),
            bool(night),
            tuple(npc.id for npc in present),
        )
        cached = self._cache.get(key)
        if cached is not None:
            self.last_error = self._cache_errors.get(key)
            return cached
        surface = self._compose(location, (width, height), present)
        if night and self.night_alpha:
            overlay = pygame.Surface((width, height), pygame.SRCALPHA)
            overlay.fill((*self.night_color, self.night_alpha))
            surface.blit(overlay, (0, 0))
        self._cache[key] = surface
        self._cache_errors[key] = self.last_error
        return surface

    def render_sprite(
        self, filename: str, size: tuple[int, int] = (200, 400)
    ) -> pygame.Surface | None:
        """Отрисовать отдельный спрайт NPC (для диагностики и проверок)."""

        width, height = max(1, int(size[0])), max(1, int(size[1]))
        self.last_error = None
        errors: list[str] = []
        surface = self._sprite_surface(filename, width, height, errors)
        if errors:
            self.last_error = "; ".join(errors)
        return surface

    def clear(self) -> None:
        self._cache.clear()
        self._cache_errors.clear()
        self._sprite_cache.clear()

    @property
    def cached_frames(self) -> int:
        return len(self._cache)

    # ------------------------------------------------------------ композиция
    def _compose(
        self,
        location: LocationDef,
        size: tuple[int, int],
        present: tuple[CharacterDef, ...],
    ) -> pygame.Surface:
        self.last_error = None
        errors: list[str] = []
        try:
            surface = self._rasterize_with_fixtures(
                location, size, present, errors
            )
        except Exception as exc:  # битый SVG не должен ронять игру
            path = self.svg_dir / location.svg
            errors.append(f"{path}: {exc}")
            try:
                # Композиция с резидентами не удалась — показываем базовую сцену.
                surface = self._rasterize_path(path, size)
            except Exception as base_exc:
                errors.append(f"{path}: {base_exc}")
                self.last_error = "; ".join(errors)
                return self._placeholder(location, size)
        self._draw_guests(surface, location, size, present, errors)
        if errors:
            self.last_error = "; ".join(errors)
        return surface

    def _rasterize_with_fixtures(
        self,
        location: LocationDef,
        size: tuple[int, int],
        present: tuple[CharacterDef, ...],
        errors: list[str],
    ) -> pygame.Surface:
        path = self.svg_dir / location.svg
        fixtures = {fixture.group: fixture for fixture in location.npc_fixtures}
        by_id = {npc.id: npc for npc in present}
        if not fixtures:
            return self._rasterize_path(path, size)
        root = ET.parse(path).getroot()
        for group_id, fixture in fixtures.items():
            group = next(
                (element for element in root.iter() if element.get("id") == group_id),
                None,
            )
            if group is None:
                errors.append(f"{path}: в SVG нет якоря {group_id!r}")
                continue
            npc = by_id.get(fixture.character)
            if npc is None or npc.sprite is None:
                group.set("display", "none")
                continue
            sprite_path = self.character_svg_dir / npc.sprite
            try:
                sprite_root = ET.parse(sprite_path).getroot()
            except Exception as exc:
                # Сломанный спрайт резидента скрывает только его, не всю сцену.
                errors.append(f"{sprite_path}: {exc}")
                group.set("display", "none")
                continue
            group.attrib.pop("display", None)
            for child in list(sprite_root):
                group.append(child)
        xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        png = _svg_to_png(
            svg_string=xml.decode("utf-8"),
            width=size[0],
            height=size[1],
        )
        return self._surface_from_png(png, size)

    def _rasterize_path(
        self, path: Path, size: tuple[int, int]
    ) -> pygame.Surface:
        png = _svg_to_png(
            svg_path=path,
            width=size[0],
            height=size[1],
        )
        return self._surface_from_png(png, size)

    @staticmethod
    def _surface_from_png(png: bytes, size: tuple[int, int]) -> pygame.Surface:
        surface = pygame.image.load(io.BytesIO(png))
        if surface.get_size() != size:
            surface = pygame.transform.smoothscale(surface, size)
        return surface

    def _draw_guests(
        self,
        surface: pygame.Surface,
        location: LocationDef,
        size: tuple[int, int],
        present: tuple[CharacterDef, ...],
        errors: list[str],
    ) -> None:
        fixture_ids = {fixture.character for fixture in location.npc_fixtures}
        guests = [
            npc
            for npc in present
            if npc.id not in fixture_ids and npc.sprite is not None
        ]
        slots = list(location.guest_slots)
        width, height = size
        for npc, slot in zip(guests, slots):
            sprite = self._sprite_surface(
                npc.sprite or "",
                max(1, round(200 * slot.scale * width / 800)),
                max(1, round(400 * slot.scale * height / 600)),
                errors,
            )
            if sprite is None:
                continue
            feet_x = round(slot.x * width / 800)
            feet_y = round(slot.y * height / 600)
            surface.blit(
                sprite,
                (feet_x - sprite.get_width() // 2, feet_y - sprite.get_height()),
            )

    def _sprite_surface(
        self,
        filename: str,
        width: int,
        height: int,
        errors: list[str],
    ) -> pygame.Surface | None:
        key = (filename, width, height)
        cached = self._sprite_cache.get(key)
        if cached is not None:
            surface, error = cached
            if error:
                errors.append(error)
            return surface
        path = self.character_svg_dir / filename
        surface: pygame.Surface | None = None
        error_text: str | None = None
        try:
            png = _svg_to_png(
                svg_path=path,
                width=width,
                height=height,
            )
            surface = self._surface_from_png(png, (width, height))
        except Exception as exc:  # отсутствующий спрайт не роняет сцену
            error_text = f"{path}: {exc}"
            errors.append(error_text)
            self._sprite_cache[key] = (None, error_text)
            return None
        self._sprite_cache[key] = (surface, None)
        return surface

    def _placeholder(
        self,
        location: LocationDef,
        size: tuple[int, int],
    ) -> pygame.Surface:
        surface = pygame.Surface(size)
        surface.fill(self.background)
        pygame.draw.rect(surface, self.border, surface.get_rect(), width=2)
        if not pygame.font.get_init():
            pygame.font.init()
        font = pygame.font.Font(None, max(12, min(size) // 12))
        lines = [
            "СЦЕНА НЕДОСТУПНА",
            location.display_name,
            location.svg,
        ]
        y = max(8, size[1] // 3)
        for line in lines:
            rendered = font.render(line, True, self.text)
            surface.blit(rendered, rendered.get_rect(center=(size[0] // 2, y)))
            y += rendered.get_height() + 4
        return surface


__all__ = ["SceneRenderer"]
