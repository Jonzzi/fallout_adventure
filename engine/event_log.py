"""Append-only журнал событий сессии.

JSONL пишется сквозь журнал при включённом `write_through`. `dump()` создаёт
копию и не имеет права перезаписывать живой файл. Время события — игровое;
системное время сюда не попадает.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from engine.intents import GameEvent

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class EventLogError(RuntimeError):
    """Журнал нельзя прочитать/записать по контракту."""


class EventLogClosed(EventLogError):
    """Попытка писать после закрытия журнала."""


class EventLog:
    def __init__(
        self,
        session_id: str,
        path: Path | str | None = None,
        write_through: bool = True,
    ) -> None:
        if not isinstance(session_id, str) or not SAFE_ID_RE.match(session_id):
            raise ValueError(f"некорректный session_id: {session_id!r}")
        self.session_id = session_id
        self._events: list[GameEvent] = []
        self._seq = 0
        self._closed = False
        self._path = Path(path).resolve() if path is not None else None
        self._fh = None
        if self._path is not None and write_through:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self._path.open("a", encoding="utf-8")
            except OSError as exc:
                raise EventLogError(f"{self._path}: не удалось открыть журнал: {exc}") from exc

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def write_through(self) -> bool:
        return self._fh is not None

    @classmethod
    def for_session(
        cls,
        session_id: str,
        logs_dir: Path | str,
        *,
        prefix: str = "session",
        enabled: bool = True,
    ) -> "EventLog":
        """Открыть журнал сессии по правилу `logs/<prefix>-<id>.jsonl`.

        `enabled=False` — запись выключена флагом `settings.logging.jsonl`;
        журнал остаётся только в памяти и файл не создаётся.
        """

        if not isinstance(prefix, str) or not SAFE_ID_RE.match(prefix):
            raise ValueError(f"некорректный префикс журнала: {prefix!r}")
        if not isinstance(session_id, str) or not SAFE_ID_RE.match(session_id):
            raise ValueError(f"некорректный session_id: {session_id!r}")
        path = Path(logs_dir) / f"{prefix}-{session_id}.jsonl" if enabled else None
        return cls(session_id, path, write_through=enabled)

    def _record(self, event: GameEvent) -> dict[str, Any]:
        record = event.model_dump(mode="json")
        record["session_id"] = self.session_id
        return record

    def _encode(self, event: GameEvent) -> str:
        try:
            return json.dumps(self._record(event), ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise EventLogError(
                f"событие {event.kind!r} не сериализуется в JSON: {exc}"
            ) from exc

    def append(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        at: datetime,
        source: str = "engine",
    ) -> GameEvent:
        """Добавить событие. `at` обязателен: системное время запрещено."""

        if self._closed:
            raise EventLogClosed("журнал уже закрыт")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("kind события не может быть пустым")
        if payload is not None and not isinstance(payload, dict):
            raise TypeError("payload события должен быть объектом")
        next_seq = self._seq + 1
        event = GameEvent(
            seq=next_seq,
            at=at,
            kind=kind,
            payload=payload or {},
            source=source,
        )
        line = self._encode(event)
        if self._fh is not None:
            try:
                self._fh.write(line + "\n")
                self._fh.flush()
            except OSError as exc:
                raise EventLogError(f"не удалось записать событие: {exc}") from exc
        self._seq = next_seq
        self._events.append(event)
        return event

    @property
    def events(self) -> tuple[GameEvent, ...]:
        return tuple(self._events)

    def tail(self, n: int) -> tuple[GameEvent, ...]:
        if n <= 0:
            return ()
        return tuple(self._events[-n:])

    def __len__(self) -> int:
        return len(self._events)

    def __iter__(self) -> Iterator[GameEvent]:
        return iter(self._events)

    def dump(self, path: Path | str) -> int:
        """Записать копию журнала. Живой файл перезаписывать запрещено."""

        target = Path(path).resolve()
        if self._path is not None and target == self._path:
            raise EventLogError("dump не может перезаписывать живой журнал")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8") as fh:
                for event in self._events:
                    fh.write(self._encode(event) + "\n")
        except OSError as exc:
            raise EventLogError(f"{target}: не удалось записать копию: {exc}") from exc
        return len(self._events)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "EventLog":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


__all__ = ["EventLog", "EventLogClosed", "EventLogError"]
