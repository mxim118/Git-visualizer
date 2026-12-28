"""Real local samples and public GUI refresh routes (FR-REPO-13)."""
import os
import pytest
from git_visualizer.main import build_main_window, build_repository_controller
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.application.services.repository_service import RepositoryService
from .test_gui_main_flow import wait_until
from .test_repository_tabs import ui_open


def baseline(path):
    runner = GitRunner()
    controller = build_repository_controller(runner=runner)
    repo = RepositoryService(lambda p: GitRepository(runner, p)).open_context(path).repository
    return controller._local_refresh_service, controller._load_data(repo)


def commit(git, root, message):
    git(root, 'add', '--', '.')
    git(root, '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
        '-c', 'commit.gpgsign=false', 'commit', '-qm', message)


def test_dirty_same_porcelain_size_mtime_and_metadata(qt_app, make_repo, git):
    root = make_repo('dirty', commits=2)
    service, old = baseline(root)
    file = root/'file0.txt'
    file.write_bytes(b'1\n')
    index_before = (root/'.git/index').read_bytes()
    first = service.collect(old, None, ('file0.txt', False), 100)
    assert not first.graph_changed and first.workspace.layout is old.layout
    assert first.snapshot.changes and '+1' in first.diff.text
    stat = file.stat()
    file.write_bytes(b'2\n')
    os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    second = service.collect(first.workspace, first.refs, ('file0.txt', False), 100)
    assert second.snapshot.changes == first.snapshot.changes
    assert '+2' in second.diff.text and first.diff != second.diff
    assert (root/'.git/index').read_bytes() == index_before
    commit(git, root, 'external commit')
    third = service.collect(second.workspace, second.refs, ('file0.txt', False), 100)
    assert third.graph_changed and third.workspace.repository.head_commit != old.repository.head_commit
    assert not third.snapshot.changes and third.diff is None
    git(root,'checkout','-qb','external')
    fourth = service.collect(third.workspace,third.refs,None,100)
    assert fourth.workspace.repository.current_branch == 'external'
    git(root,'branch','-D','main')
    fifth = service.collect(fourth.workspace,fourth.refs,None,100)
    assert fifth.graph_changed and all(b.name != 'main' for b in fifth.workspace.branches)


def test_stash_and_upstream_are_independent_of_graph(qt_app, make_repo, git):
    root = make_repo('metadata')
    service, old = baseline(root)
    first = service.collect(old,None,None,100)
    git(root,'remote','add','origin',str(root/'not-a-remote'))
    git(root,'config','branch.main.remote','origin')
    git(root,'config','branch.main.merge','refs/heads/main')
    second = service.collect(first.workspace,first.refs,None,100)
    assert not second.graph_changed and second.workspace.remotes[0].name == 'origin'
    assert second.workspace.branches[0].upstream == 'origin/main'
    (root/'file0.txt').write_text('stash this')
    git(root,'-c','user.name=Test','-c','user.email=test@example.com','stash','push','-m','test stash')
    third = service.collect(second.workspace,second.refs,None,100)
    assert not third.graph_changed and third.refs.stash != second.refs.stash
    assert len(third.stashes) == 1 and not third.snapshot.changes


@pytest.mark.parametrize('kind',['fsmonitor','filter'])
def test_external_command_is_not_started(qt_app, make_repo, git, tmp_path, kind):
    root = make_repo(kind)
    service, old = baseline(root)
    marker = tmp_path/'executed'
    script = tmp_path/'probe.sh'
    script.write_text('#!/bin/sh\n' + 'touch "' + marker.as_posix() + '"\ncat\n', encoding='utf-8')
    if kind == 'fsmonitor':
        git(root,'config','core.fsmonitor',script.as_posix())
    else:
        git(root,'config','filter.probe.clean','sh "'+script.as_posix()+'"')
        (root/'.gitattributes').write_text('file0.txt filter=probe\n')
    with pytest.raises(GitLocalReadUnavailable):
        service.collect(old,None,('file0.txt',False),100)
    assert not marker.exists()


@pytest.fixture
def window(qt_app, app_settings, monkeypatch):
    from git_visualizer.presentation.windows.main_window import MainWindow as Pane
    app_settings.set_auto_refresh_enabled(False)
    win = build_main_window(app_settings)
    errors = []
    monkeypatch.setattr(Pane,'_show_error',lambda *args,**kwargs: errors.append(args))
    monkeypatch.setattr(win,'_confirm',lambda *args: True)
    win.show()
    wait_until(qt_app,lambda: win.active_pane.start_screen.open_button.isEnabled(),timeout=30)
    yield win, errors
    win.refresh_coordinator.close()
    wait_until(qt_app,lambda: not win.runner.active_tasks(),timeout=60)
    win.close()
    wait_until(qt_app,lambda: not win.isVisible(),timeout=60)


def test_gui_active_poll_preserves_drafts_selection_and_diff(window, qt_app, monkeypatch, make_repo, git):
    win, errors = window
    a = make_repo('A', commits=2)
    b = make_repo('B')
    (a/'file0.txt').write_text('one')
    ui_open(win,qt_app,monkeypatch,a,1)
    pane_a = win.active_pane
    oid = pane_a.controller.repository.head_commit
    pane_a.workspace_page.graph_view.select_commit(oid,emit_signal=True)
    pane_a.workspace_page.graph_view.compare_base_requested.emit(oid)
    pane_a.commit_overlay.message_edit.setPlainText('draft')
    pane_a.workspace_page.changes_panel.stash_panel.message_edit.setText('stash draft')
    pane_a.search_overlay.query_edit.setText('search draft')
    panel = pane_a.workspace_page.changes_panel
    assert panel.select_file('file0.txt',staged=False)
    panel.diff_button.click()
    wait_until(qt_app,lambda: pane_a._open_worktree_diff == ('file0.txt',False),timeout=30)
    ui_open(win,qt_app,monkeypatch,b,2)
    pane_b = win.active_pane
    seen_a, seen_b = [], []
    pane_a.controller.local_refresh_applied.connect(seen_a.append)
    pane_b.controller.local_refresh_applied.connect(seen_b.append)
    coord = win.refresh_coordinator
    coord.set_enabled(True)
    coord.set_active_visible(True)
    wait_until(qt_app,lambda: bool(seen_b),timeout=45)
    assert not seen_a
    # Inactive A is neither polled nor refreshed by a direct filesystem change.
    file = a/'file0.txt'
    stamp = file.stat()
    file.write_text('two')
    os.utime(file,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    win.tab_bar.setCurrentIndex(0)
    coord.set_active_visible(True)
    wait_until(qt_app,lambda: bool(seen_a),timeout=45)
    assert pane_a._last_worktree_diff and '+two' in pane_a._last_worktree_diff.text
    assert pane_a.selected_commit_hash == oid and pane_a._compare_base_hash == oid
    assert pane_a.commit_overlay.message == 'draft'
    assert panel.stash_panel.message_edit.text() == 'stash draft'
    assert pane_a.search_overlay.query_edit.text() == 'search draft'
    assert panel.selected_file.path == 'file0.txt'
    assert not seen_a[-1].graph_changed
    # Simulate missed OS notifications: polling is independent of the watcher.
    coord.watcher.blockSignals(True)
    before = len(seen_a)
    file.write_text('six')
    assert coord.poll.interval() == 10000
    coord.poll.timeout.emit()
    wait_until(qt_app,lambda: len(seen_a)>before,timeout=45)
    assert '+six' in pane_a._last_worktree_diff.text
    # An external commit refreshes HEAD/graph without changing A and drafts.
    before = len(seen_a)
    commit(git,a,'external commit')
    pane_a.workspace_page.top_bar.refresh_button.click()
    wait_until(qt_app,lambda: len(seen_a)>before and seen_a[-1].graph_changed,timeout=60)
    assert pane_a.controller.repository.head_commit != oid
    assert pane_a.selected_commit_hash == oid and pane_a._compare_base_hash == oid
    assert pane_a.commit_overlay.message == 'draft'
    assert not errors
    coord.set_enabled(False)
    assert not coord.poll.isActive() and not coord.watcher.files() and not coord.watcher.directories()


def test_linked_stopped_rebase_reads_without_writing(qt_app, stopped_rebase, git):
    from git_visualizer.domain.models import GitOperationKind
    path, root, names, original, onto = stopped_rebase(linked=True)
    service, old = baseline(path)
    first = service.collect(old,None,None,100)
    assert first.snapshot.state.kind is GitOperationKind.REBASE
    assert any(f.is_conflicted for f in first.snapshot.changes)
    assert first.workspace.repository.current_branch is None
    assert git(path,'rev-parse','HEAD').strip() == onto


def test_gui_failclosed_keeps_old_data_and_manual_route(window, qt_app, monkeypatch, make_repo, git, tmp_path):
    win, errors = window
    root = make_repo('unsafe')
    ui_open(win,qt_app,monkeypatch,root,1)
    pane = win.active_pane
    previous = pane.workspace_page.workspace_data
    failures = []
    pane.controller.local_refresh_failed.connect(failures.append)
    marker = tmp_path/'called'
    script = tmp_path/'fsmonitor.sh'
    script.write_text('#!/bin/sh\ntouch "'+marker.as_posix()+'"\n')
    git(root,'config','core.fsmonitor',script.as_posix())
    coord = win.refresh_coordinator
    coord.set_enabled(True)
    coord.set_active_visible(True)
    wait_until(qt_app,lambda: bool(failures),timeout=45)
    assert failures[-1] is True and not marker.exists() and not errors
    assert pane.workspace_page.workspace_data is previous
    assert not coord.manual(pane)
    coord.set_active_visible(False)
    assert not coord.timer.isActive() and not coord.poll.isActive()


def test_unused_filter_and_legacy_partial_clone_guard(qt_app, make_repo, git, tmp_path):
    root = make_repo('unused-filter')
    service, old = baseline(root)
    git(root,'config','filter.unused.clean','nonexistent-filter-command')
    first = service.collect(old,None,None,100)
    assert not first.snapshot.changes
    git(root,'remote','add','origin','invalid://no-network-test')
    git(root,'config','remote.origin.promisor','true')
    if '2.23.0' in git(root,'--version'):
        with pytest.raises(GitLocalReadUnavailable):
            service.collect(first.workspace,first.refs,None,100)
    else:
        second = service.collect(first.workspace,first.refs,None,100)
        assert not second.snapshot.changes


def test_gui_pending_manual_and_old_result_on_tab_switch(window, qt_app, monkeypatch, make_repo):
    from threading import Event
    win, errors = window
    a, b = make_repo('old-A'), make_repo('active-B')
    ui_open(win,qt_app,monkeypatch,a,1)
    pane_a = win.active_pane
    ui_open(win,qt_app,monkeypatch,b,2)
    pane_b = win.active_pane
    win.tab_bar.setCurrentIndex(0)
    service = pane_a.controller._local_refresh_service
    original = service.collect
    sampled, release = Event(), Event()
    def delayed(*args):
        result = original(*args)
        sampled.set()
        assert release.wait(60)
        return result
    monkeypatch.setattr(service,'collect',delayed)
    seen_a, seen_b, starts_b = [], [], []
    pane_a.controller.local_refresh_applied.connect(seen_a.append)
    pane_b.controller.local_refresh_applied.connect(seen_b.append)
    pane_b.controller.local_refresh_started.connect(lambda: starts_b.append(True))
    coord = win.refresh_coordinator
    # Isolate manual coalescing from genuine independent filesystem/poll
    # events; the preceding GUI test exercises those sources separately.
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    coord.set_enabled(True)
    coord.set_active_visible(True)
    try:
        wait_until(qt_app,sampled.is_set,timeout=40)
        win.tab_bar.setCurrentIndex(1)
        coord.poll.stop()
        for _ in range(5):
            pane_b.workspace_page.top_bar.refresh_button.click()
            pane_b.workspace_page.changes_panel.refresh_button.click()
        assert coord.queue.pending and not starts_b
        release.set()
        wait_until(qt_app,lambda: bool(seen_b),timeout=45)
        assert not seen_a and len(starts_b) == 1
        coord.set_active_visible(False)
        (b/'file0.txt').write_text('external change')
        coord.request()
        assert not coord.poll.isActive() and not coord.queue.pending
        coord.set_active_visible(True)
        wait_until(qt_app,lambda: len(seen_b)>1,timeout=45)
        assert seen_b[-1].snapshot.changes and not errors
    finally:
        release.set()


def test_obsolete_real_refresh_stops_at_checkpoint_without_early_gate_release(
        window, qt_app, monkeypatch, make_repo, git, tmp_path):
    from pathlib import Path
    from threading import Event
    win, errors = window
    a = make_repo("old-reader")
    git(a, "branch", "topic")
    b = tmp_path / "linked reader"
    git(a, "worktree", "add", "--", str(b), "topic")
    ui_open(win, qt_app, monkeypatch, a, 1)
    pane_a = win.active_pane
    ui_open(win, qt_app, monkeypatch, b, 2)
    pane_b = win.active_pane
    assert pane_a.controller.location.common_dir == pane_b.controller.location.common_dir
    win.tab_bar.setCurrentIndex(0)
    entered, release = Event(), Event()
    calls, old_results, old_failures, new_results, new_starts = [], [], [], [], []
    original = GitRunner.run_bytes
    def held(self, args, **kw):
        cwd = kw.get("cwd")
        old_read = cwd is not None and Path(cwd).resolve() == a.resolve() and kw.get("read_only", True)
        if old_read:
            calls.append(tuple(args))
            if not entered.is_set() and "config" in args and "--get-regexp" in args and "--name-only" in args:
                entered.set()
                assert release.wait(45)
        return original(self, args, **kw)
    monkeypatch.setattr(GitRunner, "run_bytes", held)
    pane_a.controller.local_refresh_applied.connect(old_results.append)
    pane_a.controller.local_refresh_failed.connect(old_failures.append)
    pane_b.controller.local_refresh_applied.connect(new_results.append)
    pane_b.controller.local_refresh_started.connect(lambda: new_starts.append(True))
    coord = win.refresh_coordinator
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    coord.set_enabled(True)
    coord.set_active_visible(True)
    try:
        wait_until(qt_app, entered.is_set, timeout=40)
        before = len(calls)
        key = pane_a.controller._write_key(pane_a.controller.repository)
        assert win.runner.resources_busy(key.resources)
        pane_b.workspace_page.changes_panel.stash_panel.message_edit.setText("linked draft")
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is pane_b and coord.queue.inflight is not None
        # The old command has not finished, so the common-dir reservation
        # remains real. A new read/write cannot steal it.
        assert win.runner.resources_busy(key.resources)
        pane_b.workspace_page.top_bar.refresh_button.click()
        assert coord.queue.pending and not new_starts
        release.set()
        wait_until(qt_app, lambda: bool(new_results) and not win.runner.active_tasks(), timeout=60)
        assert len(calls) == before  # no later old Git command was launched
        assert not old_results and not old_failures and not errors
        assert len(new_starts) == 1
        assert pane_b.workspace_page.changes_panel.stash_panel.message_edit.text() == "linked draft"
        assert not win.runner.resources_busy(key.resources)
    finally:
        release.set()
        coord.set_enabled(False)


def test_explicit_trusted_native_fsmonitor_contract_is_distinct(qt_app, make_repo, git, tmp_path):
    root = make_repo("explicit-trusted-native")
    service, old = baseline(root)
    marker = tmp_path / "synthetic-fsmonitor-invoked"
    script = tmp_path / "synthetic-monitor.sh"
    script.write_text("#!/bin/sh\ntouch '" + marker.as_posix() + "'\nexit 0\n",
                      encoding="utf-8", newline="\n")
    git(root, "config", "core.fsmonitor", script.as_posix())
    with pytest.raises(GitLocalReadUnavailable):
        service.collect(old, None, None, 100)
    assert not marker.exists()
    # User-selected ordinary trusted native status has always retained this
    # non-sandbox contract; no actual credential or network is involved.
    GitRepository(GitRunner(), root).get_status()
    assert marker.exists()
