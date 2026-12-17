"""Тема интерфейса: палитра из пака и шрифты с кириллицей."""
from __future__ import annotations

from dataclasses import dataclass

import pygame

from engine.registry import StyleDef

Color = tuple[int, int, int]


def _rgb(value: str, fallback: Color) -> Color:
    try:
        color = pygame.Color(value)
    except ValueError:
        return fallback
    return (color.r, color.g, color.b)


def _mix(left: Color, right: Color, amount: float) -> Color:
    amount = max(0.0, min(1.0, amount))
    return tuple(
        round(left[index] + (right[index] - left[index]) * amount) for index in range(3)
    )


@dataclass(frozen=True)
class Theme:
    background: Color
    panel: Color
    panel_alt: Color
    input_background: Color
    border: Color
    text: Color
    muted: Color
    accent: Color
    error: Color
    night: Color
    shadow: Color

    @classmethod
    def from_style(cls, style: StyleDef) -> "Theme":
        palette = style.palette
        ink = _rgb(palette.get("ink", "#1a1a1a"), (26, 26, 26))
        paper = _rgb(palette.get("paper", "#f0e8c8"), (240, 232, 200))
        steel = _rgb(palette.get("steel", "#9a9a92"), (154, 154, 146))
        rust = _rgb(palette.get("rust", "#8a4a2b"), (138, 74, 43))
        lamp = _rgb(palette.get("lamp", "#e8c84a"), (232, 200, 74))
        red = _rgb(palette.get("accent_red", "#a83232"), (168, 50, 50))
        night = _rgb(palette.get("night", "#0b1a2a"), (11, 26, 42))
        border = _mix(ink, paper, 0.25)
        return cls(
            background=_mix(ink, night, 0.35),
            panel=_mix(ink, paper, 0.06),
            panel_alt=_mix(ink, paper, 0.11),
            input_background=_mix(ink, night, 0.55),
            border=border,
            text=paper,
            muted=steel,
            accent=lamp,
            error=_mix(red, paper, 0.25),
            night=night,
            shadow=rust,
        )


class FontBook:
    """Разумные размеры для 1024×640…1920×1200 и масштаб без ломки вёрстки."""

    _FAMILIES = ("dejavusans", "liberationsans", "notosans", "arial")

    def __init__(self, style: StyleDef, scale: float = 1.0) -> None:
        if not pygame.font.get_init():
            pygame.font.init()
        self.scale = max(0.85, min(1.3, scale))
        base = max(style.font.min_size, min(style.font.max_size, 17))
        self.small = self._load(base - 3)
        self.body = self._load(base)
        self.input = self._load(base + 2)
        self.title = self._load(base + 5, bold=True)
        self.display = self._load(base + 9, bold=True)

    def _load(self, size: int, *, bold: bool = False) -> pygame.font.Font:
        point = max(10, round(size * self.scale))
        for family in self._FAMILIES:
            path = pygame.font.match_font(family, bold=bold)
            if path:
                return pygame.font.Font(path, point)
        return pygame.font.Font(None, point)


__all__ = ["FontBook", "Theme"]
