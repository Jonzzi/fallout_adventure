# LLM-слой

Контракт Stage 3. Документ фиксируется до кода: сначала провайдер, grounding,
схема и границы, потом реализация.

## 1. Границы

- LLM предлагает только `Intent` и косметический текст (реплика NPC, нарратив).
- Единственный писатель состояния — `Engine`. Ни один ответ модели не меняет
  `GameState` напрямую.
- Провайдер — внешний OpenAI-совместимый HTTP-сервер. Игра остаётся desktop-
  приложением; своего web-сервера нет.
- В нормальном режиме Stage 3 LLM обязателен. Если провайдер недоступен, игра
  завершается с понятной ошибкой, а не откатывается молча на правила.
  `--no-llm` — явный dev/test-режим, не игровой сценарий.
- Grounding — полный срез активного пака. RAG/embeddings для 4 локаций, 6 NPC и
  8 предметов не нужны; вернёмся к ним на полном паке.
- Память Stage 3: недавние события мира (`recent_events.yaml`) и последние реплики
  диалога (`dialogue`-события JSONL). Ledger отношений по-прежнему не входит.

## 2. Провайдер

Локальный стенд:

- `GET /v1/models` → `llama_cpp_local`, llama.cpp, 26B, `n_ctx 131072`.
- `POST /v1/chat/completions`, `response_format: json_schema` (strict) работает.
- Ответ: `choices[0].message.content` — JSON; `reasoning_content` — рассуждение,
  которое нельзя парсить как результат.
- Латентность по живым логам: parser 1.3–4.4 с (до 337 токенов ответа),
  dialogue 5.8–8.2 с (419–615 токенов). Скрытое рассуждение
  (`reasoning_content`) входит в completion и расходует `max_tokens`, поэтому
  лимиты задаются с запасом на агента, а не одним общим числом.
- UI обязан быть асинхронным: вызовы выполняются в worker-потоке, окно не
  замирает.
- Авторизации нет. Для внешних провайдеров имя переменной окружения с ключом
  задаётся в `provider.api_key_env`; сам ключ берётся только из env, в YAML и логи
  не попадает. Пустое имя — запросы без заголовка `Authorization`.

Клиент — stdlib `urllib.request`; новые зависимости не нужны. Транспорт
абстрагирован, чтобы тесты не ходили в сеть.

## 3. Конфиг

`config/llm.yaml` — единственный источник адреса, модели, таймаутов, retry,
температуры и лимитов. В коде нет игровых чисел Stage 3.

```yaml
provider:
  base_url: "http://10.22.219.41:9931/v1"
  model: "llama_cpp_local"
  api_key_env: null
  startup_timeout_s: 5
  max_attempts: 2
  temperature: 0.0
  seed: 2285
  structured_output: "json_schema"
  health_check: true

parser:
  max_input_chars: 2000
  free_actions: true
  max_tokens: 1024
  timeout_s: 45

dialogue:
  enabled: true
  temperature: 0.8
  max_chars: 400
  max_persona_chars: 4000
  max_tokens: 2048
  timeout_s: 45

narrator:
  enabled: false
  actions: ["look", "travel", "wait"]
  temperature: 0.8
  max_chars: 600
  max_tokens: 1024
  timeout_s: 30
```

`max_tokens` и `timeout_s` задаются отдельно для `parser`, `dialogue` и `narrator`
и передаются в каждом `LLMRequest`; HTTP-клиент использует таймаут запроса, а не
общий таймаут провайдера. `provider.startup_timeout_s` относится только к
health-check `GET /v1/models`; `provider.max_attempts` — общий лимит попыток
repair/retry для всех агентов.

Переопределения: `FA_LLM_URL`, `FA_LLM_MODEL` и ключ из переменной, названной в
`provider.api_key_env` (при `null` авторизация не используется).
`features.llm` в `settings.yaml` включает Stage 3 по умолчанию.

## 4. Grounding

`agents.grounding` собирает детерминированный JSON:

- время, сезон, локация, выходы, присутствующие NPC, инвентарь, крышки;
- индексы активного среза: локации, NPC (с алиасами и `sells`), предметы
  (с алиасами);
- лимиты: `max_intents` из `rules.parser.macro_max_intents`,
  `max_wait_minutes` из `rules.time.wait.max_minutes`.

Порядок элементов — по ID. В контекст попадают только активные локации, NPC и
предметы; `id_aliases.yaml` и staging не читаются. Для диалога grounding
сужается до сцены и собеседника: чужие цены и товары не попадают в промпт.
Диалоговый grounding дополнительно включает память, прочитанную через
`Engine.dialogue_memory(npc_id)`:

- `recent_events` — публичные события и приватные, где NPC указан в `known_by`;
  окно `rules.history.recent_days`, хвост `rules.history.max_events`;
- `dialogue_history` — последние `rules.history.max_exchanges` записей
  `dialogue`, опционально по этому NPC; источник — append-only JSONL, не UI-буфер.

Ошибка чтения памяти не ломает реплику: grounding остаётся с пустыми списками.

## 5. Parser

```
text
  → локальные проверки (пусто/длина/free actions)
  → grounding + JSON-схема (enum ID активного среза)
  → LLM
  → envelope {"intents": [...]} | {"intents": [], "error": {...}}
  → Pydantic / parse_intent
  → канонизация ID и алиасов
  → Intent(source="llm")
  → Engine
```

- `oneOf` по действиям; `enum` для `destination`, `talk.target`, `consume.item`,
  `buy.vendor`; `maxItems = macro_max_intents`.
- `buy.item` — свободная строка: если названного товара нет в `CONTEXT`, парсер
  сохраняет название игрока, чтобы движок объяснил отказ по текущей
  локации/торговцу (`item_absent`/`not_for_sale`) и показал ассортимент.
- Парсер не проверяет расстояние, присутствие, цены и крышки: это делает движок.
  Если игрок называет существующее место/NPC/предмет, интент возвращается даже
  если сейчас действие невозможно.
- Невалидный JSON/ID/аргументы → один repair-запрос с текстом ошибки; всего не
  больше `provider.max_attempts` вызовов. После — `ParseError`, состояние не
  тронуто.
- `статус`, `помощь`, `инвентарь` разбираются локально и не ждут модель.
- Несколько действий в одной команде — несколько интентов; движок исполняет их
  последовательно и транзакционно.

Коды ошибок парсера: существующие (`empty_command`, `unknown_destination`,
`target_required`, `invalid_wait`, ...) плюс `input_too_long`,
`llm_invalid_response`, `llm_unavailable`, `llm_timeout`. Машинные коды
сохраняются в `ParseError`/`ErrorInfo` и журналах; в UI и headless-выводе
показываются человекочитаемое сообщение и подсказка без `[code]`.

## 6. Dialogue

- Источник персоны — `personas/*.yaml` пака, загруженные в `Registry.personas`.
- Промпт: персона, канон-локи, текущая сцена, последняя команда игрока, а также
  `recent_events` и `dialogue_history` из памяти выше.
- Ответ — JSON `{"reply": "..."}`, 1–4 предложения, лимит `dialogue.max_chars`.
- Ответ не меняет состояние; после успешной реплики `TurnService` вызывает
  `Engine.record_dialogue()` и пишет `dialogue`-событие в JSONL. При ошибке UI
  показывает детерминированный текст движка.
- Канон: Нат 12 лет, любой взрослый/сексуализированный контент запрещён;
  мэр-синт и тайны Института не раскрываются до 2287; Трэвис остаётся
  неуверенным до 2287.

## 7. Narrator

- Включается флагом `narrator.enabled`; по умолчанию выключен из-за латентности.
- Работает только для `look`, `travel`, `wait` (список в YAML).
- Вход: `EngineResponse.diff`, состояние после хода, сцена. Выход: 1–2 абзаца.
- Текст косметический: в игровой журнал не пишется, состояние не меняет.
- При ошибке UI остаётся на тексте движка.

## 8. Потоки и UI

- `TurnService` делит ход на `prepare` (LLM, worker), `apply` (Engine, main
  thread), `embellish` (LLM, worker).
- В worker нельзя вызывать `Engine` и читать живое состояние: передаётся
  `TurnContext` / `state_copy()`.
- Пока идёт вызов, ввод заблокирован, в строке — «Модель думает…»; окно, `Esc`,
  `PgUp/PgDn` продолжают работать.
- Stale-check: `apply` проверяет, что ход и игровое время не изменились с момента
  `prepare`; при сбое показывается понятная ошибка, техкод остаётся в данных.
- После успешного хода UI отдельной строкой «Последствия: ...» показывает
  изменения `EngineResponse.diff` (место, время, нужды, Стержень, крышки,
  инвентарь, флаги мира, финал). Пустой diff и служебный `turn` не выводятся.

## 9. Логи

- Игровой журнал — по-прежнему append-only state journal.
- LLM-лог — отдельный `logs/<session>-llm.jsonl`: агент, попытка, модель,
  latency, usage, finish_reason, `max_tokens`/`timeout_s` запроса,
  prompt/response (по флагу).
- `logging.prompts: false` пишет только длины/хеши. Ключи не логируются.
- `--no-log` отключает и игровой, и LLM-лог.

## 10. Гейт Stage 3

1. `features.llm: true` + недоступный провайдер → код 2, понятная ошибка, без
   traceback.
2. Невалидный ответ → 0 изменений состояния и игрового журнала; retry ровно
   `max_attempts`.
3. Parser возвращает только ID активного среза.
4. Полный маршрут через LLM даёт тот же финальный state, что и rules-парсер:
   `2285-10-15T18:08`, `turn=16`, `caps=160`, Нат на месте.
5. Dialogue не выдумывает ID/предметы/локации; Нат не проходит взрослый контент.
6. UI не фризится на 15–20 с; ввод не дублирует ход; терминал терминален.
7. Промпты/ответы логируются по флагу; ключей в логах нет.

Unit-тесты используют fake transport и не ходят в сеть. Живые проверки —
`tools/llm_gate.py` (маршрут, негативные пробы, одна реплика диалога),
`tools/ui_live_smoke.py` (окно App с worker-потоками, resize, пауза/выход) и
opt-in pytest-маркер `llm`.

## 11. Реализация Stage 3

- `agents/client.py` + `transport.py` — OpenAI-совместимый клиент и подменяемый
  транспорт; `llm_log.py` — отдельный JSONL-лог.
- `agents/parser_agent.py` — строгий JSON-парсер с repair и канонизацией ID.
- `agents/dialogue_agent.py`, `agents/narrator_agent.py`, `agents/cosmetic.py` —
  косметические агенты, общий JSON/repair-цикл и пост-фильтр канона/ID.
- `engine/registry.py` — `PersonaDef` и `Registry.personas`; `engine/validator.py`
  проверяет схему персоны, возраст и `nsfw` (Нат — только `strictly_forbidden`).
- `agents/turn.py` и `ui/app.py` — `prepare`/`apply`/`embellish` с worker-потоками,
  stale-check по `turn` и времени, блокировкой ввода и «Модель думает…».
- `config/settings.yaml`: `features.llm: true`; `--no-llm` — dev/test-режим.
- P1-полировка: у каждого агента свои `max_tokens`/`timeout_s`; UI показывает
  `diff` строкой «Последствия»; ошибки в UI/headless без машинных кодов;
  Market/Dugout остаются временным SVG до отзывов плейтеста (`docs/SVG.md`).
- Пост-плейтест (DEC-20): dialogue `max_tokens: 2048`, `timeout_s: 45`; grounding
  диалога получает `recent_events`/`dialogue_history`; `TurnService` пишет
  `dialogue` в JSONL; вкладка «История» (`F1`) читает события и историю диалогов
  через `Engine`; «Разговор» показывает полный прокручиваемый лог.
- Проверки: `tests/test_stage3_acceptance.py` (офлайн-маршрут, сверка с rules-эталоном,
  негативные пробы), `tests/test_llm_dialogue.py`, `tests/test_presentation.py`,
  `tests/test_preflight.py`, `tools/llm_gate.py` и `tools/ui_live_smoke.py`
  (живой провайдер).
