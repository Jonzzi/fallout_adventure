"""Простые виджеты: панели, перенос строк, прокрутка, кнопки."""
from __future__ import annotations

from dataclasses import dataclass

import pygame

from ui.theme import Color, Theme

PADDING = 12
LINE_GAP = 3


def draw_panel(
    surface: pygame.Surface,
    rect: pygame.Rect,
    theme: Theme,
    *,
    title: str | None = None,
    title_font: pygame.font.Font | None = None,
    fill: Color | None = None,
) -> pygame.Rect:
    """Нарисовать панель и вернуть внутреннюю область без заголовка."""

    pygame.draw.rect(surface, fill or theme.panel, rect, border_radius=6)
    pygame.draw.rect(surface, theme.border, rect, width=1, border_radius=6)
    content = rect.inflate(-PADDING * 2, -PADDING * 2)
    if title and title_font is not None:
        label = title_font.render(title, True, theme.accent)
        surface.blit(label, (content.x, content.y))
        content.y += label.get_height() + 6
        content.height = max(0, rect.bottom - PADDING - content.y)
        pygame.draw.line(
            surface,
            theme.border,
            (content.x, content.y - 4),
            (content.right, content.y - 4),
        )
    return content


def wrap_text(text: str, font: pygame.font.Font, width: int) -> list[str]:
    """Перенос по словам с сохранением пустых строк; длинные слова режутся."""

    if width <= 0:
        return []
    lines: list[str] = []
    for paragraph in text.replace("\r\n", "\n").split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        current = ""
        for word in paragraph.split():
            candidate = word if not current else f"{current} {word}"
            if font.size(candidate)[0] <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = ""
            remainder = word
            while font.size(remainder)[0] > width and len(remainder) > 1:
                cut = len(remainder) - 1
                while cut > 1 and font.size(remainder[:cut])[0] > width:
                    cut -= 1
                lines.append(remainder[:cut])
                remainder = remainder[cut:]
            current = remainder
        if current:
            lines.append(current)
    return lines


@dataclass(frozen=True)
class TextBlock:
    lines: list[str]
    line_height: int
    viewport: int
    max_scroll: int


def prepare_text(
    text: str,
    font: pygame.font.Font,
    width: int,
    height: int,
) -> TextBlock:
    lines = wrap_text(text, font, width)
    line_height = font.get_linesize() + LINE_GAP
    viewport = max(1, height // line_height)
    return TextBlock(
        lines=lines,
        line_height=line_height,
        viewport=viewport,
        max_scroll=max(0, len(lines) - viewport),
    )


def draw_text_block(
    surface: pygame.Surface,
    rect: pygame.Rect,
    text: str,
    font: pygame.font.Font,
    color: Color,
    *,
    scroll: int = 0,
    muted_color: Color | None = None,
) -> TextBlock:
    block = prepare_text(text, font, rect.width, rect.height)
    scroll = max(0, min(block.max_scroll, scroll))
    start = max(0, len(block.lines) - block.viewport - scroll)
    start = min(start, len(block.lines))
    previous_clip = surface.get_clip()
    surface.set_clip(rect)
    y = rect.y
    for line in block.lines[start : start + block.viewport]:
        if line:
            shade = muted_color if line.startswith(("—", "•", "Выходы:", "Рядом:")) else None
            rendered = font.render(line, True, shade or color)
            surface.blit(rendered, (rect.x, y))
        y += block.line_height
    surface.set_clip(previous_clip)
    return block


def draw_scroll_hint(
    surface: pygame.Surface,
    rect: pygame.Rect,
    font: pygame.font.Font,
    theme: Theme,
    *,
    has_more: bool,
) -> None:
    if not has_more:
        return
    label = font.render("PgUp/PgDn — прокрутка", True, theme.muted)
    surface.blit(label, (rect.x, rect.bottom - label.get_height()))


def draw_button(
    surface: pygame.Surface,
    rect: pygame.Rect,
    label: str,
    font: pygame.font.Font,
    theme: Theme,
    *,
    focused: bool = False,
) -> None:
    pygame.draw.rect(
        surface,
        theme.panel_alt if not focused else theme.border,
        rect,
        border_radius=5,
    )
    pygame.draw.rect(surface, theme.accent if focused else theme.border, rect, width=1, border_radius=5)
    rendered = font.render(label, True, theme.text)
    surface.blit(rendered, rendered.get_rect(center=rect.center))


__all__ = [
    "LINE_GAP",
    "PADDING",
    "TextBlock",
    "draw_button",
    "draw_panel",
    "draw_scroll_hint",
    "draw_text_block",
    "prepare_text",
    "wrap_text",
]
