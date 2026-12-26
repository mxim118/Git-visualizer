"""GUI-тесты немодального окна Git Identity."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget

from git_visualizer.domain.models import GitIdentity, GitIdentityValue
from git_visualizer.presentation.dialogs.identity_dialog import IdentityDialog

IDENTITY = GitIdentity(
    local=GitIdentityValue(name="Local Name", email="local@example.com"),
    global_scope=GitIdentityValue(
        name="Global Name", email="global@example.com"
    ),
    effective=GitIdentityValue(
        name="Local Name", email="local@example.com"
    ),
)


def test_dialog_is_non_modal_and_shows_all_scopes(qt_app) -> None:
    dialog = IdentityDialog()
    try:
        assert not dialog.isModal()
        dialog.set_identity(IDENTITY)

        assert dialog.local_name_edit.text() == "Local Name"
        assert dialog.local_email_edit.text() == "local@example.com"
        assert dialog.global_name_edit.text() == "Global Name"
        assert dialog.global_email_edit.text() == "global@example.com"
        assert dialog.effective_name_edit.text() == "Local Name"
        assert dialog.effective_email_edit.text() == "local@example.com"
        # Effective только читается.
        assert dialog.effective_name_edit.isReadOnly()
        assert dialog.effective_email_edit.isReadOnly()
        # Effective-поля не участвуют в записи: у группы нет кнопки сохранения.
        assert not hasattr(dialog, "effective_save_button")
    finally:
        dialog.close()


def test_missing_values_are_shown_as_not_set(qt_app) -> None:
    dialog = IdentityDialog()
    try:
        dialog.set_identity(
            GitIdentity(
                local=GitIdentityValue(),
                global_scope=GitIdentityValue(),
                effective=GitIdentityValue(),
            )
        )

        assert dialog.local_name_edit.text() == ""
        assert dialog.local_name_edit.placeholderText() == "Не задано"
        assert dialog.global_email_edit.text() == ""
        assert dialog.global_email_edit.placeholderText() == "Не задано"
        assert dialog.effective_name_edit.text() == "Не задано"
        assert dialog.effective_email_edit.text() == "Не задано"
    finally:
        dialog.close()


def test_save_buttons_require_valid_values(qt_app) -> None:
    dialog = IdentityDialog()
    try:
        dialog.set_identity(
            GitIdentity(
                local=GitIdentityValue(),
                global_scope=GitIdentityValue(),
                effective=GitIdentityValue(),
            )
        )
        assert not dialog.local_save_button.isEnabled()
        assert not dialog.global_save_button.isEnabled()

        dialog.local_name_edit.setText("Name")
        assert not dialog.local_save_button.isEnabled()
        assert "пустые значения" in dialog.local_save_button.toolTip()
        dialog.local_email_edit.setText("mail@example.com")
        assert dialog.local_save_button.isEnabled()
        assert "Сохранить" in dialog.local_save_button.toolTip()

        # Управляющие символы, включая CR/LF, отклоняются до отправки.
        dialog.local_name_edit.setText("Name\rInjected")
        assert not dialog.local_save_button.isEnabled()

        dialog.local_name_edit.setText("Name")
        dialog.local_email_edit.setText("mail@example.com")
        dialog.global_name_edit.setText("Global")
        dialog.global_email_edit.setText("global@example.com")
        assert dialog.global_save_button.isEnabled()
    finally:
        dialog.close()


def test_local_save_emits_trimmed_values(qt_app) -> None:
    dialog = IdentityDialog()
    requests: list[tuple[str, str]] = []
    dialog.local_save_requested.connect(
        lambda name, email: requests.append((name, email))
    )
    try:
        dialog.set_identity(IDENTITY)
        dialog.local_name_edit.setText("  Новое Имя  ")
        dialog.local_email_edit.setText("  new@example.com  ")

        dialog.local_save_button.click()

        assert requests == [("Новое Имя", "new@example.com")]
    finally:
        dialog.close()


def test_global_save_requires_confirmation(
    qt_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = IdentityDialog()
    requests: list[tuple[str, str]] = []
    dialog.global_save_requested.connect(
        lambda name, email: requests.append((name, email))
    )
    boxes: list[QMessageBox] = []

    def cancel(box: QMessageBox) -> int:
        boxes.append(box)
        return QMessageBox.StandardButton.No

    try:
        dialog.set_identity(IDENTITY)
        dialog.global_name_edit.setText("New Global")
        dialog.global_email_edit.setText("new-global@example.com")
        monkeypatch.setattr(QMessageBox, "exec", cancel)

        dialog.global_save_button.click()

        assert requests == []
        assert boxes
        assert "другие репозитории" in boxes[0].informativeText()
        assert boxes[0].defaultButton() is boxes[0].button(
            QMessageBox.StandardButton.No
        )

        monkeypatch.setattr(
            QMessageBox,
            "exec",
            lambda box: QMessageBox.StandardButton.Yes,
        )
        dialog.global_save_button.click()

        assert requests == [
            ("New Global", "new-global@example.com")
        ]
    finally:
        dialog.close()


def test_busy_state_blocks_fields_and_actions(qt_app) -> None:
    dialog = IdentityDialog()
    try:
        dialog.set_identity(IDENTITY)
        dialog.set_busy(True, "Сохранение Local Git Identity…")

        assert dialog.is_busy
        assert not dialog.local_group.isEnabled()
        assert not dialog.global_group.isEnabled()
        assert not dialog.effective_group.isEnabled()
        assert not dialog.local_save_button.isEnabled()
        assert not dialog.global_save_button.isEnabled()
        dialog.show()
        qt_app.processEvents()
        assert not dialog.close()
        assert dialog.isVisible()
        assert dialog.findChild(QWidget, "action_feedback") is not None
        assert "Сохранение Local" in dialog.status_label.text()

        dialog.set_busy(False)
        assert not dialog.is_busy
        assert dialog.local_group.isEnabled()
        assert dialog.close()
        assert not dialog.isVisible()
        assert dialog.local_save_button.isEnabled()
    finally:
        dialog.close()
