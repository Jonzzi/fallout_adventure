"""Детерминированный текстовый парсер sprint 1.

Поддерживает русские и английские формы, простые падежные варианты названий
и макросы через `;` или перевод строки. Парсер только собирает интенты:
торговлю, присутствие и смерть окончательно проверяет движок.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable, TypeVar

from engine.context import TurnContext
from engine.intents import (
    BuyIntent,
    ConsumeIntent,
    ExamineIntent,
    HelpIntent,
    Intent,
    InventoryIntent,
    LookIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    WaitIntent,
)
from engine.registry import ExitDef, Registry

from parser.protocol import ParseError

T = TypeVar("T")

_SPLIT_RE = re.compile(r"[;\n]+")
_CLEAN_RE = re.compile(r"[^\w\s:\-]", re.UNICODE)
_SPACES_RE = re.compile(r"\s+")
_QUANTITY_SUFFIX_RE = re.compile(r"^[xх](\d+)$")
_INT_RE = re.compile(r"^\d+$")

_PREPOSITIONS = frozenset(
    {
        "на",
        "в",
        "во",
        "к",
        "ко",
        "до",
        "из",
        "от",
        "с",
        "со",
        "to",
        "into",
        "at",
        "from",
        "with",
    }
)

_TRAVEL_VERBS = frozenset({"идти", "пойти", "go", "выйти", "выход", "exit"})
_TALK_VERBS = frozenset({"поговорить", "говорить", "talk", "speak"})
_BUY_VERBS = frozenset({"купить", "buy"})
_CONSUME_VERBS = frozenset(
    {"съесть", "выпить", "использовать", "eat", "drink", "use", "consume"}
)
_WAIT_VERBS = frozenset({"ждать", "wait"})
_INVENTORY_VERBS = frozenset({"инвентарь", "сумка", "вещи", "inventory", "inv"})
_STATUS_VERBS = frozenset({"статус", "состояние", "status"})
_HELP_VERBS = frozenset({"помощь", "команды", "help", "?"})
_LOOK_VERBS = frozenset({"осмотреться", "оглядеться", "look"})
_EXAMINE_VERBS = frozenset({"осмотреть", "рассмотреть", "examine", "inspect"})

_HOUR_UNITS = frozenset({"час", "часа", "часов", "ч", "hour", "hours", "h"})
_MINUTE_UNITS = frozenset(
    {"минута", "минуту", "минуты", "минут", "мин", "м", "minute", "minutes", "min", "m"}
)
_TOPIC_MARKERS = frozenset({"о", "об", "обо", "про", "about"})
_VENDOR_MARKERS = ("у", "from")

_COMMAND_OPTIONS = (
    "осмотреться",
    "осмотреть <цель>",
    "идти <место>",
    "поговорить с <кто>",
    "купить <товар> [у <кто>]",
    "съесть/выпить <предмет>",
    "ждать <N> минут",
    "инвентарь",
    "статус",
    "помощь",
)


def _clean(text: str) -> str:
    """Регистр, ё и пунктуация не должны влиять на разбор."""

    lowered = text.replace("ё", "е").replace("Ё", "Е").casefold()
    stripped = _CLEAN_RE.sub(" ", lowered)
    return _SPACES_RE.sub(" ", stripped).strip()


def _declension_variants(word: str) -> list[str]:
    """Небольшой набор форм для названий: «Скамью» → «Скамья», «лапшу» → «лапша»."""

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


def _last_word_forms(reference: str) -> list[str]:
    head, separator, last = reference.rpartition(" ")
    if not separator:
        return _declension_variants(reference)
    return [head + separator + variant for variant in _declension_variants(last)]


def _reference_forms(reference: str) -> list[str]:
    """Кандидаты для резолва: как есть, без предлога, затем простые падежи."""

    cleaned = _clean(reference)
    if not cleaned:
        return []
    forms: list[str] = [cleaned]
    first, _, rest = cleaned.partition(" ")
    if rest and first in _PREPOSITIONS:
        forms.append(rest)
    for form in list(forms):
        forms.extend(_last_word_forms(form))
    unique: list[str] = []
    for form in forms:
        if form and form not in unique:
            unique.append(form)
    return unique


def _strip_leading(reference: str, markers: Iterable[str]) -> str:
    tokens = reference.split()
    if tokens and tokens[0] in markers:
        tokens = tokens[1:]
    return " ".join(tokens)


class RuleCommandParser:
    """Детерминированная реализация `parser.protocol.CommandParser`."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    # ------------------------------------------------------------------ вход
    def parse(self, text: str, ctx: TurnContext) -> list[Intent]:
        segments = [segment.strip() for segment in _SPLIT_RE.split(text) if segment.strip()]
        if not segments:
            raise ParseError(
                "empty_command",
                "Введите команду.",
                _COMMAND_OPTIONS,
            )
        return [self._parse_segment(segment, ctx) for segment in segments]

    # --------------------------------------------------------------- команды
    def _parse_segment(self, segment: str, ctx: TurnContext) -> Intent:
        if segment.strip() in {"?", "？"}:
            return HelpIntent()

        cleaned = _clean(segment)
        if not cleaned:
            raise ParseError(
                "unknown_command",
                f"Не понимаю команду «{segment}».",
                _COMMAND_OPTIONS,
            )
        verb, _, rest = cleaned.partition(" ")
        rest = rest.strip()

        if verb in _LOOK_VERBS:
            if verb == "look" and rest.startswith(("at ", "на ")):
                return self._examine(rest, ctx)
            return LookIntent()

        if verb in _EXAMINE_VERBS:
            if verb == "осмотреть" and not rest:
                return LookIntent()
            return self._examine(rest, ctx)

        if verb in _TRAVEL_VERBS:
            return self._travel(rest, ctx)

        if verb in _TALK_VERBS:
            return self._talk(rest, ctx)

        if verb in _BUY_VERBS:
            return self._buy(rest, ctx)

        if verb in _CONSUME_VERBS:
            return self._consume(rest, ctx)

        if verb in _WAIT_VERBS:
            return self._wait(rest)

        if verb in _INVENTORY_VERBS and not rest:
            return InventoryIntent()

        if verb in _STATUS_VERBS and not rest:
            return StatusIntent()

        if verb in _HELP_VERBS and not rest:
            return HelpIntent()

        raise ParseError(
            "unknown_command",
            f"Не понимаю команду «{segment}».",
            _COMMAND_OPTIONS,
        )

    def _travel(self, rest: str, ctx: TurnContext) -> TravelIntent:
        exits = list(ctx.exits)
        if not rest:
            if len(exits) == 1:
                return TravelIntent(destination=exits[0].destination)
            if not exits:
                raise ParseError("no_exit", "Отсюда нет выхода.")
            raise ParseError(
                "destination_required",
                "Куда идти?",
                [self._exit_option(exit_def) for exit_def in exits],
            )

        location = self._resolve(rest, self.registry.find_location)
        options = [self._exit_option(exit_def) for exit_def in exits]
        if location is None:
            raise ParseError(
                "unknown_destination",
                f"Не знаю места «{rest}».",
                options,
            )
        if location.id == ctx.location.id:
            raise ParseError(
                "already_here",
                f"Вы уже в «{location.display_name}».",
                options,
            )
        exit_def = next(
            (candidate for candidate in exits if candidate.destination == location.id),
            None,
        )
        if exit_def is None:
            routes = self._route_exits(exits, location.id)
            if routes:
                route_names = ", ".join(
                    f"«{self.registry.locations[route.destination].display_name}»"
                    for route in routes
                    if route.destination in self.registry.locations
                )
                raise ParseError(
                    "no_exit",
                    f"Отсюда нет пути в «{location.display_name}» напрямую. "
                    f"Можно пройти через: {route_names}.",
                    [self._exit_option(route) for route in routes],
                )
            raise ParseError(
                "no_exit",
                f"Отсюда нет пути в «{location.display_name}».",
                options,
            )
        if exit_def.locked:
            raise ParseError(
                "exit_locked",
                f"Выход заперт: {exit_def.label}.",
                options,
            )
        return TravelIntent(destination=location.id)

    def _talk(self, rest: str, ctx: TurnContext) -> TalkIntent:
        rest = _strip_leading(rest, {"с", "со", "to", "with"})
        target_text, topic = self._split_topic(rest)
        if not target_text:
            raise ParseError(
                "target_required",
                "С кем поговорить?",
                [character.display_name for character in ctx.present_npcs],
            )
        character = self._resolve(target_text, self.registry.find_character)
        target = character.id if character is not None else target_text
        return TalkIntent(target=target, topic=topic)

    def _buy(self, rest: str, ctx: TurnContext) -> BuyIntent:
        if not rest:
            raise ParseError(
                "item_required",
                "Что купить?",
                self._stock_options(ctx),
            )
        item_text, vendor_text = self._split_vendor(rest)
        item_text, quantity = self._take_quantity(item_text)
        if not item_text:
            raise ParseError("item_required", "Что купить?", self._stock_options(ctx))
        item = self._resolve(item_text, self.registry.find_item)
        vendor = None
        if vendor_text:
            character = self._resolve(vendor_text, self.registry.find_character)
            vendor = character.id if character is not None else vendor_text
        return BuyIntent(
            item=item.id if item is not None else item_text,
            vendor=vendor,
            quantity=quantity,
        )

    def _consume(self, rest: str, ctx: TurnContext) -> ConsumeIntent:
        rest = _strip_leading(rest, {"с", "the"})
        if not rest:
            raise ParseError(
                "item_required",
                "Что съесть или выпить?",
                self._inventory_options(ctx),
            )
        item = self._resolve(rest, self.registry.find_item)
        return ConsumeIntent(item=item.id if item is not None else rest)

    def _examine(self, rest: str, ctx: TurnContext) -> ExamineIntent:
        rest = _strip_leading(rest, {"на", "в", "at", "the"})
        if not rest:
            raise ParseError(
                "target_required",
                "Что осмотреть?",
                self._scene_options(ctx),
            )
        present = {character.id for character in ctx.present_npcs}
        character = self._resolve(rest, self.registry.find_character)
        if character is not None and character.id in present:
            return ExamineIntent(target=character.id)
        item = self._resolve(rest, self.registry.find_item)
        if item is not None and any(stack.item_id == item.id for stack in ctx.inventory):
            return ExamineIntent(target=item.id)
        location = self._resolve(rest, self.registry.find_location)
        if location is not None and location.id == ctx.location.id:
            return ExamineIntent(target=location.id)
        if character is not None:
            return ExamineIntent(target=character.id)
        if item is not None:
            return ExamineIntent(target=item.id)
        if location is not None:
            return ExamineIntent(target=location.id)
        return ExamineIntent(target=rest)

    def _wait(self, rest: str) -> WaitIntent:
        tokens = rest.split()
        if not tokens or not _INT_RE.match(tokens[0]):
            raise ParseError(
                "invalid_wait",
                "Сколько ждать? Например: «ждать 30 минут».",
                ["ждать 30 минут", "ждать 1 час"],
            )
        amount = int(tokens[0])
        unit = " ".join(tokens[1:])
        if unit in _HOUR_UNITS:
            minutes = amount * 60
        elif unit in _MINUTE_UNITS or not unit:
            minutes = amount
        else:
            raise ParseError(
                "invalid_wait",
                f"Не понимаю единицу времени «{unit}».",
                ["ждать <N> минут", "ждать <N> часов"],
            )
        if minutes < 1:
            raise ParseError(
                "invalid_wait",
                "Ждать можно только положительное число минут.",
                ["ждать 30 минут"],
            )
        return WaitIntent(minutes=minutes)

    # ------------------------------------------------------------- служебное
    def _resolve(
        self,
        reference: str,
        finder: Callable[[str], T | None],
    ) -> T | None:
        for form in _reference_forms(reference):
            found = finder(form)
            if found is not None:
                return found
        return None

    def _split_topic(self, text: str) -> tuple[str, str | None]:
        tokens = text.split()
        for index, token in enumerate(tokens):
            if token in _TOPIC_MARKERS and index > 0 and index < len(tokens) - 1:
                return " ".join(tokens[:index]), " ".join(tokens[index + 1 :])
        return text, None

    def _split_vendor(self, text: str) -> tuple[str, str | None]:
        tokens = text.split()
        for marker in _VENDOR_MARKERS:
            if marker in tokens:
                index = tokens.index(marker)
                if index > 0 and index < len(tokens) - 1:
                    return " ".join(tokens[:index]), " ".join(tokens[index + 1 :])
        return text, None

    def _take_quantity(self, text: str) -> tuple[str, int]:
        tokens = text.split()
        quantity = 1
        if tokens and _INT_RE.match(tokens[0]):
            quantity = int(tokens[0])
            tokens = tokens[1:]
        elif tokens:
            suffix = _QUANTITY_SUFFIX_RE.match(tokens[-1])
            if suffix is not None:
                quantity = int(suffix.group(1))
                tokens = tokens[:-1]
        if quantity < 1:
            raise ParseError(
                "invalid_quantity",
                "Количество должно быть больше нуля.",
                ["купить <товар>"],
            )
        return " ".join(tokens), quantity

    def _exit_option(self, exit_def: ExitDef) -> str:
        destination = self.registry.locations.get(exit_def.destination)
        name = destination.display_name if destination is not None else exit_def.destination
        return f"{exit_def.label} ({name})"

    def _route_exits(
        self, exits: list[ExitDef], destination_id: str
    ) -> list[ExitDef]:
        routes: list[ExitDef] = []
        seen: set[str] = set()
        active = set(self.registry.active_locations)
        for first in exits:
            if first.locked or first.destination == destination_id:
                continue
            middle = self.registry.locations.get(first.destination)
            if middle is None or middle.id in seen:
                continue
            if any(
                second.destination == destination_id
                and second.destination in active
                and not second.locked
                for second in middle.exits
            ):
                seen.add(middle.id)
                routes.append(first)
        return routes

    def _stock_options(self, ctx: TurnContext) -> list[str]:
        names: list[str] = []
        for vendor in ctx.present_npcs:
            for item_id in vendor.sells:
                item = self.registry.items.get(item_id)
                if item is not None and item.display_name not in names:
                    names.append(item.display_name)
        return names

    def _inventory_options(self, ctx: TurnContext) -> list[str]:
        names: list[str] = []
        for stack in ctx.inventory:
            item = self.registry.items.get(stack.item_id)
            if item is not None:
                names.append(f"{item.display_name} ×{stack.quantity}")
        return names

    def _scene_options(self, ctx: TurnContext) -> list[str]:
        names = [character.display_name for character in ctx.present_npcs]
        names.extend(self._inventory_options(ctx))
        names.append(ctx.location.display_name)
        return names


__all__ = ["RuleCommandParser"]
