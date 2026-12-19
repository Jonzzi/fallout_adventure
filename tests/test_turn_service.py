"""TurnService: prepare в worker, apply в main, косметика не ломает ход."""
from __future__ import annotations

from pathlib import Path

import pytest

from agents.turn import Embellishment, TurnService, TurnStaleError
from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import EngineResponse, ErrorInfo, GameEvent, TalkIntent
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
NAT = "base_dc:npc_nat_wright"
PUBLICK = "base_dc:loc_publick_occurrences"


class FakeNarrator:
    def __init__(self, text: str | None = None, *, boom: bool = False) -> None:
        self.text = text
        self.boom = boom
        self.calls = 0

    def narrate(self, state, response) -> str | None:
        self.calls += 1
        if self.boom:
            raise RuntimeError("narrator down")
        return self.text


class FakeDialogue:
    def __init__(self, line: tuple[str, str] | None = None, *, boom: bool = False) -> None:
        self.line = line
        self.boom = boom
        self.calls: list[str] = []

    def reply(self, state, player_text: str, talk: TalkIntent):
        self.calls.append(player_text)
        if self.boom:
            raise RuntimeError("dialogue down")
        return self.line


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
        EventLog("turn", None),
        rng_seed=2285,
    )


def test_prepare_apply_and_embellish(engine: Engine, registry: Registry) -> None:
    narrator = FakeNarrator("Пайпер оглядывает типографию.")
    dialogue = FakeDialogue(("Нат", "Ты сегодня рано."))
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        narrator=narrator,
        dialogue=dialogue,
    )

    plan = service.prepare("осмотреться", engine.context())
    assert plan.ok
    assert plan.turn == 0
    response = service.apply(plan)
    assert response.ok
    assert response.action == "look"
    assert engine.state.turn == 1

    embellishment = service.embellish(plan, response, engine.state_copy())
    assert isinstance(embellishment, Embellishment)
    assert embellishment.narration == "Пайпер оглядывает типографию."
    assert embellishment.dialogue is None
    assert dialogue.calls == []
    assert narrator.calls == 1


def test_dialogue_runs_only_for_talk(engine: Engine, registry: Registry) -> None:
    narrator = FakeNarrator(None)
    dialogue = FakeDialogue(("Нат", "Привет."))
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        narrator=narrator,
        dialogue=dialogue,
    )

    plan = service.prepare("поговорить с Нат", engine.context())
    response = service.apply(plan)
    embellishment = service.embellish(plan, response, engine.state_copy())
    assert embellishment is not None
    assert embellishment.speaker == "Нат"
    assert embellishment.dialogue == "Привет."
    assert dialogue.calls == ["поговорить с Нат"]
    recorded = [event for event in engine.log.events if event.kind == "dialogue"]
    assert len(recorded) == 1
    assert recorded[0].source == "dialogue"
    assert recorded[0].at == engine.state.clock.moment
    assert recorded[0].payload == {
        "target": NAT,
        "speaker": "Нат",
        "player_text": "поговорить с Нат",
        "text": "Привет.",
        "location": PUBLICK,
    }
    assert engine.dialogue_history(NAT) == [recorded[0].payload]


def test_stale_plan_is_rejected(engine: Engine, registry: Registry) -> None:
    service = TurnService(RuleCommandParser(registry), engine)
    plan = service.prepare("осмотреться", engine.context())

    other = service.prepare("осмотреться", engine.context())
    service.apply(other)

    with pytest.raises(TurnStaleError):
        service.apply(plan)


def test_prepare_uses_context_not_live_engine(engine: Engine, registry: Registry) -> None:
    # prepare в worker не имеет права читать живой Engine.
    ctx = engine.context().model_copy(update={"turn": 7})
    service = TurnService(RuleCommandParser(registry), engine)
    plan = service.prepare("осмотреться", ctx)
    assert plan.turn == 7
    with pytest.raises(TurnStaleError):
        service.apply(plan)


def test_parse_error_becomes_plan_error(engine: Engine, registry: Registry) -> None:
    service = TurnService(RuleCommandParser(registry), engine)
    plan = service.prepare("телепортируй меня на Луну", engine.context())
    assert not plan.ok
    assert plan.error is not None
    assert plan.error.code == "unknown_command"
    with pytest.raises(ValueError):
        service.apply(plan)


def test_cosmetic_failures_are_swallowed(engine: Engine, registry: Registry) -> None:
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        narrator=FakeNarrator(boom=True),
        dialogue=FakeDialogue(boom=True),
    )
    plan = service.prepare("поговорить с Нат", engine.context())
    response = service.apply(plan)
    assert response.ok
    assert service.embellish(plan, response, engine.state_copy()) is None
    assert not [event for event in engine.log.events if event.kind == "dialogue"]


def test_failed_response_is_not_embellished(engine: Engine, registry: Registry) -> None:
    narrator = FakeNarrator("не должно быть")
    service = TurnService(
        RuleCommandParser(registry),
        engine,
        narrator=narrator,
    )
    plan = service.prepare("поговорить с Такахаси", engine.context())
    response = service.apply(plan)
    assert not response.ok
    assert service.embellish(plan, response, engine.state_copy()) is None
    assert narrator.calls == 0
