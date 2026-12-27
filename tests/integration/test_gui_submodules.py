"""Production Qt module menu and atomic parent+child reservations."""
from threading import Event
from PySide6.QtWidgets import QMessageBox

from .test_submodules import modules, read_parent
from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until


def show_dialog(win, qt_app, pane):
    win.actions["submodules"].trigger()
    dialog = pane._submodules_dialog
    assert dialog is not None
    wait_until(qt_app, lambda: dialog.snapshot is not None and not dialog._busy
               and not pane.controller.active_task_names(), timeout=45)
    return dialog


def select_and_inspect(d, qt_app, path):
    offset = next(i for i, row in enumerate(d.snapshot.entries) if row.path == path)
    d.table.selectRow(offset)
    d.inspect_button.click()
    wait_until(qt_app, lambda: d.detail is not None and not d._busy
               and not d.controller.active_task_names(), timeout=50)
    return d.detail


def test_gui_checkout_reserves_existing_child_and_open_deduplicates(window, qt_app, monkeypatch, modules, git):
    win, errors = window
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    assert not win.actions["submodules"].isEnabled()
    ui_open(win, qt_app, monkeypatch, root, 1)
    parent = win.active_pane
    ui_open(win, qt_app, monkeypatch, child, 2)
    child_pane = win.active_pane
    win.tab_bar.setCurrentIndex(0)
    d = show_dialog(win, qt_app, parent)
    assert d.table.item(0, 3).text() == "—"
    detail = select_and_inspect(d, qt_app, path)
    assert detail.plan is not None, detail
    before = read_parent(root, git)
    release = Event()
    entered = Event()
    def held():
        entered.set()
        if not release.wait(50):
            raise RuntimeError("Test reservation timed out")
    child_resources = (f"worktree:{detail.location.worktree.key}",
                       f"git-common:{detail.location.common_dir.key}")
    task = win.runner.submit(held, name="test-child-writer", resources=child_resources,
                             owner_id=child_pane.controller.task_scope.owner_id, writing=True)
    assert task is not None
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    try:
        wait_until(qt_app, entered.is_set, timeout=5)
        d.checkout_button.click()
        assert not d._writing and "родителем или подмодулем" in d.info.text()
        assert not parent.controller.submodule_busy
        assert git(child, "rev-parse", "HEAD").strip() == older
        assert read_parent(root, git) == before
    finally:
        release.set()
    wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=30)
    d.checkout_button.click()
    wait_until(qt_app, lambda: not d._busy and d.detail is not None and
               d.detail.oid == latest and child_pane.controller.repository.head_commit == latest
               and not win.runner.active_tasks(), timeout=130)
    assert read_parent(root, git) == before
    assert git(child, "rev-parse", "HEAD").strip() == latest
    assert child_pane.controller.repository.head_commit == latest
    assert not any(x.path == path and x.is_unstaged for x in parent.controller._changes)
    d.open_button.click()
    wait_until(qt_app, lambda: not win._pending_open and win.active_pane is child_pane, timeout=60)
    assert win.tab_count == 2 and not errors


def test_gui_switch_retires_confirmed_checkout_before_launch(window, qt_app, monkeypatch, modules, git, make_repo):
    win, errors = window
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    ui_open(win, qt_app, monkeypatch, root, 1)
    parent = win.active_pane
    ui_open(win, qt_app, monkeypatch, make_repo("other"), 2)
    win.tab_bar.setCurrentIndex(0)
    d = show_dialog(win, qt_app, parent)
    detail = select_and_inspect(d, qt_app, path)
    assert detail.plan is not None, detail
    before = read_parent(root, git)
    entered, release = Event(), Event()
    service = parent.controller._repository_service
    original = service.checkout_pinned_submodule
    def held(*args, **kwargs):
        entered.set()
        if not release.wait(45):
            raise RuntimeError("Test gate timed out")
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "checkout_pinned_submodule", held)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    try:
        d.checkout_button.click()
        wait_until(qt_app, entered.is_set, timeout=8)
        running = next(t for t in win.runner.active_tasks() if t.name == "submodule-checkout")
        assert f"git-common:{detail.location.common_dir.key}" in running.resources
        assert f"git-common:{parent.controller.location.common_dir.key}" in running.resources
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is not parent
        release.set()
        wait_until(qt_app, lambda: not parent.controller.submodule_busy and not win.runner.active_tasks(), timeout=130)
        assert read_parent(root, git) == before
        assert git(child, "rev-parse", "HEAD").strip() == older
        assert win.tab_count == 2 and not errors
    finally:
        release.set()



def test_gui_large_snapshot_is_paged_and_event_loop_remains_live(window, qt_app, monkeypatch, make_repo):
    from time import monotonic
    from math import ceil
    from PySide6.QtCore import QTimer
    from git_visualizer.domain.models.submodule import GitlinkEntry, SubmoduleSnapshot

    win, errors = window
    root = make_repo("large-list")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    location = pane.controller.location
    oid = pane.controller.repository.head_commit
    rows = tuple(GitlinkEntry(raw_path=f"module/{i:04d}".encode(), path=f"module/{i:04d}",
        name=None, head_oid=oid, index_oid=oid, unmerged=False, addressable=True) for i in range(501))
    snapshot = SubmoduleSnapshot(source=location, entries=rows, parent_head=oid, evidence="demo",
        index_digest="demo", parent_proof="demo", mapping_proof=None)
    entered, release = Event(), Event()
    service = pane.controller._repository_service
    def load(_location):
        entered.set()
        if not release.wait(25):
            raise RuntimeError("Test reader timed out")
        return snapshot
    def no_implicit_child(*args, **kwargs):
        raise AssertionError("Opening the list must not inspect any child")
    monkeypatch.setattr(service, "list_gitlinks", load)
    monkeypatch.setattr(service, "inspect_submodule", no_implicit_child)
    ticks = []
    timer = QTimer()
    timer.setInterval(50)
    timer.timeout.connect(lambda: ticks.append(monotonic()))
    timer.start()
    try:
        win.actions["submodules"].trigger()
        d = pane._submodules_dialog
        wait_until(qt_app, entered.is_set, timeout=5)
        wait_until(qt_app, lambda: len(ticks) >= 13, timeout=5)
        intervals = sorted((b-a)*1000 for a,b in zip(ticks,ticks[1:]))
        assert intervals[ceil(.95 * len(intervals))-1] <= 150
        assert d._busy
    finally:
        timer.stop()
        release.set()
    wait_until(qt_app, lambda: not d._busy and d.snapshot is snapshot and not win.runner.active_tasks(), timeout=20)
    assert d.table.rowCount() == 100
    for _ in range(5):
        d.more.click()
    assert d.table.rowCount() == 1 and not d.more.isEnabled()
    assert d.table.item(0, 0).text() == "module/0500"
    d.prev.click()
    assert d.table.rowCount() == 100
    assert not errors
    d.close()
