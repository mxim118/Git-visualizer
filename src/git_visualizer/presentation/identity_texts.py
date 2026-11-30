"""Русские тексты окна Git Identity и его операций."""

from __future__ import annotations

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
    return f"Сохранение {_SCOPE_LABELS[scope]} Git Identity…"


def identity_update_result_text(scope: IdentityScope) -> str:
    """Текст успешного сохранения."""
    if scope is IdentityScope.GLOBAL:
        return (
            "Global Git Identity сохранён. Новые значения затрагивают другие "
            "репозитории пользователя, где не задан Local."
        )
    return "Local Git Identity сохранён."


def identity_write_error_message(error: IdentityWriteError) -> str:
    """Понятный текст отказа записи, включая частичный успех.

    Первое поле могло записаться, а второе — нет: приложение не делает
    автоматический rollback, поэтому явно перечисляет сохранённое и сообщает,
    были ли перечитаны Local/Global/Effective.
    """
    scope = _SCOPE_LABELS[error.scope]
    failed = _FIELD_LABELS[error.failed_field]
    lines: list[str] = []
    if error.saved_fields:
        saved = "» и «".join(
            _FIELD_LABELS[field] for field in error.saved_fields
        )
        lines.append(
            f"Частичный успех: поле «{saved}» сохранено, поле «{failed}» "
            "не сохранено."
        )
    else:
        lines.append(
            f"Не удалось сохранить {scope} Git Identity: поле «{failed}» "
            "не записано. Прежние значения не изменены."
        )
    lines.append(_SCOPE_EFFECT[error.scope])
    if error.identity is not None:
        lines.append("Значения Local, Global и Effective перечитаны из Git.")
    else:
        lines.append(
            "Перечитать Local/Global/Effective не удалось: закройте и откройте "
            "окно Git Identity заново."
        )
    return " ".join(lines)


def identity_refresh_error_message(error: IdentityRefreshError) -> str:
    """Запись прошла, но перечитывание значений не удалось."""
    scope = _SCOPE_LABELS[error.scope]
    return (
        f"{scope} Git Identity сохранён, но перечитать Local/Global/Effective "
        "не удалось. Значения записаны в конфигурацию Git; закройте и откройте "
        "окно, чтобы прочитать их заново."
    )
