"""UI: вёрстка, SVG-кэш, ночной фильтр, ввод и терминальный экран."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame
import pytest

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.loader import PackLoader
from engine.registry import Registry
from engine.state import GameState
from main import run_headless
from parser.command_parser import RuleCommandParser
from ui.app import App
from ui.layout import clamp_window, compute_layout, fit_window_size
from ui.render import SceneRenderer
from ui.theme import FontBook, Theme
from ui.widgets import wrap_text

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


def new_engine(registry: Registry, bundle: ConfigBundle) -> Engine:
    return Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("ui", None),
    )


def new_app(
    registry: Registry,
    bundle: ConfigBundle,
    engine: Engine | None = None,
) -> App:
    engine = engine or new_engine(registry, bundle)
    return App(
        engine,
        RuleCommandParser(registry),
        bundle.settings,
        pygame.Surface((1280, 720)),
        night_alpha=bundle.rules.time.night_alpha,
    )


# ---------------------------------------------------------------------------
# Вёрстка
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "size",
    [(1024, 640), (1280, 720), (1366, 768), (1600, 900), (1920, 1200)],
)
def test_layout_fits_window(size: tuple[int, int]) -> None:
    layout = compute_layout(size)
    width, height = size
    assert layout.size == size
    for rect in (
        layout.scene,
        layout.narrative,
        layout.input,
        layout.status,
        layout.dialogue,
        layout.modal,
    ):
        assert rect.left >= 0 and rect.top >= 0
        assert rect.right <= width and rect.bottom <= height
        assert rect.width > 0 and rect.height > 0

    assert layout.scene.width / layout.scene.height == pytest.approx(4 / 3, abs=0.02)
    assert layout.scene.top == layout.margin
    assert layout.narrative.top == layout.scene.bottom + layout.gap
    assert layout.narrative.bottom == layout.input.top - layout.gap
    assert layout.input.bottom == height - layout.margin
    assert layout.status.right == layout.dialogue.right == width - layout.margin
    assert layout.dialogue.bottom == height - layout.margin
    assert layout.status.bottom + layout.gap == layout.dialogue.top
    assert layout.scene.right <= layout.status.left
    assert layout.narrative.right <= layout.status.left
    assert layout.modal.center == (width // 2, height // 2)


def test_layout_clamps_to_window_limits() -> None:
    assert clamp_window((1024, 600)) == (1024, 640)
    assert clamp_window((2560, 1600)) == (1920, 1200)
    assert compute_layout((800, 500)).size == (1024, 640)
    assert compute_layout((2560, 1600)).size == (1920, 1200)


def test_fit_window_size_fits_desktop() -> None:
    # 1366×768: окно с запасом под рамку и панель задач, а не 1600×900.
    assert fit_window_size((1600, 900), desktop=(1366, 768)) == (1286, 648)
    assert fit_window_size((1600, 900), desktop=(1024, 768)) == (1024, 648)
    assert fit_window_size((1600, 900), desktop=(1920, 1080)) == (1600, 900)
    assert fit_window_size((1600, 900), desktop=None) == (1600, 900)
    assert fit_window_size((3000, 2000), desktop=(2560, 1440)) == (1920, 1200)
    # Экран меньше минимального окна: размер не уходит ниже min_size.
    assert fit_window_size((1600, 900), desktop=(800, 600)) == (1024, 640)


# ---------------------------------------------------------------------------
# Текст и тема
# ---------------------------------------------------------------------------


def test_wrap_text_respects_width(registry: Registry) -> None:
    fonts = FontBook(registry.style)
    text = "Пайпер идёт через рынок к лапшичной, где пахнет бульоном и соевым соусом."
    lines = wrap_text(text, fonts.body, 220)
    assert len(lines) > 1
    assert all(fonts.body.size(line)[0] <= 220 for line in lines)
    assert " ".join(lines).split() == text.split()


def test_fonts_and_theme_have_cyrillic(registry: Registry) -> None:
    theme = Theme.from_style(registry.style)
    fonts = FontBook(registry.style, 1.0)
    surface = fonts.body.render("Пайпер Райт", True, theme.text)
    assert surface.get_width() > 0
    assert theme.background != theme.text
    assert theme.accent != theme.error


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------


def test_renderer_uses_real_svg(registry: Registry) -> None:
    renderer = SceneRenderer(registry.svg_dir)
    location = registry.locations[PUBLICK]
    surface = renderer.render(location, (320, 240), False)
    assert surface.get_size() == (320, 240)
    assert renderer.last_error is None
    assert renderer.cached_frames == 1
    assert renderer.render(location, (320, 240), False) is surface


def test_renderer_night_filter_is_cached_separately(registry: Registry) -> None:
    renderer = SceneRenderer(registry.svg_dir, night_alpha=90)
    location = registry.locations[PUBLICK]
    day = renderer.render(location, (160, 120), False)
    night = renderer.render(location, (160, 120), True)
    assert day is not night
    assert pygame.image.tobytes(day, "RGB") != pygame.image.tobytes(night, "RGB")
    assert renderer.cached_frames == 2


def test_renderer_placeholder_on_missing_svg(
    registry: Registry, tmp_path: Path
) -> None:
    renderer = SceneRenderer(tmp_path)
    location = registry.locations[PUBLICK].model_copy(update={"svg": "missing.svg"})
    surface = renderer.render(location, (200, 150), False)
    assert surface.get_size() == (200, 150)
    assert renderer.last_error is not None
    assert "missing.svg" in renderer.last_error


# ---------------------------------------------------------------------------
# Приложение
# ---------------------------------------------------------------------------


def test_app_starts_with_intro_goal_and_scene_without_spending_time(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    app = new_app(registry, bundle, engine)
    assert app.entries[0][0] == "system"
    assert "Пайпер Райт" in app.entries[0][1]
    assert "осмотреться" in app.entries[0][1]
    assert "Проживи день" in app.entries[0][1]
    assert app.entries[1][0] == "scene"
    assert "станок молчит" in app.entries[1][1]
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    app.draw()
    assert app.buttons == {}


def test_app_submit_engine_and_parser_errors(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    app = new_app(registry, bundle, engine)

    assert app.submit_and_wait("осмотреться")
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert app.last_response is not None
    assert app.last_response.action == "look"
    assert app.entries[-2][0] == "engine"
    assert app.entries[-1][0] == "diff"
    assert app.entries[-1][1].startswith("Последствия:")
    assert "Время: 08:00 → 08:01" in app.entries[-1][1]

    assert app.submit_and_wait("идти в Скамью")
    assert app.entries[-1][0] == "error"
    error_text = app.entries[-1][1]
    assert "no_exit" not in error_text
    assert "нет пути" in error_text
    assert "Подсказка:" in error_text
    assert "Выйти на рынок" in error_text
    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    app.draw()


def test_app_history_and_pause(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    app = new_app(registry, bundle, engine)

    app.input_text = "осмотреться"
    assert app.submit_and_wait("осмотреться")
    assert app.history == ["осмотреться"]

    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_UP))
    assert app.input_text == "осмотреться"
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DOWN))
    app.input_text = "черновик"
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_UP))
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DOWN))
    assert app.input_text == "черновик"

    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
    assert app.paused
    turn = engine.state.turn
    app.submit("осмотреться")
    assert engine.state.turn == turn
    app.draw()
    assert set(app.buttons) == {"resume", "quit"}
    resume = app.buttons["resume"].center
    app.handle_event(
        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=resume)
    )
    assert not app.paused


def test_app_terminal_blocks_input_and_shows_epilogue(
    registry: Registry, bundle: ConfigBundle
) -> None:
    base = new_engine(registry, bundle)
    state: GameState = base.state_copy()
    state.player.needs.hunger = 99.9
    state.player.needs.thirst = 0
    state.player.needs.fatigue = 0
    state.clock = state.clock.model_copy(
        update={"moment": datetime(2285, 10, 15, 8, 0)}
    )
    engine = Engine(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        state,
        EventLog("ui-terminal", None),
    )
    app = new_app(registry, bundle, engine)

    assert app.submit_and_wait("ждать 10 минут")
    assert app.terminal
    assert engine.state.game_over is not None
    assert app.last_response is not None
    assert app.last_response.terminal
    assert any(
        kind == "diff" and "Финал: нужда" in text for kind, text in app.entries
    )
    assert engine.state.turn == 1
    ended_at = engine.state.clock.iso()

    app.submit("осмотреться")
    assert engine.state.clock.iso() == ended_at
    assert engine.state.turn == 1
    app.draw()
    assert set(app.buttons) == {"close"}
    close = app.buttons["close"].center
    app.handle_event(
        pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=close)
    )
    assert app.exit_requested


def test_app_shows_diff_consequences_for_route(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    app = new_app(registry, bundle, engine)

    assert app.submit_and_wait("идти на рынок")
    travel = app.entries[-1]
    assert travel[0] == "diff"
    assert "Место: Редакция «Общественные события» → Рынок Даймонд-сити" in travel[1]
    assert "Время: 08:00 → 08:01" in travel[1]

    before_inventory = len(app.entries)
    assert app.submit_and_wait("инвентарь")
    assert app.last_response is not None and app.last_response.ok
    assert not any(
        kind == "diff" for kind, _ in app.entries[before_inventory:]
    )

    assert app.submit_and_wait("идти к Такахаси")
    assert app.submit_and_wait("купить лапшу")
    buy = app.entries[-1]
    assert buy[0] == "diff"
    assert "Крышки: 200 → 175" in buy[1]
    assert "Инвентарь: + Лапша Такахаси ×1" in buy[1]

    assert app.submit_and_wait("съесть лапшу")
    eat = app.entries[-1]
    assert eat[0] == "diff"
    assert "Голод:" in eat[1]
    assert "→ 0.3" in eat[1]
    assert "Инвентарь: − Лапша Такахаси ×1" in eat[1]

    assert app.submit_and_wait("ждать 10 минут")
    wait = app.entries[-1]
    assert wait[0] == "diff"
    assert "Время:" in wait[1]
    assert "Усталость:" in wait[1]
    app.draw()


def test_app_route_smoke_at_both_target_sizes(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    app = new_app(registry, bundle, engine)

    route = [
        "осмотреться",
        "поговорить с Нат",
        "идти на рынок",
        "идти к Такахаси",
        "поговорить с роботом",
        "купить лапшу",
        "идти на рынок",
        "идти в Скамью",
    ]
    for command in route:
        assert app.submit_and_wait(command), command
        assert app.last_response is not None, command
        assert app.last_response.ok, (command, app.last_response.error)
        assert not app.terminal, command

    assert engine.state.clock.iso() == "2285-10-15T08:18"
    assert engine.state.player.location == "base_dc:loc_dugout_inn"
    assert engine.state.player.caps == 175
    assert app.last_response is not None
    assert app.last_response.action == "travel"

    app.draw()
    assert app.layout.size == (1280, 720)
    assert app.buttons == {}
    assert app.renderer.last_error is None

    app.resize((1920, 1200))
    app.draw()
    assert app.layout.size == (1920, 1200)
    assert app.screen.get_size() == (1920, 1200)
    assert app.renderer.last_error is None

    app.resize((1024, 600))
    app.draw()
    assert app.layout.size == (1024, 640)
    assert app.screen.get_size() == (1024, 640)


def test_app_terminal_writes_final_log_copy(
    registry: Registry, bundle: ConfigBundle, tmp_path: Path
) -> None:
    base = new_engine(registry, bundle)
    state: GameState = base.state_copy()
    state.player.needs.hunger = 99.9
    state.player.needs.thirst = 0
    state.player.needs.fatigue = 0
    state.clock = state.clock.model_copy(
        update={"moment": datetime(2285, 10, 15, 8, 0)}
    )
    live = tmp_path / "session-ui-final.jsonl"
    log = EventLog("ui-final", live, write_through=True)
    engine = Engine(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        state,
        log,
    )
    app = new_app(registry, bundle, engine)
    try:
        assert app.submit_and_wait("ждать 10 минут")
        assert app.terminal
        assert log.path == live.resolve()

        final = tmp_path / "session-ui-final-final.jsonl"
        assert final.exists()
        assert final.read_text(encoding="utf-8") == live.read_text(encoding="utf-8")
        assert log.events[-1].kind == "session_ended"

        count = len(log.events)
        app.submit("осмотреться")
        assert len(log.events) == count
        assert app._final_log_note() == (
            "Сессия закрыта. Копия журнала: session-ui-final-final.jsonl."
        )
        app.draw()
        assert set(app.buttons) == {"close"}
    finally:
        log.close()


def test_headless_terminal_dumps_final_copy(
    registry: Registry, bundle: ConfigBundle, tmp_path: Path
) -> None:
    base = new_engine(registry, bundle)
    state: GameState = base.state_copy()
    state.player.needs.hunger = 99.9
    state.player.needs.thirst = 0
    state.player.needs.fatigue = 0
    state.clock = state.clock.model_copy(
        update={"moment": datetime(2285, 10, 15, 8, 0)}
    )
    live = tmp_path / "session-headless.jsonl"
    log = EventLog("headless", live, write_through=True)
    engine = Engine(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        state,
        log,
    )
    lines: list[str] = []
    try:
        code = run_headless(
            engine,
            RuleCommandParser(registry),
            input_fn=lambda prompt: "ждать 10 минут",
            output_fn=lines.append,
        )
        assert code == 0
        assert engine.state.turn == 1
        assert any("КОНЕЦ ИСТОРИИ" in line for line in lines)
        assert any("Копия журнала:" in line for line in lines)
        final = tmp_path / "session-headless-final.jsonl"
        assert final.exists()
        assert final.read_text(encoding="utf-8") == live.read_text(encoding="utf-8")
        assert '"session_ended"' in final.read_text(encoding="utf-8")
    finally:
        log.close()


def test_headless_cli_runs_commands(registry: Registry, bundle: ConfigBundle) -> None:
    engine = new_engine(registry, bundle)
    parser = RuleCommandParser(registry)
    replies = iter(["осмотреться", "статус", ":q"])
    lines: list[str] = []

    code = run_headless(
        engine,
        parser,
        input_fn=lambda prompt: next(replies),
        output_fn=lines.append,
    )

    assert code == 0
    # «статус» стоит 0 минут: время двигает только «осмотреться».
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert any("Редакция" in line for line in lines)
    assert any("2285-10-15T08:01" in line for line in lines)
