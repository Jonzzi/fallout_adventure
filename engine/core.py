"""Детерминированное ядро: единственный писатель состояния.

Один макрос — одна транзакция. Движок работает на глубокой копии, а коммит
заменяет ссылку ровно один раз. Отказ не оставляет частичных изменений.
Смерть — особый случай: она коммитится немедленно и не откатывается.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence

from engine.config import Economy, Rules, Settings
from engine.context import TurnContext
from engine.event_log import EventLog
from engine.intents import (
    BuyIntent,
    Change,
    ConsumeIntent,
    EngineResponse,
    ErrorInfo,
    ExamineIntent,
    GameEvent,
    HelpIntent,
    Intent,
    InventoryIntent,
    LookIntent,
    StatusIntent,
    TalkIntent,
    TravelIntent,
    WaitIntent,
)
from engine.registry import CharacterDef, ExitDef, ItemDef, LocationDef, Registry
from engine.schedules import MINUTES_PER_DAY, entry_at, present_characters
from engine.state import (
    SCHEMA_VERSION,
    GameClock,
    GameOverState,
    GameState,
    InventoryItem,
    Needs,
    NpcDynamicState,
    PlayerState,
)

FREE_ACTIONS = frozenset({"status", "help"})
_CLOTHING_OUTFIT = frozenset({"outfit", "body", "armor"})
_CLOTHING_HEAD = frozenset({"headwear", "head", "hat", "helmet"})
_SLOT_NAMES = {"outfit": "одежда", "head": "голова", "weapon": "оружие"}

# Динамическая заметка sprint 1. Когда появится слой overlays пака, текст
# переедет туда; состояние уже хранится флагом, а не в описании локации.
_PUBLICK_ID = "base_dc:loc_publick_occurrences"
_PRESS_BROKEN_NOTE = "Печатный станок молчит: ремонт не закончен."

_EPILOGUES = {
    "health_zero": "Тело сдалось раньше воли. Город продолжит шуметь без неё.",
    "need_lethal": "Голод, жажда или усталость оказались сильнее. История обрывается здесь.",
    "core_zero": "Воля погасла. Пайпер больше не поднимется на этот этаж.",
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class _RouteExit:
    exit_def: ExitDef
    option: str


def _snapshot(state: GameState) -> dict[str, Any]:
    """Плоский срез для diff: то, что действительно важно UI и тестам."""

    player = state.player
    needs = player.needs
    return {
        "location": player.location,
        "time": state.clock.iso(),
        "turn": state.turn,
        "core_strength": round(player.core_strength, 1),
        "needs.hunger": round(needs.hunger, 1),
        "needs.thirst": round(needs.thirst, 1),
        "needs.fatigue": round(needs.fatigue, 1),
        "needs.radiation": round(needs.radiation, 1),
        "needs.health": round(needs.health, 1),
        "caps": player.caps,
        "inventory": dict(sorted((item.item_id, item.quantity) for item in player.inventory)),
        "world_flags": dict(sorted(state.world_flags.items())),
        "game_over": state.game_over.reason if state.game_over is not None else None,
    }


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Change]:
    return {
        key: Change(before=before.get(key), after=after.get(key))
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    }


class Engine:
    """Транзакционный движок. Состояние меняется только через `handle*`."""

    def __init__(
        self,
        registry: Registry,
        settings: Settings,
        rules: Rules,
        economy: Economy,
        state: GameState,
        log: EventLog,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.rules = rules
        self.economy = economy
        self.log = log
        self._validate_state(state)
        self._state = state.model_copy(deep=True)

    # ------------------------------------------------------------------ сборка
    @classmethod
    def create(
        cls,
        registry: Registry,
        settings: Settings,
        rules: Rules,
        economy: Economy,
        log: EventLog | None = None,
        *,
        session_id: str | None = None,
        save_id: str | None = None,
        rng_seed: int | None = None,
    ) -> "Engine":
        """Собрать стартовое состояние. Единственная точка инициализации."""

        start_location = registry.locations.get(rules.start.location)
        if start_location is None:
            raise ValueError(f"стартовая локация отсутствует в реестре: {rules.start.location!r}")
        if start_location.id not in settings.sprint.locations:
            raise ValueError(
                f"стартовая локация не входит в активный срез: {start_location.id!r}"
            )

        if log is not None and session_id is not None and log.session_id != session_id:
            raise ValueError("session_id не совпадает с session_id журнала")
        if session_id is None:
            session_id = log.session_id if log is not None else uuid.uuid4().hex[:12]
        if save_id is None:
            save_id = uuid.uuid4().hex[:12]
        if rng_seed is None:
            rng_seed = int(uuid.uuid4().hex, 16)

        start_moment = rules.start.moment
        clock = GameClock(
            moment=start_moment,
            day_start_hour=rules.time.day_start_hour,
            night_start_hour=rules.time.night_start_hour,
            season_by_month=dict(rules.time.season_by_month),
        )

        inventory: list[InventoryItem] = []
        equipped: dict[str, str | None] = {}
        outfit_tag: str | None = None
        for entry in rules.inventory.starting_kit:
            item = registry.items.get(entry.item_id)
            if item is None:
                raise ValueError(f"стартовый предмет отсутствует в реестре: {entry.item_id!r}")
            inventory.append(InventoryItem(item_id=item.id, quantity=entry.quantity))
            if entry.equipped:
                slot = _equipment_slot(item)
                if slot in equipped:
                    raise ValueError(f"в стартовом ките два предмета на слот {slot!r}")
                equipped[slot] = item.id
                if slot == "outfit" and item.outfit_tag:
                    outfit_tag = item.outfit_tag

        player = PlayerState(
            id=settings.game.player_id,
            name=settings.game.player_name,
            location=start_location.id,
            core_strength=float(rules.start.core_strength),
            needs=Needs(**rules.start.needs.model_dump()),
            caps=economy.start_caps,
            inventory=inventory,
            equipped=equipped,
            outfit_tag=outfit_tag,
            last_social_at=start_moment,
        )
        state = GameState(
            schema_version=SCHEMA_VERSION,
            save_id=save_id,
            session_id=session_id,
            rng_seed=rng_seed,
            clock=clock,
            player=player,
            world_flags={
                "press_working": bool(economy.newspaper.press_working_at_start),
                economy.shortfall.flag: False,
                "home_plate_owned": False,
            },
            npcs={character_id: NpcDynamicState() for character_id in registry.characters},
        )
        if log is None:
            log = EventLog.for_session(
                session_id,
                settings.paths.logs_dir,
                prefix=settings.logging.session_prefix,
                enabled=settings.logging.jsonl,
            )
        engine = cls(registry, settings, rules, economy, state, log)
        log.append(
            "session_started",
            {
                "save_id": save_id,
                "pack": registry.pack_id,
                "schema_version": SCHEMA_VERSION,
                "config_version": settings.meta.config_version,
                "location": start_location.id,
                "moment": start_moment.isoformat(timespec="minutes"),
                "active_locations": list(settings.sprint.locations),
            },
            at=start_moment,
        )
        return engine

    # ------------------------------------------------------------- запросы UI
    @property
    def state(self) -> GameState:
        """Копия для чтения. UI и парсер не получают право писать."""

        return self._state.model_copy(deep=True)

    def state_copy(self) -> GameState:
        return self._state.model_copy(deep=True)

    def present_npcs(self) -> list[CharacterDef]:
        return list(self._present_at(self._state, self._state.player.location))

    def exits_for(self, location_id: str) -> tuple[ExitDef, ...]:
        location = self.registry.locations.get(location_id)
        if location is None:
            return ()
        active = set(self.settings.sprint.locations)
        return tuple(
            exit_def
            for exit_def in location.exits
            if exit_def.destination in active and exit_def.destination in self.registry.locations
        )

    def available_exits(self) -> list[ExitDef]:
        return list(self.exits_for(self._state.player.location))

    def context(self) -> TurnContext:
        state = self._state
        location = self._location(state.player.location)
        return TurnContext(
            location=location,
            exits=list(self.exits_for(location.id)),
            present_npcs=list(self._present_at(state, location.id)),
            inventory=[item.model_copy() for item in state.player.inventory],
            caps=state.player.caps,
            moment=state.clock.moment,
            turn=state.turn,
            game_over=state.game_over is not None,
        )

    def describe_current(self) -> str:
        """Текущая сцена без хода времени: для первого кадра и панели UI."""

        return self._describe(self._state, self._location(self._state.player.location))

    # ------------------------------------------------------------- память мира
    def recent_events(self, npc_id: str | None = None) -> list[dict[str, Any]]:
        """Недавние события, которые знает игрок или конкретный NPC.

        Публичные события видит весь город; приватные попадают только к тем,
        кто перечислен в `known_by`. Окно памяти задаётся `rules.history`.
        """

        moment = self._state.clock.moment
        earliest = moment - timedelta(days=self.rules.history.recent_days)
        rows: list[dict[str, Any]] = []
        for event in self.registry.recent_events:
            if event.at < earliest or event.at > moment:
                continue
            if npc_id is None:
                if not event.public:
                    continue
            elif not event.public and npc_id not in event.known_by:
                continue
            rows.append(
                {
                    "id": event.id,
                    "at": event.at.isoformat(timespec="minutes"),
                    "title": event.title,
                    "summary": event.summary,
                    "location": event.location,
                    "tags": list(event.tags),
                }
            )
        rows.sort(key=lambda row: (row["at"], row["id"]))
        return rows[-self.rules.history.max_events :]

    def dialogue_history(
        self,
        npc_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Последние реплики из журнала; читает только `dialogue`-события."""

        count = limit if limit is not None else self.rules.history.max_exchanges
        if count <= 0:
            return []
        rows = [
            dict(event.payload)
            for event in self.log.events
            if event.kind == "dialogue"
            and (npc_id is None or event.payload.get("target") == npc_id)
        ]
        return rows[-count:]

    def dialogue_memory(self, npc_id: str) -> dict[str, Any]:
        """Готовый пакет памяти для диалогового агента."""

        return {
            "recent_events": self.recent_events(npc_id),
            "dialogue_history": self.dialogue_history(npc_id),
        }

    def record_dialogue(
        self,
        target: str,
        speaker: str,
        player_text: str,
        text: str,
    ) -> GameEvent:
        """Записать состоявшуюся реплику NPC. Состояние не меняется."""

        payload = {
            "target": target,
            "speaker": speaker,
            "player_text": player_text,
            "text": text,
            "location": self._state.player.location,
        }
        return self.log.append(
            "dialogue",
            payload,
            at=self._state.clock.moment,
            source="dialogue",
        )

    # -------------------------------------------------------------- исполнение
    def handle(self, intent: Intent) -> EngineResponse:
        return self.handle_many([intent])

    def handle_many(self, intents: Sequence[Intent]) -> EngineResponse:
        items = list(intents)
        if not items:
            return self._reject(
                "empty_macro",
                "Пустой макрос: нет ни одного действия.",
                action="empty",
            )
        limit = self.rules.parser.macro_max_intents
        if len(items) > limit:
            return self._reject(
                "macro_too_long",
                f"Слишком много действий за раз: максимум {limit}.",
                action="macro",
                extra={"count": len(items)},
            )

        actions = [intent.action for intent in items]
        action_name = "+".join(actions)
        if self._state.game_over is not None:
            if not all(action in FREE_ACTIONS for action in actions):
                return EngineResponse(
                    ok=False,
                    action=action_name,
                    narrative="Сессия окончена. Доступны только «статус» и «помощь».",
                    error=ErrorInfo(
                        code="session_ended",
                        message="Сессия окончена. Доступны только «статус» и «помощь».",
                        options=["статус", "помощь"],
                    ),
                    terminal=True,
                    game_over=self._state.game_over,
                )
            return self._free_after_terminal(items)

        before = _snapshot(self._state)
        work = self._state.model_copy(deep=True)
        buffer: list[dict[str, Any]] = []
        texts: list[str] = []
        executed: list[str] = []

        for intent in items:
            ok, text, error = self._execute(intent, work, buffer)
            executed.append(intent.action)
            if not ok:
                assert error is not None
                self._log_reject(
                    action="+".join(executed),
                    code=error.code,
                    message=error.message,
                )
                return EngineResponse(
                    ok=False,
                    action="+".join(executed),
                    narrative=error.message,
                    error=error,
                    hints=list(error.options),
                )
            if text:
                texts.append(text)
            if work.game_over is not None:
                return self._commit(
                    work,
                    before,
                    buffer,
                    executed,
                    texts,
                    terminal=True,
                )

        return self._commit(work, before, buffer, executed, texts, terminal=False)

    # --------------------------------------------------------------- один шаг
    def _execute(
        self,
        intent: Intent,
        work: GameState,
        buffer: list[dict[str, Any]],
    ) -> tuple[bool, str, ErrorInfo | None]:
        action = intent.action
        location = self._location(work.player.location)
        cost = self._base_cost(action)
        text = ""
        payload: dict[str, Any] = {}

        if isinstance(intent, TravelIntent):
            destination = self.registry.find_location(intent.destination)
            if destination is None:
                return self._fail(
                    "unknown_destination",
                    f"Неизвестное место: «{intent.destination}».",
                    self._exit_options(location.id),
                )
            if destination.id == location.id:
                return self._fail(
                    "already_here",
                    f"Вы уже в «{location.display_name}».",
                    self._exit_options(location.id),
                )
            if destination.id not in self.settings.sprint.locations:
                return self._fail(
                    "no_exit",
                    f"Отсюда нельзя попасть в «{destination.display_name}».",
                    self._exit_options(location.id),
                )
            exit_def = next(
                (
                    candidate
                    for candidate in self.exits_for(location.id)
                    if candidate.destination == destination.id
                ),
                None,
            )
            if exit_def is None:
                routes = self._route_exits(location.id, destination.id)
                if routes:
                    route_names = ", ".join(
                        f"«{self._location(exit.exit_def.destination).display_name}»"
                        for exit in routes
                    )
                    return self._fail(
                        "no_exit",
                        f"Отсюда нет пути в «{destination.display_name}» напрямую. "
                        f"Можно пройти через: {route_names}.",
                        [exit.option for exit in routes],
                    )
                return self._fail(
                    "no_exit",
                    f"Отсюда нет пути в «{destination.display_name}».",
                    self._exit_options(location.id),
                )
            if exit_def.locked:
                return self._fail("exit_locked", f"Выход заперт: {exit_def.label}.")

            work.player.location = destination.id
            cost = exit_def.travel_time_min
            payload = {"from": location.id, "to": destination.id}
            self._queue_action(buffer, intent, action, cost, payload, work.clock.moment)
            self._queue(buffer, "travel", {**payload, "cost_min": cost}, work.clock.moment,
                        intent.source)
            self._advance(work, cost, buffer)
            return True, self._describe(work, destination), None

        if isinstance(intent, LookIntent):
            text = self._describe(work, location)

        elif isinstance(intent, ExamineIntent):
            present = self._present_at(work, location.id)
            character = self.registry.find_character(intent.target)
            item = self.registry.find_item(intent.target)
            target_location = self.registry.find_location(intent.target)
            if character is not None and any(
                candidate.id == character.id for candidate in present
            ):
                entry = entry_at(character.schedule, work.clock.minutes_of_day)
                text = (
                    f"{character.display_name} — {character.role}.\n"
                    f"{character.description.strip()}"
                )
                if entry is not None:
                    text += f"\nСейчас: {entry.activity}."
                payload = {"target": character.id, "kind": "character"}
            elif item is not None and any(
                stack.item_id == item.id for stack in work.player.inventory
            ):
                text = f"{item.display_name}\n{item.description.strip()}"
                payload = {"target": item.id, "kind": "item"}
            elif target_location is not None and target_location.id == location.id:
                text = self._describe(work, location)
                payload = {"target": location.id, "kind": "location"}
            else:
                return self._fail(
                    "unknown_target",
                    "Здесь такого нет.",
                    self._examine_options(work, location.id),
                )

        elif isinstance(intent, TalkIntent):
            character = self.registry.find_character(intent.target)
            present = self._present_at(work, location.id)
            if character is None or not any(
                candidate.id == character.id for candidate in present
            ):
                return self._fail(
                    "npc_absent",
                    "Этого собеседника сейчас здесь нет.",
                    [candidate.display_name for candidate in present],
                )
            entry = entry_at(character.schedule, work.clock.minutes_of_day)
            work.player.last_social_at = work.clock.moment
            text = f"{character.display_name} — {character.role}.\n{character.description.strip()}"
            if entry is not None:
                text += f"\nСейчас: {entry.activity}."
            payload = {"target": character.id}
            if intent.topic is not None:
                payload["topic"] = intent.topic
                text += f"\nТема разговора: {intent.topic}."

        elif isinstance(intent, BuyIntent):
            item = self.registry.find_item(intent.item)
            present = self._present_at(work, location.id)
            vendors = [candidate for candidate in present if candidate.sells]
            vendor: CharacterDef | None = None
            if intent.vendor is not None:
                vendor = self.registry.find_character(intent.vendor)
                if vendor is None or not any(
                    candidate.id == vendor.id for candidate in present
                ):
                    return self._fail(
                        "npc_absent",
                        "Этот продавец сейчас не здесь.",
                        [candidate.display_name for candidate in present],
                    )
            if item is None:
                local_vendors = [vendor] if vendor is not None else vendors
                return self._fail(
                    "item_absent",
                    self._absent_item_message(location, local_vendors, intent.item),
                    self._stock_options(local_vendors),
                )
            if vendor is not None:
                if item.id not in vendor.sells or not item.tradable:
                    return self._fail(
                        "not_for_sale",
                        self._local_item_message(location, [vendor], item.display_name),
                        self._stock_options([vendor]),
                    )
                seller = vendor
            else:
                sellers = [
                    candidate for candidate in vendors if item.id in candidate.sells
                ]
                if not sellers or not item.tradable:
                    return self._fail(
                        "not_for_sale",
                        self._local_item_message(location, vendors, item.display_name),
                        self._stock_options(vendors),
                    )
                seller = sellers[0]

            total = item.value * intent.quantity
            if total > work.player.caps:
                return self._fail(
                    "not_enough_caps",
                    f"Не хватает крышек: нужно {total}, есть {work.player.caps}.",
                    [f"не хватает {total - work.player.caps}"],
                )
            work.player.caps -= total
            self._add_item(work, item, intent.quantity)
            text = (
                f"Куплено: {item.display_name} ×{intent.quantity} за {total} крышек. "
                f"Осталось {work.player.caps}."
            )
            payload = {
                "item": item.id,
                "quantity": intent.quantity,
                "price": total,
                "unit_price": item.value,
                "vendor": seller.id,
            }

        elif isinstance(intent, ConsumeIntent):
            item = self.registry.find_item(intent.item)
            stack = next(
                (
                    candidate
                    for candidate in work.player.inventory
                    if item is not None and candidate.item_id == item.id
                ),
                None,
            )
            if item is None or stack is None:
                return self._fail(
                    "item_absent",
                    "У вас этого нет.",
                    self._inventory_options(work),
                )
            if not item.consumed_on_use or item.on_consume is None:
                return self._fail(
                    "not_consumable",
                    f"«{item.display_name}» нельзя съесть или выпить.",
                )
            effects = item.on_consume.model_dump(exclude_none=True)
            self._apply_effects(work, effects)
            self._remove_one(work, item.id)
            text = item.consume_text or f"Вы употребили: {item.display_name}."
            payload = {"item": item.id, "effects": effects}

        elif isinstance(intent, WaitIntent):
            limit = self.rules.time.wait.max_minutes
            if not 1 <= intent.minutes <= limit:
                return self._fail(
                    "invalid_wait",
                    f"Ждать можно от 1 до {limit} минут.",
                    [f"ждать до {limit} минут"],
                )
            cost = intent.minutes
            text = f"Вы ждёте {cost} мин."
            payload = {"minutes": cost}

        elif isinstance(intent, InventoryIntent):
            text = self._inventory_text(work)
            cost = 0

        elif isinstance(intent, StatusIntent):
            text = self._status_text(work)
            cost = 0

        elif isinstance(intent, HelpIntent):
            text = self._help_text()
            cost = 0

        else:  # pragma: no cover - union закрыт, ветка для fail-closed
            return self._fail("unknown_action", f"Неизвестное действие: {action}.")

        cost = self._resolve_cost(intent, action, cost)
        self._queue_action(buffer, intent, action, cost, payload, work.clock.moment)
        if action in ("buy", "consume", "talk", "wait"):
            kind = {
                "buy": "item_bought",
                "consume": "item_consumed",
                "talk": "talk",
                "wait": "wait",
            }[action]
            self._queue(
                buffer,
                kind,
                {**payload, "cost_min": cost},
                work.clock.moment,
                intent.source,
            )
        self._advance(work, cost, buffer)
        return True, text, None

    # ------------------------------------------------------------- служебное
    def _commit(
        self,
        work: GameState,
        before: dict[str, Any],
        buffer: list[dict[str, Any]],
        actions: list[str],
        texts: list[str],
        *,
        terminal: bool,
    ) -> EngineResponse:
        work.turn += 1
        self._state = work
        events: list[GameEvent] = [
            self.log.append(
                record["kind"],
                record["payload"],
                at=record["at"],
                source=record["source"],
            )
            for record in buffer
        ]
        if terminal:
            if work.game_over is None:
                raise RuntimeError("терминальный коммит без game_over")
            events.append(
                self.log.append(
                    "session_ended",
                    {
                        "reason": work.game_over.reason,
                        "epilogue": work.game_over.epilogue,
                    },
                    at=work.clock.moment,
                )
            )
        return EngineResponse(
            ok=True,
            action="+".join(actions),
            narrative="\n\n".join(text for text in texts if text),
            diff=_diff(before, _snapshot(work)),
            events=events,
            hints=self._hints(work),
            terminal=terminal,
            game_over=work.game_over,
        )

    def _free_after_terminal(self, intents: list[Intent]) -> EngineResponse:
        texts: list[str] = []
        events: list[GameEvent] = []
        for intent in intents:
            if isinstance(intent, StatusIntent):
                texts.append(self._status_text(self._state))
            elif isinstance(intent, HelpIntent):
                texts.append(self._help_text())
            else:  # pragma: no cover - вызывающий уже проверил FREE_ACTIONS
                raise RuntimeError(f"несвободное действие после терминала: {intent.action}")
            events.append(
                self.log.append(
                    "intent_applied",
                    {"action": intent.action, "after_terminal": True},
                    at=self._state.clock.moment,
                    source=intent.source,
                )
            )
        return EngineResponse(
            ok=True,
            action="+".join(intent.action for intent in intents),
            narrative="\n\n".join(texts),
            events=events,
            hints=self._hints(self._state),
            terminal=True,
            game_over=self._state.game_over,
        )

    def _reject(
        self,
        code: str,
        message: str,
        *,
        action: str,
        options: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> EngineResponse:
        if self._state.game_over is None:
            self._log_reject(action=action, code=code, message=message, extra=extra)
        game_over = self._state.game_over
        return EngineResponse(
            ok=False,
            action=action,
            narrative=message,
            error=ErrorInfo(code=code, message=message, options=list(options or [])),
            terminal=game_over is not None,
            game_over=game_over,
        )

    def _log_reject(
        self,
        *,
        action: str,
        code: str,
        message: str,
        extra: dict[str, Any] | None = None,
    ) -> GameEvent:
        payload: dict[str, Any] = {
            "action": action,
            "code": code,
            "message": message,
        }
        if extra:
            payload.update(extra)
        return self.log.append("intent_rejected", payload, at=self._state.clock.moment)

    def _fail(
        self,
        code: str,
        message: str,
        options: list[str] | None = None,
    ) -> tuple[bool, str, ErrorInfo]:
        return False, "", ErrorInfo(code=code, message=message, options=list(options or []))

    def _queue(
        self,
        buffer: list[dict[str, Any]],
        kind: str,
        payload: dict[str, Any],
        at: datetime,
        source: str = "engine",
    ) -> None:
        buffer.append({"kind": kind, "payload": payload, "at": at, "source": source})

    def _queue_action(
        self,
        buffer: list[dict[str, Any]],
        intent: Intent,
        action: str,
        cost: int,
        payload: dict[str, Any],
        at: datetime,
    ) -> None:
        self._queue(
            buffer,
            "intent_applied",
            {"action": action, "cost_min": cost, **payload},
            at,
            intent.source,
        )

    def _base_cost(self, action: str) -> int:
        return int(getattr(self.rules.time.action_cost_min, action, 0))

    def _resolve_cost(self, intent: Intent, action: str, default: int) -> int:
        if action in ("travel", "wait", "inventory", "status", "help"):
            return default
        proposed = intent.proposed_time_min
        if proposed is None:
            return default
        clamp = self.rules.time.proposed_cost_clamp
        return int(_clamp(proposed, clamp.min, clamp.max))

    def _add_item(self, work: GameState, item: ItemDef, quantity: int) -> None:
        for stack in work.player.inventory:
            if stack.item_id == item.id:
                stack.quantity += quantity
                return
        work.player.inventory.append(InventoryItem(item_id=item.id, quantity=quantity))

    def _remove_one(self, work: GameState, item_id: str) -> None:
        for stack in work.player.inventory:
            if stack.item_id == item_id:
                if stack.quantity == 1:
                    work.player.inventory.remove(stack)
                else:
                    stack.quantity -= 1
                return
        raise RuntimeError(f"предмет исчез из инвентаря до списания: {item_id}")

    def _apply_effects(self, work: GameState, effects: dict[str, float]) -> None:
        needs = work.player.needs
        needs_limits = self.rules.needs
        core_limits = self.rules.core_strength
        for key, delta in effects.items():
            if key == "core_strength":
                work.player.core_strength = _clamp(
                    work.player.core_strength + float(delta),
                    core_limits.min,
                    core_limits.max,
                )
            else:
                current = getattr(needs, key)
                setattr(
                    needs,
                    key,
                    _clamp(current + float(delta), needs_limits.min, needs_limits.max),
                )

    # ------------------------------------------------------------- время/нужды
    def _advance(
        self,
        work: GameState,
        minutes: int,
        buffer: list[dict[str, Any]],
    ) -> None:
        """Прожить минуты кусками до полуночи, не перескакивая смерть и списания."""

        self._check_end(work, buffer)
        if work.game_over is not None:
            return
        remaining = max(0, int(minutes))
        while remaining > 0:
            step = min(remaining, MINUTES_PER_DAY - work.clock.minutes_of_day)
            if step <= 0:  # pragma: no cover - защита от испорченных часов
                raise RuntimeError("шаг времени не может быть нулевым")
            self._apply_rates(work, step)
            work.clock = work.clock.advance(step)
            remaining -= step
            self._check_end(work, buffer)
            if work.game_over is not None:
                return
            if work.clock.minutes_of_day == 0:
                self._on_new_day(work, buffer)
                self._check_end(work, buffer)
                if work.game_over is not None:
                    return

    def _apply_rates(self, work: GameState, minutes: int) -> None:
        hours = minutes / 60.0
        limits = self.rules.needs
        rates = limits.rates_per_hour
        threshold = limits.thresholds
        multiplier = limits.season_multipliers.get(work.clock.season, {})
        needs = work.player.needs

        needs.hunger = _clamp(
            needs.hunger + rates.hunger * multiplier.get("hunger", 1.0) * hours,
            limits.min,
            limits.max,
        )
        needs.thirst = _clamp(
            needs.thirst + rates.thirst * multiplier.get("thirst", 1.0) * hours,
            limits.min,
            limits.max,
        )
        needs.fatigue = _clamp(
            needs.fatigue
            + rates.fatigue_awake * multiplier.get("fatigue_awake", 1.0) * hours,
            limits.min,
            limits.max,
        )
        needs.radiation = _clamp(
            needs.radiation + rates.radiation_ambient * hours,
            limits.min,
            limits.max,
        )
        if all(getattr(needs, key) < threshold.serious for key in limits.lethal_needs):
            needs.health = _clamp(
                needs.health + rates.health_regen * hours,
                limits.health.min,
                limits.health.max,
            )

        drain = 0.0
        for key in limits.lethal_needs:
            if getattr(needs, key) >= threshold.critical:
                drain += limits.effects.critical.core_drain_per_hour * hours

        core = self.rules.core_strength
        last_social = work.player.last_social_at
        if last_social is None:
            drain += core.drain.isolation_per_hour * hours
        else:
            elapsed = (work.clock.moment - last_social).total_seconds() / 3600.0
            threshold_hours = core.drain.isolation_after_hours
            before = max(0.0, elapsed - threshold_hours)
            after = max(0.0, elapsed + hours - threshold_hours)
            drain += core.drain.isolation_per_hour * (after - before)

        location = self._location(work.player.location)
        if work.clock.season == "winter" and location.type == "exterior":
            drain += core.drain.winter_cold_per_hour * hours

        if drain:
            work.player.core_strength = _clamp(
                work.player.core_strength - drain,
                core.min,
                core.max,
            )

    def _on_new_day(self, work: GameState, buffer: list[dict[str, Any]]) -> None:
        expenses = self.economy.daily_expenses.auto_charge
        due = int(round(expenses.nat_physiology + expenses.nat_upkeep))
        paid = min(work.player.caps, due)
        work.player.caps -= paid

        self._queue(
            buffer,
            "day_started",
            {"date": work.clock.moment.date().isoformat()},
            work.clock.moment,
        )
        self._queue(
            buffer,
            "daily_charge",
            {"due": due, "paid": paid, "caps": work.player.caps},
            work.clock.moment,
        )

        flag = self.economy.shortfall.flag
        if paid < due:
            work.world_flags[flag] = True
            delta = self.rules.shortfall.nat_underfed.core_strength_per_day
            core = self.rules.core_strength
            work.player.core_strength = _clamp(
                work.player.core_strength + delta,
                core.min,
                core.max,
            )
            self._queue(
                buffer,
                "shortfall",
                {
                    "flag": flag,
                    "due": due,
                    "paid": paid,
                    "core_delta": delta,
                },
                work.clock.moment,
            )
        else:
            work.world_flags[flag] = False

    def _check_end(self, work: GameState, buffer: list[dict[str, Any]]) -> None:
        if work.game_over is not None:
            return
        limits = self.rules.needs
        reason: str | None = None
        if work.player.needs.health <= limits.health.death_at:
            reason = "health_zero"
        elif any(
            getattr(work.player.needs, key) >= limits.thresholds.lethal
            for key in limits.lethal_needs
        ):
            reason = "need_lethal"
        elif work.player.core_strength <= self.rules.core_strength.game_over_at:
            reason = "core_zero"
        if reason is None:
            return
        epilogue = _EPILOGUES[reason]
        work.game_over = GameOverState(
            reason=reason,
            at=work.clock.moment,
            epilogue=epilogue,
        )
        self._queue(
            buffer,
            "game_over",
            {"reason": reason, "epilogue": epilogue},
            work.clock.moment,
        )

    # ------------------------------------------------------------- текст/факты
    def _location(self, location_id: str) -> LocationDef:
        location = self.registry.locations.get(location_id)
        if location is None:
            raise ValueError(f"текущая локация отсутствует в реестре: {location_id!r}")
        return location

    def _present_at(self, state: GameState, location_id: str) -> tuple[CharacterDef, ...]:
        return present_characters(
            self.registry.characters.values(),
            state.clock.moment,
            location_id,
        )

    def _describe(self, work: GameState, location: LocationDef) -> str:
        present = self._present_at(work, location.id)
        people = ", ".join(character.display_name for character in present) or "никого"
        exits = ", ".join(
            f"{exit_def.label} → {self._location(exit_def.destination).display_name}"
            for exit_def in self.exits_for(location.id)
        ) or "нет"
        parts = [
            location.display_name,
            location.description.strip(),
            location.ambient,
        ]
        if location.id == _PUBLICK_ID and not work.world_flags.get("press_working", False):
            parts.append(_PRESS_BROKEN_NOTE)
        parts.append(f"Здесь: {people}.")
        parts.append(f"Выходы: {exits}.")
        return "\n".join(parts)

    def _inventory_text(self, work: GameState) -> str:
        lines: list[str] = []
        for stack in work.player.inventory:
            item = self.registry.items.get(stack.item_id)
            if item is None:
                raise ValueError(f"предмет инвентаря отсутствует в реестре: {stack.item_id!r}")
            slots = [
                _SLOT_NAMES.get(slot, slot)
                for slot, item_id in work.player.equipped.items()
                if item_id == item.id
            ]
            suffix = f" — {', '.join(slots)}" if slots else ""
            lines.append(f"{item.display_name} ×{stack.quantity}{suffix}")
        body = "\n".join(lines) if lines else "пусто"
        return f"Инвентарь:\n{body}\nКрышки: {work.player.caps}"

    def _status_text(self, state: GameState) -> str:
        clock = state.clock
        needs = state.player.needs
        location = self._location(state.player.location)
        night = " · ночь" if clock.is_night else ""
        return (
            f"{clock.iso()} · {clock.season}{night}\n"
            f"{location.display_name}\n"
            f"Стержень {state.player.core_strength:.0f}/100 · "
            f"здоровье {needs.health:.0f}/100\n"
            f"Голод {needs.hunger:.0f} · жажда {needs.thirst:.0f} · "
            f"усталость {needs.fatigue:.0f} · радиация {needs.radiation:.0f}\n"
            f"Крышки: {state.player.caps}"
        )

    def _help_text(self) -> str:
        return (
            "Команды: осмотреться · осмотреть <цель> · идти <место> · "
            "поговорить с <кем> · купить <товар> [у <кто>] · "
            "съесть/выпить <предмет> · ждать <N> минут · инвентарь · статус · помощь"
        )

    def _hints(self, state: GameState) -> list[str]:
        location = self._location(state.player.location)
        present = self._present_at(state, location.id)
        needs = state.player.needs
        hints = [
            f"time={state.clock.iso()}",
            f"season={state.clock.season}",
            f"location={location.id}",
            f"turn={state.turn}",
            f"core_strength={state.player.core_strength:.0f}",
            *[
                f"need.{key}={getattr(needs, key):.0f}"
                f"({self._need_level(getattr(needs, key))})"
                for key in self.rules.needs.lethal_needs
            ],
            f"caps={state.player.caps}",
            *[f"npc_present={character.id}" for character in present],
            *[f"exit={exit_def.destination}" for exit_def in self.exits_for(location.id)],
        ]
        if state.game_over is not None:
            hints.append(f"game_over={state.game_over.reason}")
        return hints

    def _need_level(self, value: float) -> str:
        thresholds = self.rules.needs.thresholds
        if value >= thresholds.critical:
            return "critical"
        if value >= thresholds.serious:
            return "serious"
        if value >= thresholds.mild:
            return "mild"
        return "ok"

    def _exit_options(self, location_id: str) -> list[str]:
        return [
            f"{exit_def.label} ({self._location(exit_def.destination).display_name})"
            for exit_def in self.exits_for(location_id)
        ]

    def _route_exits(
        self, location_id: str, destination_id: str
    ) -> list["_RouteExit"]:
        """Однопрыжковые маршруты через доступный выход: подсказка вместо тупика."""

        routes: list[_RouteExit] = []
        seen: set[str] = set()
        for first in self.exits_for(location_id):
            if first.locked or first.destination == destination_id:
                continue
            middle = self.registry.locations.get(first.destination)
            if middle is None or middle.id in seen:
                continue
            if any(
                second.destination == destination_id and not second.locked
                for second in self.exits_for(middle.id)
            ):
                seen.add(middle.id)
                routes.append(
                    _RouteExit(
                        exit_def=first,
                        option=f"{first.label} ({middle.display_name})",
                    )
                )
        return routes

    def _stock_options(self, vendors: list[CharacterDef]) -> list[str]:
        names: list[str] = []
        for vendor in vendors:
            for item_id in vendor.sells:
                item = self.registry.items.get(item_id)
                if item is not None and item.display_name not in names:
                    names.append(item.display_name)
        return names

    def _vendor_names(self, vendors: list[CharacterDef]) -> str:
        return ", ".join(vendor.display_name for vendor in vendors)

    def _vendor_refuses(self, vendors: list[CharacterDef]) -> str:
        verb = "не продаёт" if len(vendors) == 1 else "не продают"
        return f"{self._vendor_names(vendors)} {verb}"

    def _absent_item_message(
        self,
        location: LocationDef,
        vendors: list[CharacterDef],
        raw: str,
    ) -> str:
        name = raw.strip() or "это"
        options = self._stock_options(vendors)
        stock = f" В продаже: {', '.join(options[:3])}." if options else ""
        if vendors:
            return f"{self._vendor_refuses(vendors)} «{name}».{stock}"
        return f"{location.display_name}: не продают «{name}».{stock}"

    def _local_item_message(
        self,
        location: LocationDef,
        vendors: list[CharacterDef],
        display_name: str,
    ) -> str:
        options = self._stock_options(vendors)
        stock = f" В продаже: {', '.join(options[:3])}." if options else ""
        if vendors:
            return f"{self._vendor_refuses(vendors)} «{display_name}».{stock}"
        return f"{location.display_name}: не продают «{display_name}».{stock}"

    def _inventory_options(self, work: GameState) -> list[str]:
        names: list[str] = []
        for stack in work.player.inventory:
            item = self.registry.items.get(stack.item_id)
            if item is not None:
                names.append(f"{item.display_name} ×{stack.quantity}")
        return names

    def _examine_options(self, work: GameState, location_id: str) -> list[str]:
        names = [character.display_name for character in self._present_at(work, location_id)]
        names.extend(self._inventory_options(work))
        names.append(self._location(location_id).display_name)
        return names

    def _validate_state(self, state: GameState) -> None:
        if state.player.location not in self.registry.locations:
            raise ValueError(
                f"локация игрока отсутствует в реестре: {state.player.location!r}"
            )
        if state.player.location not in self.settings.sprint.locations:
            raise ValueError(
                f"локация игрока не входит в активный срез: {state.player.location!r}"
            )
        for stack in state.player.inventory:
            if stack.item_id not in self.registry.items:
                raise ValueError(
                    f"предмет инвентаря отсутствует в реестре: {stack.item_id!r}"
                )


def _equipment_slot(item: ItemDef) -> str:
    if item.type == "weapon":
        return "weapon"
    if item.type == "clothing":
        if item.subtype in _CLOTHING_OUTFIT:
            return "outfit"
        if item.subtype in _CLOTHING_HEAD:
            return "head"
    raise ValueError(
        f"предмет {item.id!r} нельзя надеть: тип {item.type!r}, подтип {item.subtype!r}"
    )


__all__ = ["Engine", "FREE_ACTIONS"]
