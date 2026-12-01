"""Окно настройки upstream: выбор remote-tracking ветки и снятие связи."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog

from git_visualizer.domain.models import Branch
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog

HASH = "a" * 40


def local(
    name: str = "dev",
    *,
    upstream: str | None = None,
    commit: str | None = HASH,
) -> Branch:
    return Branch(
        name=name,
        is_remote=False,
        is_current=False,
        commit_hash=commit,
        upstream=upstream,
    )


def remote(name: str) -> Branch:
    return Branch(
        name=name, is_remote=True, is_current=False, commit_hash=HASH
    )


def make_dialog(
    *,
    branch: Branch | None = None,
    remotes: tuple[Branch, ...] | None = None,
) -> UpstreamDialog:
    return UpstreamDialog(
        branch=branch or local(),
        remote_branches=(
            remotes
            if remotes is not None
            else (remote("origin/main"), remote("backup/dev"))
        ),
    )


def test_dialog_lists_remote_branches_and_preselects_current_upstream(qt_app) -> None:
    dialog = make_dialog(branch=local(upstream="backup/dev"))
    try:
        names = [
            dialog.upstream_combo.itemText(index)
            for index in range(dialog.upstream_combo.count())
        ]
        assert names == ["origin/main", "backup/dev"]
        assert dialog.selected_upstream == "backup/dev"
        assert dialog.unset_requested is False
        assert "Текущий upstream: backup/dev" in dialog.current_label.text()
        assert dialog.set_button.isEnabled()
        assert dialog.unset_button.isEnabled()
    finally:
        dialog.close()


def test_dialog_reports_not_configured_upstream(qt_app) -> None:
    dialog = make_dialog()
    try:
        assert "не настроен" in dialog.current_label.text()
        assert dialog.unset_button.isEnabled() is False
    finally:
        dialog.close()


def test_dialog_without_remote_branches_explains_fetch_and_disables_assign(
    qt_app,
) -> None:
    dialog = make_dialog(remotes=())
    try:
        assert dialog.set_button.isEnabled() is False
        assert "Fetch" in dialog.hint_label.text()
        assert dialog.selected_upstream is None
    finally:
        dialog.close()


def test_dialog_disables_assign_for_unborn_branch_but_allows_unset(qt_app) -> None:
    dialog = make_dialog(branch=local(upstream="origin/main", commit=None))
    try:
        assert dialog.set_button.isEnabled() is False
        assert "нет коммитов" in dialog.hint_label.text()
        # Снять устаревшую связь можно и без коммитов.
        assert dialog.unset_button.isEnabled()
    finally:
        dialog.close()


def test_accepting_set_returns_selected_upstream(qt_app) -> None:
    dialog = make_dialog()
    try:
        dialog.upstream_combo.setCurrentText("backup/dev")
        dialog.set_button.click()

        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.unset_requested is False
        assert dialog.selected_upstream == "backup/dev"
    finally:
        dialog.close()


def test_accepting_unset_marks_the_request(qt_app) -> None:
    dialog = make_dialog(branch=local(upstream="origin/main"))
    try:
        dialog.unset_button.click()

        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.unset_requested is True
        assert dialog.selected_upstream is None
    finally:
        dialog.close()


def test_cancel_does_not_change_anything(qt_app) -> None:
    dialog = make_dialog(branch=local(upstream="origin/main"))
    try:
        dialog.cancel_button.click()

        assert dialog.result() == QDialog.DialogCode.Rejected
        assert dialog.unset_requested is False
    finally:
        dialog.close()
