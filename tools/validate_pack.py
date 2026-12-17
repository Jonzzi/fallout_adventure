#!/usr/bin/env python3
"""CLI-валидатор активного контент-пака.

Запуск: `.venv/bin/python tools/validate_pack.py`
Код возврата 0 — пак загружен и валиден, 1 — ошибка, 2 — ошибка конфигов.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.config import ConfigError, load_config_bundle  # noqa: E402
from engine.loader import PackLoadError, PackLoader, PackValidationError  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверить контент-пак Fallout Adventure")
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="корень проекта (по умолчанию — каталог репозитория)",
    )
    args = parser.parse_args(argv)

    try:
        bundle = load_config_bundle(args.root)
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        registry = PackLoader.from_bundle(bundle).load()
    except PackValidationError as exc:
        print(f"PACK INVALID: {registry_name(bundle)}", file=sys.stderr)
        for issue in exc.issues:
            print(f"  {issue}", file=sys.stderr)
        return 1
    except PackLoadError as exc:
        print(f"PACK ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"OK {registry.pack_id}: "
        f"локаций {len(registry.locations)}, "
        f"NPC {len(registry.characters)}, "
        f"предметов {len(registry.items)}"
    )
    return 0


def registry_name(bundle) -> str:
    return f"{bundle.settings.game.pack} ({bundle.pack_dir})"


if __name__ == "__main__":
    raise SystemExit(main())
