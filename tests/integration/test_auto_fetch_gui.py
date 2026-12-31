"""Production Qt settings, schedule, ownership and quiet automatic Fetch states."""
import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from git_visualizer.domain.models.auto_fetch import AutoFetchOutcome, AutoFetchResult
from git_visualizer.domain.models.git_journal import GitCommandSource
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog

from .test_auto_fetch import bare_pair, commit
from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until


def settings(win, action):
    errors = []
    def interact():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, SettingsDialog)
            action(dialog)
            buttons = dialog.findChild(QDialogButtonBox)
            buttons.button(QDialogButtonBox.StandardButton.Save).click()
            deadline = time.monotonic() + 60
            def close_after_save():
                if dialog.applying and time.monotonic() >= deadline:
                    errors.append(AssertionError("Settings Save did not finish"))
                    QDialog.done(dialog, QDialog.DialogCode.Rejected)
                elif dialog.applying:
                    QTimer.singleShot(20, close_after_save)
                else:
                    try:
                        assert dialog.isVisible()
                    except BaseException as error:
                        errors.append(error)
                    dialog.reject()
            QTimer.singleShot(20, close_after_save)
        except BaseException as error:
            errors.append(error)
            if dialog is not None:
                dialog.reject()
    QTimer.singleShot(0, interact)
    win.actions["settings"].trigger()
    assert not errors, errors


def enable(win, qt_app, app_settings, path):
    def edit(dialog):
        assert dialog.auto_fetch_check.isEnabled()
        assert not dialog.auto_fetch_check.isChecked()
        assert dialog.auto_fetch_interval.currentData() == 15
        dialog.auto_fetch_check.setChecked(True)
        dialog.auto_fetch_interval.setCurrentIndex(dialog.auto_fetch_interval.findData(5))
    settings(win, edit)
    wait_until(qt_app, lambda: app_settings.auto_fetch_consent(str(path)) is not None
               and not win.runner.active_tasks(), timeout=60)
    consent = app_settings.auto_fetch_consent(str(path))
    assert consent.paused is None and consent.remote=="origin" and consent.interval==5
    return consent


def fake_clock(coordinator):
    now = [100.]
    coordinator.schedule.clock = lambda: now[0]
    coordinator.set_visible(False)
    coordinator.set_visible(True)
    return now


def fetch_entries(win):
    return [entry for entry in win.git_journal.snapshot()[1] if entry.operation.type_name == "fetch"]


def test_settings_no_remote_and_default_off_no_network(window, qt_app, app_settings, monkeypatch,make_repo):
    win, errors = window
    repo = make_repo("no remote")
    ui_open(win,qt_app,monkeypatch,repo,1)
    def inspect(dialog):
        assert not dialog.auto_fetch_check.isEnabled() and not dialog.auto_fetch_check.isChecked()
        assert dialog.auto_fetch_remote.count()==0 and dialog.auto_fetch_interval.currentData()==15
    settings(win,inspect)
    coordinator=win.auto_fetch_coordinator
    now=fake_clock(coordinator)
    now[0]+=7200
    coordinator._attempt()
    assert not fetch_entries(win)
    assert app_settings.auto_fetch_consent(str(repo)) is None and not errors


def test_actual_opt_in_full_interval_modal_busy_and_manual_races_with_tab_switch(
    window,qt_app,app_settings,monkeypatch,bare_pair,git,
):
    win,errors=window
    a,b,_=bare_pair
    ui_open(win,qt_app,monkeypatch,a,1)
    a_pane=win.active_pane
    ui_open(win,qt_app,monkeypatch,b,2)
    b_pane=win.active_pane
    win.tab_bar.setCurrentIndex(0)
    confirmations=[]
    monkeypatch.setattr(win,"_confirm",lambda *args: confirmations.append(args) or True)
    enable(win,qt_app,app_settings,a)
    assert len(confirmations)==1 and "tracking refs" in confirmations[0][1]
    coordinator=win.auto_fetch_coordinator
    now=fake_clock(coordinator)
    # This scenario advances a synthetic clock and explicitly invokes due
    # callbacks. A real one-second Qt retry after a modal/reader would race
    # the next manual action on a slow machine. Test the production checks
    # with a controlled timer boundary; keep the post-Fetch refresh timer real.
    coordinator.timer.stop()
    monkeypatch.setattr(coordinator, "_arm", lambda *args, **kwargs: None)
    assert coordinator.schedule.delay()==300 and not fetch_entries(win)
    now[0]+=299
    coordinator._attempt()
    assert not fetch_entries(win)
    # A focus return resets, rather than consuming the previous interval.
    coordinator.set_visible(False)
    coordinator.set_visible(True)
    assert coordinator.schedule.delay()==300 and not fetch_entries(win)
    now[0]+=300
    dialog=QDialog(win)
    dialog.setModal(True)
    dialog.show()
    qt_app.processEvents()
    coordinator._attempt()
    assert coordinator._inflight is None and not fetch_entries(win)
    dialog.close()
    qt_app.processEvents()

    service=a_pane.controller._remote_service
    original_manual=service.fetch
    entered,release=threading.Event(),threading.Event()
    def manual(*args,**kw):
        entered.set()
        assert release.wait(60)
        return original_manual(*args,**kw)
    monkeypatch.setattr(service,"fetch",manual)
    assert a_pane.workspace_page.top_bar.fetch_button.isEnabled()
    a_pane.workspace_page.top_bar.fetch_button.click()
    try:
        wait_until(qt_app,entered.is_set,timeout=10)
        now[0]+=300
        coordinator._attempt()
        assert coordinator._inflight is None
        assert a_pane.controller.write_in_progress
    finally:
        release.set()
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=60)
    assert len(fetch_entries(win))==1 and fetch_entries(win)[0].context.source is GitCommandSource.MANUAL

    oid=commit(git,b,"new remote commit")
    git(b,"push","-q","origin","main")
    # Revoke the owner's permission before transport if a tab switch occurs
    # while the reserved worker is still doing preflight.
    original_auto=service.auto_fetch
    entered_preflight,release_preflight=threading.Event(),threading.Event()
    def delayed_preflight(*args,**kw):
        entered_preflight.set()
        assert release_preflight.wait(60)
        return original_auto(*args,**kw)
    monkeypatch.setattr(service,"auto_fetch",delayed_preflight)
    coordinator.set_visible(True)
    now[0]+=300
    coordinator._attempt()
    try:
        wait_until(qt_app,entered_preflight.is_set,timeout=10)
        assert not a_pane.controller.fetch("origin")
        win.tab_bar.setCurrentIndex(1)
    finally:
        release_preflight.set()
    wait_until(qt_app,lambda:coordinator._inflight is None and not win.runner.active_tasks(),timeout=90)
    assert len(fetch_entries(win))==1
    assert git(a,"rev-parse","refs/remotes/origin/main").strip()!=oid
    monkeypatch.setattr(service,"auto_fetch",original_auto)
    win.tab_bar.setCurrentIndex(0)
    coordinator.set_visible(True)
    assert coordinator.schedule.delay()==300

    # Once the actual Git process invocation has begun it may complete in
    # its original owner even when another tab becomes active.
    runner=service._git_repository_factory(a)._runner
    process=runner._process_runner
    entered_auto,release_auto=threading.Event(),threading.Event()
    def delayed_process(command,**kw):
        if "fetch" in command and "--refmap=" in command:
            entered_auto.set()
            assert release_auto.wait(60)
        return process(command,**kw)
    monkeypatch.setattr(runner,"_process_runner",delayed_process)
    now[0]+=300
    coordinator._attempt()
    try:
        wait_until(qt_app,entered_auto.is_set,timeout=30)
        assert not a_pane.workspace_page.top_bar.fetch_button.isEnabled()
        assert not a_pane.controller.fetch("origin")
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is b_pane
        now[0]+=600
        coordinator._attempt()
        assert len(fetch_entries(win))==1
    finally:
        release_auto.set()
    wait_until(qt_app,lambda:coordinator._inflight is None and not win.runner.active_tasks(),timeout=90)
    assert win.active_pane is b_pane
    entries=fetch_entries(win)
    assert len(entries)==2 and entries[0].context.source is GitCommandSource.BACKGROUND
    assert git(a,"rev-parse","refs/remotes/origin/main").strip()==oid
    win.tab_bar.setCurrentIndex(0)
    coordinator.set_visible(True)
    wait_until(qt_app,lambda:any(br.ref_name=="refs/remotes/origin/main" and br.commit_hash==oid
        for br in a_pane.controller.workspace.branches),timeout=60)
    assert coordinator.schedule.delay()==300 and not errors


def test_timeout_persists_pause_resume_and_changed_destination_needs_fresh_consent(
    window,qt_app,app_settings,monkeypatch,bare_pair,git,
):
    win,errors=window
    a,b,bare=bare_pair
    ui_open(win,qt_app,monkeypatch,a,1)
    pane=win.active_pane
    confirms=[]
    monkeypatch.setattr(win,"_confirm",lambda *args: confirms.append(args) or True)
    first=enable(win,qt_app,app_settings,a)
    coordinator=win.auto_fetch_coordinator
    now=fake_clock(coordinator)
    service=pane.controller._remote_service
    original=service.auto_fetch
    calls=[]
    def timed(*args, **kw):
        calls.append(args)
        return AutoFetchResult(outcome=AutoFetchOutcome.TIMEOUT,attempted=True,refs_changed=None)
    monkeypatch.setattr(service,"auto_fetch",timed)
    now[0]+=300
    coordinator._attempt()
    wait_until(qt_app,lambda: app_settings.auto_fetch_consent(str(a)).paused is AutoFetchOutcome.TIMEOUT
               and not win.runner.active_tasks(),timeout=60)
    assert len(calls)==1 and QApplication.activeModalWidget() is None
    now[0]+=7200
    coordinator._attempt()
    assert len(calls)==1 and not errors
    # Saving another setting does not count as a Resume or confirmation.
    settings(win,lambda dialog: dialog.history_limit_spin.setValue(dialog.history_limit_spin.value()+100))
    assert app_settings.auto_fetch_consent(str(a)).paused is AutoFetchOutcome.TIMEOUT
    assert len(calls)==1 and len(confirms)==1
    def resume(dialog):
        assert dialog.auto_fetch_check.isChecked() and dialog.auto_fetch_resume.isVisible()
        dialog.auto_fetch_resume.click()
    settings(win,resume)
    wait_until(qt_app,lambda: app_settings.auto_fetch_consent(str(a)).paused is None
               and not win.runner.active_tasks(),timeout=60)
    assert app_settings.auto_fetch_consent(str(a)).fingerprint==first.fingerprint
    assert len(confirms)==1  # same destination: explicit Resume is sufficient
    monkeypatch.setattr(service,"auto_fetch",original)
    git(a,"remote","set-url","origin",str(b))
    coordinator.set_visible(False)
    coordinator.set_visible(True)
    now[0]+=300
    coordinator._attempt()
    wait_until(qt_app,lambda:app_settings.auto_fetch_consent(str(a)).paused is AutoFetchOutcome.RECONFIRM
               and not win.runner.active_tasks(),timeout=60)
    assert not fetch_entries(win)
    settings(win,resume)
    wait_until(qt_app,lambda:app_settings.auto_fetch_consent(str(a)).paused is None
               and not win.runner.active_tasks(),timeout=60)
    assert len(confirms)==2 and app_settings.auto_fetch_consent(str(a)).fingerprint!=first.fingerprint
    # A stale display snapshot is not the consent evidence. Refreshing old
    # remote labels after confirmation must leave the new agreement intact.
    assert pane.controller.refresh()
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=60)
    assert app_settings.auto_fetch_consent(str(a)).paused is None
    # A successful explicit in-app config mutation, unlike the stale snapshot,
    # immediately invalidates saved consent before another interval.
    assert pane.controller.edit_remote("origin",new_name="origin",url=str(bare))
    wait_until(qt_app,lambda:app_settings.auto_fetch_consent(str(a)).paused is AutoFetchOutcome.RECONFIRM
               and not win.runner.active_tasks(),timeout=60)
    assert len(confirms)==2 and not fetch_entries(win)
    def disable(dialog):
        dialog.auto_fetch_check.setChecked(False)
    settings(win,disable)
    assert app_settings.auto_fetch_consent(str(a)) is None
    now[0]+=7200
    coordinator._attempt()
    assert not fetch_entries(win) and not errors
