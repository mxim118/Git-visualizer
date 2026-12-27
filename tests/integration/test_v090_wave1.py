"""Joint first-wave regression: module checkout and root ignore must share the guard."""
import os
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_submodules import modules, read_parent
from .test_repository_tabs import window, ui_open
from .test_gui_submodules import show_dialog, select_and_inspect
from .test_gui_main_flow import wait_until

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Native root ignore editor")


class AuditRunner(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls = []
    def run(self, args, **kwargs):
        self.calls.append((tuple(args), kwargs.get("cwd")))
        return super().run(args, **kwargs)


def test_root_ignore_save_and_submodule_checkout_keep_parent_and_no_recursive_status(modules, git):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    runner = AuditRunner()
    svc = RepositoryService(lambda p: GitRepository(runner, p))
    location = GitRepository(runner, root).get_repository_location()
    before = read_parent(root, git)
    doc = svc.read_root_ignore(location)
    saved, changes = svc.save_root_ignore(location, doc, "*.testlog\n", lambda: None)
    # The parent has gitlinks: guarded LocalRefreshReader must refuse rather
    # than invoke recursive status (even after a successful root file write).
    assert saved.file.data == b"*.testlog\n" and changes is None
    assert svc.check_root_ignore(location, "x.testlog").kind == "ignored"
    snapshot = svc.list_gitlinks(location)
    entry = next(row for row in snapshot.entries if row.path == path)
    detail = svc.inspect_submodule(location, snapshot, entry=entry)
    assert detail.plan is not None, detail
    claimed = []
    result = svc.checkout_pinned_submodule(location, detail.plan, pre_write_check=lambda: claimed.append(True))
    assert result == snapshot and claimed == [True]
    assert read_parent(root, git) == before
    assert (root / ".gitignore").read_bytes() == b"*.testlog\n"
    assert git(child, "rev-parse", "HEAD").strip() == latest
    assert not any(cwd is not None and Path(cwd) == root and "status" in args for args, cwd in runner.calls)
    assert not any(set(args) & {"submodule", "fetch", "pull", "push"} for args, _ in runner.calls)


def test_gui_two_editors_share_parent_reservation_and_keep_ignore_draft(window, qt_app, monkeypatch, modules, git):
    win, errors = window
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    win.actions["root_ignore"].trigger()
    ignore = pane._ignore_dialog
    wait_until(qt_app, lambda: ignore.doc is not None and not ignore.busy and not win.runner.active_tasks(), timeout=40)
    ignore.edit.setPlainText("*.jointlog\n")
    assert ignore.dirty()
    submodules = show_dialog(win, qt_app, pane)
    detail = select_and_inspect(submodules, qt_app, path)
    assert detail.plan is not None, detail
    before = read_parent(root, git)
    entered, release = Event(), Event()
    service = pane.controller._repository_service
    original = service.checkout_pinned_submodule
    def held(*args, **kwargs):
        entered.set()
        if not release.wait(50):
            raise RuntimeError("Test reservation timed out")
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "checkout_pinned_submodule", held)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    try:
        submodules.checkout_button.click()
        wait_until(qt_app, entered.is_set, timeout=8)
        ignore.save_button.click()
        assert not ignore.busy and ignore.dirty()
        assert not (root / ".gitignore").exists()
        assert ignore.edit.toPlainText() == "*.jointlog\n"
        assert not any(t.name == "ignore-save" for t in win.runner.active_tasks())
    finally:
        release.set()
    wait_until(qt_app, lambda: not submodules._busy and submodules.detail is not None
               and submodules.detail.oid == latest and not win.runner.active_tasks(), timeout=130)
    ignore.save_button.click()
    wait_until(qt_app, lambda: not ignore.busy and not ignore.dirty() and not win.runner.active_tasks(), timeout=45)
    assert (root / ".gitignore").read_bytes() == b"*.jointlog\n"
    assert read_parent(root, git) == before
    assert git(child, "rev-parse", "HEAD").strip() == latest
    assert not errors
    ignore.close()
    submodules.close()
