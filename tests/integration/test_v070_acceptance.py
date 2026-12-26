"""v0.7.0 acceptance: cross-feature production GUI routes in disposable repos.

These are deliberately integrated §98/§105 checks; stage-specific tests cover
the more exhaustive rejection and edge-case matrices.
"""
import logging
import os

import pytest
from PySide6.QtCore import QSettings, Qt

from git_visualizer.domain.models.git_journal import GitCommandSource, current_git_context
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.safe_operation import safe_git_operation
from git_visualizer.logging_setup import setup_logging, LOG_FILE_NAME
from git_visualizer.main import build_main_window
from git_visualizer.presentation.settings import AppSettings

from .test_auto_fetch import bare_pair, commit, protect
from .test_auto_fetch_gui import enable, fake_clock, fetch_entries, settings
from .test_favorites_gui import activate_favorite
from .test_git_journal_gui import table_strings
from .test_gui_main_flow import wait_until
from .test_repository_drop_gui import deliver, await_drop, drop_mime
from .test_repository_tabs import ui_open, window


def test_v070_local_route_keeps_user_state_no_transport_and_safe_journal(
    window, qt_app, app_settings, monkeypatch, bare_pair, git, tmp_path,
):
    win, errors = window
    a,b,_=bare_pair
    secret = "V070_ACCEPTANCE_SECRET_9D78C"
    old_marker = b"OLD_LOG_FIXTURE_MUST_STAY\n"
    logdir = tmp_path/"isolated logs"
    logdir.mkdir()
    logfile = logdir/LOG_FILE_NAME
    backup = logdir/(LOG_FILE_NAME+".1")
    logfile.write_bytes(old_marker)
    backup.write_bytes(b"old backup preserved\n")
    root_logger=logging.getLogger()
    old_level=root_logger.level
    old_handlers=tuple(root_logger.handlers)
    assert setup_logging(logdir)==logfile
    owned=[h for h in root_logger.handlers if h not in old_handlers]
    assert len(owned)==1
    try:
        # A real configured remote URL with a synthetic marker. No transport
        # may be attempted while only the local reader is enabled.
        git(a,"remote","set-url","origin",f"https://user:{secret}@example.invalid/repo")
        (a/"file0.txt").write_bytes((secret+"-1\n").encode())
        ui_open(win,qt_app,monkeypatch,a,1)
        pane=win.active_pane
        original= pane.controller.repository.head_commit
        tracking = git(a,"rev-parse","refs/remotes/origin/main").strip()
        ui_open(win,qt_app,monkeypatch,b,2)
        b_pane=win.active_pane
        win.tab_bar.setCurrentIndex(0)
        runner=pane.controller._remote_service._git_repository_factory(a)._runner
        process=runner._process_runner
        unwanted=[]
        local_reads=[]
        def guarded(command,**kw):
            op=safe_git_operation(command[1:]).type_name
            context=current_git_context()
            if op in {"fetch","pull","push","clone"}:
                unwanted.append(op)
                raise AssertionError("Unexpected transport blocked before launch")
            if context.source is GitCommandSource.BACKGROUND and op in {"status","diff","for-each-ref","log"}:
                local_reads.append((op,kw["env"].get("GIT_ALLOW_PROTOCOL"),kw["env"].get("GIT_OPTIONAL_LOCKS")))
            return process(command,**kw)
        monkeypatch.setattr(runner,"_process_runner",guarded)
        pane.workspace_page.graph_view.select_commit(original,emit_signal=True)
        pane.workspace_page.graph_view.compare_base_requested.emit(original)
        pane.commit_overlay.message_edit.setPlainText("draft A")
        pane.workspace_page.changes_panel.stash_panel.message_edit.setText("stash draft A")
        pane.search_overlay.query_edit.setText("search in A")
        panel=pane.workspace_page.changes_panel
        assert panel.select_file("file0.txt",staged=False)
        panel.diff_button.click()
        wait_until(qt_app,lambda:pane._last_worktree_diff is not None,timeout=45)
        assert secret+"-1" in pane._last_worktree_diff.text
        # Same porcelain, size, mtime: the next actual sampled Diff must
        # display the edited bytes without replacing selection/drafts.
        data=pane.controller.changes
        file=a/"file0.txt"
        stamp=file.stat()
        file.write_bytes((secret+"-2\n").encode())
        os.utime(file,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        seen=[]
        pane.controller.local_refresh_applied.connect(seen.append)
        coord=win.refresh_coordinator
        settings(win,lambda dialog:dialog.auto_refresh_check.setChecked(True))
        # Offscreen Qt has no real foreground window after a modal. Drain
        # its pending activation events, then explicitly simulate focus return
        # using the production coordinator's existing visibility boundary.
        qt_app.processEvents()
        coord.host.removeEventFilter(coord)
        coord.set_active_visible(False)
        coord.set_active_visible(True)
        assert coord.enabled and coord.active_visible
        assert pane._open_worktree_diff==("file0.txt",False)
        wait_until(qt_app,lambda:seen and pane._last_worktree_diff is not None
                   and secret+"-2" in pane._last_worktree_diff.text,timeout=60)
        assert pane.controller.changes==data
        assert pane.selected_commit_hash==pane._compare_base_hash==original
        assert pane.commit_overlay.message=="draft A"
        assert pane.search_overlay.query_edit.text()=="search in A"
        assert b_pane.commit_overlay.message=="" and b_pane._compare_base_hash is None
        # External commit: update graph, keep old selection/drafts and stop
        # any potential automatic transport despite a configured remote.
        oid=commit(git,a,secret+"-external")
        pane.workspace_page.top_bar.refresh_button.click()
        wait_until(qt_app,lambda:pane.controller.repository.head_commit==oid,timeout=60)
        assert pane.selected_commit_hash==pane._compare_base_hash==original
        assert pane.commit_overlay.message=="draft A"
        assert pane.workspace_page.changes_panel.stash_panel.message_edit.text()=="stash draft A"
        assert git(a,"rev-parse","refs/remotes/origin/main").strip()==tracking
        assert app_settings.auto_fetch_consent(str(a)) is None and not unwanted
        assert local_reads and all(env=="" and locks=="0" for _,env,locks in local_reads)

        # Inject a harmless local command marker only as config. The
        # fail-closed reader must not start it, nor replace its last snapshot.
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=60)
        previous=pane.workspace_page.workspace_data
        marker=tmp_path/"must-not-run"
        script=tmp_path/"synthetic fsmonitor.sh"
        script.write_text('#!/bin/sh\nprintf invoked > "'+marker.as_posix()+'"\n',encoding="utf-8")
        git(a,"config","core.fsmonitor",script.as_posix())
        failures=[]
        pane.controller.local_refresh_failed.connect(failures.append)
        coord.request()
        wait_until(qt_app,lambda:bool(failures),timeout=60)
        assert failures[-1] is True and not marker.exists() and not unwanted
        assert pane.workspace_page.workspace_data is previous
        coord.set_enabled(False)
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=60)
        # Journal is actual application model and real modeless Qt window.
        snapshot=win.git_journal.snapshot()[1]
        assert secret not in repr(snapshot)
        assert any(row.operation.type_name=="status" and row.context.source is GitCommandSource.BACKGROUND
                   and row.context.scope is not None and row.context.scope.tab_key==pane.controller.task_scope.journal_tab_key
                   for row in snapshot)
        assert any(row.operation.type_name=="status" and row.context.source is GitCommandSource.MANUAL
                   for row in snapshot)
        win.actions["journal"].trigger()
        dialog=win._journal_dialog
        dialog.filters.setCurrentIndex(1)
        assert dialog.table.model().rowCount()>0
        assert secret not in " ".join(table_strings(dialog))
        assert all(secret not in (dialog.table.model().index(r,c).data(Qt.ItemDataRole.ToolTipRole) or "")
                   for r in range(dialog.table.model().rowCount()) for c in range(dialog.table.model().columnCount()))
        dialog.close()
        for handler in owned:
            handler.flush()
        before_clear=logfile.read_bytes()
        assert before_clear.startswith(old_marker) and b"git status" in before_clear
        assert secret.encode() not in before_clear and backup.read_bytes()==b"old backup preserved\n"
        win.git_journal.clear()
        for handler in owned:
            handler.flush()
        assert logfile.read_bytes()==before_clear and backup.read_bytes()==b"old backup preserved\n"
        assert not errors
    finally:
        win.refresh_coordinator.set_enabled(False)
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=60)
        for handler in owned:
            root_logger.removeHandler(handler)
            handler.close()
        root_logger.setLevel(old_level)


def test_v070_favorite_restart_drop_and_opt_in_fetch_preserves_protected_state(
    window, qt_app, app_settings, monkeypatch, bare_pair, git,
):
    win, errors=window
    a,b,_=bare_pair
    (a/"nested folder").mkdir()
    ui_open(win,qt_app,monkeypatch,a,1)
    original_identity=win.active_pane.controller.location
    win.actions["favorite"].trigger()
    assert len(app_settings.favorite_repositories())==1
    assert app_settings.favorite_repositories()[0].matches(original_identity)
    win.close()
    wait_until(qt_app,lambda:not win.isVisible(),timeout=60)
    persisted=AppSettings(QSettings(app_settings._settings.fileName(),QSettings.Format.IniFormat))
    reopened=build_main_window(persisted)
    confirmations=[]
    monkeypatch.setattr(reopened,"_confirm",lambda *args:confirmations.append(args) or True)
    reopened.show()
    try:
        wait_until(qt_app,lambda:reopened.active_pane.start_screen.favorite_list.count()==1
                   and reopened.active_pane.start_screen.open_button.isEnabled(),timeout=45)
        assert reopened.tab_count==0
        activate_favorite(reopened,qt_app)
        wait_until(qt_app,lambda:reopened.tab_count==1 and reopened.controller.workspace is not None
                   and not reopened.runner.active_tasks(),timeout=60)
        pane=reopened.active_pane
        assert pane.controller.location==original_identity
        assert persisted.auto_fetch_consent(str(a)) is None
        assert deliver(reopened.tab_bar,drop_mime(a/"nested folder",b))
        await_drop(reopened,qt_app,2)
        assert reopened.panes[0] is pane and reopened.active_pane.controller.repository.path==b
        wait_until(qt_app,lambda:not reopened.runner.active_tasks(),timeout=60)
        reopened.tab_bar.setCurrentIndex(0)
        # Real app Settings Save + independent confirmation, no implicit
        # opt-in via favorite/DnD, and no immediate network.
        enable(reopened,qt_app,persisted,a)
        assert len(confirmations)==1 and not fetch_entries(reopened)
        service=pane.controller._remote_service
        repo=pane.controller.repository
        lease=service.prepare_lease(repo,"refs/heads/main")
        oid=commit(git,b,"competing route commit")
        git(b,"push","-q","origin","main")
        before=protect(git,a)
        auto=reopened.auto_fetch_coordinator
        now=fake_clock(auto)
        now[0]+=299
        auto._attempt()
        assert not fetch_entries(reopened)
        now[0]+=1
        auto._attempt()
        wait_until(qt_app,lambda:auto._inflight is None and any(br.ref_name=="refs/remotes/origin/main"
                   and br.commit_hash==oid for br in pane.controller.workspace.branches),timeout=90)
        assert protect(git,a)==before
        assert git(a,"rev-parse","refs/remotes/origin/main").strip()==oid
        entries=fetch_entries(reopened)
        assert len(entries)==1 and entries[0].context.source is GitCommandSource.BACKGROUND
        assert entries[0].context.scope.tab_key==pane.controller.task_scope.journal_tab_key
        assert persisted.auto_fetch_consent(str(b)) is None
        def forbidden(*args,**kw):
            pytest.fail("stale lease started transport")
        monkeypatch.setattr(GitRepository,"push_with_lease",forbidden)
        with pytest.raises(ValueError,match="tracking ref"):
            service.send_lease(repo,lease,typed_branch=lease.branch)
        assert not errors
    finally:
        wait_until(qt_app,lambda:not reopened.runner.active_tasks(),timeout=60)
        reopened.close()
        wait_until(qt_app,lambda:not reopened.isVisible(),timeout=60)

def test_v070_reader_blocked_two_seconds_keeps_tab_and_journal_responsive(
    window, qt_app, monkeypatch, make_repo,
):
    """§104: a blocked reader must not block tab selection or journal UI."""
    from threading import Event
    from time import monotonic

    win, errors = window
    a, b = make_repo("slow-reader-A"), make_repo("responsive-B")
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane_a = win.active_pane
    ui_open(win, qt_app, monkeypatch, b, 2)
    pane_b = win.active_pane
    win.tab_bar.setCurrentIndex(0)
    service = pane_a.controller._local_refresh_service
    collect = service.collect
    sampled, released = Event(), Event()
    def delayed(*args):
        snapshot = collect(*args)
        sampled.set()
        try:
            # At least two real seconds with the production worker still
            # holding its reader reservation, independent of the GUI loop.
            released.wait(2)
            return snapshot
        finally:
            released.set()

    monkeypatch.setattr(service, "collect", delayed)
    coord = win.refresh_coordinator
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    seen_a = []
    pane_a.controller.local_refresh_applied.connect(seen_a.append)
    try:
        coord.set_enabled(True)
        coord.set_active_visible(True)
        wait_until(qt_app, sampled.is_set, timeout=60)
        assert not released.is_set()
        started = monotonic()
        win.tab_bar.setCurrentIndex(1)
        win.actions["journal"].trigger()
        qt_app.processEvents()
        assert win.active_pane is pane_b
        assert win._journal_dialog.isVisible()
        assert not released.is_set(), (
            "reader finished before GUI could switch and open journal",
            monotonic() - started,
        )
        win._journal_dialog.close()
        wait_until(qt_app, released.is_set, timeout=15)
        coord.set_enabled(False)
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=60)
        assert not seen_a and not errors
    finally:
        released.set()
        coord.set_enabled(False)
        if win._journal_dialog is not None:
            win._journal_dialog.close()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=60)
