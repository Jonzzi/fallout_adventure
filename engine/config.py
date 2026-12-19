"""Типизированные конфиги проекта и их загрузка.

Конфиги читаются один раз на старте. Движок получает уже валидированные модели;
игровые числа не хардкодятся в коде. Манифест пака сюда не входит — он лежит в
`data/packs/<pack>/manifest.yaml`.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SCHEMA_VERSION = 1
SEASONS = ("winter", "spring", "summer", "autumn")
LETHAL_NEEDS = ("hunger", "thirst", "fatigue", "radiation")
SEASON_MULTIPLIER_KEYS = ("hunger", "thirst", "fatigue_awake")


class StrictModel(BaseModel):
    """База конфигов: лишние поля и опечатки — ошибка, а не тихий пропуск."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ConfigError(RuntimeError):
    """Ошибка чтения/валидации конфига с указанием файла и полей."""

    def __init__(self, path: Path, detail: str) -> None:
        self.path = path
        self.detail = detail
        super().__init__(f"{path}: {detail}")


# ---------------------------------------------------------------------------
# settings.yaml
# ---------------------------------------------------------------------------


class MetaConfig(StrictModel):
    project: str = Field(min_length=1)
    config_version: str = Field(min_length=1)
    schema_version: int = Field(ge=1)


class PathsConfig(StrictModel):
    packs_dir: Path
    logs_dir: Path
    saves_dir: Path


class GameConfig(StrictModel):
    pack: str = Field(min_length=1, pattern=r"^[a-z0-9_]+$")
    player_id: str = Field(min_length=1)
    player_name: str = Field(min_length=1)

    @field_validator("player_id")
    @classmethod
    def _player_id(cls, value: str) -> str:
        if ":" not in value or any(ch.isspace() for ch in value):
            raise ValueError(f"некорректный ID игрока: {value!r}")
        return value


class SprintConfig(StrictModel):
    locations: tuple[str, ...] = Field(min_length=1)

    @field_validator("locations")
    @classmethod
    def _unique_locations(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("активные локации не должны дублироваться")
        for loc in value:
            if ":" not in loc or any(ch.isspace() for ch in loc):
                raise ValueError(f"некорректный ID локации: {loc!r}")
        return value


class FeaturesConfig(StrictModel):
    llm: bool = False
    dice: bool = False
    quests: bool = False
    ledger: bool = False
    factions: bool = False
    combat: bool = False
    saves: bool = False
    containers: bool = False
    encumbrance: bool = False
    addiction: bool = False
    special_temp: bool = False


class WindowConfig(StrictModel):
    title: str = Field(min_length=1)
    default_size: tuple[int, int]
    min_size: tuple[int, int]
    max_size: tuple[int, int]
    resizable: bool = True
    fps: int = Field(ge=15, le=240)

    @model_validator(mode="after")
    def _sizes(self) -> "WindowConfig":
        for name, size in (
            ("default_size", self.default_size),
            ("min_size", self.min_size),
            ("max_size", self.max_size),
        ):
            if len(size) != 2 or any(v <= 0 for v in size):
                raise ValueError(f"{name} должен быть парой положительных чисел")
        min_w, min_h = self.min_size
        def_w, def_h = self.default_size
        max_w, max_h = self.max_size
        if min_w > max_w or min_h > max_h:
            raise ValueError("min_size не может быть больше max_size")
        if not (min_w <= def_w <= max_w and min_h <= def_h <= max_h):
            raise ValueError("default_size должен лежать между min_size и max_size")
        return self


class LoggingConfig(StrictModel):
    jsonl: bool = True
    session_prefix: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")


# ---------------------------------------------------------------------------
# llm.yaml
# ---------------------------------------------------------------------------

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_NARRATOR_ACTIONS = (
    "look",
    "travel",
    "wait",
    "talk",
    "buy",
    "consume",
    "examine",
    "inventory",
    "status",
    "help",
)


class LLMMetaConfig(StrictModel):
    schema_version: int = Field(ge=1)


class LLMProviderConfig(StrictModel):
    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key_env: str | None = None
    startup_timeout_s: int = Field(ge=1, le=120)
    max_attempts: int = Field(ge=1, le=5)
    temperature: float = Field(ge=0, le=2)
    seed: int = Field(ge=0)
    structured_output: Literal["json_schema", "json_object"] = "json_schema"
    health_check: bool = True

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not (value.startswith("http://") or value.startswith("https://")):
            raise ValueError("base_url должен начинаться с http:// или https://")
        if any(ch.isspace() for ch in value):
            raise ValueError("base_url не должен содержать пробелы")
        return value

    @field_validator("api_key_env")
    @classmethod
    def _api_key_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _ENV_NAME_RE.match(value):
            raise ValueError("api_key_env должен быть именем переменной в UPPER_SNAKE")
        return value


class LLMParserConfig(StrictModel):
    max_input_chars: int = Field(ge=1, le=20000)
    free_actions: bool = True
    max_tokens: int = Field(ge=64, le=8192)
    timeout_s: int = Field(ge=1, le=600)


class LLMDialogueConfig(StrictModel):
    enabled: bool = True
    temperature: float = Field(ge=0, le=2)
    max_chars: int = Field(ge=1, le=4000)
    max_persona_chars: int = Field(ge=100, le=20000)
    max_tokens: int = Field(ge=64, le=8192)
    timeout_s: int = Field(ge=1, le=600)


class LLMNarratorConfig(StrictModel):
    enabled: bool = False
    actions: tuple[str, ...] = Field(min_length=1)
    temperature: float = Field(ge=0, le=2)
    max_chars: int = Field(ge=1, le=4000)
    max_tokens: int = Field(ge=64, le=8192)
    timeout_s: int = Field(ge=1, le=600)

    @field_validator("actions")
    @classmethod
    def _actions(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = [action for action in value if action not in _NARRATOR_ACTIONS]
        if unknown:
            raise ValueError(f"неизвестные действия нарратора: {unknown}")
        if len(set(value)) != len(value):
            raise ValueError("действия нарратора не должны дублироваться")
        return value


class LLMLoggingConfig(StrictModel):
    enabled: bool = True
    prompts: bool = True
    max_field_chars: int = Field(ge=100, le=200000)


class LLMConfig(StrictModel):
    meta: LLMMetaConfig
    provider: LLMProviderConfig
    parser: LLMParserConfig
    dialogue: LLMDialogueConfig
    narrator: LLMNarratorConfig
    logging: LLMLoggingConfig


class Settings(StrictModel):
    meta: MetaConfig
    paths: PathsConfig
    game: GameConfig
    sprint: SprintConfig
    features: FeaturesConfig
    window: WindowConfig
    logging: LoggingConfig


# ---------------------------------------------------------------------------
# rules.yaml
# ---------------------------------------------------------------------------


class StartNeeds(StrictModel):
    hunger: float = Field(ge=0, le=100)
    thirst: float = Field(ge=0, le=100)
    fatigue: float = Field(ge=0, le=100)
    radiation: float = Field(ge=0, le=100)
    health: float = Field(ge=0, le=100)


class StartConfig(StrictModel):
    year: int = Field(ge=1, le=9999)
    month: int = Field(ge=1, le=12)
    day: int = Field(ge=1, le=31)
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)
    location: str = Field(min_length=1)
    core_strength: float = Field(ge=0, le=100)
    needs: StartNeeds
    intro: str | None = Field(default=None, min_length=1)
    goal: str | None = Field(default=None, min_length=1)

    @field_validator("intro", "goal")
    @classmethod
    def _text_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("стартовый текст не может быть пустым")
        return value

    @model_validator(mode="after")
    def _valid_moment(self) -> "StartConfig":
        try:
            datetime(self.year, self.month, self.day, self.hour, self.minute)
        except ValueError as exc:
            raise ValueError(f"некорректная стартовая дата/время: {exc}") from exc
        return self

    @property
    def moment(self) -> datetime:
        return datetime(self.year, self.month, self.day, self.hour, self.minute)


class ActionCosts(StrictModel):
    look: int = Field(ge=0)
    examine: int = Field(ge=0)
    talk: int = Field(ge=0)
    buy: int = Field(ge=0)
    consume: int = Field(ge=0)
    travel: int = Field(ge=0)
    inventory: int = Field(ge=0)
    status: int = Field(ge=0)
    help: int = Field(ge=0)
    wait: int = Field(ge=0)


class WaitConfig(StrictModel):
    max_minutes: int = Field(ge=1, le=1440)


class ClampConfig(StrictModel):
    min: int = Field(ge=0)
    max: int = Field(ge=0)

    @model_validator(mode="after")
    def _range(self) -> "ClampConfig":
        if self.min > self.max:
            raise ValueError("proposed_cost_clamp.min не может быть больше max")
        return self


class TimeConfig(StrictModel):
    day_start_hour: int = Field(ge=0, le=23)
    night_start_hour: int = Field(ge=0, le=23)
    night_alpha: float = Field(ge=0, le=1)
    season_by_month: dict[str, tuple[int, ...]]
    action_cost_min: ActionCosts
    wait: WaitConfig
    proposed_cost_clamp: ClampConfig

    @field_validator("season_by_month")
    @classmethod
    def _seasons(cls, value: dict[str, tuple[int, ...]]) -> dict[str, tuple[int, ...]]:
        if set(value) != set(SEASONS):
            raise ValueError(f"season_by_month должен содержать ровно {SEASONS}")
        months = [month for season in SEASONS for month in value[season]]
        if sorted(months) != list(range(1, 13)):
            raise ValueError("season_by_month должен покрывать месяцы 1..12 без повторов")
        return value

    @model_validator(mode="after")
    def _day_night(self) -> "TimeConfig":
        if self.day_start_hour >= self.night_start_hour:
            raise ValueError("day_start_hour должен быть меньше night_start_hour")
        return self

    def season_for_month(self, month: int) -> str:
        for season, months in self.season_by_month.items():
            if month in months:
                return season
        raise ValueError(f"месяц {month} не покрыт season_by_month")


class NeedsRates(StrictModel):
    hunger: float = Field(ge=0)
    thirst: float = Field(ge=0)
    fatigue_awake: float = Field(ge=0)
    fatigue_asleep: float = Field(le=0)
    radiation_ambient: float = Field(ge=0)
    health_regen: float = Field(ge=0)


class NeedsThresholds(StrictModel):
    mild: float = Field(ge=0)
    serious: float = Field(ge=0)
    critical: float = Field(ge=0)
    lethal: float = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> "NeedsThresholds":
        if not (self.mild < self.serious < self.critical < self.lethal):
            raise ValueError("пороги нужд должны возрастать: mild < serious < critical < lethal")
        return self


class NeedEffect(StrictModel):
    check_penalty: int = Field(default=0, ge=0)
    core_drain_per_hour: float = Field(default=0.0, ge=0)
    game_over: bool = False


class NeedsEffects(StrictModel):
    mild: NeedEffect
    serious: NeedEffect
    critical: NeedEffect
    lethal: NeedEffect


class HealthConfig(StrictModel):
    min: float = Field(ge=0)
    max: float = Field(ge=0)
    death_at: float = Field(ge=0)

    @model_validator(mode="after")
    def _health_range(self) -> "HealthConfig":
        if not (self.min < self.max):
            raise ValueError("health.min должен быть меньше health.max")
        if self.death_at != self.min:
            raise ValueError("health.death_at должен совпадать с health.min")
        return self


class NeedsConfig(StrictModel):
    min: float = Field(ge=0)
    max: float = Field(gt=0)
    rates_per_hour: NeedsRates
    thresholds: NeedsThresholds
    effects: NeedsEffects
    lethal_needs: tuple[Literal["hunger", "thirst", "fatigue", "radiation"], ...]
    health: HealthConfig
    season_multipliers: dict[str, dict[str, float]]

    @field_validator("lethal_needs")
    @classmethod
    def _lethal_needs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("lethal_needs не должны дублироваться")
        return value

    @field_validator("season_multipliers")
    @classmethod
    def _multipliers(cls, value: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        if set(value) != set(SEASONS):
            raise ValueError(f"season_multipliers должен содержать ровно {SEASONS}")
        for season, multipliers in value.items():
            for key, factor in multipliers.items():
                if key not in SEASON_MULTIPLIER_KEYS:
                    raise ValueError(f"неизвестный множитель {key!r} для {season}")
                if factor <= 0:
                    raise ValueError(f"множитель {key!r} для {season} должен быть > 0")
        return value

    @model_validator(mode="after")
    def _ranges(self) -> "NeedsConfig":
        if not (self.min < self.max):
            raise ValueError("needs.min должен быть меньше needs.max")
        if self.thresholds.lethal != self.max:
            raise ValueError("needs.thresholds.lethal должен совпадать с needs.max")
        if not (self.min <= self.thresholds.mild < self.max):
            raise ValueError("порог mild вне диапазона нужд")
        return self


class CoreThresholds(StrictModel):
    critical: float = Field(ge=0)
    low: float = Field(ge=0)
    stable: float = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> "CoreThresholds":
        if not (self.critical < self.low < self.stable):
            raise ValueError("пороги Стержня должны возрастать: critical < low < stable")
        return self


class CoreDrain(StrictModel):
    isolation_after_hours: int = Field(ge=1)
    isolation_per_hour: float = Field(ge=0)
    winter_cold_per_hour: float = Field(ge=0)


class CoreRecharge(StrictModel):
    sleep_per_hour: float = Field(ge=0)
    rest_per_hour: float = Field(ge=0)
    trusted_talk: float = Field(ge=0)
    trusted_talk_cooldown_hours: int = Field(ge=0)


class CoreConfig(StrictModel):
    min: float = Field(ge=0)
    max: float = Field(gt=0)
    game_over_at: float = Field(ge=0)
    thresholds: CoreThresholds
    drain: CoreDrain
    recharge: CoreRecharge

    @model_validator(mode="after")
    def _core_range(self) -> "CoreConfig":
        if not (self.min < self.max):
            raise ValueError("core_strength.min должен быть меньше max")
        if self.game_over_at != self.min:
            raise ValueError("core_strength.game_over_at должен совпадать с min")
        if not (self.min <= self.thresholds.critical < self.max):
            raise ValueError("порог critical вне диапазона Стержня")
        if self.thresholds.stable > self.max:
            raise ValueError("порог stable не может быть больше max")
        return self


class ShortfallEffect(StrictModel):
    core_strength_per_day: float = Field(le=0)


class ShortfallRules(StrictModel):
    nat_underfed: ShortfallEffect


class StartingKitEntry(StrictModel):
    item_id: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=1)
    equipped: bool = False

    @field_validator("item_id")
    @classmethod
    def _item_id(cls, value: str) -> str:
        if ":" not in value or any(ch.isspace() for ch in value):
            raise ValueError(f"некорректный ID предмета: {value!r}")
        return value


class InventoryConfig(StrictModel):
    starting_kit: tuple[StartingKitEntry, ...] = Field(min_length=1)

    @field_validator("starting_kit")
    @classmethod
    def _unique_items(cls, value: tuple[StartingKitEntry, ...]) -> tuple[StartingKitEntry, ...]:
        ids = [entry.item_id for entry in value]
        if len(set(ids)) != len(ids):
            raise ValueError("стартовый кит не должен содержать дубли предметов")
        return value


class ParserConfig(StrictModel):
    macro_max_intents: int = Field(ge=1, le=64)


class HistoryConfig(StrictModel):
    recent_days: int = Field(ge=1, le=3650)
    max_events: int = Field(ge=1, le=100)
    max_exchanges: int = Field(ge=1, le=100)


class Rules(StrictModel):
    start: StartConfig
    time: TimeConfig
    needs: NeedsConfig
    core_strength: CoreConfig
    shortfall: ShortfallRules
    inventory: InventoryConfig
    parser: ParserConfig
    history: HistoryConfig

    @model_validator(mode="after")
    def _start_within_limits(self) -> "Rules":
        for name in ("hunger", "thirst", "fatigue", "radiation", "health"):
            value = getattr(self.start.needs, name)
            if not (self.needs.min <= value <= self.needs.max):
                raise ValueError(f"стартовое значение {name} вне диапазона нужд")
        if not (self.core_strength.min <= self.start.core_strength <= self.core_strength.max):
            raise ValueError("стартовый Стержень вне диапазона")
        return self


# ---------------------------------------------------------------------------
# economy.yaml
# ---------------------------------------------------------------------------


class EconomyMeta(StrictModel):
    schema_version: int = Field(ge=1)


class CurrencyConfig(StrictModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    is_item: bool = False


class AutoCharge(StrictModel):
    nat_physiology: float = Field(ge=0)
    nat_upkeep: float = Field(ge=0)


class BudgetTargets(StrictModel):
    piper_physiology: float = Field(ge=0)
    morale: float = Field(ge=0)


class DailyExpenses(StrictModel):
    auto_charge: AutoCharge
    budget_targets: BudgetTargets


class ShortfallConfig(StrictModel):
    flag: str = Field(min_length=1)


class NewspaperIncome(StrictModel):
    circulation: int = Field(ge=0)
    retail_price: int = Field(ge=0)
    net_per_copy: int = Field(ge=0)
    subscribers: int = Field(ge=0)
    sub_price: int = Field(ge=0)
    ad_slots: int = Field(ge=0)
    ad_price: int = Field(ge=0)

    @model_validator(mode="after")
    def _copy_share(self) -> "NewspaperIncome":
        if self.net_per_copy > self.retail_price:
            raise ValueError("net_per_copy не может быть больше retail_price")
        return self


class CostsPerIssue(StrictModel):
    consumables: int = Field(ge=0)
    maintenance: int = Field(ge=0)


class NewspaperConfig(StrictModel):
    issue_period_days: int = Field(ge=1)
    press_working_at_start: bool = False
    income: NewspaperIncome
    costs_per_issue: CostsPerIssue


class InvariantsConfig(StrictModel):
    require_solvent_baseline: bool = True


class Economy(StrictModel):
    meta: EconomyMeta
    currency: CurrencyConfig
    start_caps: int = Field(ge=0)
    daily_expenses: DailyExpenses
    shortfall: ShortfallConfig
    newspaper: NewspaperConfig
    invariants: InvariantsConfig

    @property
    def gross_per_issue(self) -> float:
        income = self.newspaper.income
        return float(
            income.circulation * income.net_per_copy
            + income.subscribers * income.sub_price
            + income.ad_slots * income.ad_price
        )

    @property
    def net_per_issue(self) -> float:
        costs = self.newspaper.costs_per_issue
        return self.gross_per_issue - float(costs.consumables + costs.maintenance)

    @property
    def net_per_day(self) -> float:
        return self.net_per_issue / float(self.newspaper.issue_period_days)

    @property
    def mandatory_daily(self) -> float:
        expenses = self.daily_expenses
        return float(
            expenses.auto_charge.nat_physiology
            + expenses.auto_charge.nat_upkeep
            + expenses.budget_targets.piper_physiology
        )

    @property
    def operational_daily(self) -> float:
        costs = self.newspaper.costs_per_issue
        return float(costs.consumables + costs.maintenance) / float(
            self.newspaper.issue_period_days
        )

    @property
    def margin_per_day(self) -> float:
        return self.net_per_day - self.mandatory_daily - self.operational_daily

    @property
    def crisis_days(self) -> float:
        if self.mandatory_daily <= 0:
            return float("inf")
        return float(self.start_caps) / self.mandatory_daily

    @model_validator(mode="after")
    def _solvent(self) -> "Economy":
        if self.invariants.require_solvent_baseline and self.margin_per_day < 0:
            raise ValueError(
                "экономика убыточна: net_per_day меньше обязательных и операционных расходов"
            )
        return self


# ---------------------------------------------------------------------------
# Загрузка
# ---------------------------------------------------------------------------


class ConfigBundle(StrictModel):
    settings: Settings
    rules: Rules
    economy: Economy
    llm: LLMConfig
    root: Path

    @model_validator(mode="after")
    def _start_is_active(self) -> "ConfigBundle":
        if self.rules.start.location not in self.settings.sprint.locations:
            raise ValueError(
                f"стартовая локация {self.rules.start.location!r} отсутствует в "
                "settings.sprint.locations"
            )
        return self

    @property
    def pack_dir(self) -> Path:
        return self.root / self.settings.paths.packs_dir / self.settings.game.pack

    @property
    def logs_dir(self) -> Path:
        return self.root / self.settings.paths.logs_dir

    @property
    def saves_dir(self) -> Path:
        return self.root / self.settings.paths.saves_dir


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(path, f"не удалось прочитать: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(path, f"невалидный YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(path, "ожидался YAML-объект")
    return data


def _load_model(model: type[StrictModel], path: Path) -> Any:
    data = _read_yaml(path)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        details = []
        for error in exc.errors():
            loc = ".".join(str(part) for part in error["loc"])
            details.append(f"{loc}: {error['msg']}")
        raise ConfigError(path, "ошибка схемы:\n" + "\n".join(details)) from exc


def load_settings(path: Path) -> Settings:
    return _load_model(Settings, path)


def load_rules(path: Path) -> Rules:
    return _load_model(Rules, path)


def load_economy(path: Path) -> Economy:
    return _load_model(Economy, path)


def load_llm(path: Path) -> LLMConfig:
    return _load_model(LLMConfig, path)


def load_config_bundle(root: Path = Path(".")) -> ConfigBundle:
    """Загрузить четыре конфига от корня проекта.

    Пути внутри конфигов остаются относительными; `ConfigBundle.root` используется
    для их разрешения.
    """
    root = root.resolve()
    config_dir = root / "config"
    settings = load_settings(config_dir / "settings.yaml")
    rules = load_rules(config_dir / "rules.yaml")
    economy = load_economy(config_dir / "economy.yaml")
    llm = load_llm(config_dir / "llm.yaml")
    try:
        return ConfigBundle(
            settings=settings,
            rules=rules,
            economy=economy,
            llm=llm,
            root=root,
        )
    except ValidationError as exc:
        details = []
        for error in exc.errors():
            loc = ".".join(str(part) for part in error["loc"])
            details.append(f"{loc}: {error['msg']}")
        raise ConfigError(config_dir, "ошибка согласованности:\n" + "\n".join(details)) from exc


__all__ = [
    "ActionCosts",
    "ConfigBundle",
    "ConfigError",
    "Economy",
    "FeaturesConfig",
    "GameConfig",
    "InventoryConfig",
    "LLMConfig",
    "LLMDialogueConfig",
    "LLMLoggingConfig",
    "LLMMetaConfig",
    "LLMNarratorConfig",
    "LLMParserConfig",
    "LLMProviderConfig",
    "LoggingConfig",
    "MetaConfig",
    "ParserConfig",
    "PathsConfig",
    "Rules",
    "Settings",
    "SprintConfig",
    "StartConfig",
    "TimeConfig",
    "WindowConfig",
    "load_config_bundle",
    "load_economy",
    "load_llm",
    "load_rules",
    "load_settings",
]
