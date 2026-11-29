"""Тесты окна создания локальной ветки: поля, начальная точка и кнопки."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtWidgets import QDialog

from git_visualizer.domain.models import Commit
from git_visualizer.presentation.dialogs.create_branch_dialog import (
    CreateBranchDialog,
)

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
HASH = "a" * 40


def make_commit() -> Commit:
    return Commit(
        hash=HASH,
        short_hash=HASH[:7],
        parent_hashes=(),
        author_name="Test",
        author_email="test@example.com",
        authored_at=NOW,
        committer_name="Test",
        committer_email="test@example.com",
        committed_at=NOW,
        subject="Selected commit",
        body="",
    )


def test_dialog_without_selected_commit_creates_from_head(qt_app) -> None:
    dialog = CreateBranchDialog()
    try:
        assert dialog.windowTitle() == "Новая ветка"
        assert not dialog.from_commit_checkbox.isEnabled()
        assert "графе" in dialog.from_commit_checkbox.toolTip()
        assert not dialog.create_button.isEnabled()
        assert dialog.start_point is None

        dialog.name_edit.setText("  feature/new  ")

        assert dialog.create_button.isEnabled()
        assert dialog.branch_name == "feature/new"
        assert dialog.start_point is None
    finally:
        dialog.close()


def test_dialog_with_selected_commit_can_use_it_as_start_point(qt_app) -> None:
    commit = make_commit()
    dialog = CreateBranchDialog(commit=commit)
    try:
        assert dialog.from_commit_checkbox.isEnabled()
        assert commit.short_hash in dialog.from_commit_checkbox.text()
        assert commit.hash in dialog.from_commit_checkbox.toolTip()
        assert dialog.start_point is None

        dialog.from_commit_checkbox.setChecked(True)

        assert dialog.start_point == commit.hash
        assert commit.short_hash in dialog.hint_label.text()

        dialog.from_commit_checkbox.setChecked(False)

        assert dialog.start_point is None
    finally:
        dialog.close()


def test_blank_name_keeps_create_disabled_even_from_selected_commit(qt_app) -> None:
    commit = make_commit()
    dialog = CreateBranchDialog(commit=commit)
    try:
        dialog.from_commit_checkbox.setChecked(True)
        dialog.name_edit.setText("   ")

        assert not dialog.create_button.isEnabled()
        assert dialog.branch_name == ""

        dialog.name_edit.setText("branch")

        assert dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_accept_returns_entered_name_and_start_point(qt_app) -> None:
    commit = make_commit()
    dialog = CreateBranchDialog(commit=commit)
    try:
        dialog.name_edit.setText("feature/from-commit")
        dialog.from_commit_checkbox.setChecked(True)

        dialog.create_button.click()

        assert dialog.result() == int(QDialog.DialogCode.Accepted)
        assert dialog.branch_name == "feature/from-commit"
        assert dialog.start_point == commit.hash
    finally:
        dialog.close()
