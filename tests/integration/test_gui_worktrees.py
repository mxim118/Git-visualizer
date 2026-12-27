"""Production worktree menu, exact opening and shared removal admission."""
from PySide6.QtWidgets import QMessageBox

from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until


def show_dialog(win, qt_app):
    pane = win.active_pane
    win.actions["worktrees"].trigger()
    dialog = pane._worktrees_dialog
    assert dialog is not None
    wait_until(qt_app, lambda: dialog.snapshot is not None and not dialog._busy
               and not pane.controller.active_task_names(), timeout=60)
    return dialog


def select(dialog, name):
    n = next(i for i, row in enumerate(dialog.snapshot.entries) if row.path.name == name)
    assert 0 <= n < 100
    dialog.table.selectRow(n)


def test_gui_add_open_deduplicate_block_remove_and_remove_closed(
        window, qt_app, monkeypatch, make_repo, git, tmp_path):
    win, errors = window
    assert not win.actions["worktrees"].isEnabled()
    root = make_repo("root")
    git(root, "branch", "topic")
    ui_open(win, qt_app, monkeypatch, root, 1)
    first = win.active_pane
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    d = show_dialog(win, qt_app)
    d.target.setText(str(tmp_path / "linked"))
    d.branch.setCurrentIndex(0)
    d.add_button.click()
    wait_until(qt_app, lambda: d.snapshot is not None and len(d.snapshot.entries) == 2 and
               not d._busy and not first.controller.active_task_names(), timeout=90)
    select(d, "linked")
    d.open_button.click()
    wait_until(qt_app, lambda: win.tab_count == 2 and not win._pending_open
               and not win.active_pane.controller.active_task_names(), timeout=60)
    assert win.active_pane.controller.repository.path.name == "linked"
    win.tab_bar.setCurrentIndex(0)
    d = show_dialog(win, qt_app)
    select(d, "linked")
    assert not d.remove_button.isEnabled() and d.open_button.isEnabled()
    d.open_button.click()
    wait_until(qt_app, lambda: not win._pending_open and win.active_pane is win.panes[1], timeout=60)
    assert win.tab_count == 2
    win.request_close_tab(1)
    wait_until(qt_app, lambda: win.tab_count == 1 and not first.controller.active_task_names(), timeout=60)
    d = show_dialog(win, qt_app)
    select(d, "linked")
    assert d.remove_button.isEnabled()
    d.remove_button.click()
    wait_until(qt_app, lambda: d.snapshot is not None and len(d.snapshot.entries) == 1 and
               not d._busy and not first.controller.active_task_names(), timeout=90)
    assert not (tmp_path / "linked").exists()
    assert git(root, "show-ref", "--verify", "refs/heads/topic")
    assert not errors
    d.close()



def test_gui_switch_while_late_proof_prevents_write(window, qt_app, monkeypatch, make_repo, git, tmp_path):
    from threading import Event

    win, errors = window
    root = make_repo("root")
    second = make_repo("another")
    git(root, "branch", "topic")
    ui_open(win, qt_app, monkeypatch, root, 1)
    first = win.active_pane
    ui_open(win, qt_app, monkeypatch, second, 2)
    win.tab_bar.setCurrentIndex(0)
    d = show_dialog(win, qt_app)
    d.target.setText(str(tmp_path / "never-created"))
    entered, release = Event(), Event()
    service = first.controller._repository_service
    original = service.apply_worktree
    def held(*args, **kwargs):
        entered.set()
        if not release.wait(50):
            raise RuntimeError("test gate deadline")
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "apply_worktree", held)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    try:
        d.add_button.click()
        wait_until(qt_app, entered.is_set, timeout=60)
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is not first
        release.set()
        wait_until(qt_app, lambda: not first.controller.worktree_busy and not first.controller.active_task_names(),
                   timeout=90)
        assert not (tmp_path / "never-created").exists()
        assert win.tab_count == 2 and not errors
    finally:
        release.set()
