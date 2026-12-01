"""Тесты окна переименования локальной ветки (FR-BRANCH-12)."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog

from git_visualizer.domain.models import Branch
from git_visualizer.presentation.dialogs.rename_branch_dialog import (
    RenameBranchDialog,
)

HASH = "a" * 40


def make_branch(name: str = "main") -> Branch:
    return Branch(
        name=name, is_remote=False, is_current=True, commit_hash=HASH
    )


def test_dialog_shows_old_name_and_prefills_new_name(qt_app) -> None:
    branch = make_branch("feature/old")
    dialog = RenameBranchDialog(branch=branch)
    try:
        assert dialog.windowTitle() == "Переименование ветки"
        assert dialog.old_name_label.text() == "Текущее имя: feature/old"
        assert dialog.name_edit.text() == "feature/old"
        assert dialog.branch == branch
        # Имя не изменено — сохранить нельзя.
        assert not dialog.rename_button.isEnabled()
    finally:
        dialog.close()


def test_dialog_enables_rename_only_for_changed_non_empty_name(qt_app) -> None:
    dialog = RenameBranchDialog(branch=make_branch("main"))
    try:
        dialog.name_edit.setText("   ")
        assert not dialog.rename_button.isEnabled()

        dialog.name_edit.setText("main2")
        assert dialog.rename_button.isEnabled()
        assert dialog.branch_name == "main2"

        dialog.name_edit.setText("main")
        assert not dialog.rename_button.isEnabled()
    finally:
        dialog.close()


def test_dialog_returns_entered_name_and_title_mentions_both(qt_app) -> None:
    # Заголовок и подсказка показывают старое имя до выполнения операции.
    dialog = RenameBranchDialog(branch=make_branch("dev"))
    try:
        assert "dev" in dialog.old_name_label.text()
        assert "dev" in dialog.hint_label.text()
        dialog.name_edit.setText("feature/new")
        dialog.accept()
        assert dialog.result() == int(QDialog.DialogCode.Accepted)
        assert dialog.branch_name == "feature/new"
    finally:
        dialog.close()
