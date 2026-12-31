"""Real Git and production window acceptance for FR-REPO-12."""

from threading import Event
from pathlib import Path
import os

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog
from git_visualizer.application.errors import RepositoryLocationChangedError
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.main import build_main_window
from git_visualizer.presentation.windows.main_window import MainWindow as RepositoryPane
from git_visualizer.presentation.dialogs.clone_repository_dialog import CloneRepositoryDialog
from git_visualizer.presentation.dialogs.repository_chooser import RepositoryChooser
from git_visualizer.presentation.windows import tabbed_main_window as tabs_module
from .test_gui_main_flow import wait_until


def service():
    runner = GitRunner()
    return RepositoryService(lambda p: GitRepository(runner, p))


def test_identity_alias_linked_worktree_and_replacement(make_repo, git, tmp_path):
    a = make_repo("А с пробелами")
    nested = a / "inside"
    nested.mkdir()
    b = make_repo("B")
    linked = tmp_path / "linked"
    git(a, "worktree", "add", "-b", "side", str(linked))
    repo = service()
    primary = repo.open_context(a)
    alias = repo.open_context(nested)
    other = repo.open_context(b)
    companion = repo.open_context(linked)
    assert primary.location == alias.location
    if os.name == "nt":
        assert repo.open_context(str(a).upper()).location.tab_key == primary.location.tab_key
    assert primary.location.tab_key != companion.location.tab_key
    assert primary.location.common_dir.key == companion.location.common_dir.key
    assert primary.location.common_dir.key != other.location.common_dir.key
    repo.verify_location(companion.location)
    repo.verify_directories(companion.location)
    # A different working copy occupies the original name while the old
    # object's physical directories still exist.
    b.rename(tmp_path / "original-B")
    make_repo("B")
    with pytest.raises(RepositoryLocationChangedError):
        repo.verify_location(other.location)
    with pytest.raises(RepositoryLocationChangedError):
        repo.verify_directories(other.location)


@pytest.fixture
def window(qt_app, app_settings, monkeypatch):
    app_settings.set_auto_refresh_enabled(False)
    win = build_main_window(app_settings)
    errors = []
    monkeypatch.setattr(RepositoryPane, "_show_error",
        lambda self, title, error, **kw: errors.append((self, title, error)))
    monkeypatch.setattr(win, "_confirm", lambda *args: True)
    monkeypatch.setattr(RepositoryPane, "_confirm_bulk_operation", lambda *args: True)
    win.show()
    wait_until(qt_app,lambda: win.active_pane.start_screen.open_button.isEnabled(),timeout=30)
    yield win, errors
    # Each test releases its own event gates in finally.
    wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=60)
    win.close()
    wait_until(qt_app, lambda: not win.isVisible(), timeout=60)


def browse_repository_chooser():
    chooser = QApplication.activeModalWidget()
    assert isinstance(chooser, RepositoryChooser)
    chooser.browse_button.click()


def ui_open(win, qt_app, monkeypatch, path, count, *, wait_loaded=True):
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(path))
    button = win.plus_button if win.tab_count else win.active_pane.start_screen.open_button
    if win.tab_count:
        QTimer.singleShot(0,browse_repository_chooser)
    button.click()
    wait_until(qt_app, lambda: not win._pending_open and win.tab_count == count, timeout=40)
    if wait_loaded:
        wait_until(qt_app, lambda: win.active_pane.workspace_page.workspace_data is not None
                   and not win.active_pane.controller.active_task_names(), timeout=40)


def test_secondary_chooser_can_cancel_without_probe_and_open_recent(
    window, qt_app, app_settings, monkeypatch, make_repo
):
    win, errors = window
    first, second = make_repo("chooser-first"), make_repo("chooser-second")
    ui_open(win, qt_app, monkeypatch, first, 1)
    first_pane = win.active_pane
    app_settings.add_recent_repository(str(second))
    app_settings.sync()
    win.sync_recents()
    original_revision = win.git_journal.snapshot()[0]
    seen = []
    def cancel():
        dialog = QApplication.activeModalWidget()
        seen.append(isinstance(dialog,RepositoryChooser))
        if dialog is not None:
            dialog.reject()
    QTimer.singleShot(0,cancel)
    win.plus_button.click()
    assert seen == [True] and win.active_pane is first_pane and win.tab_count == 1
    assert win.git_journal.snapshot()[0] == original_revision
    def open_recent():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog,RepositoryChooser):
            if dialog is not None:
                dialog.reject()
            return
        listing = dialog.recent_list
        item = next((listing.item(i) for i in range(listing.count())
                     if Path(listing.item(i).data(Qt.ItemDataRole.UserRole)) == second),None)
        if item is None:
            dialog.reject()
            return
        rect = listing.visualItemRect(item)
        QTest.mouseClick(listing.viewport(),Qt.MouseButton.LeftButton,pos=rect.center())
    QTimer.singleShot(0,open_recent)
    win.plus_button.click()
    wait_until(qt_app,lambda:win.tab_count==2 and not win._pending_open,timeout=40)
    assert win.active_pane.controller.repository.path == second and not errors


def test_tabs_open_via_buttons_preserve_context_deduplicate_and_close(
    window, qt_app, app_settings, monkeypatch, make_repo, git, tmp_path
):
    win, errors = window
    a = make_repo("a/same", commits=2)
    b = make_repo("b/same", commits=1)
    (a / "file0.txt").write_text("staged", encoding="utf-8")
    git(a, "add", "--", "file0.txt")
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane_a = win.active_pane
    oid = pane_a.controller.repository.head_commit
    pane_a.workspace_page.graph_view.select_commit(oid, emit_signal=True)
    pane_a.workspace_page.graph_view.compare_base_requested.emit(oid)
    pane_a.workspace_page.changes_panel.commit_button.click()
    pane_a.commit_overlay.message_edit.setPlainText("message A")
    pane_a.workspace_page.changes_panel.stash_panel.message_edit.setText("stash A")
    ui_open(win, qt_app, monkeypatch, b, 2)
    pane_b = win.active_pane
    assert pane_b is not pane_a
    assert win.tab_bar.tabText(0) == win.tab_bar.tabText(1) == "same"
    assert win.tab_bar.tabToolTip(0) != win.tab_bar.tabToolTip(1)
    assert pane_b.commit_overlay.message == ""
    assert pane_b._compare_base_hash is None
    assert not pane_a.isVisible()
    win.tab_bar.setCurrentIndex(0)
    assert win.active_pane is pane_a
    assert pane_a.selected_commit_hash == oid and pane_a._compare_base_hash == oid
    assert pane_a.commit_overlay.message == "message A"
    assert pane_a.workspace_page.changes_panel.stash_panel.message_edit.text() == "stash A"
    # Opening an alias of A is a selection, no extra tab or context replacement.
    nested = a / "nested"; nested.mkdir()
    ui_open(win, qt_app, monkeypatch, nested, 2)
    assert win.active_pane is pane_a
    before = app_settings.recent_repositories()
    bad = tmp_path / "not-repo"; bad.mkdir()
    ui_open(win, qt_app, monkeypatch, bad, 2)
    assert errors and win.active_pane is pane_a
    assert app_settings.recent_repositories() == before
    # Tab A cannot be closed with unconfirmed text.
    monkeypatch.setattr(win, "_confirm", lambda *args: False)
    win.tab_bar.tabCloseRequested.emit(0)
    wait_until(qt_app, lambda: not win._pending_closes, timeout=40)
    assert win.tab_count == 2 and pane_a.commit_overlay.message == "message A"
    monkeypatch.setattr(win, "_confirm", lambda *args: True)
    win.tab_bar.tabCloseRequested.emit(0)
    wait_until(qt_app, lambda: win.tab_count == 1, timeout=40)
    assert win.active_pane is pane_b
    pane_b.workspace_page.top_bar.close_button.click()
    wait_until(qt_app, lambda: win.tab_count == 0, timeout=40)
    assert win.active_pane.stack.currentWidget() is win.active_pane.start_screen
    assert a.is_dir() and b.is_dir()


def test_linked_write_blocks_only_shared_repo_and_stays_with_own_tab(
    window, qt_app, monkeypatch, make_repo, git, tmp_path
):
    win, errors = window
    a = make_repo("A")
    b = make_repo("B")
    linked = tmp_path / "linked"
    git(a, "worktree", "add", "-b", "other", str(linked))
    for root in (a, b, linked):
        (root / "file0.txt").write_bytes(b"dirty\n")
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane_a = win.active_pane
    ui_open(win, qt_app, monkeypatch, linked, 2)
    pane_linked = win.active_pane
    ui_open(win, qt_app, monkeypatch, b, 3)
    pane_b = win.active_pane
    entered, release = Event(), Event()
    original = GitRepository.stage_all
    def slow_stage(self):
        if self.path.samefile(a):
            entered.set()
            assert release.wait(90)
        return original(self)
    monkeypatch.setattr(GitRepository, "stage_all", slow_stage)
    try:
        win.tab_bar.setCurrentIndex(0)
        pane_a.workspace_page.changes_panel.stage_all_button.click()
        wait_until(qt_app, entered.is_set, timeout=30)
        win.tab_bar.setCurrentIndex(1)
        assert pane_linked.controller.location.common_dir.key == pane_a.controller.location.common_dir.key
        # The actual Stage all route refuses a concurrent common-dir write.
        pane_linked.workspace_page.changes_panel.stage_all_button.click()
        assert not pane_linked.controller.write_in_progress
        assert git(linked, "diff", "--cached", "--name-only") == ""
        assert not win.request_close_pane(pane_a)
        assert not win.close()
        assert win.tab_count == 3
        win.tab_bar.setCurrentIndex(2)
        pane_b.workspace_page.changes_panel.stage_all_button.click()
        wait_until(qt_app, lambda: not pane_b.controller.active_task_names(), timeout=40)
        assert "file0.txt" in git(b, "diff", "--cached", "--name-only")
        pane_b.workspace_page.changes_panel.commit_button.click()
        pane_b.commit_overlay.message_edit.setPlainText("independent draft")
        release.set()
        wait_until(qt_app, lambda: not pane_a.controller.active_task_names(), timeout=40)
        assert win.active_pane is pane_b
        assert pane_b.commit_overlay.message == "independent draft"
        assert "file0.txt" in git(a,"diff","--cached","--name-only")
        assert git(linked, "diff", "--cached", "--name-only") == ""
        assert not errors
    finally:
        release.set()


def test_retired_reader_cannot_update_closed_or_reopened_tab(
    window, qt_app, monkeypatch, make_repo, git
):
    win, errors = window
    a = make_repo("A")
    b = make_repo("B", commits=3)
    entered, release = Event(), Event()
    original = GitRepository.get_history
    old_called = False
    def slow_history(self, **kwargs):
        nonlocal old_called
        result = original(self, **kwargs)
        if self.path.samefile(a) and not old_called:
            old_called = True
            entered.set()
            assert release.wait(90)
        return result
    monkeypatch.setattr(GitRepository, "get_history", slow_history)
    try:
        # The launcher intentionally waits for the first graph. A subsequent
        # tab is visible while loading and can be retired independently.
        ui_open(win, qt_app, monkeypatch, b, 1)
        pane_b = win.active_pane
        ui_open(win, qt_app, monkeypatch, a, 2, wait_loaded=False)
        old = win.active_pane
        wait_until(qt_app, entered.is_set, timeout=30)
        old_id = old.controller.task_scope.owner_id
        win.tab_bar.tabCloseRequested.emit(1)
        wait_until(qt_app, lambda: win.tab_count == 1, timeout=30)
        assert old in win._retired
        (a/"new.txt").write_bytes(b"new")
        git(a,"add","--","new.txt")
        git(a,"-c","user.name=Test","-c","user.email=test@example.com","commit","-m","new")
        ui_open(win, qt_app, monkeypatch, a, 2)
        new = win.active_pane
        assert new.controller.task_scope.owner_id != old_id
        assert len(new.controller.workspace.commits) == 2
        win.tab_bar.setCurrentIndex(0)
        release.set()
        wait_until(qt_app, lambda: not win._retired, timeout=40)
        assert win.active_pane is pane_b and len(pane_b.controller.workspace.commits)==3
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is new and len(new.controller.workspace.commits)==2
        assert not errors
    finally:
        release.set()


def test_limit_still_activates_duplicate_and_preserves_active_on_failure(
    window, qt_app, monkeypatch, make_repo
):
    win,_=window
    assert tabs_module.MAX_OPEN_TABS == 12
    monkeypatch.setattr(tabs_module, "MAX_OPEN_TABS", 2)
    paths = [make_repo(n) for n in ("A","B","C")]
    ui_open(win, qt_app, monkeypatch, paths[0], 1)
    first = win.active_pane
    ui_open(win, qt_app, monkeypatch, paths[1], 2)
    second=win.active_pane
    ui_open(win, qt_app, monkeypatch, paths[2], 2)
    assert win.active_pane is second
    assert "2 открытых вкладок" in second.statusBar().currentMessage()
    ui_open(win, qt_app, monkeypatch, paths[0], 2)
    assert win.active_pane is first


def test_external_merge_closes_view_without_aborting(window, qt_app, monkeypatch, make_repo, git):
    win,_=window
    a=make_repo("merge")
    git(a,"checkout","-b","topic")
    (a/"new.txt").write_bytes(b"topic")
    git(a,"add","--","new.txt")
    git(a,"-c","user.name=Test","-c","user.email=test@example.com","commit","-m","topic")
    git(a,"checkout","main")
    git(a,"-c","user.name=Test","-c","user.email=test@example.com","merge","--no-ff","--no-commit","topic")
    original_head=git(a,"rev-parse","HEAD")
    merge_head=(a/".git"/"MERGE_HEAD").read_bytes()
    ui_open(win,qt_app,monkeypatch,a,1)
    messages=[]
    monkeypatch.setattr(win,"_confirm",lambda title,message: messages.append((title,message)) or True)
    win.tab_bar.tabCloseRequested.emit(0)
    wait_until(qt_app,lambda:win.tab_count==0,timeout=40)
    assert any("представление" in t for t,m in messages)
    assert (a/".git"/"MERGE_HEAD").read_bytes()==merge_head
    assert git(a,"rev-parse","HEAD")==original_head


def test_production_start_init_confirmation_and_local_clone(
    window, qt_app, monkeypatch, tmp_path, make_repo, git
):
    win, errors = window
    init = tmp_path / "nonempty-init"
    init.mkdir()
    (init / "keep.txt").write_bytes(b"keep")
    confirmations = []
    monkeypatch.setattr(RepositoryPane, "_confirm_repository_init",
        lambda self,error: confirmations.append(error.path) or True)
    monkeypatch.setattr(QFileDialog,"getExistingDirectory",lambda *a: str(init))
    win.active_pane.start_screen.create_button.click()
    wait_until(qt_app,lambda:win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None
               and not win.controller.active_task_names(),timeout=45)
    assert confirmations == [init] and win.controller.repository.path.samefile(init)
    assert (init/"keep.txt").read_bytes()==b"keep"
    win.tab_bar.tabCloseRequested.emit(0)
    wait_until(qt_app,lambda:win.tab_count==0,timeout=40)
    wait_until(qt_app,lambda:win.active_pane.start_screen.clone_button.isEnabled(),timeout=40)
    source=make_repo("source")
    destination=tmp_path/"local clone"
    win.active_pane.start_screen.clone_button.click()
    dialog=win.active_pane.findChild(CloneRepositoryDialog)
    assert dialog is not None
    dialog.source_edit.setText(str(source))
    dialog.destination_edit.setText(str(destination))
    dialog.clone_button.click()
    wait_until(qt_app,lambda:win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None
               and not win.controller.active_task_names(),timeout=50)
    assert win.controller.repository.path.samefile(destination)
    assert git(destination,"rev-parse","HEAD")==git(source,"rev-parse","HEAD")
    assert not errors


def test_replaced_worktree_refuses_real_stage_route_before_git(
    window, qt_app, monkeypatch, tmp_path, make_repo, git
):
    win, errors = window
    a=make_repo("worktree")
    (a/"file0.txt").write_bytes(b"original dirty")
    ui_open(win,qt_app,monkeypatch,a,1)
    pane=win.active_pane
    a.rename(tmp_path/"old-worktree")
    make_repo("worktree")
    (a/"file0.txt").write_bytes(b"replacement dirty")
    original=GitRepository.stage_all
    writes=[]
    def record(self):
        writes.append(self.path)
        return original(self)
    monkeypatch.setattr(GitRepository,"stage_all",record)
    pane.workspace_page.changes_panel.stage_all_button.click()
    wait_until(qt_app,lambda:bool(errors) and not pane.controller.active_task_names(),timeout=40)
    assert not writes
    assert git(a,"diff","--cached","--name-only")==""
    assert git(tmp_path/"old-worktree","diff","--cached","--name-only")==""
    assert any(isinstance(error,RepositoryLocationChangedError) for _,_,error in errors)


def test_close_probe_does_not_run_status_fsmonitor(
    window, qt_app, monkeypatch, tmp_path, make_repo, git
):
    win, errors = window
    a = make_repo("fsmonitor-close")
    ui_open(win, qt_app, monkeypatch, a, 1)
    marker=tmp_path/"fsmonitor-invoked"
    hook=tmp_path/"fsmonitor.sh"
    # Synthetic local hook. Do not execute it just to close a presentation.
    hook.write_bytes(("#!/bin/sh\nprintf invoked > '"+marker.as_posix()+"'\nexit 1\n").encode())
    git(a,"config","--local","core.fsmonitor",hook.as_posix())
    win.tab_bar.tabCloseRequested.emit(0)
    wait_until(qt_app,lambda:win.tab_count==0,timeout=40)
    assert not marker.exists() and not errors


def test_snapshot_dialog_belongs_to_tab_and_preserves_blame_and_geometry(
    window, qt_app, monkeypatch, make_repo
):
    win, errors = window
    a=make_repo("snapshot-A")
    b=make_repo("snapshot-B")
    ui_open(win,qt_app,monkeypatch,a,1)
    pane=win.active_pane
    oid=pane.controller.repository.head_commit
    menu=pane.workspace_page.graph_view.build_commit_menu(oid)
    action=next(item for item in menu.actions() if item.objectName()=="graph_repository_tree")
    action.trigger()
    tree=pane._repository_tree_dialog
    wait_until(qt_app,lambda:(b"file0.txt",) in tree._nodes,timeout=40)
    tree.tree.setCurrentItem(tree._nodes[(b"file0.txt",)])
    tree.open_button.click()
    dialog=pane._snapshot_file_dialog
    wait_until(qt_app,lambda:dialog.result is not None,timeout=40)
    dialog.table.setCurrentIndex(dialog.model.index(0,1))
    frame=dialog.frameGeometry()
    dialog.blame_button.click()
    wait_until(qt_app,lambda:bool(dialog.model.blame),timeout=40)
    assert dialog.frameGeometry()==frame
    ui_open(win,qt_app,monkeypatch,b,2)
    assert not tree.isVisible() and not dialog.isVisible()
    assert win.active_pane._snapshot_file_dialog is None
    win.tab_bar.setCurrentIndex(0)
    assert pane._snapshot_file_dialog is dialog and tree.isVisible() and dialog.isVisible()
    assert dialog.model.blame and dialog.table.currentIndex().row()==0
    dialog.blame_button.click()
    assert not dialog.model.blame and dialog.frameGeometry()==frame
    assert not errors
