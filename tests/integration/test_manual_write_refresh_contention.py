"""Foreground write actions behind a real guarded local reader, on disposable repos."""
import os
import pytest
from PySide6.QtWidgets import QToolButton
from .test_identity import isolated_global_home
from git_visualizer.presentation.widgets.action_feedback import ActionFeedback
from .test_remote_refresh_contention import hold_local_refresh
from .test_repository_tabs import ui_open, window
from .test_gui_main_flow import wait_until


def test_local_tag_delete_one_click_during_local_refresh(
    window, qt_app, monkeypatch, make_repo, git,
):
    win, errors = window
    repo = make_repo("tag-delete")
    git(repo, "tag", "delete-me")
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    confirmed, succeeded = [], []
    monkeypatch.setattr(pane, "_confirm_delete_tag", lambda tag: confirmed.append(tag.object_hash) or True)
    pane.controller.tag_operation_succeeded.connect(lambda *args: succeeded.append(args))
    panel = pane.workspace_page.branches_panel
    try:
        assert panel.select_tag("delete-me") and panel.delete_tag_action.isEnabled()
        panel.delete_tag_action.trigger()
        panel.delete_tag_action.trigger()  # repeat cannot create a second intent
        notice = pane.findChild(ActionFeedback, "action_feedback")
        assert notice is None or not notice.isVisible() or notice.heading.text() != "Действие не выполнено", notice.body.text() if notice else ""
        assert git(repo, "tag", "--list", "delete-me").strip() == "delete-me"
        release.set()
        wait_until(qt_app, lambda: bool(succeeded), timeout=40)
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        assert len(confirmed) == len(succeeded) == 1
        assert not git(repo, "tag", "--list", "delete-me").strip()
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)

def finish_one(win, pane, qt_app, monkeypatch, trigger, signal, *, owner=None):
    """Actual production signal/button with one real reader and no writer."""
    release, coord = hold_local_refresh(win, qt_app, monkeypatch, pane)
    succeeded = []
    signal.connect(lambda *args: succeeded.append(args))
    owner = owner or pane
    try:
        trigger()
        assert pane.controller.foreground_action_waiting, "the one click must be admitted, not refused"
        notice = owner.findChild(ActionFeedback, "action_feedback")
        assert notice is not None and notice.isVisible()
        assert notice.heading.text() == "Ожидание локального обновления", notice.body.text()
        assert not succeeded
        release.set()
        wait_until(qt_app, lambda: bool(succeeded), timeout=55)
        wait_until(qt_app, lambda: not win.runner.active_tasks(), timeout=55)
        assert len(succeeded) == 1
        assert not pane.controller.foreground_action_waiting
    finally:
        release.set()
        coord.set_enabled(False)


def config_identity(git, repo):
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")


@pytest.mark.parametrize("operation", ["tag-create", "branch-create", "branch-rename", "branch-delete", "checkout"])
def test_refs_actions_wait_before_confirmation(window, qt_app, monkeypatch, make_repo, git, operation):
    win, errors = window
    repo = make_repo("refs")
    if operation in ("branch-rename", "branch-delete", "checkout"):
        git(repo, "branch", "topic")
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    page = pane.workspace_page
    original = git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(pane, "_confirm_delete_local_branch", lambda *_: True)
    monkeypatch.setattr(pane, "_confirm_branch_head_change", lambda *_: True)
    if operation == "tag-create":
        trigger = lambda: page.tag_create_requested.emit("new-tag", original, False, "")
        signal = pane.controller.tag_operation_succeeded
    elif operation == "branch-create":
        trigger = lambda: page.branch_create_requested.emit("created", None)
        signal = pane.controller.branch_operation_succeeded
    elif operation == "branch-rename":
        trigger = lambda: page.branch_rename_requested.emit("topic", "renamed")
        signal = pane.controller.branch_operation_succeeded
    elif operation == "branch-delete":
        trigger = lambda: page.branch_delete_requested.emit("topic")
        signal = pane.controller.branch_operation_succeeded
    else:
        trigger = lambda: page.branch_switch_requested.emit("topic")
        signal = pane.controller.branch_operation_succeeded
    finish_one(win, pane, qt_app, monkeypatch, trigger, signal)
    if operation == "tag-create":
        assert git(repo, "rev-parse", "refs/tags/new-tag").strip() == original
    elif operation == "branch-create":
        assert git(repo, "rev-parse", "refs/heads/created").strip() == original
    elif operation == "branch-rename":
        assert git(repo, "rev-parse", "refs/heads/renamed").strip() == original
        assert not git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/topic").strip()
    elif operation == "branch-delete":
        assert not git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/topic").strip()
    else:
        assert git(repo, "symbolic-ref", "--short", "HEAD").strip() == "topic"
    assert not errors


@pytest.mark.parametrize("operation", ["stage", "unstage", "stage-all", "unstage-all", "discard", "commit", "amend"])
def test_index_changes_and_commit_gate(window, qt_app, monkeypatch, make_repo, git, operation):
    win, errors = window
    repo = make_repo("changes")
    config_identity(git, repo)
    original = git(repo, "rev-parse", "HEAD").strip()
    (repo / "file0.txt").write_text("new content", encoding="utf-8")
    if operation in ("unstage", "unstage-all", "commit", "amend"):
        git(repo, "add", "--", "file0.txt")
    ui_open(win, qt_app, monkeypatch, repo, 1)
    pane = win.active_pane
    panel = pane.workspace_page.changes_panel
    page = pane.workspace_page
    monkeypatch.setattr(pane, "_confirm_discard", lambda *_a, **_kw: True)
    if operation in ("stage", "discard"):
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
    if operation == "unstage":
        panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
    if operation in ("commit", "amend"):
        if operation == "amend":
            page.graph_view.amend_requested.emit(original)
            wait_until(qt_app, lambda: pane.commit_overlay.amend_head == original, timeout=40)
        else:
            page.changes_commit_requested.emit()
        wait_until(qt_app, lambda: not pane.controller.active_task_names(), timeout=40)
        pane.commit_overlay.message_edit.setPlainText("foreground message")
        trigger = lambda: pane.commit_overlay.submitted.emit("foreground message")
        signal = pane.controller.commit_succeeded
    else:
        trigger = {"stage":panel.stage_button.click, "unstage":panel.unstage_button.click,
                   "stage-all":panel.stage_all_button.click, "unstage-all":panel.unstage_all_button.click,
                   "discard":panel.discard_button.click}[operation]
        signal = pane.controller.changes_operation_succeeded
    finish_one(win, pane, qt_app, monkeypatch, trigger, signal)
    if operation in ("stage","stage-all"):
        assert git(repo,"diff","--cached","--name-only").strip() == "file0.txt"
    elif operation in ("unstage","unstage-all"):
        assert not git(repo,"diff","--cached","--name-only").strip()
        assert git(repo,"diff","--name-only").strip()=="file0.txt"
    elif operation=="discard":
        assert not git(repo,"status","--porcelain").strip()
    else:
        assert git(repo,"rev-parse","HEAD").strip()!=original
        assert git(repo,"log","-1","--format=%s").strip()=="foreground message"
        assert not git(repo,"status","--porcelain").strip()
    assert not errors


@pytest.mark.parametrize("operation", ["create","apply","pop","drop"])
def test_stash_foreground_actions(window, qt_app, monkeypatch, make_repo, git, operation):
    win, errors=window
    repo=make_repo("stash")
    config_identity(git,repo)
    (repo/"file0.txt").write_text("stash data",encoding="utf-8")
    if operation!="create":
        git(repo,"stash","push","-m","fixture")
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    page=pane.workspace_page
    panel=page.changes_panel
    panel.tabs.setCurrentIndex(1)
    wait_until(qt_app,lambda:not pane.controller.active_task_names(),timeout=40)
    monkeypatch.setattr(pane,"_confirm_stash_drop",lambda *_:True)
    if operation=="create":
        panel.stash_panel.message_edit.setText("foreground stash")
        trigger=lambda:page.stash_create_requested.emit("foreground stash")
    else:
        assert panel.stash_entries
        entry=panel.stash_entries[0]
        trigger=lambda:getattr(page,"stash_"+operation+"_requested").emit(entry)
    finish_one(win,pane,qt_app,monkeypatch,trigger,pane.controller.stash_operation_succeeded)
    if operation=="create":
        assert git(repo,"stash","list").strip() and not git(repo,"status","--porcelain").strip()
    elif operation=="apply":
        assert git(repo,"stash","list").strip() and (repo/"file0.txt").read_text()=="stash data"
    elif operation=="pop":
        assert not git(repo,"stash","list").strip() and (repo/"file0.txt").read_text()=="stash data"
    else:
        assert not git(repo,"stash","list").strip()
    assert not errors

@pytest.mark.parametrize("operation", ["set-upstream","unset-upstream","track","remote-add","remote-edit","remote-remove","identity-local"])
def test_configuration_and_tracking_actions(window,qt_app,monkeypatch,make_repo,git,tmp_path,operation):
    win, errors=window
    repo=make_repo("config")
    bare=tmp_path/"bare.git"
    git(tmp_path,"init","--bare","-q",str(bare))
    if operation not in ("remote-add","identity-local"):
        git(repo,"remote","add","origin",str(bare))
        git(repo,"push","-u","origin","main")
        if operation=="set-upstream":
            git(repo,"branch","--unset-upstream")
        if operation=="track":
            git(repo,"branch","topic")
            git(repo,"push","origin","topic")
            git(repo,"branch","-d","topic")
            git(repo,"fetch","origin")
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    page=pane.workspace_page
    owner=None
    if operation=="set-upstream":
        trigger=lambda:page.branch_set_upstream_requested.emit("main","origin/main")
        signal=pane.controller.branch_operation_succeeded
    elif operation=="unset-upstream":
        trigger=lambda:page.branch_unset_upstream_requested.emit("main")
        signal=pane.controller.branch_operation_succeeded
    elif operation=="track":
        trigger=lambda:page.branch_track_requested.emit("origin/topic","topic")
        signal=pane.controller.branch_operation_succeeded
    elif operation=="identity-local":
        pane._open_identity_dialog()
        owner=pane._identity_dialog
        wait_until(qt_app,lambda:owner.identity is not None and not pane.controller.active_task_names(),timeout=40)
        owner.local_name_edit.setText("Foreground")
        owner.local_email_edit.setText("foreground@example.invalid")
        trigger=owner.local_save_button.click
        signal=pane.controller.identity_update_succeeded
    else:
        pane._open_remote_settings_dialog()
        owner=pane._remote_settings_dialog
        signal=pane.controller.remote_configuration_succeeded
        if operation=="remote-add":
            trigger=lambda:owner.add_requested.emit("origin",str(bare))
        elif operation=="remote-edit":
            trigger=lambda:owner.edit_requested.emit("origin","renamed",str(bare))
        else:
            trigger=lambda:owner.remove_requested.emit("origin")
    finish_one(win,pane,qt_app,monkeypatch,trigger,signal,owner=owner)
    if operation=="identity-local":
        assert git(repo,"config","--local","user.name").strip()=="Foreground"
    elif operation=="set-upstream":
        assert git(repo,"rev-parse","--abbrev-ref","@{u}").strip()=="origin/main"
    elif operation=="unset-upstream":
        assert not git(repo,"for-each-ref","--format=%(upstream)","refs/heads/main").strip()
    elif operation=="track":
        assert git(repo,"rev-parse","--abbrev-ref","@{u}").strip()=="origin/topic"
    elif operation=="remote-add":
        assert git(repo,"remote").strip()=="origin"
    elif operation=="remote-edit":
        assert git(repo,"remote").strip()=="renamed"
    else:
        assert not git(repo,"remote").strip()
    assert not errors


@pytest.mark.parametrize("operation", ["merge","revert","cherry-pick"])
def test_history_write_action_and_async_preflight(window,qt_app,monkeypatch,make_repo,git,operation):
    win, errors=window
    repo=make_repo("history",commits=2)
    config_identity(git,repo)
    if operation in ("merge","cherry-pick"):
        git(repo,"branch","topic")
        git(repo,"checkout","topic")
        (repo/"side.txt").write_text("side",encoding="utf8")
        git(repo,"add","--","side.txt")
        git(repo,"commit","-qm","side")
        target=git(repo,"rev-parse","HEAD").strip()
        git(repo,"checkout","main")
    else:
        target=git(repo,"rev-parse","HEAD").strip()
    original=git(repo,"rev-parse","HEAD").strip()
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    page=pane.workspace_page
    monkeypatch.setattr(pane,"_confirm_operation",lambda *_:True)
    if operation=="merge":
        trigger=lambda:page.branch_merge_requested.emit("refs/heads/topic")
    else:
        commit=next(c for c in pane.controller.workspace.commits if c.hash==target)
        def trigger():
            if operation == "cherry-pick":
                checked=[]
                pane.controller.check_cherry_pick_availability(target,checked.append)
                wait_until(qt_app,lambda:bool(checked),timeout=30)
                assert checked==[None], "a local reader must not disable Cherry-pick availability"
            getattr(page.graph_view,operation.replace("-","_")+"_requested").emit(commit)
    finish_one(win,pane,qt_app,monkeypatch,trigger,pane.controller.operation_action_succeeded)
    assert git(repo,"rev-parse","HEAD").strip()!=original
    assert (repo/"side.txt").exists() if operation in ("merge","cherry-pick") else not (repo/"file1.txt").exists()
    assert not errors


@pytest.mark.parametrize("operation", ["reset","rebase","lease","reflog","conflict-abort"])
def test_modeless_confirmed_operation_routes(window,qt_app,monkeypatch,make_repo,git,tmp_path,stopped_rebase,operation):
    from PySide6.QtWidgets import QInputDialog
    from git_visualizer.domain.models.reset import ResetMode
    from .test_rebase import setup
    from .test_remote_refresh_contention import prepare
    win,errors=window
    if operation=="rebase":
        repo, original, base=setup(make_repo,git,conflict=False)
    elif operation=="lease":
        repo,bare,old,original=prepare(make_repo,git,tmp_path)
    elif operation=="conflict-abort":
        repo,_,_,original,_=stopped_rebase()
    else:
        repo=make_repo("review",commits=2)
        original=git(repo,"rev-parse","HEAD").strip()
        target=git(repo,"rev-parse","HEAD^").strip()
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    if operation=="reset":
        pane._open_reset(target)
        dialog=pane._reset_dialog
        # The soft Reset is sufficient to exercise the exact immutable preview.
        dialog.mode.setCurrentIndex(dialog.mode.findData(ResetMode.SOFT))
        wait_until(qt_app,lambda:dialog.preview is not None and dialog.apply.isEnabled() and not pane.controller.active_task_names(),timeout=45)
        monkeypatch.setattr(dialog,"confirm",lambda *_:True)
        trigger=dialog.apply.click
        signal=pane.controller.reset_finished
    elif operation=="rebase":
        pane._open_branch_rebase("refs/heads/main")
        dialog=pane._branch_review_dialog
        wait_until(qt_app,lambda:dialog.preview is not None and dialog.apply.isEnabled() and not pane.controller.active_task_names(),timeout=45)
        trigger=dialog.apply.click
        signal=pane.controller.branch_review_finished
    elif operation=="lease":
        pane._open_branch_review("refs/heads/main","lease_push")
        dialog=pane._branch_review_dialog
        wait_until(qt_app,lambda:dialog.preview is not None and not pane.controller.active_task_names(),timeout=45)
        dialog.word.setText(dialog.preview.branch)
        trigger=dialog.apply.click
        signal=pane.controller.lease_finished
    elif operation=="reflog":
        pane._open_reflog()
        dialog=pane._reflog_dialog
        wait_until(qt_app,lambda:dialog.table.topLevelItemCount()>1 and not pane.controller.active_task_names(),timeout=45)
        dialog.table.setCurrentItem(dialog.table.topLevelItem(1))
        expected=dialog._oid()
        monkeypatch.setattr(QInputDialog,"getText",lambda *_:("restored",True))
        monkeypatch.setattr(dialog,"_confirm",lambda *_:True)
        trigger=dialog.recover.click
        signal=pane.controller.recovery_finished
    else:
        pane._open_operation_dialog()
        dialog=pane.operation_dialog
        wait_until(qt_app,lambda:dialog.abort_operation_button.isEnabled() and not pane.controller.active_task_names(),timeout=45)
        monkeypatch.setattr(pane,"_confirm_operation",lambda *_:True)
        trigger=dialog.abort_operation_button.click
        signal=pane.controller.operation_action_succeeded
    finish_one(win,pane,qt_app,monkeypatch,trigger,signal,owner=dialog)
    if operation=="reset":
        assert git(repo,"rev-parse","HEAD").strip()==target
    elif operation=="rebase":
        assert git(repo,"rev-parse","HEAD").strip()!=original
    elif operation=="lease":
        assert git(bare,"rev-parse","refs/heads/main").strip()==original
    elif operation=="reflog":
        assert git(repo,"rev-parse","refs/heads/restored").strip()==expected
    else:
        assert git(repo,"rev-parse","HEAD").strip()==original
    assert not errors

@pytest.mark.parametrize("change", ["tag-oid","selection","dismiss","switch","timeout","close"])
def test_delete_tag_never_retargets_or_runs_after_cancel(window,qt_app,monkeypatch,make_repo,git,change):
    from git_visualizer.application.errors import ManualActionCancelled
    win,errors=window
    repo=make_repo("tag-stale",commits=2)
    tip=git(repo,"rev-parse","HEAD").strip()
    old=git(repo,"rev-parse","HEAD^").strip()
    git(repo,"tag","selected",tip)
    git(repo,"tag","other",old)
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    if change=="switch":
        ui_open(win,qt_app,monkeypatch,make_repo("B"),2)
        win.tab_bar.setCurrentIndex(0)
    panel=pane.workspace_page.branches_panel
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,pane)
    confirmed,succeeded,failed=[],[],[]
    monkeypatch.setattr(pane,"_confirm_delete_tag",lambda tag:confirmed.append(tag.object_hash) or True)
    pane.controller.tag_operation_succeeded.connect(lambda *args:succeeded.append(args))
    pane.controller.tag_operation_failed.connect(lambda _operation,_name,failure:failed.append(failure))
    try:
        assert panel.select_tag("selected")
        panel.delete_tag_action.trigger()
        assert pane.controller.foreground_action_waiting and not confirmed
        if change=="tag-oid":
            # The local sample was already taken, so this must be noticed by
            # the fresh proof under the real write reservation.
            git(repo,"tag","-f","selected",old)
        elif change=="selection":
            assert panel.select_tag("other")
        elif change=="dismiss":
            notice=pane.findChild(ActionFeedback,"action_feedback")
            notice.findChild(QToolButton,"dismiss_action_feedback").click()
        elif change=="switch":
            win.tab_bar.setCurrentIndex(1)
            win.tab_bar.setCurrentIndex(0)
        elif change=="close":
            win.request_close_pane(pane)
        else:
            pane._manual_gate.timer.start(1)
            wait_until(qt_app,lambda:not pane.controller.foreground_action_waiting,timeout=10)
        release.set()
        wait_until(qt_app,lambda:not win.runner.active_tasks() and not pane.controller.foreground_action_waiting,timeout=50)
        assert not succeeded
        assert git(repo,"rev-parse","refs/tags/other").strip()==old
        assert git(repo,"rev-parse","refs/tags/selected").strip()==(old if change=="tag-oid" else tip)
        if change=="tag-oid":
            assert len(confirmed)==1 and confirmed[0]==tip
            assert len(failed)==1 and isinstance(failed[0].exception,ManualActionCancelled)
        else:
            assert not confirmed and not failed
    finally:
        release.set()
        coord.set_enabled(False)


def test_same_size_mtime_worktree_edit_cancels_deferred_stage(window,qt_app,monkeypatch,make_repo,git):
    from git_visualizer.application.errors import ManualActionCancelled
    win,errors=window
    repo=make_repo("worktree-stale")
    file=repo/"file0.txt"
    file.write_bytes(b"one\n")
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,pane)
    panel=pane.workspace_page.changes_panel
    failed=[]
    pane.controller.changes_operation_failed.connect(failed.append)
    try:
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        panel.stage_button.click()
        assert pane.controller.foreground_action_waiting
        info=file.stat()
        file.write_bytes(b"two\n")
        os.utime(file,ns=(info.st_atime_ns,info.st_mtime_ns))
        release.set()
        wait_until(qt_app,lambda:bool(failed),timeout=50)
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=50)
        assert isinstance(failed[0].exception,ManualActionCancelled)
        assert not git(repo,"diff","--cached","--name-only").strip()
        assert file.read_bytes()==b"two\n"
    finally:
        release.set()
        coord.set_enabled(False)


def test_global_identity_waits_for_other_tabs_local_read(window,qt_app,monkeypatch,make_repo,git,isolated_global_home):
    win,errors=window
    a,b=make_repo("A"),make_repo("B")
    ui_open(win,qt_app,monkeypatch,a,1)
    first=win.active_pane
    ui_open(win,qt_app,monkeypatch,b,2)
    second=win.active_pane
    win.tab_bar.setCurrentIndex(0)
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,first)
    done=[]
    second.controller.identity_update_succeeded.connect(done.append)
    try:
        win.tab_bar.setCurrentIndex(1)
        second._open_identity_dialog()
        dialog=second._identity_dialog
        wait_until(qt_app,lambda:dialog.identity is not None,timeout=30)
        dialog.global_name_edit.setText("Fixture Global")
        dialog.global_email_edit.setText("fixture-global@example.invalid")
        monkeypatch.setattr(dialog,"_confirm_global_save",lambda:True)
        dialog.global_save_button.click()
        assert second.controller.foreground_action_waiting
        release.set()
        wait_until(qt_app,lambda:bool(done),timeout=50)
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=50)
        assert git(b,"config","--global","user.name").strip()=="Fixture Global"
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


@pytest.mark.parametrize("operation",["branch","tag"])
def test_remote_delete_confirmation_occurs_after_local_read(window,qt_app,monkeypatch,make_repo,git,tmp_path,operation):
    win,errors=window
    repo=make_repo("delete-remote")
    bare=tmp_path/"bare.git"
    git(tmp_path,"init","--bare","-q",str(bare))
    git(repo,"remote","add","origin",str(bare))
    git(repo,"push","-u","origin","main")
    git(repo,"branch","remove-me")
    git(repo,"push","origin","remove-me")
    git(repo,"tag","remove-tag")
    git(repo,"push","origin","remove-tag")
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    page=pane.workspace_page
    confirmations=[]
    monkeypatch.setattr(pane,"_confirm_delete_remote_branch",lambda *_:confirmations.append(True) or True)
    monkeypatch.setattr(pane,"_confirm_delete_remote_tag",lambda *_:confirmations.append(True) or True)
    if operation=="tag":
        trigger=lambda:page.tag_delete_remote_requested.emit("remove-tag")
        assert page.branches_panel.select_tag("remove-tag")
    else:
        trigger=lambda:page.branch_delete_remote_requested.emit("origin","remove-me")
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,pane)
    done=[]
    pane.controller.remote_operation_succeeded.connect(done.append)
    try:
        trigger()
        assert pane.controller.foreground_action_waiting and not confirmations
        release.set()
        wait_until(qt_app,lambda:bool(done),timeout=50)
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=50)
        assert len(confirmations)==len(done)==1
        ref="refs/tags/remove-tag" if operation=="tag" else "refs/heads/remove-me"
        assert not git(bare,"for-each-ref","--format=%(refname)",ref).strip()
        assert git(repo,"for-each-ref","--format=%(refname)",ref).strip()==ref
        assert not errors
    finally:
        release.set()
        coord.set_enabled(False)


def test_real_local_writer_still_refuses_other_linked_worktree(window,qt_app,monkeypatch,make_repo,git,tmp_path):
    from threading import Event
    win,errors=window
    repo=make_repo("main")
    git(repo,"tag","keep-me")
    linked=tmp_path/"linked"
    git(repo,"worktree","add","-b","side",str(linked))
    (repo/"file0.txt").write_text("dirty",encoding="utf-8")
    ui_open(win,qt_app,monkeypatch,repo,1)
    first=win.active_pane
    ui_open(win,qt_app,monkeypatch,linked,2)
    second=win.active_pane
    win.tab_bar.setCurrentIndex(0)
    service=first.controller._changes_service
    original=service.stage_all
    entered,release=Event(),Event()
    def blocked(*args):
        entered.set()
        assert release.wait(60)
        return original(*args)
    monkeypatch.setattr(service,"stage_all",blocked)
    confirmations=[]
    monkeypatch.setattr(second,"_confirm_delete_tag",lambda *_:confirmations.append(True) or True)
    try:
        first.workspace_page.changes_panel.stage_all_button.click()
        wait_until(qt_app,entered.is_set,timeout=30)
        win.tab_bar.setCurrentIndex(1)
        panel=second.workspace_page.branches_panel
        assert panel.select_tag("keep-me")
        panel.delete_tag_action.trigger()
        assert not second.controller.foreground_action_waiting
        notice=second.findChild(ActionFeedback,"action_feedback")
        assert notice.isVisible() and "Другая операция Git" in notice.body.text()
        assert not confirmations
        release.set()
        wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=50)
        assert git(repo,"tag","--list","keep-me").strip()=="keep-me"
        assert not errors
    finally:
        release.set()

def test_partial_stage_keeps_exact_hunk_and_worktree(window,qt_app,monkeypatch,make_repo,git):
    from .test_gui_partial_stage_flow import write_two_hunks_base,modify_two_hunks,open_diff
    win,errors=window
    repo=make_repo("partial")
    config_identity(git,repo)
    write_two_hunks_base(repo)
    git(repo,"add","--","file0.txt")
    git(repo,"commit","-qm","two hunks base")
    expected=modify_two_hunks(repo)
    ui_open(win,qt_app,monkeypatch,repo,1)
    pane=win.active_pane
    open_diff(qt_app,pane,staged=False,expected_hunks=2)
    pane.hunk_panel.combo.setCurrentIndex(0)
    wait_until(qt_app,lambda:not pane.controller.active_task_names(),timeout=40)
    finish_one(win,pane,qt_app,monkeypatch,pane.hunk_panel.action_button.click,pane.controller.partial_stage_succeeded)
    staged=git(repo,"diff","--cached","--","file0.txt")
    assert "+line 2 changed" in staged and "+line 17 changed" not in staged
    assert (repo/"file0.txt").read_bytes()==expected
    assert not errors
