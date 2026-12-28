"""FR-REPO-13 scheduler, raw protocols and configuration."""
import pytest
from git_visualizer.presentation.workers.auto_refresh import RefreshQueue
from git_visualizer.infrastructure.git.local_refresh_reader import parse_local_refs, records
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog


def test_queue_debounce_throttle_pending_and_generation():
    now = [0.]
    queue = RefreshQueue(lambda: now[0])
    queue.request()
    assert queue.delay() == pytest.approx(.35)
    now[0] = .2
    queue.request()
    assert queue.delay() == pytest.approx(.35)
    now[0] = .55
    assert queue.delay() == 0
    queue.started()
    for _ in range(10):
        queue.request()
    assert queue.delay() is None
    queue.finished()
    assert queue.delay() == pytest.approx(2)
    now[0] = 2.
    assert queue.delay() == pytest.approx(.55)
    queue.invalidate()
    assert queue.delay() is None and queue.generation == 1
    queue.request()
    now[0] = 2.55
    assert queue.delay() == 0


def test_refs_strict_nul_lf_and_stash_independent():
    oid = b'a' * 40
    base = b'refs/heads/main\0'+oid+b'\0\n'
    stash = b'refs/stash\0'+oid+b'\0\n'
    first = parse_local_refs(base)
    second = parse_local_refs(base+stash)
    assert first.graph == second.graph
    assert first.stash != second.stash
    for bad in (base.rstrip(b'\n'), base.replace(oid, b'broken'), base.replace(b'main', b'\xff')):
        with pytest.raises(GitLocalReadUnavailable):
            parse_local_refs(bad)
    assert records(b'a\0b\0') == [b'a', b'b']
    with pytest.raises(GitLocalReadUnavailable):
        records(b'a\0b')


def test_settings_default_enabled_and_explicit_disable(qt_app, app_settings):
    assert app_settings.auto_refresh_enabled()
    dialog = SettingsDialog(history_limit=3000, auto_refresh_enabled=True)
    assert dialog.auto_refresh_enabled()
    dialog.auto_refresh_check.setChecked(False)
    app_settings.set_auto_refresh_enabled(dialog.auto_refresh_enabled())
    app_settings.sync()
    assert not app_settings.auto_refresh_enabled()
    assert not SettingsDialog(history_limit=3000, auto_refresh_enabled=False).auto_refresh_enabled()


def test_guarded_transport_environment_and_raw_stdin(monkeypatch, tmp_path):
    import subprocess
    from git_visualizer.infrastructure.git.git_runner import GitRunner
    from git_visualizer.infrastructure.git.local_refresh_reader import LocalRefreshReader
    calls = []
    def process(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=b'a\\0', stderr=b'')
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL','https:ssh:file')
    monkeypatch.setenv('GIT_OPTIONAL_LOCKS','1')
    monkeypatch.setenv('GIT_NO_LAZY_FETCH','0')
    raw = b'path\\0'
    GitRunner(process_runner=process).run_bytes(['check-attr','-z','--stdin','filter'],
                                               cwd=tmp_path,max_bytes=1024,stdin_data=raw)
    assert calls[0][1]['input'] == raw
    assert {k:calls[0][1]['env'][k] for k in ('GIT_ALLOW_PROTOCOL','GIT_OPTIONAL_LOCKS','GIT_NO_LAZY_FETCH')} == {
        'GIT_ALLOW_PROTOCOL':'','GIT_OPTIONAL_LOCKS':'0','GIT_NO_LAZY_FETCH':'1'}
    guarded = LocalRefreshReader.__new__(LocalRefreshReader)
    for args in (['fetch','origin'],['stash','pop'],['config','core.fsmonitor','unsafe']):
        with pytest.raises(GitLocalReadUnavailable):
            guarded.run(args)


def test_pending_manual_source_is_not_overwritten_by_watcher():
    from git_visualizer.domain.models.git_journal import GitCommandSource
    queue=RefreshQueue(lambda: 0.)
    queue.request(GitCommandSource.BACKGROUND)
    queue.request(GitCommandSource.MANUAL)
    queue.request(GitCommandSource.BACKGROUND)
    assert queue.source is GitCommandSource.MANUAL
    queue.started()
    queue.request(GitCommandSource.BACKGROUND)
    assert queue.source is GitCommandSource.BACKGROUND


def test_periodic_deadline_restarts_only_after_real_accepted_sample(qt_app):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QWidget
    from git_visualizer.presentation.workers.auto_refresh import LocalRefreshCoordinator
    host = QWidget()
    now = [0.]
    callbacks = []
    accepted = [False]
    def request(target, accept, finished, **kwargs):
        if accepted[0]:
            callbacks.append(finished)
        return accepted[0]
    pane = SimpleNamespace(controller=SimpleNamespace(location=object(), request_local_refresh=request),
                           _open_worktree_diff=None, _last_worktree_diff=None)
    coord = LocalRefreshCoordinator(host, True, clock=lambda: now[0])
    try:
        # The real coordinator, isolated from the filesystem only for this
        # scheduling invariant; real watcher/poll exercised in integration.
        coord._subscribe = lambda: None
        coord.pane = pane
        coord.active_visible = True
        coord.poll.start(1000)
        coord.request()
        now[0] = 1.
        coord._attempt()
        assert coord.queue.inflight is None and coord.queue.pending
        assert coord.poll.interval() == 1000  # rejection didn't reset it
        accepted[0] = True
        coord.poll.setInterval(10000)
        coord._attempt()
        assert coord.queue.inflight is not None and not coord.queue.pending
        assert coord.poll.remainingTime() > 9000
        # A newer event must not be coalesced out of an in-flight sample.
        coord.request()
        callbacks[0]()
        assert coord.queue.pending and coord.queue.inflight is None
    finally:
        coord.close()
        host.deleteLater()


def test_reentrant_selection_does_not_consume_new_pending_refresh():
    now = [0.]
    queue = RefreshQueue(lambda: now[0])
    queue.request()
    previous = queue.generation
    queue.invalidate()
    queue.request()
    queue.started(previous)
    assert queue.inflight == previous and queue.pending
    assert queue.delay() is None
    queue.finished()
    assert queue.pending and queue.delay() is not None
