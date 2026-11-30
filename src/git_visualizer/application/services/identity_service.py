"""Git Identity: чтение Local/Global/Effective и запись Local/Global.

Сервис работает через ``GitRepositoryPort``: команды ``git config`` собирает
Infrastructure. Отсутствующий ключ (exit code 1) — штатное состояние «Не задано».
System scope отдельно не читается и не изменяется; Effective-значение вычисляет
сам Git с учётом приоритетов областей.

Запись выполняется последовательно по полям: сначала ``user.name``, затем
``user.email``. Если вторая запись отказала, первая не откатывается — сервис
перечитывает Local/Global/Effective и сообщает частичный успех через
``IdentityWriteError`` (ТЗ 23.7, 26.2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from git_visualizer.application.errors import (
    IdentityRefreshError,
    IdentityValueInvalidError,
    IdentityWriteError,
)
from git_visualizer.application.ports import (
    GitRepositoryFactory,
    GitRepositoryPort,
)
from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import GitIdentity, Repository

# Управляющие символы, включая CR/LF, запрещены: значение передаётся одним argv
# и не должно ломать конфигурацию. Строгая проверка формата email не вводится.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WRITE_ORDER = (IdentityField.NAME, IdentityField.EMAIL)


@dataclass(frozen=True, kw_only=True)
class IdentityUpdateResult:
    """Успешная запись Git Identity и перечитанные значения всех областей."""

    scope: IdentityScope
    identity: GitIdentity


class IdentityService:
    """Читает и изменяет Git Identity открытого репозитория."""

    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory

    def read(self, repository: Repository) -> GitIdentity:
        """Читает Local, Global и Effective значения из конфигурации Git."""
        git = self._git_repository_factory(repository.path)
        return git.get_identity()

    def update_local(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        """Меняет ``user.name``/``user.email`` только текущего репозитория.

        :raises IdentityValueInvalidError: имя или email пусты либо содержат
            управляющие символы; Git не запускается.
        :raises IdentityWriteError: одна из записей отказала; поля, записанные до
            отказа, остаются, значения перечитаны.
        :raises IdentityRefreshError: запись прошла, но перечитать значения не
            удалось.
        """
        return self._update(
            repository, scope=IdentityScope.LOCAL, name=name, email=email
        )

    def update_global(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        """Меняет global ``user.name``/``user.email`` пользователя.

        Local и system scope не изменяются. Подтверждение влияния на другие
        репозитории — обязанность Presentation.

        :raises IdentityValueInvalidError: имя или email пусты либо содержат
            управляющие символы; Git не запускается.
        :raises IdentityWriteError: одна из записей отказала; поля, записанные до
            отказа, остаются, значения перечитаны.
        :raises IdentityRefreshError: запись прошла, но перечитать значения не
            удалось.
        """
        return self._update(
            repository, scope=IdentityScope.GLOBAL, name=name, email=email
        )

    def _update(
        self,
        repository: Repository,
        *,
        scope: IdentityScope,
        name: str,
        email: str,
    ) -> IdentityUpdateResult:
        # Оба значения проверяются до запуска Git: недопустимый email не должен
        # оставить частично записанное имя.
        values = {
            IdentityField.NAME: validate_identity_name(name),
            IdentityField.EMAIL: validate_identity_email(email),
        }
        git = self._git_repository_factory(repository.path)
        saved: list[IdentityField] = []
        for field in _WRITE_ORDER:
            try:
                git.set_identity_value(
                    scope=scope, field=field, value=values[field]
                )
            except Exception as error:
                identity, refresh_error = self._read_after_failure(git)
                raise IdentityWriteError(
                    f"Failed to write Git Identity field {field.value}",
                    scope=scope,
                    saved_fields=tuple(saved),
                    failed_field=field,
                    identity=identity,
                    refresh_error=refresh_error,
                ) from error
            saved.append(field)

        try:
            identity = git.get_identity()
        except Exception as error:
            raise IdentityRefreshError(
                "Git Identity was written but could not be re-read",
                scope=scope,
                saved_fields=tuple(saved),
            ) from error
        return IdentityUpdateResult(scope=scope, identity=identity)

    @staticmethod
    def _read_after_failure(
        git: GitRepositoryPort,
    ) -> tuple[GitIdentity | None, BaseException | None]:
        """Перечитывает все области после отказа записи; ошибку чтения не теряет."""
        try:
            identity = git.get_identity()
        except Exception as error:  # noqa: BLE001 - отказ записи важнее ошибки чтения
            return None, error
        return identity, None


def validate_identity_name(value: str) -> str:
    """Проверяет имя Git Identity и возвращает значение без внешних пробелов.

    Пустое/состоящее только из пробелов имя и управляющие символы (включая
    CR/LF) отклоняются; строгая проверка формата не выполняется.
    """
    return _validate_identity_value(value, IdentityField.NAME)


def validate_identity_email(value: str) -> str:
    """Проверяет email Git Identity на пустоту и управляющие символы.

    Формат email не проверяется регулярным выражением: Git допускает
    идентификаторы, которые строгая RFC-проверка отклонила бы.
    """
    return _validate_identity_value(value, IdentityField.EMAIL)


def _validate_identity_value(value: str, field: IdentityField) -> str:
    if _CONTROL_CHARS.search(value):
        raise IdentityValueInvalidError(field)
    trimmed = value.strip()
    if not trimmed:
        raise IdentityValueInvalidError(field)
    return trimmed
