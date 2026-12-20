"""LLM-парсер: свободный текст → проверенные `Intent`.

Пайплайн: локальные проверки → grounding + JSON-схема → вызов → envelope →
Pydantic → канонизация ID → повторная проверка реестром. Ошибка парсера — это
`ParseError`; состояние игры не трогается.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from agents.client import LLMClient
from agents.errors import LLMError, LLMResponseError, LLMTimeout, LLMUnavailable
from agents.grounding import parser_grounding
from agents.schema import parser_schema
from agents.types import LLMMessage, LLMRequest
from engine.config import LLMConfig, Rules
from engine.context import TurnContext
from engine.intents import (
    BuyIntent,
    ConsumeIntent,
    ExamineIntent,
    HelpIntent,
    Intent,
    InventoryIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    parse_intent,
)
from engine.registry import Registry
from parser.protocol import ParseError

T = TypeVar("T")

PROMPT_VERSION = "parser.v1"
_PROMPT_DIR = Path(__file__).with_name("prompts")
_FREE_ACTIONS: dict[str, type[BaseModel]] = {
    "статус": StatusIntent,
    "status": StatusIntent,
    "помощь": HelpIntent,
    "help": HelpIntent,
    "инвентарь": InventoryIntent,
    "inventory": InventoryIntent,
}
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_PREPOSITIONS = frozenset(
    {
        "в", "во", "на", "к", "ко", "до", "из", "от", "у", "с", "со",
        "to", "at", "with", "from", "in", "on",
    }
)
_OPTION_VERBS = {
    "идти": "идти",
    "иду": "идти",
    "пойду": "идти",
    "пойти": "идти",
    "пойдём": "идти",
    "пойдем": "идти",
    "go": "идти",
    "travel": "идти",
    "поговорить": "поговорить",
    "поговори": "поговорить",
    "говорить": "поговорить",
    "сказать": "поговорить",
    "talk": "поговорить",
    "speak": "поговорить",
    "осмотреть": "осмотреть",
    "осмотри": "осмотреть",
    "посмотреть": "осмотреть",
    "посмотри": "осмотреть",
    "examine": "осмотреть",
    "inspect": "осмотреть",
    "купить": "купить",
    "купи": "купить",
    "buy": "купить",
    "съесть": "съесть",
    "съешь": "съесть",
    "eat": "съесть",
    "выпить": "выпить",
    "выпей": "выпить",
    "drink": "выпить",
    "использовать": "использовать",
    "используй": "использовать",
    "use": "использовать",
    "ждать": "ждать",
    "подождать": "ждать",
    "подожди": "ждать",
    "wait": "ждать",
}
_OPTION_STANDALONE = {
    "осмотреться": "осмотреться",
    "осмотрись": "осмотреться",
    "осмотретьсь": "осмотреться",
    "оглядеться": "осмотреться",
    "оглянись": "осмотреться",
    "look": "осмотреться",
    "инвентарь": "инвентарь",
    "сумка": "инвентарь",
    "вещи": "инвентарь",
    "inventory": "инвентарь",
    "inv": "инвентарь",
    "статус": "статус",
    "состояние": "статус",
    "status": "статус",
    "помощь": "помощь",
    "команды": "помощь",
    "help": "помощь",
}


class _EnvelopeError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    options: list[str] = []


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intents: list[Any] = []
    error: _EnvelopeError | None = None


class _ReplyError(Exception):
    """Ответ модели не прошёл проверку; его можно попробовать починить."""


class LLMParser:
    """Реализация `CommandParser` поверх OpenAI-совместимого клиента."""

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
        self.schema = parser_schema(registry, rules)
        self.system_prompt = (_PROMPT_DIR / "parser_system.md").read_text(
            encoding="utf-8"
        ).strip()

    def parse(self, text: str, ctx: TurnContext) -> list[Intent]:
        raw = text.strip()
        if not raw:
            raise ParseError("empty_command", "Пустая команда.")
        if len(raw) > self.config.parser.max_input_chars:
            raise ParseError(
                "input_too_long",
                f"Слишком длинная команда: максимум {self.config.parser.max_input_chars} символов.",
                ["сформулируй короче"],
            )
        free = self._free_action(raw)
        if free is not None:
            return [free]

        schema = self.schema
        context = parser_grounding(self.registry, ctx, self.rules)
        base_messages = (
            LLMMessage("system", self.system_prompt),
            LLMMessage("user", self._user_message(context, raw)),
        )
        messages = base_messages
        last: Exception | None = None
        attempts = self.config.provider.max_attempts
        for attempt in range(1, attempts + 1):
            request = LLMRequest(
                messages=messages,
                schema=schema,
                temperature=self.config.provider.temperature,
                max_tokens=self.config.parser.max_tokens,
                timeout_s=self.config.parser.timeout_s,
                seed=self.config.provider.seed,
                agent="parser",
                attempt=attempt,
                prompt_id=PROMPT_VERSION,
            )
            try:
                result = self.client.complete(request)
            except LLMError as exc:
                last = exc
                if attempt < attempts and exc.retryable:
                    continue
                raise self._error_from_llm(exc, ctx) from exc
            try:
                return self._validate(result.content, ctx)
            except ParseError:
                raise
            except _ReplyError as exc:
                last = exc
                if attempt >= attempts:
                    break
                messages = base_messages + (
                    LLMMessage("assistant", _short(result.content, 4000)),
                    LLMMessage("user", self._repair_message(str(exc))),
                )
        if isinstance(last, LLMError):
            raise self._error_from_llm(last, ctx) from last
        raise ParseError(
            "llm_invalid_response",
            "Модель не вернула допустимое действие. Попробуй переформулировать.",
            self._options(ctx),
        )

    # ------------------------------------------------------------- локальное
    def _free_action(self, text: str) -> Intent | None:
        if not self.config.parser.free_actions:
            return None
        normalized = _NON_WORD_RE.sub(" ", text.replace("ё", "е").replace("Ё", "Е").casefold())
        normalized = _SPACES_RE.sub(" ", normalized).strip()
        intent_type = _FREE_ACTIONS.get(normalized)
        if intent_type is None:
            return None
        return intent_type(source="rules")

    def _user_message(self, context: dict[str, Any], text: str) -> str:
        payload = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        return f"CONTEXT:\n{payload}\n\nCOMMAND:\n{text}"

    def _repair_message(self, error: str) -> str:
        return (
            f"Предыдущий JSON не прошёл проверку: {_short(error, 600)}.\n"
            "Верни ИСПРАВЛЕННЫЙ JSON по той же схеме. "
            "Используй только ID из CONTEXT. Без markdown и пояснений."
        )

    # ------------------------------------------------------------- валидация
    def _validate(self, content: str, ctx: TurnContext) -> list[Intent]:
        text = _strip_fences(content)
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _ReplyError(f"невалидный JSON: {exc.msg}") from exc
        try:
            envelope = _Envelope.model_validate(payload)
        except ValidationError as exc:
            raise _ReplyError(_first_validation_error(exc)) from exc
        if envelope.error is not None:
            options = self._safe_options(envelope.error.options, ctx)
            raise ParseError(
                _safe_code(envelope.error.code),
                _safe_message(envelope.error.message),
                options or self._options(ctx),
            )
        if not envelope.intents:
            raise _ReplyError("пустой список intents без error")
        limit = self.rules.parser.macro_max_intents
        if len(envelope.intents) > limit:
            raise _ReplyError(f"слишком много интентов: максимум {limit}")
        result: list[Intent] = []
        for index, raw in enumerate(envelope.intents, start=1):
            if not isinstance(raw, dict):
                raise _ReplyError(f"интент {index}: ожидался объект")
            try:
                normalized = self._canonicalize(raw, index)
                intent = parse_intent({**normalized, "source": "llm"})
            except ValidationError as exc:
                raise _ReplyError(
                    f"интент {index}: {_first_validation_error(exc)}"
                ) from exc
            self._check_semantics(intent, index)
            result.append(intent)
        return result

    def _canonicalize(self, raw: dict[str, Any], index: int) -> dict[str, Any]:
        action = raw.get("action")
        if not isinstance(action, str) or not action:
            raise _ReplyError(f"интент {index}: нет action")
        data = dict(raw)
        if action == "travel":
            data["destination"] = self._required_id(
                data.get("destination"), self.registry.find_location, "локация", index
            )
        elif action == "talk":
            data["target"] = self._required_id(
                data.get("target"), self.registry.find_character, "NPC", index
            )
        elif action == "buy":
            raw_item = data.get("item")
            if not isinstance(raw_item, str) or not raw_item.strip():
                raise _ReplyError(f"интент {index}: не указан предмет")
            found_item = self.registry.find_item(raw_item)
            data["item"] = found_item.id if found_item is not None else raw_item.strip()
            vendor = data.get("vendor")
            if vendor is not None:
                data["vendor"] = self._required_id(
                    vendor, self.registry.find_character, "продавец", index
                )
        elif action == "consume":
            data["item"] = self._required_id(
                data.get("item"), self.registry.find_item, "предмет", index
            )
        elif action == "examine":
            target = data.get("target")
            if not isinstance(target, str) or not target.strip():
                raise _ReplyError(f"интент {index}: пустая цель осмотра")
            found = (
                self.registry.find_character(target)
                or self.registry.find_item(target)
                or self.registry.find_location(target)
            )
            if found is not None:
                data["target"] = found.id
        return data

    def _required_id(
        self,
        value: Any,
        finder: Callable[[str], T | None],
        label: str,
        index: int,
    ) -> str:
        if not isinstance(value, str) or not value.strip():
            raise _ReplyError(f"интент {index}: не указан {label}")
        found = finder(value)
        if found is None:
            raise _ReplyError(f"интент {index}: неизвестный {label} {value!r}")
        identifier = getattr(found, "id", None)
        if not isinstance(identifier, str) or not identifier:
            raise _ReplyError(f"интент {index}: у {label} нет ID")
        return identifier

    def _check_semantics(self, intent: Intent, index: int) -> None:
        if isinstance(intent, TravelIntent):
            if intent.destination not in self.registry.active_locations:
                raise _ReplyError(
                    f"интент {index}: локация {intent.destination!r} не входит в активный срез"
                )
        elif isinstance(intent, TalkIntent):
            if intent.target not in self.registry.characters:
                raise _ReplyError(f"интент {index}: NPC {intent.target!r} отсутствует в реестре")
        elif isinstance(intent, BuyIntent):
            if intent.vendor is not None and intent.vendor not in self.registry.characters:
                raise _ReplyError(f"интент {index}: продавец {intent.vendor!r} отсутствует в реестре")
        elif isinstance(intent, ConsumeIntent):
            if intent.item not in self.registry.items:
                raise _ReplyError(f"интент {index}: предмет {intent.item!r} отсутствует в реестре")
        elif isinstance(intent, ExamineIntent):
            if not intent.target.strip():
                raise _ReplyError(f"интент {index}: пустая цель осмотра")

    # ------------------------------------------------------------- ошибки
    def _error_from_llm(self, exc: LLMError, ctx: TurnContext) -> ParseError:
        if isinstance(exc, LLMTimeout):
            return ParseError(
                "llm_timeout",
                "Модель не ответила вовремя. Попробуй ещё раз.",
                self._options(ctx),
            )
        if isinstance(exc, LLMUnavailable):
            return ParseError(
                "llm_unavailable",
                "Нет связи с моделью. Проверь, что сервер запущен.",
                self._options(ctx),
            )
        if isinstance(exc, LLMResponseError):
            return ParseError(
                "llm_invalid_response",
                "Модель вернула некорректный ответ. Попробуй переформулировать.",
                self._options(ctx),
            )
        return ParseError(
            "llm_unavailable",
            "Модель недоступна. Проверь сервер и настройки.",
            self._options(ctx),
        )

    def _options(self, ctx: TurnContext) -> list[str]:
        options = [f"поговорить с {npc.display_name}" for npc in ctx.present_npcs[:3]]
        for exit_def in ctx.exits[:3]:
            dest = self.registry.locations.get(exit_def.destination)
            if dest is not None:
                options.append(f"идти {_place_option(dest)}")
        if not options:
            options = ["осмотреться", "инвентарь", "статус"]
        return options[:6]

    def _safe_options(self, values: list[str], ctx: TurnContext) -> list[str]:
        result: list[str] = []
        for value in values:
            option = self._normalize_option(value, ctx)
            if option is not None and option not in result:
                result.append(option)
            if len(result) >= 6:
                break
        return result

    def _normalize_option(self, value: str, ctx: TurnContext) -> str | None:
        raw = " ".join(str(value).split()).strip(" .,:;!?«»\"'()[]")
        if not raw:
            return None
        lowered = raw.replace("ё", "е").replace("Ё", "Е").casefold()
        if lowered in _OPTION_STANDALONE:
            return _OPTION_STANDALONE[lowered]
        tokens = lowered.split()
        head = tokens[0].rstrip(",;:")
        rest = " ".join(tokens[1:]).strip()
        if head == "look":
            if rest.startswith(("at ", "на ")):
                target = _strip_prepositions(rest)
                return self._examine_option(target, ctx)
            return "осмотреться"
        verb = _OPTION_VERBS.get(head)
        if verb is not None:
            return self._normalize_verb_option(verb, rest, raw, ctx)
        found_location = self.registry.find_location(raw)
        if found_location is not None:
            return self._travel_option(found_location, ctx)
        found_character = self._find_character(raw)
        if found_character is not None and any(
            npc.id == found_character.id for npc in ctx.present_npcs
        ):
            return f"поговорить с {found_character.display_name}"
        found_item = self.registry.find_item(raw)
        if found_item is not None:
            return f"купить {found_item.aliases[0] if found_item.aliases else found_item.display_name}"
        return None

    def _normalize_verb_option(
        self,
        verb: str,
        rest: str,
        raw: str,
        ctx: TurnContext,
    ) -> str | None:
        if verb == "осмотреться":
            if rest.startswith(("на ", "at ")):
                return f"осмотреть {rest.split(' ', 1)[1].strip()}".strip()
            return "осмотреться"
        if verb == "идти":
            location = self._find_location(rest) if rest else None
            if location is None and not rest:
                location = self._first_exit_location(ctx)
            if location is not None:
                return self._travel_option(location, ctx)
            return None
        if verb == "поговорить":
            target = _strip_prepositions(rest)
            target = target.split(" о ", 1)[0].split(" про ", 1)[0].strip()
            character = self._find_character(target) if target else None
            if character is None and not target:
                character = ctx.present_npcs[0] if ctx.present_npcs else None
            if character is not None and any(
                npc.id == character.id for npc in ctx.present_npcs
            ):
                return f"поговорить с {character.display_name}"
            return None
        if verb == "осмотреть":
            return self._examine_option(_strip_prepositions(rest), ctx)
        if verb == "купить":
            return f"купить {rest}" if rest else None
        if verb in {"съесть", "выпить", "использовать"}:
            return f"{verb} {rest}" if rest else None
        if verb == "ждать":
            return f"ждать {rest}" if rest else "ждать 10 минут"
        return None

    def _examine_option(self, target: str, ctx: TurnContext) -> str | None:
        if not target:
            return "осмотреться"
        found_character = self._find_character(target)
        if found_character is not None and any(
            npc.id == found_character.id for npc in ctx.present_npcs
        ):
            return f"осмотреть {found_character.display_name}"
        found_item = self.registry.find_item(target)
        if found_item is not None and any(
            stack.item_id == found_item.id for stack in ctx.inventory
        ):
            return f"осмотреть {found_item.aliases[0] if found_item.aliases else found_item.display_name}"
        found_location = self.registry.find_location(target)
        if found_location is not None and found_location.id == ctx.location.id:
            return f"осмотреть {found_location.display_name}"
        # Неизвестная или отсутствующая цель не должна становиться
        # нерабочей подсказкой; «осмотреться» всегда валидно.
        return "осмотреться"

    def _find_location(self, text: str):
        if not text:
            return None
        candidates = _reference_forms(text)
        for candidate in candidates:
            found = self.registry.find_location(candidate)
            if found is not None:
                return found
        for token in text.split():
            for candidate in _reference_forms(token):
                found = self.registry.find_location(candidate)
                if found is not None:
                    return found
        return None

    def _travel_option(self, location, ctx: TurnContext) -> str | None:
        """Готовая команда перехода: сам выход или первый шаг маршрута."""

        if location.id == ctx.location.id:
            return None
        if any(
            exit_def.destination == location.id and not exit_def.locked
            for exit_def in ctx.exits
        ):
            return f"идти {_place_option(location)}"
        for first in ctx.exits:
            if first.locked:
                continue
            middle = self.registry.locations.get(first.destination)
            if middle is None:
                continue
            if any(
                second.destination == location.id and not second.locked
                for second in middle.exits
            ):
                return f"идти {_place_option(middle)}"
        return None

    def _first_exit_location(self, ctx: TurnContext):
        for exit_def in ctx.exits:
            location = self.registry.locations.get(exit_def.destination)
            if location is not None:
                return location
        return None

    def _find_character(self, text: str):
        if not text:
            return None
        found = self.registry.find_character(text)
        if found is not None:
            return found
        last = text.split()[-1]
        for suffix in ("ом", "ем", "ой", "ей", "у", "ю", "а", "я", "ью", "е"):
            if len(last) > len(suffix) + 2 and last.endswith(suffix):
                stem = last[: -len(suffix)]
                head = text[: len(text) - len(last)]
                candidate = head + stem
                found = self.registry.find_character(candidate)
                if found is not None:
                    return found
        return None


def _strip_fences(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = _JSON_FENCE_RE.sub("", text)
        text = _JSON_FENCE_RE.sub("", text).strip()
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    return text


def _safe_code(value: str) -> str:
    code = value.strip()
    return code if _ERROR_CODE_RE.match(code) else "llm_unclear"


def _safe_message(value: str) -> str:
    message = _short(" ".join(value.split()), 300)
    return message or "Не удалось разобрать команду."


def _declension_variants(word: str) -> list[str]:
    if len(word) < 4:
        return []
    variants: list[str] = []
    if word.endswith("ью"):
        variants.append(word[:-2] + "ья")
    elif word.endswith("ию"):
        variants.append(word[:-2] + "ия")
    elif word.endswith("ую"):
        variants.append(word[:-2] + "ая")
    elif word.endswith("ю"):
        variants.append(word[:-1] + "я")
    elif word.endswith("у"):
        variants.append(word[:-1] + "а")
    elif word.endswith("ом"):
        variants.append(word[:-2])
    elif word.endswith("ем"):
        variants.append(word[:-2] + "ь")
    elif word.endswith("ой"):
        variants.append(word[:-2] + "а")
    elif word.endswith("а"):
        variants.append(word[:-1])
    elif word.endswith("я"):
        variants.append(word[:-1] + "ь")
    elif word.endswith("ьи"):
        variants.append(word[:-2] + "ья")
    elif word.endswith("и"):
        variants.extend([word[:-1] + "а", word[:-1] + "ь", word[:-1] + "я"])
    elif word.endswith("е"):
        variants.append(word[:-1])
    return variants


def _reference_forms(text: str) -> list[str]:
    """Формы для резолва: как есть, без предлога и простые падежи последнего слова."""

    raw = " ".join(text.split())
    if not raw:
        return []
    forms = [raw]
    stripped = _strip_prepositions(raw)
    if stripped and stripped not in forms:
        forms.append(stripped)
    for form in list(forms):
        head, separator, last = form.rpartition(" ")
        for variant in _declension_variants(last):
            expanded = (head + separator + variant) if separator else variant
            if expanded not in forms:
                forms.append(expanded)
    return forms


def _strip_prepositions(text: str) -> str:
    tokens = text.split()
    while tokens and tokens[0] in _PREPOSITIONS:
        tokens = tokens[1:]
    return " ".join(tokens).strip()


def _place_option(location) -> str:
    if location.aliases:
        return location.aliases[0]
    return location.display_name


def _first_validation_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"])
    message = str(error["msg"])
    return f"{location}: {message}" if location else message


def _short(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "…"


__all__ = ["LLMParser", "PROMPT_VERSION"]
