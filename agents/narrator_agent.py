"""Нарратор: косметическое описание уже случившегося хода.

Включается флагом `narrator.enabled`; работает только для разрешённых действий.
Текст не пишется в игровой журнал и не меняет состояние.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from agents.client import LLMClient
from agents.cosmetic import (
    ReplyError,
    complete_json,
    first_validation_error,
    parse_json_object,
)
from agents.grounding import narrator_grounding
from agents.schema import narrator_schema
from agents.types import LLMMessage
from engine.config import LLMConfig, Rules
from engine.intents import EngineResponse
from engine.registry import Registry
from engine.state import GameState

PROMPT_VERSION = "narrator.v1"
_PROMPT_DIR = Path(__file__).with_name("prompts")
_TECH_ID_RE = re.compile(r"\bbase_dc:[a-z0-9_]+\b", re.IGNORECASE)


class _NarrationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str


class LLMNarrator:
    """Реализация `NarratorAgent` поверх OpenAI-совместимого клиента."""

    def __init__(
        self,
        client: LLMClient,
        registry: Registry,
        rules: Rules,
        config: LLMConfig,
    ) -> None:
        self.client = client
        self.registry = registry
        self.rules = rules
        self.config = config
        self.schema = narrator_schema(config.narrator.max_chars)
        self.system_prompt = (_PROMPT_DIR / "narrator_system.md").read_text(
            encoding="utf-8"
        ).strip()

    def narrate(self, state: GameState, response: EngineResponse) -> str | None:
        if not self.config.narrator.enabled:
            return None
        if not response.ok or response.terminal:
            return None
        allowed = set(self.config.narrator.actions)
        actions = [part for part in response.action.split("+") if part]
        if not actions or any(action not in allowed for action in actions):
            return None

        diff: dict[str, Any] = {
            key: (
                change.model_dump(mode="json")
                if hasattr(change, "model_dump")
                else change
            )
            for key, change in response.diff.items()
        }
        grounding = narrator_grounding(
            self.registry,
            state,
            self.rules,
            action=response.action,
            diff=diff,
            engine_narrative=response.narrative,
        )
        scene_json = json.dumps(grounding, ensure_ascii=False, separators=(",", ":"))
        limits_json = json.dumps(
            {
                "max_chars": self.config.narrator.max_chars,
                "paragraphs": 2,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        messages = (
            LLMMessage("system", self.system_prompt),
            LLMMessage(
                "user",
                "SCENE_AFTER_TURN:\n"
                + scene_json
                + "\n\nLIMITS:\n"
                + limits_json,
            ),
        )

        def validate(content: str) -> str:
            payload = parse_json_object(content)
            try:
                model = _NarrationPayload.model_validate(payload)
            except ValidationError as exc:
                raise ReplyError(first_validation_error(exc)) from exc
            text = model.text.strip()
            if not text:
                raise ReplyError("пустой текст нарратора")
            if len(text) > self.config.narrator.max_chars:
                raise ReplyError(
                    f"текст длиннее {self.config.narrator.max_chars} символов"
                )
            if _TECH_ID_RE.search(text):
                raise ReplyError("в тексте не должно быть технических ID")
            return text

        return complete_json(
            self.client,
            messages=messages,
            schema=self.schema,
            temperature=self.config.narrator.temperature,
            max_tokens=self.config.narrator.max_tokens,
            timeout_s=self.config.narrator.timeout_s,
            seed=self.config.provider.seed,
            agent="narrator",
            prompt_id=PROMPT_VERSION,
            max_attempts=self.config.provider.max_attempts,
            validate=validate,
        )


__all__ = ["LLMNarrator", "PROMPT_VERSION"]
