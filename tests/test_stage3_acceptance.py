"""Stage 3 acceptance: LLM-путь без сети, сверка с детерминированным эталоном."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.dialogue_agent import LLMDialogue
from agents.llm_log import LLMLogger
from agents.narrator_agent import LLMNarrator
from agents.parser_agent import LLMParser
from agents.turn import TurnService
from agents.types import LLMRequest, LLMResult
from engine.config import ConfigBundle, load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.loader import PackLoader
from engine.registry import Registry
from parser.command_parser import RuleCommandParser
from parser.protocol import ParseError

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = load_config_bundle(ROOT)
PUBLICK = "base_dc:loc_publick_occurrences"
NAT = "base_dc:npc_nat_wright"
TAKAHASHI = "base_dc:npc_takahashi"

COMMANDS = [
    "осмотреться",
    "поговорить с Нат",
    "идти на рынок",
    "идти к Такахаси",
    "поговорить с роботом",
    "купить лапшу",
    "съесть лапшу",
    "идти на рынок",
    "идти в Скамью",
    "поговорить с Бобровски",
    "купить пиво",
    "выпить пиво",
    "ждать 565 минут",
    "идти на рынок",
    "идти в редакцию",
    "поговорить с Нат",
]

EXPECTED_TIMES = [
    "2285-10-15T08:01",
    "2285-10-15T08:06",
    "2285-10-15T08:07",
    "2285-10-15T08:08",
    "2285-10-15T08:13",
    "2285-10-15T08:15",
    "2285-10-15T08:20",
    "2285-10-15T08:21",
    "2285-10-15T08:23",
    "2285-10-15T08:28",
    "2285-10-15T08:30",
    "2285-10-15T08:35",
    "2285-10-15T18:00",
    "2285-10-15T18:02",
    "2285-10-15T18:03",
    "2285-10-15T18:08",
]

ROUTE_PAYLOADS: dict[str, dict] = {
    "осмотреться": {"intents": [{"action": "look"}]},
    "поговорить с Нат": {"intents": [{"action": "talk", "target": "Нат"}]},
    "идти на рынок": {"intents": [{"action": "travel", "destination": "Рынок"}]},
    "идти к Такахаси": {
        "intents": [{"action": "travel", "destination": "к Такахаси"}]
    },
    "поговорить с роботом": {
        "intents": [{"action": "talk", "target": "робот"}]
    },
    "купить лапшу": {"intents": [{"action": "buy", "item": "лапша"}]},
    "съесть лапшу": {"intents": [{"action": "consume", "item": "лапша"}]},
    "идти в Скамью": {
        "intents": [{"action": "travel", "destination": "Скамья запасных"}]
    },
    "поговорить с Бобровски": {
        "intents": [{"action": "talk", "target": "Бобровски"}]
    },
    "купить пиво": {"intents": [{"action": "buy", "item": "пиво"}]},
    "выпить пиво": {"intents": [{"action": "consume", "item": "пиво"}]},
    "ждать 565 минут": {"intents": [{"action": "wait", "minutes": 565}]},
    "идти в редакцию": {
        "intents": [{"action": "travel", "destination": "редакция"}]
    },
}


def result(payload: object) -> LLMResult:
    content = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, ensure_ascii=False)
    )
    return LLMResult(
        content=content,
        reasoning="fake reasoning",
        model="fake",
        finish_reason="stop",
    )


class RouteClient:
    """Отвечает как LLM-парсер и диалоговый агент на эталонном маршруте."""

    def __init__(self) -> None:
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        if request.agent == "dialogue":
            return result({"reply": "Короткая реплика в характере."})
        assert request.agent == "parser"
        prompt = request.messages[-1].content
        command = prompt.rsplit("COMMAND:\n", 1)[1].strip()
        return result(ROUTE_PAYLOADS[command])

    def health(self) -> str:
        return "fake"


class SequenceClient:
    def __init__(self, *responses: LLMResult | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def health(self) -> str:
        return "fake"


class RepeatClient:
    def __init__(self, response: LLMResult) -> None:
        self.response = response
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        return self.response

    def health(self) -> str:
        return "fake"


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
        EventLog("stage3", None),
        save_id="stage3",
        rng_seed=2285,
    )


def snapshot(engine: Engine) -> dict:
    return engine.state.model_dump(mode="json")


def test_stage3_route_matches_deterministic_baseline(
    registry: Registry, bundle: ConfigBundle
) -> None:
    baseline = new_engine(registry, bundle)
    rule_parser = RuleCommandParser(registry)
    for command in COMMANDS:
        response = baseline.handle_many(rule_parser.parse(command, baseline.context()))
        assert response.ok and not response.terminal, command

    client = RouteClient()
    engine = new_engine(registry, bundle)
    llm_parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    dialogue = LLMDialogue(client, registry, bundle.rules, bundle.llm)
    service = TurnService(llm_parser, engine, dialogue=dialogue)

    times: list[str] = []
    replies: list[str] = []
    for command, expected_time in zip(COMMANDS, EXPECTED_TIMES, strict=True):
        turn = service.run(command)
        assert turn.plan.error is None, (command, turn.plan.error)
        assert turn.response is not None and turn.response.ok, command
        assert not turn.response.terminal, command
        actual_time = engine.state.clock.iso()
        assert actual_time == expected_time, (command, actual_time)
        times.append(actual_time)
        if command.startswith("поговорить"):
            assert turn.embellishment is not None, command
            assert turn.embellishment.dialogue, command
            assert turn.embellishment.speaker, command
            replies.append(turn.embellishment.dialogue)

    state = engine.state
    assert times == EXPECTED_TIMES
    assert state.turn == 16
    assert state.clock.iso() == "2285-10-15T18:08"
    assert state.player.caps == 160
    assert state.player.location == PUBLICK
    assert state.game_over is None
    assert [npc.id for npc in engine.present_npcs()] == [NAT]
    assert len(replies) == 4
    assert snapshot(engine) == snapshot(baseline)

    parser_calls = [call for call in client.calls if call.agent == "parser"]
    dialogue_calls = [call for call in client.calls if call.agent == "dialogue"]
    assert len(parser_calls) == 16
    assert len(dialogue_calls) == 4
    assert all(call.attempt == 1 for call in parser_calls)
    assert all(call.prompt_id == "parser.v1" for call in parser_calls)
    assert all(call.prompt_id == "dialogue.v1" for call in dialogue_calls)
    assert all(
        call.max_tokens == bundle.llm.parser.max_tokens
        and call.timeout_s == bundle.llm.parser.timeout_s
        for call in parser_calls
    )
    assert all(
        call.max_tokens == bundle.llm.dialogue.max_tokens
        and call.timeout_s == bundle.llm.dialogue.timeout_s
        for call in dialogue_calls
    )

    kinds = [event.kind for event in engine.log.events]
    dialogue_events = [event for event in engine.log.events if event.kind == "dialogue"]
    assert len(dialogue_events) == 4
    assert all(event.payload["text"] == "Короткая реплика в характере." for event in dialogue_events)
    assert all(event.payload["speaker"] for event in dialogue_events)
    without_dialogue = [kind for kind in kinds if kind != "dialogue"]
    assert without_dialogue == [event.kind for event in baseline.log.events]
    assert kinds.count("intent_applied") == 16
    assert kinds.count("item_bought") == 2
    assert kinds.count("item_consumed") == 2
    assert kinds.count("travel") == 6
    assert kinds.count("talk") == 4
    assert kinds.count("wait") == 1
    assert "intent_rejected" not in kinds
    assert "session_ended" not in kinds


def test_stage3_llm_log_is_separate_from_game_log(
    tmp_path: Path, registry: Registry, bundle: ConfigBundle
) -> None:
    game_path = tmp_path / "session-s3.jsonl"
    llm_path = tmp_path / "session-s3-llm.jsonl"
    game_log = EventLog("s3", game_path)
    llm_logger = LLMLogger("s3", llm_path, log_prompts=True)
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        game_log,
        rng_seed=2285,
    )

    class LoggedRouteClient(RouteClient):
        def complete(self, request: LLMRequest) -> LLMResult:
            self.calls.append(request)
            if request.agent == "narrator":
                response = result({"text": "Тишина и гул."})
            elif request.agent == "dialogue":
                response = result({"reply": "Короткая реплика."})
            else:
                prompt = request.messages[-1].content
                command = prompt.rsplit("COMMAND:\n", 1)[1].strip()
                response = result(ROUTE_PAYLOADS[command])
            llm_logger.record(
                request,
                result=response,
                latency_ms=1,
                model=response.model,
            )
            return response

    narrator_config = bundle.llm.model_copy(
        update={"narrator": bundle.llm.narrator.model_copy(update={"enabled": True})}
    )
    client = LoggedRouteClient()
    service = TurnService(
        LLMParser(client, registry, bundle.rules, bundle.llm),
        engine,
        narrator=LLMNarrator(client, registry, bundle.rules, narrator_config),
        dialogue=LLMDialogue(client, registry, bundle.rules, bundle.llm),
    )
    try:
        for command in COMMANDS[:3]:
            turn = service.run(command)
            assert turn.response is not None and turn.response.ok, command
    finally:
        llm_logger.close()
        game_log.close()

    game_records = [json.loads(line) for line in game_path.read_text(encoding="utf-8").splitlines()]
    game_text = game_path.read_text(encoding="utf-8")
    assert game_records and all("kind" in record for record in game_records)
    assert "parser.v1" not in game_text
    assert "dialogue.v1" not in game_text
    assert "narrator.v1" not in game_text
    assert "COMMAND:" not in game_text
    assert game_records[-1]["kind"] == "travel"

    llm_records = [json.loads(line) for line in llm_path.read_text(encoding="utf-8").splitlines()]
    assert [record["agent"] for record in llm_records] == [
        "parser",
        "narrator",
        "parser",
        "dialogue",
        "parser",
        "narrator",
    ]
    assert all(record["session_id"] == "s3" for record in llm_records)
    assert all(record["ok"] for record in llm_records)
    assert all("kind" not in record for record in llm_records)
    assert "messages" in llm_records[0]["request"]


def test_stage3_invalid_response_keeps_state_and_journal(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    client = RepeatClient(result("это не JSON"))
    parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    before_state = snapshot(engine)
    before_events = [event.kind for event in engine.log.events]

    with pytest.raises(ParseError) as caught:
        parser.parse("осмотреться", engine.context())

    assert caught.value.code == "llm_invalid_response"
    assert len(client.calls) == bundle.llm.provider.max_attempts
    assert [call.attempt for call in client.calls] == list(
        range(1, bundle.llm.provider.max_attempts + 1)
    )
    assert snapshot(engine) == before_state
    assert [event.kind for event in engine.log.events] == before_events
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_stage3_envelope_error_keeps_state_and_journal(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    client = SequenceClient(
        result(
            {
                "intents": [],
                "error": {
                    "code": "unknown_destination",
                    "message": "Такого места нет.",
                    "options": ["Рынок", "Редакция"],
                },
            }
        )
    )
    parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    before_state = snapshot(engine)
    before_events = [event.kind for event in engine.log.events]

    with pytest.raises(ParseError) as caught:
        parser.parse("на Луну", engine.context())

    assert caught.value.code == "unknown_destination"
    assert caught.value.options == ["Рынок", "Редакция"]
    assert len(client.calls) == 1
    assert snapshot(engine) == before_state
    assert [event.kind for event in engine.log.events] == before_events


def test_stage3_engine_rejects_valid_llm_intents_without_state_change(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    client = SequenceClient(
        result({"intents": [{"action": "talk", "target": "Такахаси"}]}),
        result(
            {
                "intents": [
                    {
                        "action": "travel",
                        "destination": "base_dc:loc_dugout_inn",
                    }
                ]
            }
        ),
    )
    parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    service = TurnService(parser, engine)
    before = snapshot(engine)

    first = service.run("поговорить с Такахаси")
    assert first.response is not None and not first.response.ok
    assert first.response.error is not None
    assert first.response.error.code == "npc_absent"
    assert snapshot(engine) == before

    second = service.run("идти в Скамью")
    assert second.response is not None and not second.response.ok
    assert second.response.error is not None
    assert second.response.error.code == "no_exit"
    assert snapshot(engine) == before
    assert engine.state.turn == 0
    assert engine.state.clock.iso() == "2285-10-15T08:00"


def test_stage3_terminal_session_still_rejects_llm_intents(
    registry: Registry, bundle: ConfigBundle
) -> None:
    engine = new_engine(registry, bundle)
    rules = RuleCommandParser(registry)
    death = engine.handle_many(rules.parse("ждать 1440 минут", engine.context()))
    assert death.terminal and engine.state.game_over is not None
    before = snapshot(engine)

    client = SequenceClient(result({"intents": [{"action": "look"}]}))
    parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    service = TurnService(parser, engine)
    turn = service.run("осмотреться")

    assert turn.plan.error is None
    assert turn.response is not None and not turn.response.ok
    assert turn.response.terminal
    assert turn.response.error is not None
    assert turn.response.error.code == "session_ended"
    assert snapshot(engine) == before
    assert len(client.calls) == 1
