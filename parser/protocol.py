"""Граница парсера: текст → интенты или структурированная ошибка.

Парсер не пишет состояние, не ходит в файлы и не вызывает движок. Ошибка
парсера — данные для UI, а не traceback. Окончательная проверка всё равно
остаётся за движком.
"""
from __future__ import annotations

from typing import Protocol, Sequence

from engine.context import TurnContext
from engine.intents import ErrorInfo, Intent


class ParseError(Exception):
    """Текст не разобран. Код и варианты — для панели ошибки и подсказок."""

    def __init__(
        self,
        code: str,
        message: str,
        options: Sequence[str] = (),
    ) -> None:
        if not code:
            raise ValueError("код ошибки парсера не может быть пустым")
        if not message:
            raise ValueError("сообщение ошибки парсера не может быть пустым")
        self.code = code
        self.message = message
        self.options = [str(option) for option in options]
        super().__init__(message)

    def as_error_info(self) -> ErrorInfo:
        return ErrorInfo(
            code=self.code,
            message=self.message,
            options=list(self.options),
        )

    def __str__(self) -> str:
        return self.message


class CommandParser(Protocol):
    """Общий контракт детерминированного и будущего LLM-парсера."""

    def parse(self, text: str, ctx: TurnContext) -> list[Intent]: ...


__all__ = ["CommandParser", "ParseError"]
