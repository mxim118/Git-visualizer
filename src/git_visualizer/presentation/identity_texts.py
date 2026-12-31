"""Русские тексты окна Git Identity и его операций."""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from git_visualizer.application.errors import (
    IdentityRefreshError,
    IdentityWriteError,
)
from git_visualizer.domain.enums import IdentityField, IdentityScope

_SCOPE_LABELS = {
    IdentityScope.LOCAL: "Local",
    IdentityScope.GLOBAL: "Global",
}
_FIELD_LABELS = {
    IdentityField.NAME: "имя",
    IdentityField.EMAIL: "email",
}
_SCOPE_EFFECT = {
    IdentityScope.LOCAL: "Global-значения не изменялись.",
    IdentityScope.GLOBAL: (
        "Local-значения открытого репозитория не изменялись и продолжают иметь "
        "приоритет."
    ),
}


def identity_update_progress_text(scope: IdentityScope) -> str:
    """Текст «Выполняется…» для сохранения выбранной области."""
    return tr('Сохранение {0} Git Identity…', _SCOPE_LABELS[scope])


def identity_update_result_text(scope: IdentityScope) -> str:
    """Текст успешного сохранения."""
    if scope is IdentityScope.GLOBAL:
        return (
            tr('Global Git Identity сохранён. Новые значения затрагивают другие репозитории пользователя, где не задан Local.')
        )
    return tr('Local Git Identity сохранён.')


def identity_write_error_message(error: IdentityWriteError) -> str:
    """Понятный текст отказа записи, включая частичный успех.

    Первое поле могло записаться, а второе — нет: приложение не делает
    автоматический rollback, поэтому явно перечисляет сохранённое и сообщает,
    были ли перечитаны Local/Global/Effective.
    """
    scope = _SCOPE_LABELS[error.scope]
    failed = translated_static(_FIELD_LABELS)[error.failed_field]
    lines: list[str] = []
    if error.saved_fields:
        saved = tr('» и «').join(
            translated_static(_FIELD_LABELS)[field] for field in error.saved_fields
        )
        lines.append(
            tr('Частичный успех: поле «{0}» сохранено, поле «{1}» не сохранено.', saved, failed)
        )
    else:
        lines.append(
            tr('Не удалось сохранить {0} Git Identity: поле «{1}» не записано. Прежние значения не изменены.', scope, failed)
        )
    lines.append(translated_static(_SCOPE_EFFECT)[error.scope])
    if error.identity is not None:
        lines.append(tr('Значения Local, Global и Effective перечитаны из Git.'))
    else:
        lines.append(
            tr('Перечитать Local/Global/Effective не удалось: закройте и откройте окно Git Identity заново.')
        )
    return " ".join(lines)


def identity_refresh_error_message(error: IdentityRefreshError) -> str:
    """Запись прошла, но перечитывание значений не удалось."""
    scope = _SCOPE_LABELS[error.scope]
    return (
        tr('{0} Git Identity сохранён, но перечитать Local/Global/Effective не удалось. Значения записаны в конфигурацию Git; закройте и откройте окно, чтобы прочитать их заново.', scope)
    )
