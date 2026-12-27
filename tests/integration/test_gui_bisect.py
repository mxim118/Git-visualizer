"""Production graph, operation window and foreground admission for manual Bisect."""
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.bisect import BisectPhase
from .test_bisect import linear, port
from .test_interactive_rebase import private_storage
from .test_repository_tabs import window, ui_open
from .test_remote_refresh_contention import hold_local_refresh
from .test_gui_main_flow import wait_until


def test_graph_review_cancel_foreground_mark_and_return(window,qt_app,monkeypatch,make_repo,git):
    win, errors=window
    root,ids=linear(make_repo,git,3,"bisect-gui")
    other=make_repo("other-tab")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    ctrl=pane.controller
    graph=pane.workspace_page.graph_view
    graph.compare_base_requested.emit(ids[0])
    before_a=pane._compare_base_hash

    def review():
        menu=graph.build_commit_menu(ids[-1])
        action=next(a for a in menu.actions() if a.objectName()=="graph_bisect")
        assert action.isEnabled()
        action.trigger()
        dialog=pane._branch_review_dialog
        assert dialog.bad.currentData()==ids[-1] and dialog.good.currentData() is None
        assert not dialog.apply.isEnabled()
        dialog.good.setCurrentIndex(dialog.good.findData(ids[0]))
        dialog.retry.click()
        wait_until(qt_app,lambda:dialog.preview is not None and not ctrl.active_task_names(),timeout=60)
        assert dialog.preview.good==ids[0] and dialog.preview.bad==ids[-1]
        assert pane._compare_base_hash==before_a
        return dialog

    dialog=review()
    dialog.cancel.click()
    assert pane._branch_review_dialog is None and git(root,"rev-parse","HEAD").strip()==ids[-1]
    dialog=review()
    choices=[]
    reconciliations=[]
    original_load = ctrl._load_changes_with_revert_availability
    def load(*args):
        reconciliations.append(True)
        return original_load(*args)
    monkeypatch.setattr(ctrl,"_load_changes_with_revert_availability",load)
    monkeypatch.setattr(QMessageBox,"question",lambda *a: choices.append(a) or QMessageBox.StandardButton.Yes)
    release,coord=hold_local_refresh(win,qt_app,monkeypatch,pane)
    try:
        dialog.apply.click()
        dialog.apply.click()
        assert ctrl.foreground_action_waiting and not choices
        release.set()
        wait_until(qt_app,lambda:pane.operation_dialog.isVisible() and not ctrl.confirmed_write_busy
                   and ctrl.operation_state is not None and ctrl.operation_state.bisect is not None,timeout=120)
        assert len(choices)==1
    finally:
        release.set()
        coord.set_enabled(False)
    d=pane.operation_dialog
    candidate=ctrl.operation_state.bisect
    assert candidate.phase is BisectPhase.CANDIDATE and candidate.candidate==ids[1]
    assert ids[1] in d.bisect_evidence.toPlainText()
    assert pane.workspace_page.changes_panel.writes_blocked
    wait_until(qt_app,lambda:d.bisect_good_button.isEnabled() and not ctrl.active_task_names(),timeout=90)
    # The reviewed write already returns a complete fresh snapshot. Opening
    # its operation dialog must not repeat the expensive status/phase proof.
    assert len(reconciliations)==1
    assert not d.continue_operation_button.isVisible() and not d.mark_resolved_button.isVisible()
    # Other tabs remain independently readable, and returning recovers the
    # actual checked-out candidate rather than a previously selected graph node.
    ui_open(win,qt_app,monkeypatch,other,2)
    assert win.active_pane is not pane and not d.isVisible()
    win.tab_bar.setCurrentIndex(0)
    prior_reads=len(reconciliations)
    pane.workspace_page.changes_panel.operation_button.click()
    wait_until(qt_app,lambda:d.bisect_good_button.isEnabled() and not ctrl.active_task_names(),timeout=90)
    # An explicit reopen is a new boundary and *must* read again.
    assert len(reconciliations)>prior_reads
    assert ctrl.operation_state.bisect.candidate==ids[1]
    confirms=[]
    monkeypatch.setattr(pane,"_confirm_operation",lambda q: confirms.append(q) or True)
    d.bisect_good_button.click()
    d.bisect_good_button.click()
    wait_until(qt_app,lambda:not ctrl.confirmed_write_busy and ctrl.operation_state is not None
               and ctrl.operation_state.bisect.phase is BisectPhase.FOUND,timeout=120)
    assert len(confirms)==1 and ctrl.operation_state.bisect.found==ids[-1]
    assert ids[-1] in d.bisect_evidence.toPlainText() and ids[1] in d.bisect_evidence.toPlainText()
    assert not d.bisect_good_button.isEnabled() and d.bisect_finish_button.isEnabled()
    assert git(root,"rev-parse","HEAD").strip()==ids[1]
    d.bisect_finish_button.click()
    wait_until(qt_app,lambda:ctrl.operation_state is None and not ctrl.confirmed_write_busy,timeout=120)
    assert git(root,"rev-parse","HEAD").strip()==ids[-1]
    assert len(confirms)==2 and not errors


def test_reopen_owned_bisect_dirty_blocks_mark_and_finish(window,qt_app,monkeypatch,make_repo,git):
    win,errors=window
    root,ids=linear(make_repo,git,4,"bisect-reopen")
    r=port(root)
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    f=root/"file0.txt"
    original=f.read_bytes()
    f.write_bytes(b"manual test changes\n")
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    ctrl=pane.controller
    pane.workspace_page.changes_panel.operation_button.click()
    d=pane.operation_dialog
    wait_until(qt_app,lambda:ctrl.operation_state is not None and ctrl.operation_state.bisect is not None
               and ctrl.operation_state.bisect.reason=="dirty",timeout=90)
    assert not d.bisect_good_button.isEnabled() and not d.bisect_finish_button.isEnabled()
    assert "изменены" in d.operation_details_label.text() and f.read_bytes()==b"manual test changes\n"
    f.write_bytes(original)
    d.refresh_button.click()
    wait_until(qt_app,d.bisect_finish_button.isEnabled,timeout=90)
    monkeypatch.setattr(pane,"_confirm_operation",lambda *_:True)
    d.bisect_finish_button.click()
    wait_until(qt_app,lambda:ctrl.operation_state is None and not ctrl.confirmed_write_busy,timeout=120)
    assert git(root,"rev-parse","HEAD").strip()==ids[-1] and not errors
