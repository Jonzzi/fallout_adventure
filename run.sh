#!/usr/bin/env bash
# Запуск Fallout Adventure: .venv → зависимости → preflight → main.py.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  BASE_PY=""
  for candidate in python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&        [[ "$("$candidate" -c 'import sys; print("ok" if sys.version_info[:2] == (3, 11) else "bad")' 2>/dev/null)" == "ok" ]]; then
      BASE_PY="$candidate"
      break
    fi
  done
  if [[ -z "$BASE_PY" ]]; then
    echo "ОШИБКА: не найден Python 3.11. Установи Python 3.11 и модуль venv." >&2
    exit 2
  fi
  echo "Создаю .venv через $BASE_PY..." >&2
  if ! "$BASE_PY" -m venv "$ROOT/.venv"; then
    echo "ОШИБКА: не удалось создать .venv. Установи Python 3.11 и модуль venv." >&2
    exit 2
  fi
fi
if [[ ! -x "$PY" ]]; then
  echo "ОШИБКА: не найден $PY после создания окружения." >&2
  exit 2
fi

MARKER="$ROOT/.venv/.requirements-installed"
if [[ ! -f "$MARKER" || "$ROOT/requirements.txt" -nt "$MARKER" ]]; then
  echo "Устанавливаю зависимости из requirements.txt..." >&2
  if ! "$PY" -m pip install --disable-pip-version-check -r "$ROOT/requirements.txt"; then
    echo "ОШИБКА: pip install -r requirements.txt не удался." >&2
    exit 2
  fi
  touch "$MARKER"
fi

PREFLIGHT_ARGS=()
if [[ " $* " == *" --no-llm "* ]]; then
  PREFLIGHT_ARGS+=(--skip-llm)
fi
"$PY" "$ROOT/tools/preflight.py" "${PREFLIGHT_ARGS[@]}"
exec "$PY" "$ROOT/main.py" "$@"
