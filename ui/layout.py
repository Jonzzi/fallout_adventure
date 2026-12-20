"""Адаптивная вёрстка: сцена и локация слева, хроника и разговор справа."""
from __future__ import annotations

from dataclasses import dataclass

import pygame


@dataclass(frozen=True)
class Layout:
    size: tuple[int, int]
    margin: int
    gap: int
    scene: pygame.Rect
    location: pygame.Rect
    input: pygame.Rect
    narrative: pygame.Rect
    dialogue: pygame.Rect
    modal: pygame.Rect


def clamp_window(
    size: tuple[int, int],
    min_size: tuple[int, int] = (1024, 640),
    max_size: tuple[int, int] = (1920, 1200),
) -> tuple[int, int]:
    width = max(min_size[0], min(max_size[0], int(size[0])))
    height = max(min_size[1], min(max_size[1], int(size[1])))
    return width, height


def fit_window_size(
    preferred: tuple[int, int],
    min_size: tuple[int, int] = (1024, 640),
    max_size: tuple[int, int] = (1920, 1200),
    desktop: tuple[int, int] | None = None,
    *,
    desktop_margin_x: int = 80,
    desktop_margin_y: int = 120,
) -> tuple[int, int]:
    """Подобрать стартовое окно так, чтобы оно помещалось на рабочем столе.

    Окно не должно вылезать за экран ноутбука: от ширины/высоты дисплея
    оставляем запас на рамку и панель задач. Если дисплей неизвестен, работает
    только обычный clamp по min/max.
    """

    width, height = clamp_window(preferred, min_size, max_size)
    if desktop is None:
        return width, height
    desktop_w, desktop_h = int(desktop[0]), int(desktop[1])
    if desktop_w <= 0 or desktop_h <= 0:
        return width, height
    width = min(width, max(min_size[0], desktop_w - desktop_margin_x))
    height = min(height, max(min_size[1], desktop_h - desktop_margin_y))
    return clamp_window((width, height), min_size, max_size)


def compute_layout(
    size: tuple[int, int],
    min_size: tuple[int, int] = (1024, 640),
    max_size: tuple[int, int] = (1920, 1200),
) -> Layout:
    width, height = clamp_window(size, min_size, max_size)
    margin = max(14, round(min(width, height) * 0.025))
    gap = max(10, round(margin * 0.75))
    input_height = max(44, round(height * 0.065))

    content_width = width - margin * 2 - gap
    left_width = round(content_width * 0.62)
    right_x = margin + left_width + gap
    right_width = width - margin - right_x

    available_height = height - margin * 2 - input_height - gap * 2
    scene_height = round(available_height * 0.62)
    scene_height = max(220, scene_height)
    scene_width = min(left_width, round(scene_height * 4 / 3))
    scene_x = margin + (left_width - scene_width) // 2
    scene = pygame.Rect(scene_x, margin, scene_width, scene_height)

    input_top = height - margin - input_height
    input_rect = pygame.Rect(margin, input_top, left_width, input_height)
    location_top = scene.bottom + gap
    location = pygame.Rect(
        margin,
        location_top,
        left_width,
        max(120, input_top - gap - location_top),
    )

    right_height = height - margin * 2
    narrative_height = round((right_height - gap) * 0.58)
    narrative = pygame.Rect(right_x, margin, right_width, narrative_height)
    dialogue = pygame.Rect(
        right_x,
        narrative.bottom + gap,
        right_width,
        height - margin - (narrative.bottom + gap),
    )

    modal_width = max(520, round(width * 0.7))
    modal_height = max(320, round(height * 0.62))
    # Чётные размеры дают точное центрирование на чётном экране.
    modal_width += modal_width % 2
    modal_height += modal_height % 2
    modal = pygame.Rect(
        (width - modal_width) // 2,
        (height - modal_height) // 2,
        modal_width,
        modal_height,
    )

    return Layout(
        size=(width, height),
        margin=margin,
        gap=gap,
        scene=scene,
        location=location,
        input=input_rect,
        narrative=narrative,
        dialogue=dialogue,
        modal=modal,
    )


__all__ = ["Layout", "clamp_window", "compute_layout", "fit_window_size"]
