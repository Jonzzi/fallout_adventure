"""Append-only журнал: seq, JSONL, копия дампа и закрытие."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from engine.event_log import EventLog, EventLogClosed, EventLogError

NOW = datetime(2285, 10, 15, 8, 0)
LATER = datetime(2285, 10, 15, 8, 5)


def read_lines(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def test_append_is_monotonic_and_immutable(tmp_path: Path) -> None:
    log = EventLog("s1", tmp_path / "session.jsonl")
    first = log.append("session_started", {"pack": "base_dc"}, at=NOW)
    second = log.append(
        "intent_applied", {"action": "look"}, at=LATER, source="player"
    )
    assert (first.seq, second.seq) == (1, 2)
    assert first.kind == "session_started"
    assert second.source == "player"
    assert len(log) == 2
    assert log.tail(1) == (second,)
    assert log.tail(0) == ()
    assert list(log) == [first, second]
    events = log.events
    assert isinstance(events, tuple)
    with pytest.raises(ValidationError):
        first.kind = "hacked"  # type: ignore[misc]
    log.close()


def test_jsonl_lines_are_complete_records(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    log = EventLog("s1", path)
    log.append("travel", {"to": "база:loc_market_square"}, at=NOW)
    log.append("item_bought", {"item": "лапша", "цена": 25}, at=LATER)
    log.close()

    records = read_lines(path)
    assert [record["seq"] for record in records] == [1, 2]
    assert all(record["session_id"] == "s1" for record in records)
    assert records[0]["at"] == NOW.isoformat()
    assert records[0]["payload"] == {"to": "база:loc_market_square"}
    assert records[1]["payload"]["цена"] == 25
    # Русский текст не должен превращаться в \uXXXX.
    assert "лапша" in path.read_text(encoding="utf-8")


def test_write_through_false_keeps_file_untouched(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    log = EventLog("s1", path, write_through=False)
    log.append("session_started", at=NOW)
    assert not path.exists()
    assert len(log) == 1
    log.close()


def test_no_path_keeps_memory_only() -> None:
    log = EventLog("s1", None)
    log.append("session_started", at=NOW)
    assert log.path is None
    assert log.write_through is False
    log.close()


def test_for_session_builds_filename_and_creates_directory(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    log = EventLog.for_session("abc123", logs_dir)
    assert log.path == (logs_dir / "session-abc123.jsonl").resolve()
    log.append("session_started", at=NOW)
    log.close()
    assert read_lines(logs_dir / "session-abc123.jsonl")[0]["seq"] == 1

    custom = EventLog.for_session("abc123", logs_dir, prefix="run")
    assert custom.path == (logs_dir / "run-abc123.jsonl").resolve()
    custom.close()


def test_for_session_disabled_writes_nothing(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    log = EventLog.for_session("abc123", logs_dir, enabled=False)
    log.append("session_started", at=NOW)
    assert log.path is None
    assert not logs_dir.exists()
    log.close()


def test_for_session_rejects_path_components(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="session_id"):
        EventLog.for_session("../escape", tmp_path / "logs")
    with pytest.raises(ValueError, match="session_id"):
        EventLog.for_session("a/b", tmp_path / "logs")
    with pytest.raises(ValueError, match="префикс"):
        EventLog.for_session("s1", tmp_path / "logs", prefix="../bad")
    assert not (tmp_path / "logs").exists()


def test_dump_writes_copy_and_never_overwrites_live_log(tmp_path: Path) -> None:
    live = tmp_path / "live.jsonl"
    copy = tmp_path / "copy.jsonl"
    log = EventLog("s1", live)
    log.append("session_started", at=NOW)
    log.append("intent_applied", {"action": "look"}, at=LATER)

    assert log.dump(copy) == 2
    assert read_lines(copy) == read_lines(live)
    before = live.read_text(encoding="utf-8")

    with pytest.raises(EventLogError, match="живой журнал"):
        log.dump(live)
    assert live.read_text(encoding="utf-8") == before
    log.close()


def test_close_blocks_further_writes(tmp_path: Path) -> None:
    log = EventLog("s1", tmp_path / "session.jsonl")
    log.append("session_started", at=NOW)
    log.close()
    log.close()  # идемпотентно
    with pytest.raises(EventLogClosed):
        log.append("intent_applied", at=LATER)


def test_context_manager_closes(tmp_path: Path) -> None:
    with EventLog("s1", tmp_path / "session.jsonl") as log:
        log.append("session_started", at=NOW)
    with pytest.raises(EventLogClosed):
        log.append("intent_applied", at=LATER)


def test_reopen_appends_without_truncating(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    with EventLog("s1", path) as log:
        log.append("session_started", at=NOW)
    with EventLog("s2", path) as log:
        log.append("session_started", at=LATER)
    records = read_lines(path)
    assert len(records) == 2
    assert [record["session_id"] for record in records] == ["s1", "s2"]


def test_failed_serialization_does_not_consume_seq(tmp_path: Path) -> None:
    log = EventLog("s1", tmp_path / "session.jsonl")
    log.append("session_started", at=NOW)
    with pytest.raises(EventLogError, match="не сериализуется"):
        log.append("broken", {"bad": object()}, at=LATER)  # type: ignore[dict-item]
    assert len(log) == 1
    follow_up = log.append("intent_applied", at=LATER)
    assert follow_up.seq == 2
    log.close()


def test_invalid_input_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="session_id"):
        EventLog("bad id", tmp_path / "session.jsonl")
    log = EventLog("s1", tmp_path / "session.jsonl")
    with pytest.raises(ValueError, match="kind"):
        log.append("  ", at=NOW)
    with pytest.raises(TypeError, match="payload"):
        log.append("travel", ["не", "объект"], at=NOW)  # type: ignore[arg-type]
    assert len(log) == 0
    log.close()
