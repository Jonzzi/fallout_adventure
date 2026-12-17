"""pygame-приложение: цикл, ввод, панели, пауза и терминальный экран."""
from __future__ import annotations

import queue
import threading
import time

import pygame

from agents.turn import (
    DialogueAgent,
    Embellishment,
    NarratorAgent,
    TurnPlan,
    TurnService,
    TurnStaleError,
)
from engine.config import Settings
from engine.core import Engine
from engine.event_log import EventLogError
from engine.intents import EngineResponse, ErrorInfo
from engine.state import GameState
from parser.protocol import CommandParser
from ui.layout import Layout, clamp_window, compute_layout
from ui.presentation import GAME_OVER_REASONS, format_diff, format_error
from ui.render import SceneRenderer
from ui.theme import FontBook, Theme
from ui.widgets import (
    PADDING,
    draw_button,
    draw_panel,
    draw_text_block,
    wrap_text,
)

MAX_INPUT = 300
_SEASONS = {
    "winter": "зима",
    "spring": "весна",
    "summer": "лето",
    "autumn": "осень",
}


class App:
    def __init__(
        self,
        engine: Engine,
        parser: CommandParser,
        settings: Settings,
        screen: pygame.Surface,
        *,
        night_alpha: float = 0.35,
        fps: int | None = None,
        turn_service: TurnService | None = None,
        narrator: NarratorAgent | None = None,
        dialogue: DialogueAgent | None = None,
    ) -> None:
        if not pygame.display.get_init():
            pygame.display.init()
        if not pygame.font.get_init():
            pygame.font.init()

        self.engine = engine
        self.parser = parser
        self.turn_service = turn_service or TurnService(
            parser,
            engine,
            narrator=narrator,
            dialogue=dialogue,
        )
        self.settings = settings
        self.screen = screen
        self.fps = fps or settings.window.fps
        self.clock = pygame.time.Clock()
        self.style = engine.registry.style
        self.theme = Theme.from_style(self.style)
        self.night_alpha = max(0.0, min(1.0, night_alpha))
        self.renderer = SceneRenderer(
            engine.registry.svg_dir,
            night_color=self.theme.night,
            night_alpha=round(self.night_alpha * 255),
        )

        self.layout: Layout = compute_layout(
            screen.get_size(),
            tuple(settings.window.min_size),
            tuple(settings.window.max_size),
        )
        self.fonts = self._fonts()
        self.entries: list[tuple[str, str]] = []
        start = engine.rules.start
        start_parts = [part for part in (start.intro, start.goal) if part]
        if start_parts:
            self.entries.append(("system", "\n\n".join(start_parts)))
        self.entries.append(("scene", engine.describe_current()))
        self.last_response: EngineResponse | None = None
        self.last_dialogue: tuple[str, str] | None = None
        self.worker_busy = False
        self.worker_phase: str | None = None
        self._worker_results: queue.Queue[tuple[str, object]] = queue.Queue()
        self._worker_thread: threading.Thread | None = None
        self._closed = False
        self.player_name = settings.game.player_name
        self.input_text = ""
        self.history: list[str] = []
        self.history_index: int | None = None
        self.draft = ""
        self.first_visible = 0
        self.max_first = 0
        self.narrative_viewport = 1
        self._focus_latest = False
        self._first_narrative_draw = True
        self.paused = False
        self.terminal = False
        self.exit_requested = False
        self.final_log_dumped = False
        self.final_log_target = None
        self.buttons: dict[str, pygame.Rect] = {}
        self.dirty = True

    # --------------------------------------------------------------- команды
    @property
    def busy(self) -> bool:
        return self.worker_busy

    def submit(self, text: str) -> bool:
        text = text.strip()
        if (
            not text
            or self.paused
            or self.terminal
            or self.worker_busy
            or self._closed
        ):
            return False
        self.history.append(text)
        self.history_index = None
        self.draft = ""
        self.last_dialogue = None
        self.entries.append(("player", f"› {text}"))
        self._start_prepare(text)
        self._after_entry()
        return True

    def submit_and_wait(self, text: str, timeout: float = 10.0) -> bool:
        """Синхронный helper для тестов и скриптов; UI-цикл использует poll."""

        if not self.submit(text):
            return False
        self.wait_for_idle(timeout)
        return True

    def wait_for_idle(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while self.worker_busy:
            if time.monotonic() > deadline:
                raise TimeoutError("LLM-ход не завершился за отведённое время")
            self._poll_async()
            if self.worker_busy:
                time.sleep(0.002)
        self._poll_async()

    def shutdown(self) -> None:
        """Завершить приложение: результаты фоновых потоков больше не нужны."""

        self._closed = True
        self.worker_busy = False
        self.worker_phase = None
        while True:
            try:
                self._worker_results.get_nowait()
            except queue.Empty:
                break

    # --------------------------------------------------------- worker-потоки
    def _start_prepare(self, text: str) -> None:
        self.worker_busy = True
        self.worker_phase = "prepare"
        ctx = self.engine.context()
        service = self.turn_service

        def work() -> None:
            try:
                plan = service.prepare(text, ctx)
            except Exception as exc:  # worker не имеет права уронить UI
                self._worker_results.put(("prepare_error", exc))
            else:
                self._worker_results.put(("plan", plan))

        self._worker_thread = threading.Thread(
            target=work,
            name="fallout-prepare",
            daemon=True,
        )
        self._worker_thread.start()

    def _start_embellish(
        self,
        plan: TurnPlan,
        response: EngineResponse,
        state: GameState,
    ) -> None:
        service = self.turn_service
        if service.narrator is None and service.dialogue is None:
            self._finish_turn()
            return
        self.worker_phase = "embellish"

        def work() -> None:
            try:
                embellishment = service.embellish(plan, response, state)
            except Exception as exc:  # косметика не ломает ход
                self._worker_results.put(("embellish_error", exc))
            else:
                self._worker_results.put(("embellishment", embellishment))

        self._worker_thread = threading.Thread(
            target=work,
            name="fallout-embellish",
            daemon=True,
        )
        self._worker_thread.start()

    def _poll_async(self) -> None:
        if self.paused or self._closed:
            return
        while True:
            try:
                kind, payload = self._worker_results.get_nowait()
            except queue.Empty:
                return
            if kind == "plan":
                assert isinstance(payload, TurnPlan)
                self._complete_plan(payload)
            elif kind == "prepare_error":
                message = _short_error(payload)
                self.entries.append(
                    ("error", f"Сбой разбора: {message}")
                )
                self.last_response = None
                self._finish_turn()
            elif kind == "embellishment":
                assert payload is None or isinstance(payload, Embellishment)
                self._complete_embellishment(payload)
            elif kind == "embellish_error":
                # Текст движка уже показан; косметическая ошибка не ломает UI.
                self._finish_turn()
            if not self.worker_busy:
                return

    def _complete_plan(self, plan: TurnPlan) -> None:
        if plan.error is not None:
            self.entries.append(
                ("error", self._format_error(plan.error.as_error_info()))
            )
            self.last_response = None
            self._finish_turn()
            return
        try:
            response = self.turn_service.apply(plan)
        except TurnStaleError:
            self.entries.append(
                ("error", "Ход не применён: состояние уже изменилось. Повтори команду.")
            )
            self.last_response = None
            self._finish_turn()
            return
        except Exception as exc:  # движок не должен ронять окно
            self.entries.append(("error", f"Сбой движка: {_short_error(exc)}"))
            self.last_response = None
            self._finish_turn()
            return

        self.last_response = response
        if response.ok and response.narrative:
            self.entries.append(("engine", response.narrative))
        if response.ok:
            consequences = format_diff(self.engine.registry, response.diff)
            if consequences:
                self.entries.append(("diff", consequences))
        if not response.ok:
            assert response.error is not None
            self.entries.append(("error", self._format_error(response.error)))
        if response.terminal:
            self.terminal = True
            self.paused = False
            if response.game_over is not None:
                self.entries.append(
                    (
                        "system",
                        "История окончена. "
                        + (response.game_over.epilogue or "Сессия закрыта."),
                    )
                )
            self._dump_final_log()
            self._finish_turn()
            return
        self._start_embellish(plan, response, self.engine.state_copy())
        self._after_entry()

    def _complete_embellishment(
        self, embellishment: Embellishment | None
    ) -> None:
        if embellishment is not None:
            if embellishment.narration:
                self.entries.append(("narration", embellishment.narration))
            if embellishment.dialogue:
                self.last_dialogue = (
                    embellishment.speaker or "",
                    embellishment.dialogue,
                )
        self._finish_turn()

    def _finish_turn(self) -> None:
        self.worker_busy = False
        self.worker_phase = None
        self._worker_thread = None
        self._after_entry()

    def resize(self, size: tuple[int, int]) -> None:
        size = clamp_window(
            size,
            tuple(self.settings.window.min_size),
            tuple(self.settings.window.max_size),
        )
        self.screen = pygame.display.set_mode(size, pygame.RESIZABLE)
        self.layout = compute_layout(
            size,
            tuple(self.settings.window.min_size),
            tuple(self.settings.window.max_size),
        )
        self.fonts = self._fonts()
        self.renderer.clear()
        self.dirty = True

    # ------------------------------------------------------------------ цикл
    def run(self) -> None:
        pygame.key.start_text_input()
        self.dirty = True
        try:
            while not self.exit_requested:
                self._poll_async()
                for event in pygame.event.get():
                    self.handle_event(event)
                if self.dirty:
                    self.draw()
                    pygame.display.flip()
                    self.dirty = False
                self.clock.tick(self.fps)
        finally:
            self.shutdown()
            pygame.key.stop_text_input()

    def handle_event(self, event: pygame.event.Event) -> None:
        if event.type == pygame.QUIT:
            self.exit_requested = True
            return
        if event.type == pygame.VIDEORESIZE:
            self.resize((event.w, event.h))
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self._handle_click(event.pos)
            return
        if event.type == pygame.TEXTINPUT:
            if not self.paused and not self.terminal and not self.worker_busy:
                self.input_text = (self.input_text + event.text)[:MAX_INPUT]
                self.dirty = True
            return
        if event.type != pygame.KEYDOWN:
            return

        if self.terminal:
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_q):
                self.exit_requested = True
            return

        if self.paused:
            if event.key == pygame.K_ESCAPE:
                self.paused = False
                self.dirty = True
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_q):
                self.exit_requested = True
            return

        if event.key == pygame.K_ESCAPE:
            self.paused = True
            self.dirty = True
            return
        if self.worker_busy:
            if event.key == pygame.K_PAGEUP:
                self._scroll_page(-1)
            elif event.key == pygame.K_PAGEDOWN:
                self._scroll_page(1)
            return
        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            text = self.input_text
            self.input_text = ""
            self.submit(text)
        elif event.key == pygame.K_BACKSPACE:
            self.input_text = self.input_text[:-1]
            self.dirty = True
        elif event.key == pygame.K_UP:
            self._history_previous()
        elif event.key == pygame.K_DOWN:
            self._history_next()
        elif event.key == pygame.K_PAGEUP:
            self._scroll_page(-1)
        elif event.key == pygame.K_PAGEDOWN:
            self._scroll_page(1)

    def _scroll_page(self, direction: int) -> None:
        self._focus_latest = False
        step = max(1, self.narrative_viewport - 2)
        if direction < 0:
            self.first_visible = max(0, self.first_visible - step)
        else:
            self.first_visible = min(self.max_first, self.first_visible + step)
        self.dirty = True

    def draw(self) -> None:
        self.screen.fill(self.theme.background)
        self._draw_scene()
        self._draw_narrative()
        self._draw_input()
        self._draw_status()
        self._draw_dialogue()
        if self.paused or self.terminal:
            self._draw_modal()

    # -------------------------------------------------------------- рисование
    def _draw_scene(self) -> None:
        state = self.engine.state
        location = self.engine.registry.locations[state.player.location]
        surface = self.renderer.render(
            location,
            self.layout.scene.size,
            state.clock.is_night,
        )
        self.screen.blit(surface, self.layout.scene.topleft)
        pygame.draw.rect(self.screen, self.theme.border, self.layout.scene, width=1)

    def _draw_narrative(self) -> None:
        content = draw_panel(
            self.screen,
            self.layout.narrative,
            self.theme,
            title="Хроника",
            title_font=self.fonts.title,
        )
        font = self.fonts.body
        line_height = font.get_linesize() + 3
        lines: list[tuple[str, tuple[int, int, int]]] = []
        offsets: list[int] = []
        for kind, text in self.entries:
            offsets.append(len(lines))
            color = {
                "player": self.theme.accent,
                "error": self.theme.error,
                "system": self.theme.muted,
                "narration": self.theme.muted,
                "diff": self.theme.muted,
                "scene": self.theme.text,
            }.get(kind, self.theme.text)
            for line in wrap_text(text, font, content.width):
                lines.append((line, color))
            lines.append(("", color))

        hint_font = self.fonts.small
        hint_height = hint_font.get_linesize() + 4
        viewport = max(1, content.height // line_height)
        max_first = max(0, len(lines) - viewport)
        if max_first:
            viewport = max(1, (content.height - hint_height) // line_height)
            max_first = max(0, len(lines) - viewport)
        self.narrative_viewport = viewport
        self.max_first = max_first

        if self._first_narrative_draw:
            self.first_visible = 0
            self._first_narrative_draw = False
        elif self._focus_latest:
            self.first_visible = offsets[-1] if offsets else 0
            self._focus_latest = False
        self.first_visible = max(0, min(max_first, self.first_visible))

        previous_clip = self.screen.get_clip()
        self.screen.set_clip(content)
        y = content.y
        for line, color in lines[
            self.first_visible : self.first_visible + viewport
        ]:
            if line:
                rendered = font.render(line, True, color)
                self.screen.blit(rendered, (content.x, y))
            y += line_height
        self.screen.set_clip(previous_clip)

        if max_first:
            hint = hint_font.render("PgUp/PgDn — прокрутка", True, self.theme.muted)
            self.screen.blit(hint, (content.x, content.bottom - hint.get_height()))

    def _draw_input(self) -> None:
        content = draw_panel(
            self.screen,
            self.layout.input,
            self.theme,
            fill=self.theme.input_background,
        )
        font = self.fonts.input
        banner = self._input_banner()
        if banner is not None:
            rendered = font.render(banner, True, self.theme.muted)
            self.screen.blit(rendered, (content.x, content.centery - rendered.get_height() // 2))
            return

        prompt = font.render("› ", True, self.theme.accent)
        prompt_y = content.centery - prompt.get_height() // 2
        self.screen.blit(prompt, (content.x, prompt_y))
        available = max(20, content.width - prompt.get_width() - 12)
        display = self.input_text
        clipped = False
        while display and font.size(display)[0] > available:
            display = display[1:]
            clipped = True
        if clipped:
            display = "…" + display
        rendered = font.render(display, True, self.theme.text)
        self.screen.blit(rendered, (content.x + prompt.get_width(), prompt_y))
        caret_x = content.x + prompt.get_width() + rendered.get_width() + 2
        pygame.draw.rect(
            self.screen,
            self.theme.accent,
            pygame.Rect(caret_x, content.y + 3, 2, font.get_height()),
        )

    def _input_banner(self) -> str | None:
        if self.terminal:
            return "Сессия окончена. Enter или Esc — закрыть."
        if self.paused:
            return "Пауза. Esc — продолжить."
        if self.worker_busy:
            return "Модель думает…"
        return None

    def _draw_status(self) -> None:
        content = draw_panel(
            self.screen,
            self.layout.status,
            self.theme,
            title="Статус",
            title_font=self.fonts.title,
        )
        state = self.engine.state
        location = self.engine.registry.locations[state.player.location]
        needs = state.player.needs
        season = _SEASONS.get(state.clock.season, state.clock.season)
        parts = [
            self.player_name,
            f"{state.clock.iso()} · {season} · {'ночь' if state.clock.is_night else 'день'}",
            location.display_name,
            f"Стержень {state.player.core_strength:.0f}/100 · здоровье {needs.health:.0f}/100",
            f"Голод {needs.hunger:.0f} · жажда {needs.thirst:.0f}",
            f"Усталость {needs.fatigue:.0f} · радиация {needs.radiation:.0f}",
            f"Крышки: {state.player.caps}",
        ]
        if state.game_over is not None:
            reason = GAME_OVER_REASONS.get(
                state.game_over.reason, state.game_over.reason
            )
            parts.append(f"Сессия окончена: {reason}")
        if state.player.inventory:
            stacks = []
            for stack in state.player.inventory:
                item = self.engine.registry.items.get(stack.item_id)
                title = item.display_name if item is not None else stack.item_id
                stacks.append(f"{title} ×{stack.quantity}")
            parts.append("Инвентарь: " + ", ".join(stacks))
        else:
            parts.append("Инвентарь пуст")
        draw_text_block(
            self.screen,
            content,
            "\n".join(parts),
            self.fonts.small,
            self.theme.text,
        )

    def _draw_dialogue(self) -> None:
        content = draw_panel(
            self.screen,
            self.layout.dialogue,
            self.theme,
            title="Разговор",
            title_font=self.fonts.title,
        )
        context = self.engine.context()
        people = ", ".join(npc.display_name for npc in context.present_npcs) or "никого"
        exits = "\n".join(f"• {exit_def.label}" for exit_def in context.exits) or "нет"
        text = f"Рядом: {people}\n\nВыходы:\n{exits}"
        if self.last_dialogue is not None:
            speaker, line = self.last_dialogue
            text += f"\n\n{speaker}: {line}" if speaker else f"\n\n{line}"
        elif (
            self.last_response is not None
            and self.last_response.ok
            and self.last_response.action == "talk"
            and self.last_response.narrative
        ):
            text += f"\n\n{self.last_response.narrative}"
        draw_text_block(
            self.screen,
            content,
            text,
            self.fonts.small,
            self.theme.text,
            muted_color=self.theme.muted,
        )

    def _draw_modal(self) -> None:
        overlay = pygame.Surface(self.layout.size, pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 170))
        self.screen.blit(overlay, (0, 0))
        self.buttons = {}
        content = draw_panel(
            self.screen,
            self.layout.modal,
            self.theme,
            title="Конец истории" if self.terminal else "Пауза",
            title_font=self.fonts.display,
            fill=self.theme.panel_alt,
        )

        button_height = 44
        button_y = self.layout.modal.bottom - PADDING - button_height
        if self.terminal:
            epilogue = (
                self.last_response.game_over.epilogue
                if self.last_response is not None and self.last_response.game_over is not None
                else "Сессия закрыта."
            )
            text = f"{epilogue}\n\n{self._final_log_note()}"
            draw_text_block(
                self.screen,
                pygame.Rect(content.x, content.y, content.width, button_y - content.y - 12),
                text,
                self.fonts.body,
                self.theme.text,
            )
            button = pygame.Rect(0, button_y, 260, button_height)
            button.centerx = self.layout.modal.centerx
            draw_button(self.screen, button, "Закрыть", self.fonts.body, self.theme, focused=True)
            self.buttons["close"] = button
            return

        text = (
            "Игра остановлена. Игровое время не идёт.\n\n"
            "Esc — продолжить\nEnter — выйти из игры"
        )
        draw_text_block(
            self.screen,
            pygame.Rect(content.x, content.y, content.width, button_y - content.y - 12),
            text,
            self.fonts.body,
            self.theme.text,
        )
        gap = 12
        width = (content.width - gap) // 2
        resume = pygame.Rect(content.x, button_y, width, button_height)
        quit_button = pygame.Rect(resume.right + gap, button_y, width, button_height)
        draw_button(self.screen, resume, "Продолжить", self.fonts.body, self.theme, focused=True)
        draw_button(self.screen, quit_button, "Выйти", self.fonts.body, self.theme)
        self.buttons["resume"] = resume
        self.buttons["quit"] = quit_button

    # ------------------------------------------------------------- служебное
    def _fonts(self) -> FontBook:
        width, height = self.layout.size
        scale = min(width / 1600, height / 900)
        return FontBook(self.style, scale)

    def _handle_click(self, position: tuple[int, int]) -> None:
        for name, rect in self.buttons.items():
            if not rect.collidepoint(position):
                continue
            if name == "close":
                self.exit_requested = True
            elif name == "resume":
                self.paused = False
                self.dirty = True
            elif name == "quit":
                self.exit_requested = True
            return

    def _history_previous(self) -> None:
        if not self.history:
            return
        if self.history_index is None:
            self.draft = self.input_text
            self.history_index = len(self.history) - 1
        elif self.history_index > 0:
            self.history_index -= 1
        self.input_text = self.history[self.history_index]
        self.dirty = True

    def _history_next(self) -> None:
        if self.history_index is None:
            return
        if self.history_index < len(self.history) - 1:
            self.history_index += 1
            self.input_text = self.history[self.history_index]
        else:
            self.history_index = None
            self.input_text = self.draft
        self.dirty = True

    def _after_entry(self) -> None:
        self._focus_latest = True
        self.dirty = True

    def _format_error(self, error: ErrorInfo) -> str:
        return format_error(error)

    def _dump_final_log(self) -> None:
        if self.final_log_dumped or not self.settings.logging.jsonl:
            return
        live = self.engine.log.path
        if live is None:
            return
        target = live.with_name(f"{live.stem}-final.jsonl")
        try:
            self.engine.log.dump(target)
        except EventLogError as exc:
            self.entries.append(("error", f"Не удалось сохранить журнал: {exc}"))
            return
        self.final_log_dumped = True
        self.final_log_target = target
        self.entries.append(("system", f"Копия журнала: {target.name}"))

    def _final_log_note(self) -> str:
        if not self.settings.logging.jsonl:
            return "Сессия закрыта. Запись журнала выключена настройкой."
        if self.engine.log.path is None:
            return "Сессия закрыта. Журнал остался только в памяти."
        if self.final_log_dumped and self.final_log_target is not None:
            return f"Сессия закрыта. Копия журнала: {self.final_log_target.name}."
        return "Сессия закрыта. Копию журнала сохранить не удалось."


def _short_error(exc: object) -> str:
    message = " ".join(str(exc).split())
    if not message:
        message = type(exc).__name__
    return message if len(message) <= 300 else message[:300] + "…"


__all__ = ["App"]
