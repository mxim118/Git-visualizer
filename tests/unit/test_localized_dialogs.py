"""English surfaces of every application-owned dialog, in both palettes."""
from datetime import datetime, timezone
import re

import pytest
from PySide6.QtCore import QAbstractListModel, QEvent, QCoreApplication, QModelIndex, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QComboBox, QLabel, QLineEdit,
    QTabWidget, QTextEdit, QPlainTextEdit, QWidget,
)

from git_visualizer.main import build_main_window
from git_visualizer.domain.models import Branch, Commit
from git_visualizer.presentation.language import install_language
from git_visualizer.presentation.dialogs.branch_comparison_dialog import BranchComparisonDialog
from git_visualizer.presentation.dialogs.clone_repository_dialog import CloneRepositoryDialog
from git_visualizer.presentation.dialogs.create_branch_dialog import CreateBranchDialog
from git_visualizer.presentation.dialogs.create_tag_dialog import CreateTagDialog
from git_visualizer.presentation.dialogs.create_tracking_branch_dialog import CreateTrackingBranchDialog
from git_visualizer.presentation.dialogs.git_config_dialog import GitConfigDialog
from git_visualizer.presentation.dialogs.lease_dialog import LeaseDialog
from git_visualizer.presentation.dialogs.lfs_dialog import LFSDialog
from git_visualizer.presentation.dialogs.rebase_dialog import RebaseDialog
from git_visualizer.presentation.dialogs.remote_edit_dialog import RemoteEditDialog
from git_visualizer.presentation.dialogs.rename_branch_dialog import RenameBranchDialog
from git_visualizer.presentation.dialogs.repository_chooser import RepositoryChooser
from git_visualizer.presentation.dialogs.reset_dialog import ResetDialog
from git_visualizer.presentation.dialogs.root_ignore_dialog import RootIgnoreDialog
from git_visualizer.presentation.dialogs.submodules_dialog import SubmodulesDialog
from git_visualizer.presentation.dialogs.upstream_dialog import UpstreamDialog
from git_visualizer.presentation.dialogs.worktrees_dialog import WorktreesDialog
from tests.unit.large_window_samples import NATIVE_NAMES, make_native_sample

CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def visible_texts(dialog):
    yield dialog.windowTitle()
    for widget in dialog.findChildren(QWidget):
        if not widget.isVisible():
            continue
        yield widget.toolTip()
        yield widget.accessibleName()
        if isinstance(widget, (QLabel, QAbstractButton)):
            yield widget.text()
        if isinstance(widget, QLineEdit):
            yield widget.placeholderText()
        if isinstance(widget, (QTextEdit, QPlainTextEdit)):
            yield widget.toPlainText()
            yield widget.placeholderText()
        if isinstance(widget, QComboBox):
            for i in range(widget.count()):
                yield widget.itemText(i)
        if isinstance(widget, QTabWidget):
            for i in range(widget.count()):
                yield widget.tabText(i)
        if isinstance(widget, QAbstractItemView):
            model = widget.model()
            if model is not None:
                for column in range(1 if isinstance(model, QAbstractListModel) else model.columnCount(QModelIndex())):
                    yield str(model.headerData(column, Qt.Orientation.Horizontal) or "")
                    for row in range(min(model.rowCount(QModelIndex()), 100)):
                        yield str(model.data(model.index(row, column)) or "")
    for action in dialog.findChildren(QAction):
        if action.isVisible():
            yield action.text()
            yield action.toolTip()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_all_dialog_classes_render_in_english(qt_app, app_settings, tmp_path, theme):
    previous = qt_app.property("gitVisualLanguage") or "ru"
    old_theme = qt_app.property("gitVisualTheme") or "light"
    old_accent = qt_app.property("gitVisualAccent") or "purple"
    app_settings.set_language("en")
    app_settings.set_theme(theme)
    win = build_main_window(app_settings)
    win.resize(900, 720)
    win.show()
    qt_app.processEvents()
    pane = win.active_pane
    now = datetime.now(timezone.utc)
    commit = Commit(hash="1"*40, short_hash="1"*7, parent_hashes=(), author_name="Demo",
                    author_email="demo@example.invalid", authored_at=now,
                    committer_name="Demo", committer_email="demo@example.invalid",
                    committed_at=now, subject="Example", body="Text")
    branch = Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash)
    remote = Branch(name="origin/main", is_remote=True, is_current=False, commit_hash=commit.hash)
    factories = {name: (lambda name=name: make_native_sample(name, win, tmp_path))
                 for name in (*NATIVE_NAMES, "operation-bisect")}
    factories.update({
        "clone": lambda: CloneRepositoryDialog(win),
        "create-branch": lambda: CreateBranchDialog(commit=commit, parent=win),
        "create-tag": lambda: CreateTagDialog(commit=commit, parent=win),
        "tracking": lambda: CreateTrackingBranchDialog(remote_branch=remote, suggested_name="main", parent=win),
        "rename": lambda: RenameBranchDialog(branch=branch, parent=win),
        "remote-edit": lambda: RemoteEditDialog(parent=win),
        "upstream": lambda: UpstreamDialog(branch=branch, remote_branches=(remote,), parent=win),
        "compare-branches": lambda: BranchComparisonDialog("refs/heads/main", ("refs/heads/main", "refs/remotes/origin/main"), win),
        "chooser": lambda: RepositoryChooser(win),
        "reset": lambda: ResetDialog(pane.controller, -1, commit.hash, win),
        "rebase": lambda: RebaseDialog(pane.controller, -1, win),
        "lease": lambda: LeaseDialog(pane.controller, -1, win),
        "worktrees": lambda: WorktreesDialog(pane, -1),
        "submodules": lambda: SubmodulesDialog(pane, -1),
        "git-config": lambda: GitConfigDialog(pane, -1),
        "root-ignore": lambda: RootIgnoreDialog(pane),
        "lfs": lambda: LFSDialog(pane),
    })
    try:
        problems = {}
        for name, factory in factories.items():
            dialog = factory()
            try:
                dialog.show()
                qt_app.processEvents()
                if name == "settings":
                    dialog.appearance_button.click()
                    qt_app.processEvents()
                leaks = [text for text in visible_texts(dialog) if CYRILLIC.search(text) and text != "Русский"]
                if leaks:
                    problems[name] = leaks
                assert not dialog.grab().isNull(), name
            finally:
                dialog.close()
                dialog.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                qt_app.processEvents()
        assert not problems, problems
    finally:
        win.close()
        install_language(qt_app, previous)
        from git_visualizer.presentation.theme import apply_theme
        apply_theme(old_theme, old_accent)
