"""SVG-сцена → pygame.Surface с кэшем, ночным фильтром и заглушкой."""
from __future__ import annotations

import io
from pathlib import Path

import pygame

from engine.registry import LocationDef
from ui.theme import Color


class SceneRenderer:
    """Растеризует только SVG локации; ночь — фильтр поверх дневного кадра."""

    def __init__(
        self,
        svg_dir: Path,
        *,
        night_color: Color = (11, 26, 42),
        night_alpha: int = 90,
        background: Color = (20, 20, 18),
        border: Color = (74, 70, 58),
        text: Color = (210, 200, 170),
    ) -> None:
        self.svg_dir = Path(svg_dir)
        self.night_color = night_color
        self.night_alpha = max(0, min(255, int(night_alpha)))
        self.background = background
        self.border = border
        self.text = text
        self.last_error: str | None = None
        self._cache: dict[tuple[str, tuple[int, int], bool], pygame.Surface] = {}

    def render(
        self,
        location: LocationDef,
        size: tuple[int, int],
        night: bool,
    ) -> pygame.Surface:
        width, height = max(1, int(size[0])), max(1, int(size[1]))
        key = (location.svg, (width, height), bool(night))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        surface = self._rasterize(location, (width, height))
        if night and self.night_alpha:
            overlay = pygame.Surface((width, height), pygame.SRCALPHA)
            overlay.fill((*self.night_color, self.night_alpha))
            surface.blit(overlay, (0, 0))
        self._cache[key] = surface
        return surface

    def clear(self) -> None:
        self._cache.clear()

    @property
    def cached_frames(self) -> int:
        return len(self._cache)

    def _rasterize(self, location: LocationDef, size: tuple[int, int]) -> pygame.Surface:
        path = self.svg_dir / location.svg
        try:
            import cairosvg

            png = cairosvg.svg2png(
                url=str(path),
                output_width=size[0],
                output_height=size[1],
            )
            if png is None:
                raise ValueError("cairosvg вернул пустой PNG")
            surface = pygame.image.load(io.BytesIO(png))
            if surface.get_size() != size:
                surface = pygame.transform.smoothscale(surface, size)
            self.last_error = None
            return surface
        except Exception as exc:  # битый SVG не должен ронять игру
            self.last_error = f"{path}: {exc}"
            return self._placeholder(location, size)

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
