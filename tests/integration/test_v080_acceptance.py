"""Focused production acceptance routes from §§113, 120 (disposable repos only)."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.bisect import BisectPhase
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.dialogs.replay_group_message_dialog import GroupMessageDialog
from .test_bisect import linear, port
from .test_gui_main_flow import wait_until
from .test_interactive_rebase import commit, configure, private_storage
from .test_remote_refresh_contention import hold_local_refresh
from .test_repository_tabs import window, ui_open
from .test_squash_fixup import history, raw


def test_reorder_and_squash_one_confirmed_plan_with_untouched_remote(window,qt_app,monkeypatch,make_repo,git,tmp_path):
    win, errors=window
    root=make_repo("accept-reorder")
    configure(git,root)
    base=git(root,"rev-parse","HEAD").strip()
    for name in ("A","B","C","D"):
        commit(git,root,name+".txt",(name+"\n").encode(),name)
    head=git(root,"rev-parse","HEAD").strip()
    tree=git(root,"rev-parse","HEAD^{tree}").strip()
    bare=tmp_path/"local-accept-origin.git"
    bare.mkdir()
    git(bare,"init","--bare","-q")
    git(root,"remote","add","origin",str(bare))
    git(root,"push","-q","origin","main")
    tracked=git(root,"rev-parse","refs/remotes/origin/main").strip()
    assert tracked==head
    before_config=(root/".git"/"config").read_bytes()
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    ctrl=pane.controller
    text="Группа C+D\n# literal ☃  \n\n"

    def review():
        menu=pane.workspace_page.graph_view.build_commit_menu(base)
        action=next(a for a in menu.actions() if a.objectName()=="graph_interactive_rebase")
        assert action.isEnabled()
        action.trigger()
        dialog=pane._branch_review_dialog
        wait_until(qt_app,lambda:dialog.preview is not None and not ctrl.active_task_names(),timeout=60)
        assert dialog.preview.published
        dialog.table.selectRow(1)
        dialog.up.click()
        dialog.table.selectRow(3)
        dialog.squash.click()
        assert not dialog.apply.isEnabled()
        failures=[]
        def approve():
            modal=qt_app.activeModalWidget()
            try:
                assert isinstance(modal,GroupMessageDialog)
                proposal=modal.editor.toPlainText()
                assert "C" in proposal and "D" in proposal
                modal.editor.setPlainText(text)
                modal.confirm.click()
            except BaseException as exc:
                failures.append(exc)
                if modal:modal.reject()
        QTimer.singleShot(20,approve)
        dialog.edit_message.click()
        assert not failures and dialog.apply.isEnabled()
        return dialog

    cancelled=review()
    cancelled.cancel.click()
    assert git(root,"rev-parse","HEAD").strip()==head
    assert git(bare,"rev-parse","refs/heads/main").strip()==head
    dialog=review()
    confirmations=[]
    monkeypatch.setattr(QMessageBox,"question",lambda *a:confirmations.append("history") or QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox,"warning",lambda *a:confirmations.append("published") or QMessageBox.StandardButton.Yes)
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,pane)
    try:
        dialog.apply.click()
        dialog.apply.click()
        assert ctrl.foreground_action_waiting and not confirmations
        release.set()
        wait_until(qt_app,lambda:dialog.writing,timeout=60)
        wait_until(qt_app,lambda:not dialog.writing and not ctrl.active_task_names(),timeout=150)
    finally:
        release.set()
        coord.set_enabled(False)
    assert confirmations==["history","published"]
    assert "История переписана" in dialog.status.text() and not errors
    actual=history(git,root,base)
    assert len(actual)==3
    assert [raw(GitRunner(),root,oid)[1] for oid in actual]==[b"B\n",b"A\n",text.encode()]
    assert git(root,"symbolic-ref","HEAD").strip()=="refs/heads/main"
    assert git(root,"rev-parse","HEAD^{tree}").strip()==tree
    assert git(root,"rev-parse","HEAD").strip()!=head
    assert git(root,"rev-parse","refs/remotes/origin/main").strip()==head
    assert git(bare,"rev-parse","refs/heads/main").strip()==head
    assert (root/".git"/"config").read_bytes()==before_config
    assert git(root,"status","--porcelain")==""
    dialog.close()


def test_manual_bisect_ambiguous_gui_and_explicit_return(window,qt_app,monkeypatch,make_repo,git):
    win,errors=window
    root,ids=linear(make_repo,git,4,"accept-ambiguous")
    repo=port(root)
    repo.start_bisect(repo.preview_bisect(ids[0],ids[-1]))
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    ctrl=pane.controller
    pane.workspace_page.changes_panel.operation_button.click()
    d=pane.operation_dialog
    wait_until(qt_app,d.bisect_skip_button.isEnabled,timeout=90)
    confirmations=[]
    monkeypatch.setattr(pane,"_confirm_operation",lambda q:confirmations.append(q) or True)
    for count in (1,2):
        d.bisect_skip_button.click()
        wait_until(qt_app,lambda: not ctrl.confirmed_write_busy and ctrl.operation_state is not None
                   and ctrl.operation_state.bisect.skip_count==count,timeout=120)
        if count==1:
            assert ctrl.operation_state.bisect.phase is BisectPhase.CANDIDATE
            wait_until(qt_app,d.bisect_skip_button.isEnabled)
    found=ctrl.operation_state.bisect
    assert found.phase is BisectPhase.AMBIGUOUS and found.found is None
    assert set(found.possibilities)==set(ids[1:])
    assert "Однозначный результат невозможен" in d.operation_details_label.text()
    assert all(oid in d.bisect_evidence.toPlainText() for oid in ids[1:])
    assert not d.bisect_good_button.isEnabled() and not d.bisect_bad_button.isEnabled() and not d.bisect_skip_button.isEnabled()
    assert d.bisect_finish_button.isEnabled()
    d.bisect_finish_button.click()
    wait_until(qt_app,lambda:not ctrl.confirmed_write_busy and ctrl.operation_state is None,timeout=120)
    assert len(confirmations)==3 and not errors
    assert git(root,"symbolic-ref","HEAD").strip()=="refs/heads/main"
    assert git(root,"rev-parse","HEAD").strip()==ids[-1] and git(root,"status","--porcelain")==""
