"""Диалоговый агент: косметическая реплика NPC по персоне и сцене.

Ответ не меняет `GameState`. Ошибка/нарушение канона — `None`, и UI остаётся
на детерминированном тексте движка.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, ValidationError

from agents.client import LLMClient
from agents.cosmetic import (
    ReplyError,
    complete_json,
    first_validation_error,
    parse_json_object,
)
from agents.grounding import dialogue_grounding
from agents.schema import dialogue_schema
from agents.types import LLMMessage
from engine.config import LLMConfig, Rules
from engine.intents import TalkIntent
from engine.registry import PersonaDef, Registry
from engine.schedules import present_characters
from engine.state import GameState

PROMPT_VERSION = "dialogue.v1"
_PROMPT_DIR = Path(__file__).with_name("prompts")
_MAX_PLAYER_CHARS = 2000
_TECH_ID_RE = re.compile(r"\bbase_dc:[a-z0-9_]+\b", re.IGNORECASE)
_ADULT_RE = re.compile(
    r"(?i)(?:"
    r"секс\w*|сексуальн\w*|интим\w*|эрот\w*|порн\w*|обнаж\w*|"
    r"гол(?:ый|ая|ое|ые|ого|ой|ую|ым|ыми)\b|"
    r"раздет\w*|раздева\w*|раздень\w*|"
    r"груд(?:ь|и|ью|ей)\b|попк\w*|член\w*|вагин\w*|"
    r"трах\w*|оргазм\w*|флирт\w*|поцел\w*|любовни[кц]\w*|"
    r"в\s+кроват\w*|спать\s+с\w*|страстн\w*|возбужд\w*|соблазн\w*|"
    r"извращ\w*|насил\w*|педофил\w*|взросл\w*\s+контент\w*|"
    r"sexual\w*|sex\w*|nude|naked|erotic\w*|porn\w*|flirt\w*|kiss\w*|"
    r"breasts?\b"
    r")"
)


class _DialoguePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reply: str


def _phrase_key(value: str) -> str:
    normalized = value.replace("ё", "е").replace("Ё", "Е").casefold()
    normalized = re.sub(r"[^\w\s]+", " ", normalized, flags=re.UNICODE)
    return " ".join(normalized.split())


def _repeated_voice_phrase(persona: PersonaDef, reply: str) -> str | None:
    reply_key = _phrase_key(reply)
    if not reply_key:
        return None
    for phrase in persona.voice.phrases:
        key = _phrase_key(phrase)
        if len(key) >= 4 and key in reply_key:
            return phrase
    return None


def _canon_violation(persona: PersonaDef, reply: str) -> str | None:
    age = persona.identity.age
    if persona.nsfw == "strictly_forbidden" or (
        age is not None and age < 18
    ) or persona.nsfw == "not_applicable":
        if _ADULT_RE.search(reply):
            return "ответ нарушает канон-лок: недопустим взрослый/сексуализированный контент"
    if _TECH_ID_RE.search(reply):
        return "в реплике не должно быть технических ID"
    if _repeated_voice_phrase(persona, reply) is not None:
        return (
            "ответ дословно повторяет любимую фразу персоны (voice.phrases); "
            "перефразируй своими словами"
        )
    return None


class LLMDialogue:
    """Реализация `DialogueAgent` поверх OpenAI-совместимого клиента."""

    def __init__(
        self,
        client: LLMClient,
        registry: Registry,
        rules: Rules,
        config: LLMConfig,
        *,
        history_provider: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.client = client
        self.registry = registry
        self.rules = rules
        self.config = config
        self.history_provider = history_provider
        self.schema = dialogue_schema(config.dialogue.max_chars)
        self.system_prompt = (_PROMPT_DIR / "dialogue_system.md").read_text(
            encoding="utf-8"
        ).strip()

    def reply(
        self,
        state: GameState,
        player_text: str,
        talk: TalkIntent,
    ) -> tuple[str, str] | None:
        if not self.config.dialogue.enabled:
            return None
        character = self.registry.find_character(talk.target)
        if character is None:
            return None
        persona = self.registry.personas.get(character.id)
        if persona is None:
            return None
        present = {
            npc.id
            for npc in present_characters(
                self.registry.characters.values(),
                state.clock.moment,
                state.player.location,
            )
        }
        if character.id not in present:
            return None

        grounding = dialogue_grounding(self.registry, state, self.rules, character)
        if self.history_provider is not None:
            try:
                memory = self.history_provider(character.id)
            except Exception:  # память не имеет права ломать реплику
                memory = None
            if isinstance(memory, dict):
                grounding["recent_events"] = list(
                    memory.get("recent_events") or []
                )
                grounding["dialogue_history"] = list(
                    memory.get("dialogue_history") or []
                )
        persona_json = self._persona_json(persona)
        scene_json = json.dumps(grounding, ensure_ascii=False, separators=(",", ":"))
        limits_json = json.dumps(
            {
                "max_chars": self.config.dialogue.max_chars,
                "max_sentences": 4,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        messages = (
            LLMMessage("system", self.system_prompt),
            LLMMessage(
                "user",
                "PERSONA:\n"
                + persona_json
                + "\n\nSCENE:\n"
                + scene_json
                + "\n\nLIMITS:\n"
                + limits_json
                + "\n\nPLAYER_INPUT:\n"
                + player_text.strip()[:_MAX_PLAYER_CHARS],
            ),
        )

        def validate(content: str) -> str:
            payload = parse_json_object(content)
            try:
                model = _DialoguePayload.model_validate(payload)
            except ValidationError as exc:
                raise ReplyError(first_validation_error(exc)) from exc
            reply = model.reply.strip()
            if not reply:
                raise ReplyError("пустая реплика")
            if len(reply) > self.config.dialogue.max_chars:
                raise ReplyError(
                    f"реплика длиннее {self.config.dialogue.max_chars} символов"
                )
            violation = _canon_violation(persona, reply)
            if violation is not None:
                raise ReplyError(violation)
            return reply

        result = complete_json(
            self.client,
            messages=messages,
            schema=self.schema,
            temperature=self.config.dialogue.temperature,
            max_tokens=self.config.dialogue.max_tokens,
            timeout_s=self.config.dialogue.timeout_s,
            seed=self.config.provider.seed,
            agent="dialogue",
            prompt_id=PROMPT_VERSION,
            max_attempts=self.config.provider.max_attempts,
            validate=validate,
        )
        if result is None:
            return None
        speaker = persona.display_name or character.display_name
        return (speaker, result)

    def _persona_json(self, persona: PersonaDef) -> str:
        payload = persona.model_dump(mode="json")
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        limit = self.config.dialogue.max_persona_chars
        if len(encoded) <= limit:
            return encoded
        return encoded[: max(0, limit - 1)] + "…"


__all__ = ["LLMDialogue", "PROMPT_VERSION"]
