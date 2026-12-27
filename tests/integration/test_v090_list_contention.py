"""Focused regressions for a fresh read-only list behind the local refresh owner."""
from threading import Event

import pytest

from .test_repository_tabs import window, ui_open
from .test_remote_refresh_contention import hold_local_refresh
from .test_gui_main_flow import wait_until


def dialog_for(pane, kind):
    return pane._worktrees_dialog if kind == "worktrees" else pane._submodules_dialog


def list_method(kind):
    return "list_worktrees" if kind == "worktrees" else "list_gitlinks"


def list_name(kind):
    return "worktree-list" if kind == "worktrees" else "submodule-list"


def open_dialog(win, kind):
    win.actions[kind].trigger()
    dialog = dialog_for(win.active_pane, kind)
    assert dialog is not None
    return dialog


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
@pytest.mark.parametrize("start", ["fresh", "reload"])
def test_list_waits_for_real_local_reader_and_reads_fresh_data(
        window, qt_app, monkeypatch, make_repo, git, tmp_path, kind, start):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    observations = []

    def observed(*args, **kwargs):
        result = original(*args, **kwargs)
        observations.append(result)
        return result

    monkeypatch.setattr(service, list_method(kind), observed)
    d = None
    if start == "reload":
        d = open_dialog(win, kind)
        wait_until(qt_app, lambda: d.snapshot is not None and not win.runner.active_tasks(), timeout=40)
        assert len(observations) == 1
        observations.clear()

    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        # The local sample was already taken; the user requests a *new* list.
        # External fixture Git changes after that sample must be visible.
        if kind == "worktrees":
            git(root, "worktree", "add", "-b", "later", str(tmp_path / "later"))
        else:
            oid = git(root, "rev-parse", "HEAD").strip()
            git(root, "update-index", "--add", "--cacheinfo", "160000", oid, "later")
        if d is None:
            d = open_dialog(win, kind)
        else:
            d.reload.click()
        assert d._busy, d.status.text()
        assert d.snapshot is None and not d.reload.isEnabled()
        assert not any(t.name == list_name(kind) for t in win.runner.active_tasks())
        assert not observations
        # The list remains pending until the actual reader releases its resources.
        coord.set_enabled(False)
        release.set()
        wait_until(qt_app, lambda: d.snapshot is not None and not d._busy
                   and not win.runner.active_tasks(), timeout=45)
        assert observations == [d.snapshot]  # once, no manual refresh
        if kind == "worktrees":
            assert any(row.path.name == "later" for row in d.snapshot.entries)
        else:
            assert [row.path for row in d.snapshot.entries] == ["later"]
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)
        if d is not None:
            d.close()


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
def test_list_close_reopen_retires_old_waiter(window, qt_app, monkeypatch, make_repo, kind):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        old = open_dialog(win, kind)
        assert old._busy, old.status.text()
        old.close()
        assert dialog_for(pane, kind) is None
        new = open_dialog(win, kind)
        assert new is not old and new._busy
        coord.set_enabled(False)
        release.set()
        wait_until(qt_app, lambda: new.snapshot is not None and not new._busy
                   and not win.runner.active_tasks(), timeout=45)
        assert calls == [True] and not errors
        new.close()
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
@pytest.mark.parametrize("blocker", ["real-write", "auto-fetch"])
def test_list_refuses_competing_writer_or_network_without_queued_read(
        window, qt_app, monkeypatch, make_repo, kind, blocker):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    entered, release = Event(), Event()

    def hold():
        entered.set()
        assert release.wait(50)

    key = pane.controller._write_key(pane.controller.repository)
    task = win.runner.submit(hold, name=blocker, resources=key.resources, writing=True)
    assert task is not None
    try:
        wait_until(qt_app, entered.is_set, timeout=5)
        d = open_dialog(win, kind)
        assert not d._busy and d.snapshot is None and d.reload.isEnabled()
        assert "занят" in d.status.text()
        assert not calls
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=10)
        assert not calls and d.snapshot is None
        d.reload.click()
        wait_until(qt_app, lambda: d.snapshot is not None and not win.runner.active_tasks(), timeout=40)
        assert calls == [True] and not errors
        d.close()
    finally:
        release.set()


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
@pytest.mark.parametrize("retire", ["switch", "close-tab"])
def test_list_wait_is_retired_with_tab(window, qt_app, monkeypatch, make_repo, kind, retire):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    if retire == "switch":
        ui_open(win, qt_app, monkeypatch, make_repo("other"), 2)
        win.tab_bar.setCurrentIndex(0)
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        d = open_dialog(win, kind)
        assert d._busy
        if retire == "switch":
            win.tab_bar.setCurrentIndex(1)
            assert win.active_pane is not pane
        else:
            win.request_close_tab(0)
            wait_until(qt_app, lambda: win.tab_count == 0, timeout=30)
        coord.set_enabled(False)
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=30)
        assert not calls and not errors
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
def test_list_wait_expiry_does_not_run_later(window, qt_app, monkeypatch, make_repo, kind):
    from git_visualizer.presentation.controllers import list_read

    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    monkeypatch.setattr(list_read, "LIST_WAIT_MS", 60)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        d = open_dialog(win, kind)
        assert d._busy
        wait_until(qt_app, lambda: not d._busy, timeout=5)
        assert "не завершилось" in d.status.text() and d.snapshot is None
        assert d.reload.isEnabled() and not calls
        coord.set_enabled(False)
        release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=20)
        assert not calls and d.snapshot is None and not errors
        d.close()
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
def test_list_wait_late_identity_guard_refuses_replaced_repository(
        window, qt_app, monkeypatch, make_repo, tmp_path, kind):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    try:
        d = open_dialog(win, kind)
        assert d._busy
        coord.set_enabled(False)
        root.rename(tmp_path / "old-root")
        make_repo("root")
        release.set()
        wait_until(qt_app, lambda: not d._busy and not win.runner.active_tasks(), timeout=30)
        # Both location checks use the originally proven physical directories.
        # The replacement is never listed as if it were the old view.
        assert not calls and d.snapshot is None and d.reload.isEnabled()
        d.close()
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
def test_wait_refuses_writer_acquiring_reservation_before_list(
        window, qt_app, monkeypatch, make_repo, kind):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    calls = []

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, list_method(kind), observed)
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    writer_release, writer_entered = Event(), Event()
    key = pane.controller._write_key(pane.controller.repository)

    def hold():
        writer_entered.set()
        assert writer_release.wait(50)

    submitted = []

    def admit_writer():
        submitted.append(win.runner.submit(hold, name="remote-fetch", resources=key.resources, writing=True))

    reader = next(t for t in win.runner.active_tasks() if t.name == "local-refresh")
    reader.finished.connect(admit_writer)
    try:
        d = open_dialog(win, kind)
        assert d._busy
        coord.set_enabled(False)
        release.set()
        wait_until(qt_app, lambda: writer_entered.is_set() and not d._busy, timeout=15)
        assert len(submitted) == 1 and submitted[0] is not None
        assert not calls and d.snapshot is None and "другая операция Git" in d.status.text()
        writer_release.set()
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=20)
        assert not calls and not errors
        d.close()
    finally:
        release.set()
        writer_release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("kind", ["worktrees", "submodules"])
def test_reopen_waits_for_retired_list_and_never_uses_its_result(
        window, qt_app, monkeypatch, make_repo, git, tmp_path, kind):
    win, errors = window
    root = make_repo("root")
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    service = pane.controller._repository_service
    original = getattr(service, list_method(kind))
    samples = []
    sampled, release = Event(), Event()

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        samples.append(result)
        if len(samples) == 1:
            sampled.set()
            assert release.wait(50)
        return result

    monkeypatch.setattr(service, list_method(kind), delayed)
    try:
        old = open_dialog(win, kind)
        wait_until(qt_app, sampled.is_set, timeout=30)
        old.close()
        if kind == "worktrees":
            git(root, "worktree", "add", "-b", "later", str(tmp_path / "later"))
        else:
            oid = git(root, "rev-parse", "HEAD").strip()
            git(root, "update-index", "--add", "--cacheinfo", "160000", oid, "later")
        new = open_dialog(win, kind)
        assert new._busy and len(samples) == 1 and new.snapshot is None
        release.set()
        wait_until(qt_app, lambda: new.snapshot is not None and not new._busy
                   and not win.runner.active_tasks(), timeout=45)
        assert len(samples) == 2 and samples[0] != samples[1]
        assert new.snapshot is samples[1] and not errors
        if kind == "worktrees":
            assert any(row.path.name == "later" for row in new.snapshot.entries)
        else:
            assert [row.path for row in new.snapshot.entries] == ["later"]
        new.close()
    finally:
        release.set()
