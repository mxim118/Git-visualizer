"""Production graph/plan dialog with explicit group text and real native replay."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from git_visualizer.main import build_main_window
from git_visualizer.presentation.dialogs.replay_group_message_dialog import GroupMessageDialog
from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until
from .test_interactive_rebase import commit, configure, private_storage
from .test_squash_fixup import raw, history
from git_visualizer.infrastructure.git.git_runner import GitRunner


def test_group_message_visible_reconfirmed_and_cancel_safe(window, qt_app, monkeypatch, make_repo, git):
    win, errors = window
    root = make_repo("squash-gui")
    configure(git, root)
    base = git(root,"rev-parse","HEAD").strip()
    for i in range(3):
        commit(git,root,f"part{i}",str(i).encode(),f"Part {i}")
    head = git(root,"rev-parse","HEAD").strip()
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    ctrl=pane.controller
    text="\n# GUI exact ☃  \n\n"

    def open_dialog():
        menu=pane.workspace_page.graph_view.build_commit_menu(base)
        next(a for a in menu.actions() if a.objectName()=="graph_interactive_rebase").trigger()
        d=pane._branch_review_dialog
        wait_until(qt_app,lambda:d.preview is not None and not ctrl.active_task_names(),timeout=60)
        return d

    def approve(d):
        errors_inside=[]
        def fill():
            modal=qt_app.activeModalWidget()
            try:
                assert isinstance(modal,GroupMessageDialog)
                proposal = modal.editor.toPlainText()
                assert "Part 0" in proposal and "Part 1" in proposal and "Part 2" not in proposal
                modal.editor.setPlainText(text)
                assert modal.editor.toPlainText()==text and modal.confirm.isEnabled()
                modal.confirm.click()
            except BaseException as exc:
                errors_inside.append(exc)
                if modal:modal.reject()
        QTimer.singleShot(20,fill)
        d.edit_message.click()
        assert not errors_inside

    d=open_dialog()
    d.table.selectRow(0)
    d.squash.click()
    assert not d.apply.isEnabled() and "Первая" in d.status.text()
    d.toggle.click()
    d.table.selectRow(1)
    d.squash.click()
    d.table.selectRow(2)
    d.fixup.click()
    assert not d.apply.isEnabled()
    approve(d)
    assert d.apply.isEnabled() and d.plan().messages[0].text==text
    d.toggle.click()  # changes selected fixup to pick; stale confirmation must disappear
    d.fixup.click()
    assert not d.apply.isEnabled()
    approve(d)
    assert d.apply.isEnabled()
    d.cancel.click()
    assert git(root,"rev-parse","HEAD").strip()==head

    d=open_dialog()
    d.table.selectRow(1)
    d.squash.click()
    d.table.selectRow(2)
    d.fixup.click()
    approve(d)
    questions=[]
    monkeypatch.setattr(QMessageBox,"question",lambda *a: questions.append(a[2]) or QMessageBox.StandardButton.Yes)
    d.apply.click()
    wait_until(qt_app,lambda:not d.writing and not ctrl.active_task_names(),timeout=120)
    assert questions and "Fixup" in questions[-1]
    assert "История переписана" in d.status.text()
    assert len(history(git,root,base))==1
    assert raw(GitRunner(),root,"HEAD")[1]==text.encode()
    assert all((root/f"part{i}").exists() for i in range(3))
    assert not errors
    d.close()
