"""Git Identity: значения ``user.name``/``user.email`` по областям.

Модели только хранят прочитанные значения. Отсутствующий ключ конфигурации
представлен как ``None``: это штатное состояние «Не задано», а не ошибка.
Effective-значения вычисляет Git с учётом приоритетов local/global/system;
приложение их только показывает.
"""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class GitIdentityValue:
    """Имя и email одной области Git Identity (``None`` — ключ не задан)."""

    name: str | None = None
    email: str | None = None


@dataclass(frozen=True, kw_only=True)
class GitIdentity:
    """Local, global и effective значения Git Identity.

    ``global_scope`` — глобальная конфигурация пользователя. Поле называется так,
    потому что ``global`` — зарезервированное слово Python.
    """

    local: GitIdentityValue
    global_scope: GitIdentityValue
    effective: GitIdentityValue
