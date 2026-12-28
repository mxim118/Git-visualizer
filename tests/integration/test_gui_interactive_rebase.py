"""Production graph/menu and foreground admission for Interactive Rebase."""
from PySide6.QtWidgets import QMessageBox

from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until
from .test_remote_refresh_contention import hold_local_refresh
from .test_interactive_rebase import private_storage, commit, configure


def test_graph_plan_cancel_and_one_foreground_write(window, qt_app, monkeypatch, make_repo, git):
    win, errors = window
    root = make_repo("replay-gui")
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    first = commit(git, root, "first", b"first", "First")
    second = commit(git, root, "second", b"second", "Second")
    third = commit(git, root, "third", b"third", "Third")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    ctrl = pane.controller

    def open_dialog():
        menu = pane.workspace_page.graph_view.build_commit_menu(base)
        action = next(a for a in menu.actions() if a.objectName() == "graph_interactive_rebase")
        assert action.isEnabled()
        action.trigger()
        dialog = pane._branch_review_dialog
        wait_until(qt_app, lambda: dialog.preview is not None, timeout=60)
        wait_until(qt_app, lambda: not ctrl.active_task_names(), timeout=60)
        return dialog

    dialog = open_dialog()
    assert dialog.preview.head == third and dialog.preview.base == base
    assert not dialog.apply.isEnabled()
    dialog.table.selectRow(1)
    dialog.up.click()
    assert dialog.steps[0].oid == second and dialog.steps[1].oid == first
    dialog.cancel.click()
    assert pane._branch_review_dialog is None
    assert git(root, "rev-parse", "HEAD").strip() == third

    dialog = open_dialog()
    dialog.table.selectRow(1)
    dialog.up.click()
    dialog.table.selectRow(2)
    dialog.toggle.click()
    choices = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: choices.append(args) or QMessageBox.StandardButton.Yes)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        dialog.apply.click()
        dialog.apply.click()
        assert ctrl.foreground_action_waiting and not choices
        release.set()
        wait_until(qt_app, lambda: dialog.writing, timeout=40)
        wait_until(qt_app, lambda: not dialog.writing and not ctrl.active_task_names(), timeout=100)
        assert len(choices) == 1
        assert git(root, "log", "-2", "--format=%s").splitlines() == ["First", "Second"]
        assert not (root / "third").exists()
        assert "История переписана" in dialog.status.text()
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)
        dialog.close()


def test_owned_conflict_opens_existing_operation_and_abort(window, qt_app, monkeypatch, make_repo, git):
    win, errors = window
    root = make_repo("replay-conflict-gui")
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    head = commit(git, root, "file0.txt", b"two\n", "Two")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    ctrl = pane.controller
    menu = pane.workspace_page.graph_view.build_commit_menu(base)
    next(a for a in menu.actions() if a.objectName() == "graph_interactive_rebase").trigger()
    dialog = pane._branch_review_dialog
    wait_until(qt_app, lambda: dialog.preview is not None and not ctrl.active_task_names(), timeout=60)
    dialog.table.selectRow(1)
    dialog.up.click()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    dialog.apply.click()
    wait_until(qt_app, lambda: pane.operation_dialog.isVisible() and not ctrl.confirmed_write_busy, timeout=100)
    assert ctrl.operation_state.rebase.owned_plan
    assert ctrl.operation_state.rebase.commit == head
    wait_until(qt_app, pane.operation_dialog.skip_operation_button.isEnabled, timeout=60)
    assert not pane.operation_dialog.continue_operation_button.isEnabled()
    monkeypatch.setattr(pane, "_confirm_operation", lambda *_: True)
    pane.operation_dialog.abort_operation_button.click()
    wait_until(qt_app, lambda: ctrl.operation_state is None and not ctrl.rebase_write_busy, timeout=100)
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert git(root, "status", "--porcelain") == ""
    assert not errors


def test_owned_abort_reconciliation_stays_protected_after_receipt_removal(
        window, qt_app, monkeypatch, make_repo, git, tmp_path):
    from .test_bisect import _synthetic_clean_filter
    from git_visualizer.infrastructure.git.git_repository import GitRepository
    win, errors = window
    root = make_repo("replay-post-abort-guard")
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    commit(git, root, "file0.txt", b"one\n", "One")
    head = commit(git, root, "file0.txt", b"two\n", "Two")
    marker = _synthetic_clean_filter(git, root, tmp_path)
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    ctrl = pane.controller
    menu = pane.workspace_page.graph_view.build_commit_menu(base)
    next(a for a in menu.actions() if a.objectName() == "graph_interactive_rebase").trigger()
    dialog = pane._branch_review_dialog
    wait_until(qt_app, lambda: dialog.preview is not None and not ctrl.active_task_names(), timeout=60)
    dialog.table.selectRow(1)
    dialog.up.click()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    dialog.apply.click()
    wait_until(qt_app, lambda: pane.operation_dialog.isVisible() and not ctrl.confirmed_write_busy, timeout=100)
    assert ctrl.operation_state.rebase.owned_plan
    wait_until(qt_app, pane.operation_dialog.abort_operation_button.isEnabled, timeout=60)
    original = GitRepository.abort_operation
    writes = []
    def after_abort(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        writes.append(True)
        (root / ".gitattributes").write_bytes(b"file0.txt filter=synthetic\n")
        (root / "file0.txt").write_bytes(b"NEW\n")
        return result
    monkeypatch.setattr(GitRepository, "abort_operation", after_abort)
    monkeypatch.setattr(pane, "_confirm_operation", lambda *_: True)
    pane.operation_dialog.abort_operation_button.click()
    wait_until(qt_app, lambda: bool(writes) and not ctrl.rebase_write_busy
               and not ctrl.confirmed_write_busy and not ctrl.active_task_names(), timeout=120)
    assert writes == [True] and ctrl.recovery_read_failed
    assert not marker.exists() and ctrl.reset_block_reason()
    assert (root / "file0.txt").read_bytes() == b"NEW\n"
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert not (root / ".git/rebase-merge").exists()
