"""Русские тексты Git Identity, включая частичный успех записи."""

from git_visualizer.application.errors import (
    IdentityRefreshError,
    IdentityWriteError,
)
from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import GitIdentity, GitIdentityValue
from git_visualizer.presentation.identity_texts import (
    identity_refresh_error_message,
    identity_update_progress_text,
    identity_update_result_text,
    identity_write_error_message,
)

IDENTITY = GitIdentity(
    local=GitIdentityValue(name="New", email="old@example.com"),
    global_scope=GitIdentityValue(),
    effective=GitIdentityValue(name="New", email="old@example.com"),
)


def test_progress_and_result_texts_use_scope() -> None:
    assert "Local" in identity_update_progress_text(IdentityScope.LOCAL)
    assert "Global" in identity_update_progress_text(IdentityScope.GLOBAL)
    assert "Local" in identity_update_result_text(IdentityScope.LOCAL)
    global_text = identity_update_result_text(IdentityScope.GLOBAL)
    assert "Global" in global_text
    assert "другие репозитории" in global_text


def test_partial_success_names_saved_and_failed_fields() -> None:
    error = IdentityWriteError(
        "write failed",
        scope=IdentityScope.LOCAL,
        saved_fields=(IdentityField.NAME,),
        failed_field=IdentityField.EMAIL,
        identity=IDENTITY,
    )

    message = identity_write_error_message(error)

    assert "Частичный успех" in message
    assert "имя" in message
    assert "email" in message
    assert "перечитаны" in message
    assert "Global-значения не изменялись" in message


def test_failure_without_saved_fields_reports_values_unchanged() -> None:
    error = IdentityWriteError(
        "write failed",
        scope=IdentityScope.GLOBAL,
        saved_fields=(),
        failed_field=IdentityField.NAME,
        identity=IDENTITY,
    )

    message = identity_write_error_message(error)

    assert "Прежние значения не изменены" in message
    assert "Local-значения" in message
    assert "Частичный успех" not in message


def test_failed_reread_is_visible_in_partial_success() -> None:
    error = IdentityWriteError(
        "write failed",
        scope=IdentityScope.LOCAL,
        saved_fields=(IdentityField.NAME,),
        failed_field=IdentityField.EMAIL,
        identity=None,
        refresh_error=RuntimeError("cannot read"),
    )

    message = identity_write_error_message(error)

    assert "Перечитать Local/Global/Effective не удалось" in message


def test_refresh_error_text_says_values_were_written() -> None:
    message = identity_refresh_error_message(
        IdentityRefreshError(
            "written",
            scope=IdentityScope.GLOBAL,
            saved_fields=(IdentityField.NAME, IdentityField.EMAIL),
        )
    )

    assert "Global Git Identity сохранён" in message
    assert "перечитать" in message
