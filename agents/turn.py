"""Один ход игры: разбор, применение, косметика.

`prepare` и `embellish` можно вызывать в worker-потоке: они не пишут состояние.
`apply` — только в главном потоке, потому что Engine — единственный писатель.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from engine.context import TurnContext
from engine.core import Engine
from engine.intents import EngineResponse, Intent, TalkIntent
from engine.state import GameState
from parser.protocol import CommandParser, ParseError


class TurnStaleError(RuntimeError):
    """Между prepare и apply состояние изменилось; ход нельзя применять."""


class NarratorAgent(Protocol):
    def narrate(self, state: GameState, response: EngineResponse) -> str | None: ...


class DialogueAgent(Protocol):
    def reply(
        self,
        state: GameState,
        player_text: str,
        talk: TalkIntent,
    ) -> tuple[str, str] | None: ...


@dataclass(frozen=True)
class TurnPlan:
    text: str
    turn: int
    moment: datetime
    intents: tuple[Intent, ...] = ()
    error: ParseError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class Embellishment:
    narration: str | None = None
    dialogue: str | None = None
    speaker: str | None = None


@dataclass(frozen=True)
class TurnResult:
    plan: TurnPlan
    response: EngineResponse | None = None
    embellishment: Embellishment | None = None


class TurnService:
    """Синхронный сценарий для headless; UI вызывает фазы раздельно."""

    def __init__(
        self,
        parser: CommandParser,
        engine: Engine,
        *,
        narrator: NarratorAgent | None = None,
        dialogue: DialogueAgent | None = None,
    ) -> None:
        self.parser = parser
        self.engine = engine
        self.narrator = narrator
        self.dialogue = dialogue

    def prepare(self, text: str, ctx: TurnContext | None = None) -> TurnPlan:
        if ctx is None:
            ctx = self.engine.context()
        try:
            intents = self.parser.parse(text, ctx)
        except ParseError as exc:
            return TurnPlan(
                text=text,
                turn=ctx.turn,
                moment=ctx.moment,
                error=exc,
            )
        return TurnPlan(
            text=text,
            turn=ctx.turn,
            moment=ctx.moment,
            intents=tuple(intents),
        )

    def apply(self, plan: TurnPlan) -> EngineResponse:
        if plan.error is not None:
            raise ValueError("нельзя применить план с ошибкой разбора")
        state = self.engine.state
        if state.turn != plan.turn or state.clock.moment != plan.moment:
            raise TurnStaleError(
                "состояние изменилось после разбора команды; ход отклонён"
            )
        return self.engine.handle_many(list(plan.intents))

    def embellish(
        self,
        plan: TurnPlan,
        response: EngineResponse,
        state: GameState | None = None,
    ) -> Embellishment | None:
        if not response.ok or response.terminal:
            return None
        if self.narrator is None and self.dialogue is None:
            return None
        if state is None:
            state = self.engine.state_copy()
        narration = None
        if self.narrator is not None:
            try:
                narration = self.narrator.narrate(state, response)
            except Exception:  # косметика не имеет права ломать ход
                narration = None
        dialogue = speaker = None
        if self.dialogue is not None:
            talk = next(
                (intent for intent in reversed(plan.intents) if isinstance(intent, TalkIntent)),
                None,
            )
            if talk is not None:
                try:
                    line = self.dialogue.reply(state, plan.text, talk)
                except Exception:  # косметика не имеет права ломать ход
                    line = None
                if line is not None:
                    speaker, dialogue = line
                    try:
                        self.engine.record_dialogue(
                            talk.target,
                            speaker,
                            plan.text,
                            dialogue,
                        )
                    except Exception:  # журнал памяти не ломает косметику хода
                        pass
        if narration is None and dialogue is None:
            return None
        return Embellishment(narration=narration, dialogue=dialogue, speaker=speaker)

    def run(self, text: str) -> TurnResult:
        plan = self.prepare(text)
        if plan.error is not None:
            return TurnResult(plan=plan)
        response = self.apply(plan)
        embellishment = self.embellish(plan, response, self.engine.state_copy())
        return TurnResult(plan=plan, response=response, embellishment=embellishment)


__all__ = [
    "DialogueAgent",
    "Embellishment",
    "NarratorAgent",
    "TurnPlan",
    "TurnResult",
    "TurnService",
    "TurnStaleError",
]
