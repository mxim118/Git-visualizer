"""Closed, typed common-local configuration contract (FR-GIT-05)."""
from git_visualizer.localization import tr
from dataclasses import dataclass, field
from enum import Enum

from git_visualizer.domain.models.repository_location import RepositoryLocation


class ConfigRefusal(ValueError):
    """Fixed user-visible configuration refusal; never raw Git config."""


class ConfigKey(Enum):
    DIFF_CONTEXT = "diff.context"
    LOG_DATE = "log.date"


class LogDate(Enum):
    SHORT = "short"
    ISO = "iso"
    ISO_STRICT = "iso-strict"
    RELATIVE = "relative"


class ConfigKind(Enum):
    ABSENT = "Не задано"
    EMPTY = "Пустая строка"
    DUPLICATE = "Несколько локальных значений"
    VALID = "Поддерживается"
    UNSUPPORTED = "Вне поддерживаемого набора"


ConfigValue = int | LogDate


def native_value(key: ConfigKey, value: ConfigValue) -> str:
    """Strictly convert a closed typed value; bool and free text are invalid."""
    if key is ConfigKey.DIFF_CONTEXT and type(value) is int and 0 <= value <= 99:
        return str(value)
    if key is ConfigKey.LOG_DATE and isinstance(value, LogDate):
        return value.value
    raise ConfigRefusal(tr('Значение вне поддерживаемого набора Git Config.'))


@dataclass(frozen=True, kw_only=True)
class ConfigObservation:
    count: int
    kind: ConfigKind
    value: ConfigValue | None
    # Raw unknown values are never retained in a displayable model.
    evidence: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class ConfigRow:
    key: ConfigKey
    local: ConfigObservation
    effective: ConfigObservation

    @property
    def editable(self):
        return self.local.kind in (ConfigKind.ABSENT, ConfigKind.VALID)


@dataclass(frozen=True, kw_only=True)
class ConfigSnapshot:
    source: RepositoryLocation
    rows: tuple[ConfigRow, ...]
    config_stamp: tuple[int, ...] = field(repr=False)
    locked: bool

    def row(self, key: ConfigKey):
        if not isinstance(key, ConfigKey):
            raise ConfigRefusal(tr('Ключ не входит в поддерживаемый набор Git Config.'))
        found = [row for row in self.rows if row.key is key]
        if len(found) != 1:
            raise ConfigRefusal(tr('Снимок Git Config не подтверждён.'))
        return found[0]


@dataclass(frozen=True, kw_only=True)
class ConfigPlan:
    snapshot: ConfigSnapshot
    key: ConfigKey
    value: ConfigValue | None


def validate_plan(plan: ConfigPlan) -> ConfigRow:
    if not isinstance(plan, ConfigPlan):
        raise ConfigRefusal(tr('Не подтверждён запрос Git Config.'))
    row = plan.snapshot.row(plan.key)
    if plan.snapshot.locked:
        raise ConfigRefusal(tr('Общий config.lock уже занят. Обновите список после завершения другой записи.'))
    if not row.editable:
        raise ConfigRefusal(tr('Локальный ключ содержит дубликат, пустое или неподдерживаемое значение. Исправьте его вручную.'))
    if plan.value is None:
        if row.local.kind is not ConfigKind.VALID:
            raise ConfigRefusal(tr('Нет собственного локального значения для снятия.'))
    else:
        native_value(plan.key, plan.value)
    return row


@dataclass(frozen=True, kw_only=True)
class ConfigApplyResult:
    snapshot: ConfigSnapshot | None
    verified: bool
    message: str
    writer_attempted: bool = False
