#!/usr/bin/env bash
# Запуск Fallout Adventure для плейтеста: сначала диагностика, потом окно/цикл.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "ОШИБКА: не найден $PY." >&2
  echo "Создай окружение: python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 2
fi
if [[ " $* " == *" --no-llm "* ]]; then
  "$PY" tools/preflight.py --skip-llm
else
  "$PY" tools/preflight.py
fi
exec "$PY" main.py "$@"
