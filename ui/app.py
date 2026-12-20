"""pygame-приложение: цикл, ввод, панели, пауза и терминальный экран."""
from __future__ import annotations

import queue
import sys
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
from engine.intents import EngineResponse, ErrorInfo, TalkIntent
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
    prepare_text,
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
            character_svg_dir=engine.registry.character_svg_dir,
            night_color=self.theme.night,
            night_alpha=round(self.night_alpha * 255),
        )
        self._scene_error: str | None = None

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
        self.dialogue_log: list[tuple[str, str]] = []
        self.dialogue_target: str | None = None
        self._pending_talk = False
        self._pending_talk_narrative = ""
        self._dialogue_departure_message: str | None = None
        self.worker_busy = False
        self.worker_phase: str | None = None
        self._worker_started: float | None = None
        self._wait_second: int | None = None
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
        self.location_scroll = 0
        self.location_max_scroll = 0
        self.location_viewport = 1
        self._location_to_top = True
        self._last_location_id: str | None = None
        self.dialogue_scroll = 0
        self.dialogue_max_scroll = 0
        self.dialogue_viewport = 1
        self._dialogue_follow = True
        self.status_scroll = 0
        self.status_max_scroll = 0
        self.status_viewport = 1
        self._status_to_top = False
        self.modal_scroll = 0
        self.modal_max_scroll = 0
        self.modal_viewport = 1
        self._modal_to_top = False
        self.show_history = False
        self.show_status = False
        self._history_to_top = False
        self.history_scroll = 0
        self.history_max_scroll = 0
        self.history_viewport = 1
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
            or self.show_history
            or self.show_status
            or self.worker_busy
            or self._closed
        ):
            return False
        if self.dialogue_target is not None:
            return self._submit_dialogue(text)
        self.history.append(text)
        self.history_index = None
        self.draft = ""
        self.last_dialogue = None
        self._pending_talk = False
        self._pending_talk_narrative = ""
        self._dialogue_departure_message = None
        self.entries.append(("player", f"› {text}"))
        self._start_prepare(text)
        self._after_entry()
        return True

    def _submit_dialogue(self, text: str) -> bool:
        """Реплика в разговоре идёт напрямую NPC, без парсера и префикса «Сказать»."""

        assert self.dialogue_target is not None
        self.history.append(text)
        self.history_index = None
        self.draft = ""
        self.last_dialogue = None
        self._pending_talk = False
        self._pending_talk_narrative = ""
        self._dialogue_departure_message = None
        self.entries.append(("player", f"› {text}"))
        ctx = self.engine.context()
        plan = TurnPlan(
            text=text,
            turn=ctx.turn,
            moment=ctx.moment,
            intents=(
                TalkIntent(
                    target=self.dialogue_target,
                    topic=text,
                    source="player",
                ),
            ),
        )
        self.worker_busy = True
        self.worker_phase = "apply"
        self._worker_started = time.monotonic()
        self._complete_plan(plan)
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
        self._worker_started = None
        while True:
            try:
                self._worker_results.get_nowait()
            except queue.Empty:
                break

    # --------------------------------------------------------- worker-потоки
    def _start_prepare(self, text: str) -> None:
        self.worker_busy = True
        self.worker_phase = "prepare"
        self._worker_started = time.monotonic()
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
        self._worker_started = time.monotonic()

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
            self.show_history = False
            self.show_status = False
            self.dialogue_target = None
            self._dialogue_departure_message = None
            self._modal_to_top = True
            self.modal_scroll = 0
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
        talk = next(
            (
                intent
                for intent in reversed(plan.intents)
                if isinstance(intent, TalkIntent)
            ),
            None,
        )
        if response.ok and talk is not None:
            self._pending_talk = True
            self._pending_talk_narrative = response.narrative or ""
            self.dialogue_target = talk.target
            self.dialogue_log.append(("Вы", plan.text))
        self._sync_dialogue_presence()
        self._start_embellish(plan, response, self.engine.state_copy())
        self._after_entry()

    def _character_name(self, character_id: str) -> str:
        character = self.engine.registry.find_character(character_id)
        if character is None:
            character = self.engine.registry.characters.get(character_id)
        return character.display_name if character is not None else character_id

    def _end_dialogue(self, message: str | None = None) -> None:
        if self.dialogue_target is None:
            return
        name = self._character_name(self.dialogue_target)
        self.dialogue_target = None
        if message is None:
            message = f"Разговор с {name} завершён."
        self.entries.append(("system", message))
        self.dialogue_log.append(("", message))
        self.dirty = True

    def _sync_dialogue_presence(self) -> None:
        if self.dialogue_target is None:
            return
        present = {npc.id for npc in self.engine.context().present_npcs}
        if self.dialogue_target in present:
            return
        name = self._character_name(self.dialogue_target)
        self.dialogue_target = None
        self._dialogue_departure_message = (
            f"{name} больше не рядом — разговор завершён."
        )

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
                self.dialogue_log.append(
                    (embellishment.speaker or "", embellishment.dialogue)
                )
                self._pending_talk = False
                self._pending_talk_narrative = ""
        self._finish_turn()

    def _finish_turn(self) -> None:
        if self._pending_talk:
            if self._pending_talk_narrative:
                self.dialogue_log.append(("", self._pending_talk_narrative))
            self._pending_talk = False
            self._pending_talk_narrative = ""
        if self._dialogue_departure_message is not None:
            message = self._dialogue_departure_message
            self._dialogue_departure_message = None
            self.entries.append(("system", message))
            self.dialogue_log.append(("", message))
        self.worker_busy = False
        self.worker_phase = None
        self._worker_started = None
        self._wait_second = None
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
                if self.worker_busy:
                    elapsed = self._elapsed_wait_seconds()
                    if elapsed != self._wait_second:
                        self._wait_second = elapsed
                        self.dirty = True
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
        if event.type == pygame.MOUSEWHEEL:
            self._handle_wheel(event)
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self._handle_click(event.pos)
            return
        if event.type == pygame.TEXTINPUT:
            if (
                not self.paused
                and not self.terminal
                and not self.show_history
                and not self.show_status
                and not self.worker_busy
            ):
                self.input_text = (self.input_text + event.text)[:MAX_INPUT]
                self.dirty = True
            return
        if event.type != pygame.KEYDOWN:
            return

        mod = int(getattr(event, "mod", 0) or 0)
        ctrl = bool(mod & pygame.KMOD_CTRL)
        if self.terminal:
            if event.key == pygame.K_PAGEUP:
                self._scroll_modal(self._page_step(self.modal_viewport))
            elif event.key == pygame.K_PAGEDOWN:
                self._scroll_modal(-self._page_step(self.modal_viewport))
            elif event.key in (
                pygame.K_RETURN,
                pygame.K_KP_ENTER,
                pygame.K_ESCAPE,
                pygame.K_F2,
            ):
                self.exit_requested = True
            return

        if self.paused:
            if event.key == pygame.K_ESCAPE:
                self.paused = False
                self.dirty = True
            elif event.key == pygame.K_PAGEUP:
                self._scroll_modal(self._page_step(self.modal_viewport))
            elif event.key == pygame.K_PAGEDOWN:
                self._scroll_modal(-self._page_step(self.modal_viewport))
            elif event.key in (
                pygame.K_RETURN,
                pygame.K_KP_ENTER,
                pygame.K_F2,
            ):
                self.exit_requested = True
            return

        if self.show_history:
            if event.key in (pygame.K_ESCAPE, pygame.K_F1):
                self.show_history = False
                self.dirty = True
            elif event.key == pygame.K_PAGEUP:
                self._scroll_history(self._page_step(self.history_viewport))
            elif event.key == pygame.K_PAGEDOWN:
                self._scroll_history(-self._page_step(self.history_viewport))
            return

        if self.show_status:
            if event.key in (pygame.K_ESCAPE, pygame.K_F3):
                self.show_status = False
                self.dirty = True
            elif event.key == pygame.K_PAGEUP:
                self._scroll_status(self._page_step(self.status_viewport))
            elif event.key == pygame.K_PAGEDOWN:
                self._scroll_status(-self._page_step(self.status_viewport))
            return

        if event.key == pygame.K_ESCAPE:
            if self.dialogue_target is not None:
                self._end_dialogue()
                return
            self.paused = True
            self.modal_scroll = 0
            self.modal_max_scroll = 0
            self.dirty = True
            return
        if event.key == pygame.K_F1:
            self.show_history = True
            self.show_status = False
            self._history_to_top = True
            self.history_scroll = 0
            self.history_max_scroll = 0
            self.dirty = True
            return
        if event.key == pygame.K_F3:
            self.show_status = True
            self.show_history = False
            self._status_to_top = True
            self.status_scroll = 0
            self.status_max_scroll = 0
            self.dirty = True
            return
        if self.worker_busy:
            if ctrl and event.key == pygame.K_PAGEUP:
                self._scroll_dialogue(self._page_step(self.dialogue_viewport))
            elif ctrl and event.key == pygame.K_PAGEDOWN:
                self._scroll_dialogue(-self._page_step(self.dialogue_viewport))
            elif event.key == pygame.K_PAGEUP:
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
        elif ctrl and event.key == pygame.K_PAGEUP:
            self._scroll_dialogue(self._page_step(self.dialogue_viewport))
        elif ctrl and event.key == pygame.K_PAGEDOWN:
            self._scroll_dialogue(-self._page_step(self.dialogue_viewport))
        elif event.key == pygame.K_PAGEUP:
            self._scroll_page(-1)
        elif event.key == pygame.K_PAGEDOWN:
            self._scroll_page(1)

    def _handle_wheel(self, event: pygame.event.Event) -> None:
        dy = int(getattr(event, "y", 0) or 0)
        if not dy:
            return
        pos = getattr(event, "pos", None)
        if pos is None:
            pos = pygame.mouse.get_pos()
        direction = 1 if dy > 0 else -1
        lines = max(1, abs(dy) * 3)
        if self.show_history and not (self.paused or self.terminal):
            self._scroll_history(direction * lines)
            return
        if self.paused or self.terminal:
            self._scroll_modal(direction * lines)
            return
        if self.show_status:
            self._scroll_status(direction * lines)
            return
        if self.layout.dialogue.collidepoint(pos):
            self._scroll_dialogue(direction * lines)
        elif self.layout.narrative.collidepoint(pos):
            self._scroll_narrative(-direction * lines)
        elif self.layout.location.collidepoint(pos):
            self._scroll_location(direction * lines)

    @staticmethod
    def _page_step(viewport: int) -> int:
        return max(1, viewport - 2)

    def _scroll_narrative(self, delta_lines: int) -> None:
        self._focus_latest = False
        self.first_visible = max(
            0, min(self.max_first, self.first_visible + delta_lines)
        )
        self.dirty = True

    def _scroll_location(self, delta_lines: int) -> None:
        self.location_scroll = max(
            0, min(self.location_max_scroll, self.location_scroll + delta_lines)
        )
        self.dirty = True

    def _scroll_page(self, direction: int) -> None:
        step = self._page_step(self.narrative_viewport)
        self._scroll_narrative(direction * step)

    def _scroll_dialogue(self, delta_lines: int) -> None:
        if delta_lines > 0:
            self._dialogue_follow = False
            self.dialogue_scroll = min(
                self.dialogue_max_scroll, self.dialogue_scroll + delta_lines
            )
        else:
            self.dialogue_scroll = max(
                0, self.dialogue_scroll + delta_lines
            )
            if self.dialogue_scroll == 0:
                self._dialogue_follow = True
        self.dirty = True

    def _scroll_status(self, delta_lines: int) -> None:
        self.status_scroll = max(
            0, min(self.status_max_scroll, self.status_scroll + delta_lines)
        )
        self.dirty = True

    def _scroll_modal(self, delta_lines: int) -> None:
        self.modal_scroll = max(
            0, min(self.modal_max_scroll, self.modal_scroll + delta_lines)
        )
        self.dirty = True

    def _scroll_history(self, delta_lines: int) -> None:
        self.history_scroll = max(
            0, min(self.history_max_scroll, self.history_scroll + delta_lines)
        )
        self.dirty = True

    def draw(self) -> None:
        self.buttons = {}
        self.screen.fill(self.theme.background)
        self._draw_scene()
        self._draw_location()
        self._draw_input()
        self._draw_narrative()
        self._draw_dialogue()
        if self.paused or self.terminal:
            self._draw_modal()
        elif self.show_history:
            self._draw_history_modal()
        elif self.show_status:
            self._draw_status()

    # -------------------------------------------------------------- рисование
    def _draw_scene(self) -> None:
        state = self.engine.state
        location = self.engine.registry.locations[state.player.location]
        present = self.engine.context().present_npcs
        surface = self.renderer.render(
            location,
            self.layout.scene.size,
            state.clock.is_night,
            present,
        )
        error = self.renderer.last_error
        if error and error != self._scene_error:
            print(f"SVG-сцена: {error}", file=sys.stderr)
        self._scene_error = error
        self.screen.blit(surface, self.layout.scene.topleft)
        pygame.draw.rect(self.screen, self.theme.border, self.layout.scene, width=1)

    def _draw_location(self) -> None:
        state = self.engine.state
        location = self.engine.registry.locations[state.player.location]
        context = self.engine.context()
        if self._last_location_id != location.id:
            self._last_location_id = location.id
            self._location_to_top = True
        content = draw_panel(
            self.screen,
            self.layout.location,
            self.theme,
            title=location.display_name,
            title_font=self.fonts.title,
        )
        people = ", ".join(npc.display_name for npc in context.present_npcs) or "никого"
        exits = "\n".join(f"• {exit_def.label}" for exit_def in context.exits) or "• нет"
        text = (
            f"{location.description.strip()}\n\n"
            f"Сейчас здесь: {people}\n"
            f"Выходы:\n{exits}"
        )
        block, scroll = self._paint_text(
            content,
            text,
            self.fonts.small,
            self.theme.text,
            scroll=self.location_scroll,
            hint="Колесо — прокрутка",
            muted_color=self.theme.muted,
            to_top=self._location_to_top,
        )
        self._location_to_top = False
        self.location_max_scroll = block.max_scroll
        self.location_viewport = block.viewport
        self.location_scroll = scroll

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

    def _elapsed_wait_seconds(self) -> int:
        if not self.worker_busy or self._worker_started is None:
            return 0
        return max(0, int(time.monotonic() - self._worker_started))

    def _input_banner(self) -> str | None:
        if self.terminal:
            return "Сессия окончена. Enter, Esc или F2 — закрыть."
        if self.paused:
            return "Пауза. Esc — продолжить."
        if self.worker_busy:
            elapsed = self._elapsed_wait_seconds()
            label = {
                "prepare": "разбор команды",
                "apply": "применение хода",
                "embellish": "ответ сцены и NPC",
            }.get(self.worker_phase or "", "ожидание ответа")
            return f"Модель думает… {elapsed} с · {label}"
        return None

    def _draw_status(self) -> None:
        overlay = pygame.Surface(self.layout.size, pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 170))
        self.screen.blit(overlay, (0, 0))
        self.buttons = {}
        content = draw_panel(
            self.screen,
            self.layout.modal,
            self.theme,
            title="Статус",
            title_font=self.fonts.display,
            fill=self.theme.panel_alt,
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
        block, scroll = self._paint_text(
            content,
            "\n".join(parts),
            self.fonts.small,
            self.theme.text,
            scroll=self.status_scroll,
            hint="PgUp/PgDn, колесо — прокрутка · F3/Esc — закрыть",
            to_top=self._status_to_top,
        )
        self._status_to_top = False
        self.status_max_scroll = block.max_scroll
        self.status_viewport = block.viewport
        self.status_scroll = scroll

    def _draw_dialogue(self) -> None:
        title = "Разговор"
        if self.dialogue_target is not None:
            title = f"Разговор · {self._character_name(self.dialogue_target)}"
        content = draw_panel(
            self.screen,
            self.layout.dialogue,
            self.theme,
            title=title,
            title_font=self.fonts.title,
        )
        button_height = 30
        active = self.dialogue_target is not None
        text_rect = content
        if active:
            text_rect = pygame.Rect(
                content.x,
                content.y,
                content.width,
                max(1, content.height - button_height - 8),
            )
            button = pygame.Rect(
                content.x,
                content.bottom - button_height,
                content.width,
                button_height,
            )
            draw_button(
                self.screen,
                button,
                "Завершить разговор (Esc)",
                self.fonts.small,
                self.theme,
                focused=True,
            )
            self.buttons["end_dialogue"] = button
        parts: list[str] = []
        if self.dialogue_log:
            for speaker, line in self.dialogue_log:
                parts.append(f"{speaker}: {line}" if speaker else line)
        elif (
            self.last_response is not None
            and self.last_response.ok
            and self.last_response.action == "talk"
            and self.last_response.narrative
        ):
            parts.append(self.last_response.narrative)
        else:
            parts.append("Пока никто не говорил.")
        text = "\n".join(parts)
        desired = 0 if self._dialogue_follow else self.dialogue_scroll
        block, scroll = self._paint_text(
            text_rect,
            text,
            self.fonts.small,
            self.theme.text,
            scroll=desired,
            hint="Ctrl+PgUp/PgDn, колесо — прокрутка",
            muted_color=self.theme.muted,
        )
        self.dialogue_max_scroll = block.max_scroll
        self.dialogue_viewport = block.viewport
        self.dialogue_scroll = scroll
        self._dialogue_follow = scroll == 0

    def _history_text(self) -> str:
        events = self.engine.recent_events()
        lines = ["НЕДАВНИЕ СОБЫТИЯ ГОРОДА", ""]
        if events:
            for event in events:
                moment = str(event.get("at", "")).replace("T", " ")[:16]
                location_id = event.get("location")
                location = (
                    self.engine.registry.locations.get(location_id)
                    if location_id
                    else None
                )
                place = f" · {location.display_name}" if location is not None else ""
                lines.append(f"{moment}{place}")
                lines.append(f"{event.get('title', '')}. {event.get('summary', '')}")
                lines.append("")
        else:
            lines.extend(["Пока ничего не произошло.", ""])
        lines.extend(["ДИАЛОГИ", ""])
        history = self.engine.dialogue_history()
        if history:
            for row in history:
                player_text = str(row.get("player_text") or "").strip()
                speaker = str(row.get("speaker") or "").strip()
                text = str(row.get("text") or "").strip()
                if player_text:
                    lines.append(f"Вы: {player_text}")
                if text:
                    lines.append(f"{speaker}: {text}" if speaker else text)
                lines.append("")
        else:
            lines.append("Вы ещё ни с кем не говорили.")
        return "\n".join(lines)

    def _paint_text(
        self,
        rect: pygame.Rect,
        text: str,
        font: pygame.font.Font,
        color: tuple[int, int, int],
        *,
        scroll: int,
        hint: str | None = None,
        muted_color: tuple[int, int, int] | None = None,
        to_top: bool = False,
    ):
        hint_font = self.fonts.small
        body = rect
        block = prepare_text(text, font, rect.width, rect.height)
        if hint and block.max_scroll > 0:
            hint_height = hint_font.get_linesize() + 2
            body = pygame.Rect(
                rect.x,
                rect.y,
                rect.width,
                max(1, rect.height - hint_height),
            )
            block = prepare_text(text, font, body.width, body.height)
        if to_top:
            scroll = block.max_scroll
        scroll = max(0, min(block.max_scroll, scroll))
        draw_text_block(
            self.screen,
            body,
            text,
            font,
            color,
            scroll=scroll,
            muted_color=muted_color,
        )
        if hint and block.max_scroll > 0:
            rendered = hint_font.render(hint, True, self.theme.muted)
            self.screen.blit(rendered, (rect.x, rect.bottom - rendered.get_height()))
        return block, scroll

    def _draw_history_modal(self) -> None:
        overlay = pygame.Surface(self.layout.size, pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 170))
        self.screen.blit(overlay, (0, 0))
        self.buttons = {}
        content = draw_panel(
            self.screen,
            self.layout.modal,
            self.theme,
            title="История",
            title_font=self.fonts.display,
            fill=self.theme.panel_alt,
        )
        block, scroll = self._paint_text(
            content,
            self._history_text(),
            self.fonts.body,
            self.theme.text,
            scroll=self.history_scroll,
            hint="PgUp/PgDn, колесо — прокрутка · F1/Esc — закрыть",
            to_top=self._history_to_top,
        )
        self._history_to_top = False
        self.history_max_scroll = block.max_scroll
        self.history_viewport = block.viewport
        self.history_scroll = scroll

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
            text_rect = pygame.Rect(
                content.x, content.y, content.width, button_y - content.y - 12
            )
            block, scroll = self._paint_text(
                text_rect,
                text,
                self.fonts.body,
                self.theme.text,
                scroll=self.modal_scroll,
                hint="PgUp/PgDn, колесо — прокрутка",
                to_top=self._modal_to_top,
            )
            self._modal_to_top = False
            self.modal_max_scroll = block.max_scroll
            self.modal_viewport = block.viewport
            self.modal_scroll = scroll
            button = pygame.Rect(0, button_y, 260, button_height)
            button.centerx = self.layout.modal.centerx
            draw_button(self.screen, button, "Закрыть", self.fonts.body, self.theme, focused=True)
            self.buttons["close"] = button
            return

        text = (
            "Игра остановлена. Игровое время не идёт.\n\n"
            "Esc — продолжить\nEnter или F2 — выйти из игры"
        )
        text_rect = pygame.Rect(
            content.x, content.y, content.width, button_y - content.y - 12
        )
        block, scroll = self._paint_text(
            text_rect,
            text,
            self.fonts.body,
            self.theme.text,
            scroll=self.modal_scroll,
            hint="PgUp/PgDn, колесо — прокрутка",
        )
        self.modal_max_scroll = block.max_scroll
        self.modal_viewport = block.viewport
        self.modal_scroll = scroll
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
            elif name == "end_dialogue":
                self._end_dialogue()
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
