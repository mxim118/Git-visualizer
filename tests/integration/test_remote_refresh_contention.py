"""Manual network actions must not be lost behind an app-owned local read.

All transports here are file-local to disposable bare repositories.
"""
from threading import Event

from PySide6.QtWidgets import QToolButton

import pytest

from git_visualizer.presentation.widgets.action_feedback import ActionFeedback
from .test_repository_tabs import ui_open, window
from .test_gui_main_flow import wait_until


def prepare(make_repo, git, tmp_path, *, name="A"):
    repo = make_repo(name)
    bare = tmp_path / (name + "-remote.git")
    git(tmp_path, "init", "--bare", "-q", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "main")
    old = git(repo, "rev-parse", "HEAD").strip()
    (repo / "file0.txt").write_text("new local content")
    git(repo, "add", "--", "file0.txt")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "new local commit")
    head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "tag", "test-tag")
    return repo, bare, old, head


def hold_local_refresh(win, qt_app, monkeypatch, pane):
    service = pane.controller._local_refresh_service
    original = service.collect
    sampled, release = Event(), Event()

    def delayed(*args):
        result = original(*args)
        sampled.set()
        assert release.wait(60)
        return result

    monkeypatch.setattr(service, "collect", delayed)
    coord = win.refresh_coordinator
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    coord.set_enabled(True)
    coord.set_active_visible(True)
    coord.poll.stop()
    try:
        wait_until(qt_app, sampled.is_set, timeout=40)
        assert not pane.controller.write_in_progress
        active = pane.controller.task_scope.active_tasks()
        assert len(active) == 1 and active[0].name == "local-refresh" and not active[0].writing
        assert win.auto_fetch_coordinator._inflight is None
        return release, coord
    except BaseException:
        release.set()
        raise


def click_push(pane, operation):
    if operation == "push":
        button = pane.workspace_page.top_bar.push_button
        assert button.isEnabled()
        button.click()
    elif operation == "fetch":
        pane.workspace_page.top_bar.fetch_button.click()
    elif operation == "pull":
        pane.workspace_page.top_bar.pull_button.click()
    else:
        panel = pane.workspace_page.branches_panel
        assert panel.select_tag("test-tag") and panel.push_tag_action.isEnabled()
        panel.push_tag_action.trigger()


@pytest.mark.parametrize("operation", ["push", "push-tag", "fetch", "pull"])
def test_one_manual_click_while_real_local_refresh_holds_shared_guard(
    window, qt_app, monkeypatch, make_repo, git, tmp_path, operation,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    started, succeeded = [], []
    pane.controller.remote_operation_started.connect(started.append)
    pane.controller.remote_operation_succeeded.connect(succeeded.append)
    try:
        click_push(pane, operation)
        # No transport while the read owns the physical worktree/common-dir.
        assert git(bare, "rev-parse", "refs/heads/main").strip() == old
        assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/tags/test-tag").strip()
        notice = pane.findChild(ActionFeedback, "action_feedback")
        assert notice is not None and notice.isVisible()
        assert notice.heading.text() == "Ожидание локального обновления", notice.body.text()
        assert pane.controller.remote_request_waiting
        assert not started
        # A second signal/click is never an additional request.
        assert not pane.controller.fetch("origin")
        release.set()
        wait_until(qt_app, lambda: bool(succeeded), timeout=40)
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        assert len(started) == len(succeeded) == 1
        assert succeeded[0].operation == operation
        if operation == "push":
            assert git(bare, "rev-parse", "refs/heads/main").strip() == head
            assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/tags/test-tag").strip()
        elif operation == "push-tag":
            assert git(bare, "rev-parse", "refs/tags/test-tag").strip() == head
            assert git(bare, "rev-parse", "refs/heads/main").strip() == old
        else:
            assert git(bare, "rev-parse", "refs/heads/main").strip() == old
            assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/tags/test-tag").strip()
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)

def assert_no_push(git, bare, old):
    assert git(bare, "rev-parse", "refs/heads/main").strip() == old
    assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/tags/test-tag").strip()


@pytest.mark.parametrize("change", ["head", "tag", "upstream", "routing", "pushurl"])
def test_changed_local_evidence_cancels_without_transport(
    window, qt_app, monkeypatch, make_repo, git, tmp_path, change,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    succeeded, cancelled, failed = [], [], []
    pane.controller.remote_operation_succeeded.connect(succeeded.append)
    pane.controller.remote_operation_cancelled.connect(cancelled.append)
    pane.controller.remote_operation_failed.connect(lambda _context, error: failed.append(error))
    try:
        click_push(pane, "push-tag" if change == "tag" else "push")
        assert pane.controller.remote_request_waiting
        # The local sample was already taken; the worker's pre-transport check
        # must independently detect changes which the GUI did not yet observe.
        if change == "head":
            git(repo, "reset", "--soft", old)
        elif change == "tag":
            git(repo, "tag", "-f", "test-tag", old)
        elif change == "upstream":
            git(repo, "config", "branch.main.merge", "refs/heads/another")
        elif change == "pushurl":
            other = tmp_path / "redirected.git"
            git(tmp_path, "init", "--bare", "-q", str(other))
            git(repo, "config", "remote.origin.pushurl", str(other))
        else:
            # Even without a change to displayed remote URLs or branch refs,
            # push routing can change, e.g. Git's explicit per-remote refspec.
            git(repo, "config", "remote.origin.push", "refs/heads/main:refs/heads/unexpected")
        release.set()
        wait_until(qt_app, lambda: bool(cancelled or failed), timeout=40)
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        assert not succeeded
        assert_no_push(git, bare, old)
        assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/heads/unexpected").strip()
        if change == "pushurl":
            assert not git(other, "for-each-ref", "--format=%(refname)").strip()
        notice = pane.findChild(ActionFeedback, "action_feedback")
        assert notice.isVisible() and notice.heading.text() == "Сетевой запрос отменён"
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("cancel", ["dismiss", "timeout", "switch", "close"])
def test_pending_request_can_be_cancelled_before_the_reader_releases(
    window, qt_app, monkeypatch, make_repo, git, tmp_path, cancel,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    if cancel == "switch":
        ui_open(win, qt_app, monkeypatch, make_repo("B"), 2)
        win.tab_bar.setCurrentIndex(0)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    started, cancelled = [], []
    pane.controller.remote_operation_started.connect(started.append)
    pane.controller.remote_operation_cancelled.connect(cancelled.append)
    try:
        click_push(pane, "push-tag")
        assert pane.controller.remote_request_waiting
        if cancel == "dismiss":
            notice = pane.findChild(ActionFeedback, "action_feedback")
            notice.findChild(QToolButton, "dismiss_action_feedback").click()
        elif cancel == "timeout":
            # Trigger the real expiry callback without a 12-second sleep.
            pane.controller._remote_wait_timer.start(1)
        elif cancel == "switch":
            win.tab_bar.setCurrentIndex(1)
            win.tab_bar.setCurrentIndex(0)
        else:
            win.request_close_pane(pane)
        wait_until(qt_app, lambda: not pane.controller.remote_request_waiting, timeout=10)
        assert len(cancelled) == 1
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=40)
        assert not started
        assert_no_push(git, bare, old)
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


def test_tab_switch_during_deferred_transport_preflight_revokes_permission(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    ui_open(win, qt_app, monkeypatch, make_repo("B"), 2)
    win.tab_bar.setCurrentIndex(0)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    service = pane.controller._remote_service
    original = service.request_matches
    entered, finish = Event(), Event()

    def delayed(*args):
        verdict = original(*args)
        entered.set()
        assert finish.wait(60)
        return verdict

    failed, succeeded = [], []
    pane.controller.remote_operation_failed.connect(lambda _context, error: failed.append(error))
    pane.controller.remote_operation_succeeded.connect(succeeded.append)
    monkeypatch.setattr(service, "request_matches", delayed)
    try:
        click_push(pane, "push")
        assert pane.controller.remote_request_waiting
        release.set()
        wait_until(qt_app, entered.is_set, timeout=30)
        win.tab_bar.setCurrentIndex(1)
        assert not pane.controller.remote_request_waiting
        finish.set()
        wait_until(qt_app, lambda: bool(failed), timeout=30)
        assert not succeeded
        assert_no_push(git, bare, old)
        assert not errors
    finally:
        release.set()
        finish.set()
        coord.set_enabled(False)


def test_real_shared_network_writer_is_not_queued(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-b", "other", str(linked))
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    ui_open(win, qt_app, monkeypatch, linked, 2)
    companion = win.active_pane
    win.tab_bar.setCurrentIndex(0)
    service = pane.controller._remote_service
    fetch = service.fetch
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(60)
        return fetch(*args, **kwargs)

    monkeypatch.setattr(service, "fetch", delayed)
    started = []
    companion.controller.remote_operation_started.connect(started.append)
    try:
        click_push(pane, "fetch")
        wait_until(qt_app, entered.is_set, timeout=20)
        assert pane.controller.write_in_progress
        win.tab_bar.setCurrentIndex(1)
        click_push(companion, "push-tag")
        assert not companion.controller.remote_request_waiting
        notice = companion.findChild(ActionFeedback, "action_feedback")
        assert notice.isVisible() and "Другая сетевая операция" in notice.body.text()
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=40)
        assert not started
        assert_no_push(git, bare, old)
        assert not errors
    finally:
        release.set()

def test_first_push_confirmation_is_retained_and_sent_once(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    git(repo, "branch", "--unset-upstream")
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    confirmed, succeeded = [], []
    monkeypatch.setattr(pane, "_confirm_initial_push", lambda branch, remote: confirmed.append((branch, remote)) or True)
    pane.controller.remote_operation_succeeded.connect(succeeded.append)
    try:
        click_push(pane, "push")
        assert pane.controller.remote_request_waiting and confirmed == [("main", "origin")]
        release.set()
        wait_until(qt_app, lambda: bool(succeeded), timeout=40)
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        assert len(confirmed) == len(succeeded) == 1
        assert git(bare, "rev-parse", "refs/heads/main").strip() == head
        assert git(repo, "rev-parse", "--abbrev-ref", "@{u}").strip() == "origin/main"
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


def test_one_click_behind_linked_worktree_local_read(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-b", "other", str(linked))
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    ui_open(win, qt_app, monkeypatch, linked, 2)
    companion = win.active_pane
    win.tab_bar.setCurrentIndex(0)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    succeeded = []
    companion.controller.remote_operation_succeeded.connect(succeeded.append)
    try:
        win.tab_bar.setCurrentIndex(1)
        click_push(companion, "push-tag")
        assert companion.controller.remote_request_waiting
        release.set()
        wait_until(qt_app, lambda: bool(succeeded), timeout=40)
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=40)
        assert len(succeeded) == 1 and succeeded[0].operation == "push-tag"
        assert git(bare, "rev-parse", "refs/tags/test-tag").strip() == head
        assert git(bare, "rev-parse", "refs/heads/main").strip() == old
        assert not errors
    finally:
        coord.set_enabled(False)
        release.set()

def test_unknown_evidence_refuses_with_local_not_network_reason(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    from git_visualizer.infrastructure.git.git_repository import GitRepository
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)

    def unknown(_self):
        raise ValueError("unavailable evidence")

    monkeypatch.setattr(GitRepository, "remote_request_fingerprint", unknown)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    started = []
    pane.controller.remote_operation_started.connect(started.append)
    try:
        click_push(pane, "push")
        assert not pane.controller.remote_request_waiting
        notice = pane.findChild(ActionFeedback, "action_feedback")
        assert notice.isVisible() and "локальное обновление" in notice.body.text()
        assert "сетевая операция" not in notice.body.text()
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=40)
        assert not started
        assert_no_push(git, bare, old)
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


def test_routing_evidence_remains_opaque_and_local_only(make_repo, git):
    from git_visualizer.infrastructure.git.git_repository import GitRepository
    from git_visualizer.infrastructure.git.git_runner import GitRunner
    repo = make_repo("evidence")
    marker = "SYNTHETIC_GIT_ROUTE_SECRET_X293"
    git(repo, "remote", "add", "origin", f"https://u:{marker}@example.invalid/repo")
    runner = GitRunner()
    view = GitRepository(runner, repo)
    evidence = view.remote_request_fingerprint()
    safe = view.local_refresh_view()
    assert safe.remote_request_fingerprint() == evidence
    assert len(evidence) == 64 and marker not in evidence
    git(repo, "config", "url.https://example.invalid/elsewhere.pushInsteadOf",
        f"https://u:{marker}@example.invalid/")
    assert view.remote_request_fingerprint() != evidence
    _, rows = runner.journal.snapshot()
    assert rows and marker not in repr(rows)
    assert not any(row.operation.type_name in ("fetch", "pull", "push") for row in rows)

def test_deferred_initial_push_refuses_transient_preflight_branch_change(
    window, qt_app, monkeypatch, make_repo, git, tmp_path,
):
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    git(repo, "branch", "other")
    git(repo, "branch", "--unset-upstream")
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    monkeypatch.setattr(pane, "_confirm_initial_push", lambda *args: True)
    failed = []
    pane.controller.remote_operation_failed.connect(lambda _context, error: failed.append(error))

    def preflight_observed_other(*args, before_transport=None):
        # Model only the transient value seen by the service: HEAD on disk is
        # restored to main, while a captured refspec would still target other.
        before_transport("other")
        pytest.fail("an inconsistent preflight branch was admitted")

    monkeypatch.setattr(pane.controller._remote_service, "push_initial", preflight_observed_other)
    try:
        click_push(pane, "push")
        assert pane.controller.remote_request_waiting
        release.set()
        wait_until(qt_app, lambda: bool(failed), timeout=40)
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        assert_no_push(git, bare, old)
        assert not git(bare, "for-each-ref", "--format=%(refname)", "refs/heads/other").strip()
        notice = pane.findChild(ActionFeedback, "action_feedback")
        assert notice.isVisible() and notice.heading.text() == "Сетевой запрос отменён"
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


def test_genuine_local_refresh_failure_still_cancels_waiting_remote(
        window, qt_app, monkeypatch, make_repo, git, tmp_path):
    from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
    win, errors = window
    repo, bare, old, head = prepare(make_repo, git, tmp_path)
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    service = pane.controller._local_refresh_service
    original = service.collect
    sampled, release = Event(), Event()
    def fail_after_read(*args):
        original(*args)
        sampled.set()
        assert release.wait(50)
        raise GitLocalReadUnavailable("Synthetic actual local-read proof failure")
    monkeypatch.setattr(service, "collect", fail_after_read)
    coord = win.refresh_coordinator
    coord.host.removeEventFilter(coord)
    coord.watcher.blockSignals(True)
    coord.set_enabled(True)
    coord.set_active_visible(True)
    entered, cancelled = [], []
    pane.controller.remote_operation_started.connect(entered.append)
    pane.controller.remote_operation_cancelled.connect(cancelled.append)
    try:
        wait_until(qt_app, sampled.is_set, timeout=40)
        click_push(pane, "push-tag")
        assert pane.controller.remote_request_waiting
        release.set()
        wait_until(qt_app, lambda: bool(cancelled) and not win.runner.active_tasks(), timeout=40)
        assert not entered and not pane.controller.remote_request_waiting
        assert_no_push(git, bare, old)
    finally:
        release.set()
        coord.set_enabled(False)
