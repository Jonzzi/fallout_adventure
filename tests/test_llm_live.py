"""Opt-in интеграция с живым провайдером.

По умолчанию пропускается: сеть в обычном `pytest` запрещена. Включается
переменной `FA_LLM_URL` (и при необходимости `FA_LLM_MODEL` / `FA_LLM_API_KEY`).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from agents.client import OpenAICompatClient
from agents.parser_agent import LLMParser
from engine.config import load_config_bundle
from engine.core import Engine
from engine.event_log import EventLog
from engine.intents import TravelIntent
from engine.loader import PackLoader

ROOT = Path(__file__).resolve().parents[1]
LIVE = bool(os.environ.get("FA_LLM_URL"))


@pytest.mark.llm
@pytest.mark.skipif(not LIVE, reason="FA_LLM_URL не задан: живой провайдер не опрашивается")
def test_live_parser_returns_canonical_intent() -> None:
    bundle = load_config_bundle(ROOT)
    registry = PackLoader.from_bundle(bundle).load()
    client = OpenAICompatClient(bundle.llm.provider)
    client.health()
    parser = LLMParser(client, registry, bundle.rules, bundle.llm)
    engine = Engine.create(
        registry,
        bundle.settings,
        bundle.rules,
        bundle.economy,
        EventLog("live-test", None),
        rng_seed=2285,
    )

    intents = parser.parse("иду на рынок", engine.context())

    assert len(intents) == 1
    assert isinstance(intents[0], TravelIntent)
    assert intents[0].destination == "base_dc:loc_market_square"
    assert intents[0].source == "llm"
    assert engine.state.turn == 0
