"""Окно создания тега: lightweight/annotated и обязательное сообщение."""

from datetime import datetime, timezone

from PySide6.QtWidgets import QDialogButtonBox

from git_visualizer.domain.models import Commit
from git_visualizer.presentation.dialogs.create_tag_dialog import CreateTagDialog

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
COMMIT = Commit(
    hash="a" * 40,
    short_hash="aaaaaaa",
    parent_hashes=(),
    author_name="Test",
    author_email="test@example.com",
    authored_at=NOW,
    committer_name="Test",
    committer_email="test@example.com",
    committed_at=NOW,
    subject="Fix bug",
    body="",
)


def make_dialog() -> CreateTagDialog:
    return CreateTagDialog(commit=COMMIT)


def test_lightweight_tag_requires_only_name(qt_app) -> None:
    dialog = make_dialog()
    try:
        assert COMMIT.short_hash in dialog.target_label.text()
        assert not dialog.create_button.isEnabled()
        dialog.name_edit.setText("v1.0")
        assert dialog.create_button.isEnabled()
        assert dialog.annotated is False
        assert dialog.tag_name == "v1.0"
        assert dialog.message == ""
        assert not dialog.message_edit.isVisibleTo(dialog)
    finally:
        dialog.close()


def test_annotated_tag_requires_non_empty_message(qt_app) -> None:
    dialog = make_dialog()
    try:
        dialog.annotated_checkbox.setChecked(True)
        dialog.name_edit.setText("v1")
        assert dialog.message_edit.isVisibleTo(dialog)
        assert not dialog.create_button.isEnabled()

        dialog.message_edit.setPlainText("   \n\t")
        assert not dialog.create_button.isEnabled()

        dialog.message_edit.setPlainText("Subject\n\n  body")
        assert dialog.create_button.isEnabled()
        assert dialog.annotated is True
        assert dialog.message == "Subject\n\n  body"
    finally:
        dialog.close()


def test_message_is_not_stripped(qt_app) -> None:
    dialog = make_dialog()
    try:
        dialog.annotated_checkbox.setChecked(True)
        dialog.name_edit.setText("v1")
        text = "  leading spaces\n\nlast line\n"
        dialog.message_edit.setPlainText(text)

        assert dialog.message == text
    finally:
        dialog.close()


def test_dialog_buttons_are_localized(qt_app) -> None:
    dialog = make_dialog()
    try:
        assert dialog.create_button.text() == "Создать"
        cancel = dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        assert cancel.text() == "Отмена"
        assert COMMIT.subject in dialog.target_label.text()
    finally:
        dialog.close()
