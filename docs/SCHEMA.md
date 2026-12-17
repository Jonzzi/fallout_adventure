# SCHEMA

> Рабочий контракт рантайма. Общая модель контента — в `CONTENT.md`; примеры ниже относятся
> к текущему срезу.

Контракт данных sprint 1. Все runtime-модели — Pydantic v2 с `extra="forbid"`.
Неизвестное поле — ошибка загрузки, а не «проглотим».

## 1. Общие правила

- UTF-8, YAML 1.2, отступ 2 пробела.
- Строки с `:`, `,`, `(`, `)` и кавычками — всегда в кавычках.
- ID: `base_dc:<kind>_<snake_case>`; `kind` ∈ `loc`, `npc`, `item`, `pc`.
- `name` — машинное имя без пробелов; `display_name` — русское имя для UI.
- Даты — ISO `YYYY-MM-DDTHH:MM`; время суток — `"HH:MM"`.
- Ссылки хранятся только каноническими ID. Алиасы живут в `aliases: []`.
- Закрытый мир: любая ссылка обязана резолвиться в загруженном срезе.

## 2. Локация (`data/locations.yaml`)

```yaml
- id: base_dc:loc_publick_occurrences
  name: publick_occurrences
  display_name: "Редакция «Общественные события»"
  type: interior          # interior | exterior | room | stall
  district: lower         # upper_stands | stands | lower | wall | gates
  description: |
    Статическое описание. Без NPC, без состояния, без «сейчас».
  ambient: "Скрип станка, запах бумаги и машинного масла."
  svg: publick_occurrences.svg
  exits:
    - destination: base_dc:loc_market_square
      travel_time_min: 1
      label: "Выйти на рынок"
      locked: false
  aliases: ["редакция", "газета", "Publick Occurrences"]
```

Запрещено в локации: `npcs_present`, `schedule`, `containers`, `items`, `spawns`, `vendors`,
`npc_residents`, `secrets`, `svg_spec`, `view`, `parent_location`, `travel_time`.
Присутствие NPC и товары выводятся из карточек; контейнеры выключены фичей.

### Выходы

- `destination` — активная локация; self-loop запрещён.
- `travel_time_min` — целое ≥ 1; одинаково в обе стороны.
- reciprocity: если A→B есть, то B→A есть с тем же временем.
- `locked: true` в sprint 1 не используется; validator считает ошибкой.
- UI-категория перехода — производная: 1–2 мин «рядом», 3–10 «коротко», >10 «далеко».

Граф sprint 1 — звезда вокруг рынка:
`publick ↔ market 1`, `takahashi ↔ market 1`, `dugout ↔ market 2`.
Прямых интерьер→интерьер рёбер нет.

## 3. Персонаж (`data/characters.yaml`)

```yaml
- id: base_dc:npc_nat_wright
  full_name: "Натали Райт"
  display_name: "Нат"
  role: "младшая сестра, разносчица газет"
  age: 12
  description: "Короткая рантайм-справка для UI и talk."
  persona: personas/nat_wright.yaml     # богатый текст; Stage 3: Registry.personas
  aliases: ["Нат", "Натали", "nat"]
  sells: []
  canon_lock: true
  schedule:
    - { start: "00:00", end: "09:00", location: base_dc:loc_publick_occurrences, activity: "дома, собирает газеты" }
    - { start: "09:00", end: "18:00", location: base_dc:loc_market_square, activity: "продаёт газету на площади" }
    - { start: "18:00", end: "24:00", location: base_dc:loc_publick_occurrences, activity: "дома, ужин" }
```

- `age` — целое или `null`; у Нат строго 12. Для нечеловека — `age: null`, `age_note`.
- `persona` — путь внутри пака; файл хранит `identity/personality/values/…`.
  В Stage 3 персона валидируется и загружается в `Registry.personas` для диалога;
  `description` остаётся краткой рантайм-справкой UI. Если файла нет — ошибка.
  Для несовершеннолетних `nsfw` обязан быть `strictly_forbidden`.
- `sells` — ID предметов; цена берётся из `items[].value`, не дублируется.
- `aliases` — «Бобровски» у Вадима, «робот» у Такахаси.
- `depth` не используется; удалён из схемы.

### Расписание

- `start`/`end` — `"HH:MM"`; `end < start` означает переход через полночь.
- `location: null` — NPC за кадром, не присутствует и не доступен для `talk`.
- Для каждого NPC: записи не пересекаются и покрывают все 24 часа. Дыра — ошибка.
- Присутствие в момент `t`: запись, содержащая `t` (полуинтервал `[start, end)`),
  с непустой локацией, равной текущей. Расписание — единственный источник присутствия.
- Один NPC не может стоять в двух местах; overlap ловится validator-ом.

## 4. Предмет (`data/items.yaml`)

```yaml
- id: base_dc:item_food_noodles_takashi
  name: noodles_takashi
  display_name: "Лапша Такахаси"
  type: consumable          # consumable | clothing | tool | weapon | ammo | junk
  subtype: food
  description: "Горячая, солёная, с привкусом консервов."
  consume_text: "Пар ударяет в лицо. На минуту становится тепло."
  weight: 0.4
  value: 25
  legality: legal
  rarity: common
  stackable: false
  consumed_on_use: true
  tradable: true
  outfit_tag: null
  on_consume:               # дельты со знаком
    hunger: -30
    thirst: -5
    core_strength: 5
  aliases: ["лапша", "noodles"]
```

- `on_consume` разрешён только для `consumable`; ключи: `hunger`, `thirst`, `fatigue`,
  `radiation`, `health`, `core_strength`.
- Нужды растут 0→100: еда/питьё дают **минус**. `core_strength` — плюс/минус.
- `special_temp` в sprint 1 запрещён (Pydantic `extra=forbid`). Условные эффекты, зависимость,
  износ (`condition`) отсутствуют.
- `value` — базовая цена; скидки/наценки — позже.
- `outfit_tag` только у носимого; пальто — `press`, шляпа — `press`.

## 5. Конфиги

### `config/settings.yaml`
Ключи: `meta`, `paths`, `game` (`pack`, `player_id`, `player_name`), `sprint.locations`
(единственный источник активного среза), `features` (все флаги sprint 1:
LLM/dice/quests/ledger/factions/combat/saves/containers/encumbrance/addiction/special_temp =
false), `window`, `logging` (`jsonl`, `session_prefix`). Каталог журнала — один:
`paths.logs_dir`. `player_name` — отображаемое имя игрока, ID остаётся `player_id`.

### `config/rules.yaml`
`start` (дата/время, локация, Стержень, нужды), `time` (`day_start_hour`,
`night_start_hour`, `night_alpha`, `season_by_month`, `action_cost_min`, `wait`,
`proposed_cost_clamp`),
`needs`, `core_strength`, `shortfall` (последствия нехватки крышек),
`inventory.starting_kit`, `parser.macro_max_intents`. Стартовые значения — только здесь.

### `config/economy.yaml`
`start_caps: 200`, доходы выпуска, обязательные/операционные расходы.
Инвариант проверяется при загрузке: `net_per_issue / issue_period_days >=
mandatory_daily + operational_daily`.

### `data/packs/<pack_id>/manifest.yaml`
`id`, `version`, `schema_version`, `data` (пути), `assets`, `provides` (полный инвентарь пака),
`requires`, `migrations`, `counts`. Дублирования `sprint_scope` нет: активный срез — только
`settings.sprint.locations`. Валидатор сверяет `provides` с фактическими файлами.

## 6. Состояние

`GameState`: `schema_version`, `save_id`, `session_id`, `rng_seed`, `turn`, `clock`, `player`,
`world_flags`, `npcs`, `relations`, `faction_rep`, `quests`, **`game_over`**.
`GameOverState`: `reason`, `at`, `epilogue`.
`PlayerState`: `id`, `name`, `location`, `core_strength`, `needs`, `caps`, `inventory`,
`equipped`, `outfit_tag`, `last_social_at` (инициализируется при старте).
`GameClock`: `moment`, `day_start_hour`, `night_start_hour`, `season_by_month`;
`season`/`is_night` — вычисляемые. Месяц в коде не хардкодится.

Инварианты: `location` существует; каждый `inventory[].item_id` существует; `caps >= 0`;
нужды 0…100; health 0…100; `core_strength` 0…100; при `game_over != null` коммит уже случился.

### Сутки и списания

- В 00:00 сначала проверяется смерть после начислений за прожитые минуты. Если игрок мёртв,
  суточные списания не выполняются и новые сутки не начинаются.
- Если смерть не наступила, начисляется `daily_expenses.auto_charge` (14 + 6 = 20 крышек).
- Нехватка крышек ставит флаг `economy.shortfall.flag` (`nat_underfed`) и применяет
  `rules.shortfall.nat_underfed.core_strength_per_day` один раз за сутки.
- После терминала `status`/`help` не двигают время и не увеличивают `turn`.

## 7. Интенты

| action | Поля | Стоимость |
|---|---|---|
| `travel` | `destination` | `exit.travel_time_min` |
| `look` | — | 1 мин |
| `examine` | `target` | 2 мин |
| `talk` | `target`, `topic?` | 5 мин |
| `buy` | `item`, `vendor?`, `quantity ≥1` | 2 мин |
| `consume` | `item` | 5 мин |
| `wait` | `minutes ≥1` | ровно `minutes` |
| `inventory` | — | 0 |
| `status` | — | 0 |
| `help` | — | 0 |

Общие поля: `source` (`player|rules|llm|auto`), `proposed_time_min?`.
`EngineResponse`: `ok`, `action`, `narrative`, `diff`, `events`, `hints`, `error`,
`terminal`, `game_over`. `ErrorInfo`: `code`, `message`, `options[]`.
`TurnContext` (`engine/context.py`) — read-only срез: локация, выходы, присутствующие NPC,
инвентарь, крышки, момент, `game_over`. Его собирает движок; парсер не мутирует состояние.
`Engine.describe_current()` отдаёт стартовую сцену для UI без вызова `look` и без списания
времени.

Парсер (`parser/command_parser.py`) сопоставляет русские и английские формы, снимает
предлоги и простые падежи, резолвит алиасы через реестр и отдаёт канонические ID.
Окончательная проверка остаётся за движком. Ошибка парсера не является интентом и не
пишется как `intent_rejected`; UI показывает её из `ParseError.as_error_info()`.

Смерть: коммит немедленно, `terminal: true`, `game_over` заполнен. После неё разрешены только
`status` и `help`; остальные — `session_ended`.

## 8. Журнал

Запись JSONL: `seq`, `at` (игровое ISO-время), `kind`, `payload`, `source`.
Файл `logs/session-<session_id>.jsonl`, только append. `dump` пишет копию, не трогая живой файл.
События минимум: `session_started`, `intent_applied`, `intent_rejected`, `item_bought`,
`item_consumed`, `travel`, `talk`, `wait`, `day_started`, `daily_charge`, `shortfall`,
`game_over`, `session_ended`. После терминала разрешённые `status`/`help` пишут
`intent_applied` с `after_terminal: true`; отклонённые игровые интенты новых записей не
порождают.

## 9. Валидация пака (ошибка = отказ загрузки)

1. Уникальные ID; все активные локации из `settings.sprint.locations` существуют.
2. Выходы: destination активен, reciprocal, одинаковое время, без self-loop.
3. Расписания: 24h coverage, без overlap, локации активны или `null`.
4. `sells` и `starting_kit` резолвятся; стартовый кит не пуст.
5. `on_consume` только у consumable и только разрешённые ключи; `special_temp` отсутствует.
6. SVG-файл каждой активной локации существует и парсится как XML.
7. `manifest.provides` = фактический инвентарь активного среза; `counts` совпадают.
8. Нат `age: 12`; канон-локи включены.
9. Никаких ссылок на неактивные локации/предметы/NPC.
