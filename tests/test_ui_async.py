"""UI Stage 3: worker-потоки, блокировка ввода, пауза и косметика."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame
import pytest

from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import LookIntent
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser
from ui.app import App

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)


class BlockingParser:
    def __init__(self, intents: list[Any]) -> None:
        self.intents = intents
        self.calls: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()

    def parse(self, text: str, ctx: Any):
        self.calls.append(text)
        self.started.set()
        if not self.release.wait(5):
            raise RuntimeError("BlockingParser: тест не отпустил worker")
        return list(self.intents)


class DelayedParser:
    def __init__(self, delay: float, intents: list[Any]) -> None:
        self.delay = delay
        self.intents = intents
        self.calls: list[str] = []

    def parse(self, text: str, ctx: Any):
        self.calls.append(text)
        time.sleep(self.delay)
        return list(self.intents)


class RecordingNarrator:
    def __init__(self, *, boom: bool = False) -> None:
        self.boom = boom
        self.thread: threading.Thread | None = None
        self.calls = 0

    def narrate(self, state, response) -> str | None:
        self.calls += 1
        self.thread = threading.current_thread()
        state.player.caps = 123  # проверяем, что это копия, а не живой state
        if self.boom:
            raise RuntimeError("narrator down")
        return "Тишина типографии."


class RecordingDialogue:
    def __init__(self, *, boom: bool = False) -> None:
        self.boom = boom
        self.thread: threading.Thread | None = None
        self.calls: list[str] = []

    def reply(self, state, player_text: str, talk):
        self.calls.append(player_text)
        self.thread = threading.current_thread()
        state.player.caps = 123
        if self.boom:
            raise RuntimeError("dialogue down")
        return ("Нат", "Привет.")


@pytest.fixture(scope="module")
def bundle() -> ConfigBundle:
    return BUNDLE


@pytest.fixture(scope="module")
def registry(bundle: ConfigBundle) -> Registry:
    return PackLoader.from_bundle(bundle).load()


@pytest.fixture()
def engine(registry: Registry, bundle: ConfigBundle) -> Engine:
    return Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("ui-async", None),
        rng_seed=2285,
    )


def new_app(
    registry: Registry,
    bundle: ConfigBundle,
    engine: Engine,
    parser,
    *,
    narrator=None,
    dialogue=None,
) -> App:
    return App(
        engine,
        parser,
        bundle.settings,
        pygame.Surface((1280, 720)),
        night_alpha=bundle.rules.time.night_alpha,
        narrator=narrator,
        dialogue=dialogue,
    )


def test_submit_is_nonblocking_and_locks_input(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    parser = BlockingParser([LookIntent(source="player")])
    app = new_app(registry, bundle, engine, parser)

    started = time.perf_counter()
    assert app.submit("осмотреться")
    assert time.perf_counter() - started < 0.5
    assert parser.started.wait(1)
    assert app.busy
    assert app.worker_phase == "prepare"
    banner = app._input_banner()
    assert banner is not None
    assert banner.startswith("Модель думает… ")
    assert banner.endswith(" с · разбор команды")
    assert app._elapsed_wait_seconds() >= 0
    assert engine.state.turn == 0

    # Повторный ввод не запускает второй ход.
    assert app.submit("статус") is False
    assert parser.calls == ["осмотреться"]
    assert app.history == ["осмотреться"]

    # Текстовый ввод и Enter заблокированы, пока модель думает.
    app.input_text = ""
    app.handle_event(pygame.event.Event(pygame.TEXTINPUT, text="x"))
    assert app.input_text == ""
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN))
    assert engine.state.turn == 0

    # Прокрутка хроники работает и во время вызова.
    app.narrative_viewport = 10
    app.max_first = 100
    app.first_visible = 50
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_PAGEUP))
    assert app.first_visible == 42
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_PAGEDOWN))
    assert app.first_visible == 50
    app.draw()

    parser.release.set()
    app.wait_for_idle(timeout=3)
    assert not app.busy
    assert app.worker_phase is None
    assert engine.state.turn == 1
    assert parser.calls == ["осмотреться"]
    assert any(kind == "engine" for kind, _ in app.entries)
    assert app.entries[-1][0] == "diff"
    assert app.last_response is not None
    assert app.last_response.action == "look"


def test_pause_during_worker_delays_apply(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    parser = BlockingParser([LookIntent(source="player")])
    app = new_app(registry, bundle, engine, parser)

    assert app.submit("осмотреться")
    assert parser.started.wait(1)
    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
    assert app.paused
    parser.release.set()
    assert app._worker_thread is not None
    app._worker_thread.join(2)
    app._poll_async()
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"
    assert app.busy

    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
    assert not app.paused
    app._poll_async()
    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert not app.busy


def test_stale_worker_result_is_rejected_without_double_turn(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    parser = BlockingParser([LookIntent(source="player")])
    app = new_app(registry, bundle, engine, parser)

    assert app.submit("осмотреться")
    assert parser.started.wait(1)
    direct = engine.handle(LookIntent(source="player"))
    assert direct.ok
    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:01"

    parser.release.set()
    app.wait_for_idle(timeout=3)

    assert engine.state.turn == 1
    assert engine.state.clock.iso() == "2285-10-15T08:01"
    assert not app.busy
    assert app.last_response is None
    assert app.entries[-1][0] == "error"
    assert "stale_turn" not in app.entries[-1][1]
    assert "состояние уже изменилось" in app.entries[-1][1]


def test_embellishment_runs_in_worker_and_is_displayed(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    narrator = RecordingNarrator()
    dialogue = RecordingDialogue()
    app = new_app(
        registry,
        bundle,
        engine,
        RuleCommandParser(registry),
        narrator=narrator,
        dialogue=dialogue,
    )

    assert app.submit_and_wait("поговорить с Нат")
    assert engine.state.turn == 1
    assert engine.state.player.caps == 200  # копия state не влияет на движок
    assert app.last_response is not None and app.last_response.ok
    assert narrator.calls == 1
    assert dialogue.calls == ["поговорить с Нат"]
    assert narrator.thread is not None and narrator.thread is not threading.main_thread()
    assert dialogue.thread is not None and dialogue.thread is not threading.main_thread()
    assert ("narration", "Тишина типографии.") in app.entries
    assert app.last_dialogue == ("Нат", "Привет.")
    assert app.dialogue_log == [
        ("Вы", "поговорить с Нат"),
        ("Нат", "Привет."),
    ]
    assert engine.dialogue_history("base_dc:npc_nat_wright")[-1]["text"] == "Привет."
    app.draw()


def test_cosmetic_failure_keeps_engine_text(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    narrator = RecordingNarrator(boom=True)
    dialogue = RecordingDialogue(boom=True)
    app = new_app(
        registry,
        bundle,
        engine,
        RuleCommandParser(registry),
        narrator=narrator,
        dialogue=dialogue,
    )

    assert app.submit_and_wait("поговорить с Нат")
    assert engine.state.turn == 1
    assert app.last_response is not None and app.last_response.ok
    assert app.last_response.narrative
    assert app.last_dialogue is None
    assert app.dialogue_log[0] == ("Вы", "поговорить с Нат")
    assert app.dialogue_log[1][0] == ""
    assert "Нат" in app.dialogue_log[1][1]
    assert not any(kind == "narration" for kind, _ in app.entries)
    app.draw()


def test_dialogue_mode_direct_line_bypasses_parser_and_uses_worker(
    registry: Registry, bundle: ConfigBundle, engine: Engine
) -> None:
    dialogue = RecordingDialogue()
    app = new_app(
        registry,
        bundle,
        engine,
        RuleCommandParser(registry),
        dialogue=dialogue,
    )

    assert app.submit_and_wait("поговорить с Нат")
    assert app.dialogue_target == "base_dc:npc_nat_wright"
    assert dialogue.calls == ["поговорить с Нат"]
    assert engine.state.clock.iso() == "2285-10-15T08:05"

    # Свободная фраза не является командой парсера: в диалоговом режиме она
    # уходит напрямую NPC через TurnService/Engine и остаётся в журнале.
    assert app.submit_and_wait("Привет, как дела?")
    assert engine.state.clock.iso() == "2285-10-15T08:10"
    assert engine.state.turn == 2
    assert app.last_response is not None
    assert app.last_response.ok and app.last_response.action == "talk"
    assert dialogue.calls == ["поговорить с Нат", "Привет, как дела?"]
    assert app.dialogue_target == "base_dc:npc_nat_wright"
    history = engine.dialogue_history("base_dc:npc_nat_wright")
    assert history[-1]["player_text"] == "Привет, как дела?"
    assert history[-1]["text"] == "Привет."
    assert ("Вы", "Привет, как дела?") in app.dialogue_log
    assert ("Нат", "Привет.") in app.dialogue_log
    assert dialogue.thread is not None and dialogue.thread is not threading.main_thread()

    app.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
    assert app.dialogue_target is None
    assert not app.paused


def test_run_loop_polls_worker_without_freezing(
    monkeypatch: pytest.MonkeyPatch,
    registry: Registry,
    bundle: ConfigBundle,
    engine: Engine,
) -> None:
    parser = DelayedParser(0.05, [LookIntent(source="player")])
    app = new_app(registry, bundle, engine, parser)
    deadline = time.monotonic() + 2.0

    def fake_get():
        if app.last_response is not None or time.monotonic() > deadline:
            return [pygame.event.Event(pygame.QUIT)]
        return []

    monkeypatch.setattr(pygame.event, "get", fake_get)
    monkeypatch.setattr(pygame.display, "flip", lambda: None)
    assert app.submit("осмотреться")
    app.run()

    assert app.last_response is not None
    assert app.last_response.action == "look"
    assert engine.state.turn == 1
    assert parser.calls == ["осмотреться"]
