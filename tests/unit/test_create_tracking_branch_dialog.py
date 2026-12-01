"""Тесты окна создания локальной tracking branch (FR-BRANCH-08)."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog

from git_visualizer.domain.models import Branch
from git_visualizer.presentation.dialogs.create_tracking_branch_dialog import (
    CreateTrackingBranchDialog,
)

HASH = "a" * 40


def make_remote_branch(name: str = "origin/feature/x") -> Branch:
    return Branch(
        name=name,
        is_remote=True,
        is_current=False,
        commit_hash=HASH,
    )


def test_dialog_prefills_short_remote_branch_name_and_allows_editing(qt_app) -> None:
    branch = make_remote_branch()
    dialog = CreateTrackingBranchDialog(
        remote_branch=branch, suggested_name="feature/x"
    )
    try:
        assert dialog.windowTitle() == "Новая tracking branch"
        assert dialog.branch_name == "feature/x"
        assert branch.name in dialog.remote_label.text()
        assert branch.ref_name in dialog.remote_label.toolTip()
        assert dialog.create_button.isEnabled()
        assert dialog.create_button.text() == "Создать и переключиться"

        dialog.name_edit.setText("  local/feature  ")

        assert dialog.branch_name == "local/feature"
        assert dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_dialog_explains_fetch_and_worktree_safety(qt_app) -> None:
    dialog = CreateTrackingBranchDialog(
        remote_branch=make_remote_branch(), suggested_name="feature/x"
    )
    try:
        hint = dialog.hint_label.text()
        assert "Fetch" in hint
        assert "не выполняет" in hint
        assert "Незакоммиченные изменения не удаляются" in hint
        assert "stash" in hint and "reset" in hint and "discard" in hint
    finally:
        dialog.close()


def test_blank_name_disables_creation(qt_app) -> None:
    dialog = CreateTrackingBranchDialog(
        remote_branch=make_remote_branch(), suggested_name="feature/x"
    )
    try:
        dialog.name_edit.setText("   ")

        assert dialog.branch_name == ""
        assert not dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_accept_returns_trimmed_local_name(qt_app) -> None:
    dialog = CreateTrackingBranchDialog(
        remote_branch=make_remote_branch(), suggested_name="feature/x"
    )
    try:
        dialog.name_edit.setText(" local/tracking ")

        dialog.create_button.click()

        assert dialog.result() == int(QDialog.DialogCode.Accepted)
        assert dialog.branch_name == "local/tracking"
        assert dialog.remote_branch.name == "origin/feature/x"
    finally:
        dialog.close()
