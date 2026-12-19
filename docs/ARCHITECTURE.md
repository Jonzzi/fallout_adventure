# ARCHITECTURE

Планируемая архитектура программы. Документ описывает границы модулей, контракты и порядок
работы; он не является отчётом о реализации. Статус модулей: **есть в плане** — ещё не
написан, **каркас** — форма зафиксирована, **позже** — отдельная стадия.

## 1. Цели архитектуры

1. Детерминированное ядро, которое можно тестировать без UI и без LLM.
2. Один писатель состояния и один транзакционный коммит на ход.
3. Замена парсера «правила → LLM» без переписывания движка.
4. Контент-паки без изменения кода ядра.
5. UI, который не знает правил игры и не мутирует состояние.
6. Возможность позже добавить сейвы, квесты, отношения, бой и миграции, не ломая контракт.

## 2. Ограничения

- Python 3.11, `venv`, pygame-ce, Pydantic v2, PyYAML, cairosvg, pytest.
- Один процесс, один игрок, один поток — писатель состояния.
- До Stage 3 сеть не используется. После — только локальный OpenAI-совместимый сервер.
- Все игровые числа — в YAML; код получает их через конфиг.
- Никакого HTML/веб-рендера; SVG растеризуется в PNG для SDL.
- Ошибка загрузки пака — отказ старта, а не «частичная игра».

## 3. Принципы

- **Направление зависимостей внутрь.** UI и парсер зависят от контрактов движка; движок не
  импортирует UI, парсер или агентов.
- **Контент неизменяем.** После загрузки `Registry` не меняется. Динамика — только в
  `GameState`.
- **Копия на ход.** Движок работает с deep-copy состояния; коммит — одна замена ссылки.
- **Ошибки как данные на границе.** Неизвестная команда и отсутствующий NPC — нормальный
  `EngineResponse` с кодом, а не исключение.
- **Fail closed.** Невалидный пак, невалидный интент от LLM или повреждённый сейв не
  приводят к «примерно правильной» игре.
- **Инъекция зависимостей.** Время, RNG, LLM-клиент, лог и пути передаются снаружи; нет
  глобального синглтона.
- **Фича-флаги.** Незрелые системы выключены в `settings.features` и не влияют на ядро.

## 4. Контекст системы

```
┌─────────────────────────────────────────────────────────────┐
│                         pygame-ce                           │
│  ┌─────────────┐   текст    ┌──────────────┐   интенты     │
│  │  UI / App   │───────────▶│    Parser    │──────────────┐ │
│  │  (view)     │            │ rules / LLM  │              │ │
│  └─────▲───────┘            └──────────────┘              ▼ │
│        │ EngineResponse                          ┌───────────┐
│        │                                         │  Engine   │
│  ┌─────┴───────┐        GameState / diff         │  (core)   │
│  │  Renderer   │◀────────────────────────────────│           │
│  │ SVG → PNG   │                                 └─────┬─────┘
│  └─────────────┘                                       │
│                                                  ┌─────▼─────┐
│  config/*.yaml ──▶ Loader ──▶ Registry ─────────▶│  State    │
│  data/packs/**      │          (immutable)        │  (memory) │
│                     ▼                             └─────┬─────┘
│                 Validator                               │ append
│                                                     ┌───▼───────┐
│                                                     │ EventLog  │
│                                                     │  JSONL    │
│                                                     └───────────┘
└─────────────────────────────────────────────────────────────┘
```

Внешний LLM-сервер появляется только на Stage 3+ как ещё один адаптер парсера/диалога.
Он не входит в контур записи состояния.

## 5. Модульная карта

```
main.py                        entrypoint: пути, загрузка, App.run()
config/                        settings / rules / economy (манифест — в паке)
engine/
  state.py                     GameState, GameClock, Needs, PlayerState, GameOverState
  intents.py                   Intent union, EngineResponse, ErrorInfo, Change
  registry.py                  LocationDef, CharacterDef, ItemDef, ScheduleEntry, Registry
  config.py                    Settings, Rules, Economy (Pydantic)
  loader.py                    чтение YAML, сборка пака, style, personas, recent_events
  validator.py                 закрытый мир, reciprocity, расписания, стартовый кит, SVG/спрайты, события
  rules.py                     типизированный доступ к правилам, стоимости, формулы
  schedules.py                 парсинг HH:MM, покрытие суток, presence_at()
  event_log.py                 append-only JSONL, seq, flush, dump copy
  context.py                   TurnContext: read-only срез для парсера и UI
  core.py                      Engine: транзакция, интенты, diff, память событий/диалогов
parser/
  command_parser.py            детерминированный текст → Intent[]
  protocol.py                  Protocol парсера (общий для rules/LLM)
ui/
  app.py                       главный цикл, ввод, прокрутка панелей, модалки, «История», терминал
  layout.py                    адаптивные прямоугольники
  render.py                    SVG → PNG, слои NPC/гости, кэш, night-фильтр, placeholder
  widgets.py                   панели, прокрутка, список, поле ввода
  theme.py                     шрифты, цвета, отступы
agents/                        Stage 3: client, transport, grounding, schema, parser_agent,
                               cosmetic, dialogue_agent, narrator_agent, turn, llm_log
saves/                         позже: snapshot store, migrations
tools/
  extract_staging.py           извлечение из chat/ (есть)
  validate_pack.py             CLI-валидатор пака
  llm_gate.py                  живой гейт Stage 3 (опционально, с провайдером)
tests/                         unit / integration / acceptance / ui smoke
data/packs/<pack_id>/          manifest, data, personas, assets
```

Статус C1–C12: `config`, `state`, `intents`, `event_log`, `registry`, `schedules`,
`loader`, `validator`, `context`, `core`, `parser`, `agents`, `ui` и
`tools/validate_pack.py` реализованы и покрыты тестами; `main.py` запускает окно,
headless-режим, `--diagnose` или `--parse-only`, а в обычном режиме требует
LLM-провайдера (`--no-llm` оставлен для dev/test). Плейтест-обвязка: `run.sh`,
`tools/preflight.py`, `README.md`, `docs/PLAYTEST.md`. Черновые формы из staging в
рантайм не копируются, `saves` остаются на потом.

## 6. Правила зависимостей

| Модуль | Может импортировать | Запрещено |
|---|---|---|
| `engine.core` | stdlib, `state`, `intents`, `registry`, `config`, `rules`, `schedules`, `event_log` | `ui`, `parser`, `agents` |
| `engine.event_log` | stdlib, `intents` (`GameEvent`) | `core`, `ui`, `loader` |
| `engine.intents` | stdlib, `pydantic`, `state` (`GameOverState`) | `core`, `ui`, `loader` |
| `engine.state` | stdlib, `pydantic` | `core`, `ui`, `loader` |
| `engine.loader` | stdlib, `yaml`, `config`, `registry`, `validator` | `core`, `ui` |
| `engine.validator` | `registry`, `config`, `rules`, `schedules` | `core`, `ui` |
| `engine.registry` | stdlib, `pydantic` | `core`, `ui`, `loader` |
| `engine.schedules` | stdlib, `registry` (типы `ScheduleEntry`) | `core`, `ui` |
| `parser.command_parser` | `engine.intents`, `engine.context`, read-only `engine.registry` | `engine.core`, `ui` |
| `main.py` | `engine.config`, `engine.loader`, `engine.core`, `engine.event_log`, `parser.command_parser`, `agents.*`, `ui.app`, `ui.presentation` | `ui.*` internals, `engine.core` writing |
| `ui.*` | `engine.core` (публичный фасад), `engine.intents`, `engine.config`, `engine.state` (чтение), `engine.registry` (чтение), `parser.protocol`, `agents.turn`, `ui.*` | писать в `state`, приватные методы `engine.*`, `parser.command_parser` |
| `agents.*` | `engine.intents`, `engine.context`, `engine.state` (чтение/копия), read-only `registry`, `engine.config`, HTTP-клиент | `engine.core`, `ui`, запись файлов состояния |
| `saves.*` (позже) | `engine.state`, `registry` | `ui` |

Проверка: на CI позже добавить import-linter или простой AST-тест. Нарушение направления —
архитектурный дефект, а не стилистика.

Запись файлов разрешена только:
- `EventLog` — в `logs/`;
- `saves.SaveStore` — в `saves/` (позже);
- `tools/*` — офлайн, вне рантайма.

## 7. Старт приложения

```
1. main.py читает CLI/env: путь к settings, режим (headless/ui), seed.
2. SettingsLoader читает config/settings.yaml, rules.yaml, economy.yaml.
3. PackLoader читает manifest.yaml и перечисленные data-файлы.
4. Validator проверяет схемы, ссылки, reciprocity, расписания, стартовый кит, SVG.
5. Registry собирается и замораживается; алиасы индексируются один раз.
6. EventLog открывается на append.
7. Engine.create() инициализирует GameClock, PlayerState, инвентарь, флаги, game_over=None,
   затем пишет session_started ровно один раз.
8. UI получает read-only view модели и запускает цикл.
```

Любой шаг 1–7 при ошибке завершает запуск с человекочитаемым сообщением и кодом. UI не
стартует с частично загруженным миром.

## 8. Ход игрока

```
UI: текст + контекст (локация, NPC, выходы, инвентарь)
        │
        ▼
Parser.parse(text, TurnContext) -> list[Intent] | ParseError
        │
        ▼
Engine.handle_many(intents)
    ├─ game_over? → только FREE_ACTIONS, иначе session_ended
    ├─ пустой макрос / превышен лимит → reject без коммита
    ├─ before = snapshot(state)
    ├─ work = deepcopy(state)
    ├─ для каждого интента: execute(work) → текст, события, diff
    │    └─ смерть → немедленный commit(work), terminal=True
    ├─ все ок → commit(work) один раз
    └─ ошибка → reject, state не меняется
        │
        ▼
EngineResponse(ok, action, narrative, diff, events, hints, error,
               terminal, game_over)
        │
        ├─ EventLog.append(...) уже выполнен при commit
        └─ UI обновляет панели; terminal → эпилог и закрытие сессии
```

Ключевые инварианты:
- reject не оставляет частичных изменений;
- смерть — единственное исключение: частичный макрос коммитится, потому что конец истории
  уже наступил;
- `turn += 1` ровно один раз на успешный `handle_many`;
- `EngineResponse.diff` строится сравнением before/after, а не «на память»;
- UI никогда не вызывает редьюсеры напрямую.

## 9. Контракты

### 9.1. TurnContext

Read-only срез для парсера и UI. Собирается движком, не хранится в состоянии.

```python
class TurnContext(BaseModel):
    location: LocationDef
    exits: list[ExitDef]
    present_npcs: list[CharacterDef]
    inventory: list[InventoryItem]
    caps: int
    moment: datetime
    game_over: bool
```

Парсер использует его только для резолва имён и проверки очевидного; окончательная
валидация — в движке. Это защита от гонки и от доверия тексту игрока.

### 9.2. Parser

```python
class CommandParser(Protocol):
    def parse(self, text: str, ctx: TurnContext) -> list[Intent]: ...
```

- Детерминированная реализация — `parser.command_parser`.
- LLM-реализация появится позже и обязана возвращать те же `Intent`.
- Парсер не пишет состояние, не ходит в файлы, не вызывает движок.
- Ошибка парсера — `ParseError(code, message, options)`, UI показывает её как ответ.

### 9.3. Engine

```python
class Engine:
    @classmethod
    def create(cls, registry: Registry, settings: Settings, rules: Rules,
               economy: Economy, log: EventLog | None = None) -> "Engine": ...

    def handle_many(self, intents: list[Intent]) -> EngineResponse: ...
    def handle(self, intent: Intent) -> EngineResponse: ...

    def context(self) -> TurnContext: ...
    def present_npcs(self) -> list[CharacterDef]: ...
    def available_exits(self) -> list[ExitDef]: ...
    def state_copy(self) -> GameState: ...  # read-only копия для UI/сейва
```

`FREE_ACTIONS` — только `status` и `help`; они разрешены после терминала и не меняют мир.

`create()` — единственная точка инициализации состояния. Она обязана:
- проверить стартовую локацию;
- собрать стартовый кит и экипировку;
- инициализировать `last_social_at`;
- проверить, что все стартовые предметы существуют;
- создать `GameOverState | None = None`.

### 9.4. Ответ и ошибки

`EngineResponse` содержит `terminal` и `game_over`; это не выводится из diff.
`ErrorInfo.code` — стабильный машинный код, `message` — русский текст, `options` —
заземлённые варианты для UI/LLM retry.

Коды минимум: `empty_macro`, `macro_too_long`, `unknown_command`, `unknown_destination`,
`no_exit`, `npc_absent`, `item_absent`, `not_for_sale`, `not_enough_caps`,
`not_consumable`, `session_ended`, `invalid_pack`, `llm_unavailable`, `llm_invalid_output`.

## 10. Состояние и транзакции

`GameState` — полный снапшот: версия схемы, идентификаторы, ход, часы, игрок, флаги мира,
динамика NPC, заделы отношений/фракций/квестов, `game_over`.

Игрок в состоянии — `PlayerState`; конкретная личность и стартовые значения приходят из
конфига пака, а не из имени класса.

- Модели Pydantic v2, `extra="forbid"` на границах.
- `GameClock` иммутабелен; `advance()` возвращает новый объект.
- Инвентарь — список стаков `{item_id, quantity}`; экипировка — отдельный словарь слотов.
- Нужды 0…100 (100 = смерть), здоровье 0…100 (0 = смерть), Стержень 0…100 (0 = конец).
- `world_flags` — только булевы сюжетные факты, не «мешок всего».
- Динамика NPC — `alive`, флаги; расписание и локация в состоянии не дублируются.
- Глубокое копирование только на границе хода; внутри — работа с `work`.

Позже, при сейвах, состояние сериализуется целиком и не зависит от объектов Python.

## 11. Время, расписания, присутствие

- Время — `datetime`; никакого `time.time()` в игровой логике.
- Сезон вычисляется по `rules.time.season_by_month`; месяц в коде не хардкодится.
- Ночь — по `day_start_hour`/`night_start_hour`.
- Стоимость действия — `action_cost_min`; для `travel` перекрывается
  `exit.travel_time_min`.
- `wait` ограничен `max_minutes`; длинный сон/ожидание идёт по шагам и не перескакивает
  смерть или смену суток.
- Нужды начисляются за прожитые минуты; сезонные множители — из правил.
- Расписание NPC: полуинтервалы `[start, end)`, переход через полночь поддержан.
- Валидатор требует полного покрытия суток и отсутствия пересечений.
- `location: null` — NPC за кадром; `talk`/`buy` с ним невозможны.
- Присутствие вычисляется в момент запроса, не кэшируется между ходами.

## 12. Контент и реестр

- `Loader` читает только пути из манифеста, не сканирует диск «на удачу».
- `Registry` — неизменяемые словари по ID плюс индекс алиасов.
- `id_aliases.yaml` — офлайн-инструмент; в рантайм не попадает.
- Закрытый мир: активный срез из `settings.sprint.locations`; всё остальное — ошибка ссылки.
- `Validator` проверяет: уникальность ID, reciprocal-выходы, время переходов, расписания,
  `sells`, стартовый кит, `on_consume`, наличие и парсинг SVG, соответствие `provides`,
  спрайты персонажей, якоря резидентов/`guest_slots` и `recent_events`.
- Слои NPC (`npc_fixtures`, `guest_slots`) — тоже контент: без изменения кода рендера
  добавляются новые персонажи и точки в сцене.
- Пак не может переопределить системные поля состояния.
- Ошибки валидатора собираются списком с путями и строками YAML; загрузка не начинается,
  пока список не пуст.

## 13. Экономика и инвентарь

- Крышки — скаляр, не предмет; цена товара — в карточке предмета.
- `buy`: товар должен продаваться текущим NPC, крышек хватает, quantity ≥ 1.
  Неизвестный `buy.item` парсер передаёт строкой; движок объясняет отказ по текущей
  локации/торговцу и перечисляет доступный здесь ассортимент. Если `vendor` указан,
  сначала проверяется его присутствие (`npc_absent`), затем ассортимент (`not_for_sale`).
- `consume`: предмет есть, `consumable`, эффекты применяются атомарно, предмет списывается
  при `consumed_on_use`.
- Вес, контейнеры, износ и зависимость выключены фича-флагами в baseline.
- Экономические инварианты проверяются валидатором конфига, а не UI.
- Позже: скидки, кража, долги, ledger — отдельные системы, не «ещё поля в buy».

## 14. Журнал и сохранения

### Сейчас
- JSONL, append-only, один файл на сессию.
- Запись: `seq`, `at`, `kind`, `payload`, `source`.
- `EventLog.append()` сразу пишет строку и flush; `dump()` делает копию, не перезаписывая
  живой файл.
- `settings.logging.jsonl: false` действительно отключает запись (без «тихого» дефолта).
- `dialogue`-события пишет `Engine.record_dialogue()` после успешной реплики NPC;
  `recent_events.yaml` задаёт статическую память мира. `Engine.dialogue_memory(npc_id)`
  объединяет релевантные события и последние реплики для grounding.

### Позже
- Сейв — снапшот `GameState` + версия схемы + версии паков + время + последний `seq`.
- Атомарная запись: temp-файл → fsync → rename.
- Миграции — цепочка `vN → vN+1`; неизвестная версия — отказ, не догадки.
- Терминальное состояние сохраняется как факт; загрузка не воскрешает сессию.
- Сейв не является журналом; журнал не является сейвом.

## 15. Парсер и LLM-слой

### Baseline
`command_parser` — нормализация регистра/пунктуации, таблица глаголов, резолв цели по
алиасам, проверка контекста, сборка `Intent[]`. Неизвестное — `unknown_command` с подсказками.
Макрос разделяется `;` или переводом строки; пустые сегменты игнорируются.
Для `buy.item` неизвестное название сохраняется строкой и объясняется движком по
локации/торговцу, а не отклоняется парсером.
Коды ошибок парсера: `empty_command`, `unknown_command`, `unknown_destination`, `no_exit`,
`exit_locked`, `destination_required`, `target_required`, `item_required`,
`invalid_quantity`, `invalid_wait`. Это не `intent_rejected`: движок ещё не вызывался.

### Stage 3+
```
текст + TurnContext + grounding
        │
        ▼
LLMClient.complete(messages, json_schema)  (таймаут, retry)
        │
        ▼
Pydantic-валидация Intent[]  ── invalid ──▶ repair-запрос (N раз)
        │ ok
        ▼
Engine.handle_many()
```

- Модель не получает файловую систему, состояние на запись или право менять цены/правила.
- Grounding-пакет: локация, выходы, присутствующие NPC, инвентарь, крышки, время, нужны,
  последние события, разрешённые действия. Всё — из состояния, не из фантазии.
- При недоступном LLM игра не подменяется правилами молча: показывается ошибка
  `llm_unavailable`, состояние не меняется. Это требование стадии, а не баг.
- Dialogue-агент возвращает только текст/настроение/подсказки; флаги и предметы меняются
  только через интенты.
- Narrator получает diff и hints, не состояние целиком; не пишет в лог сам.
- Director появится позже и сможет предлагать события только как интенты.
- Вызовы LLM — в worker-потоке; движок и запись состояния остаются в главном потоке.
- Таймауты, retry и лимит длины — в конфиге, не в коде.

## 16. UI

- `App` владеет циклом pygame, вводом, историей, модалками и терминальным экраном.
- `App` не знает правил: он вызывает `parser.parse` и `engine.handle_many`.
- View-модель: сцена, описание, присутствующие, выходы, статус, полный лог диалогов,
  инвентарь, подсказки, ошибка, модалка.
- Ввод: Enter — отправить, Esc — пауза/закрыть модалку, `PgUp/PgDn` — скролл хроники/
  модалок, `Ctrl+PgUp/PgDn` — скролл «Разговора», колесо мыши — панель под курсором
  (хроника/статус/разговор) или активная модалка, `H` — «История», ↑/↓ — история команд.
- Кликабельных зон действий нет; кнопки допустимы только в модалках паузы/терминала.
- `Renderer`: `cairosvg` → PNG → `pygame.image`; кэш по `(svg, size, night, present_ids)`;
  спрайты NPC кэшируются отдельно; placeholder при ошибке SVG/спрайта; ночь — фильтр.
  Резиденты вкладываются в якоря `scene-actors` до растеризации (перекрываются
  `scene-front`), гости ставятся поверх сцены по `guest_slots`.
- `Layout`: минимум 1024×640, максимум 1920×1200; левая колонка ~62%, правая ~38%;
  SVG 4:3, нарратив под ним, ввод снизу, статус сверху справа, диалоги снизу справа.
- 60 FPS, но перерисовка по dirty-флагам; текст не пересобирается каждый кадр.
- Headless-режим: тот же движок без pygame, для тестов и acceptance.
- `Engine.describe_current()` даёт стартовую сцену без списания времени; UI строит первый
  кадр по нему, не вызывая интент `look`.
- Хроника после каждой команды ставит в начало экрана последнюю запись; `PgUp/PgDn`
  двигают видимую область. На старте показывается начало сцены.
- «Разговор» показывает присутствующих, выходы и весь накопленный лог диалога; лог
  следует за хвостом, пока пользователь не пролистал вверх, и снова следует при
  возврате вниз. «История» (`H`) читает публичные события из пака и `dialogue`-записи
  журнала (через `Engine.dialogue_history()`), а не только UI-локальный буфер.
- Ночной фильтр включается по `GameClock.is_night`; прозрачность берётся из
  `rules.time.night_alpha`. Кэш рендерера — `(svg, size, night, present_ids)`.
- Эпилог и модалка паузы прокручиваются (`PgUp/PgDn` и колесо); длинный текст не
  обрезается.
- На терминале ввод заблокирован, показывается модалка с эпилогом и кнопкой «Закрыть»;
  при включённом JSONL рядом с живым журналом пишется копия `*-final.jsonl`.
- `main.py --headless` использует те же `parser` и `engine`, печатает ответы и завершается
  по `:q`/EOF/терминалу; `--no-log` отключает запись, `--seed` фиксирует seed. На
  терминале печатается эпилог и при включённом JSONL пишется `*-final.jsonl`.

## 17. Ошибки и наблюдаемость

- На границе — `ErrorInfo`, не traceback.
- Программные ошибки (нарушение инварианта, отсутствующий обязательный файл) — исключение и
  падение в dev; в проде — фатальный экран без продолжения игры.
- Каждый reject в живой игре пишется в JSONL с кодом и действием. После терминала
  отклонённые игровые интенты не порождают новых записей: смерть уже зафиксирована, а
  разрешённые `status`/`help` не меняют мир.
- Каждый старт пишет версии пака, схемы и конфига.
- Секреты/пути к моделям не логируются; промпты — по флагу.
- Не глотать исключения `except Exception: pass`.

## 18. Потоки и конкурентность

- Главный поток: pygame, ввод, движок, состояние, запись JSONL.
- Worker: только сетевой вызов LLM и, позже, тяжёлая растеризация (если понадобится).
- Результат worker-а возвращается в очередь; движок применяет его в главном потоке.
- Отмена/выход: worker получает флаг, UI не блокируется дольше таймаута.
- Один писатель состояния — это инвариант, а не соглашение.

## 19. Точки расширения

| Что | Как добавлять |
|---|---|
| Локация | YAML + SVG + reciprocal-выход + валидатор |
| NPC | YAML-карточка + персона + полное расписание + продажи |
| Предмет | YAML-карточка + цена + эффекты + ссылка в `sells`/ките |
| Пак | manifest + data + assets + версия + миграция |
| Новый интент | модель + ветка исполнения + тест + запись в whitelist |
| Новая система | фича-флаг + модель состояния + редьюсер + тесты + миграция сейва |
| LLM-агент | протокол + JSON-схема + grounding + retry + тесты на галлюцинации |
| SVG-стиль | `assets/style.yaml` + палитра района, без изменения кода рендера |

## 20. Тестовые швы

- `Engine.create(..., log=...)` — подмена журнала.
- `GameClock` — стартовая дата и время из конфига; тесты могут собрать часы напрямую.
- `rng_seed` — детерминированные броски (позже).
- `LLMClient` — Protocol; в тестах fake-клиент с очередью ответов.
- `Registry` — фикстурный мини-пак, не боевой контент.
- UI — `SDL_VIDEODRIVER=dummy` для smoke; логика UI не тестируется через скриншоты.
- Acceptance — headless-сценарий, который проверяет ответы и JSONL.

## 21. Соглашения кода

- Полные аннотации типов; `from __future__ import annotations`.
- Pydantic v2; `model_config = ConfigDict(extra="forbid")` на границах.
- Никаких изменяемых глобалов и «магических» констант баланса.
- Один модуль — одна ответственность; публичные функции — в `__all__` при необходимости.
- Ошибки на границе — данные; внутри — исключения для нарушения инвариантов.
- Имена: `snake_case`, классы `PascalCase`, константы `UPPER_SNAKE`.
- Комментарии — почему, а не что; русский текст UI, английские идентификаторы.
- Форматирование и линт — позже (ruff/black), но стиль фиксируется с первого модуля.

## 22. Риски и решения, которые ещё не приняты

| Риск | mitigation |
|---|---|
| Расползание scope | фича-флаги, стадии, gate на каждый этап |
| LLM галлюцинирует факты | grounding, JSON-схема, retry, движок-судья |
| UI начнёт менять состояние | dependency rule + code review + read-only view |
| Контент и схема разъедутся | единый валидатор, CI, staging → normalize |
| SVG съест время | placeholder, приёмка ядра раньше арта |
| Сейвы сломают совместимость | версия схемы + цепочка миграций |
| Смерть откатится | терминальный commit + тест на `session_ended` |
| Логи перезапишутся | append-only + dump copy + тест |

Не приняты окончательно: формат сейва (JSON vs SQLite), стратегия памяти диалогов,
конкретный LLM-провайдер, формат квестов, боевая система, упаковка релиза. Эти решения
фиксируются отдельными ADR до соответствующей стадии.

## 23. Порядок реализации baseline

Порядок выбран так, чтобы каждый шаг был тестируем без следующего:

1. `engine/config.py` — типизированные Settings/Rules/Economy; загрузка и ошибки.
2. `engine/state.py`, `engine/intents.py` — модели, `extra=forbid`, `game_over`.
3. `engine/registry.py` — определения и резолв алиасов без I/O.
4. `engine/schedules.py` — парсинг, покрытие, presence; юнит-тесты до загрузчика.
5. `engine/loader.py` + `engine/validator.py` — мини-пак, список `ValidationIssue`.
6. `engine/event_log.py` — append, seq, dump copy, флаг JSONL.
7. `engine/core.py` — транзакция, время, нужды, покупка/еда, смерть.
8. `parser/command_parser.py` — команды и контекст; headless-приёмка.
9. `ui/*` + `main.py` — окно, layout, SVG-кэш, ввод, модалки, терминал.
10. `tools/validate_pack.py` — CLI поверх валидатора; gate для контента.

После шага 8 приёмка уже проходит без окна. UI не начинается, пока ядро не зелёное.
Шаги 1–9 реализованы (C1–C7); baseline-приёмка и UI smoke зелёные.

