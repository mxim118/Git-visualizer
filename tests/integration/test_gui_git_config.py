"""Production Qt config dialog on the existing tabbed shell."""
from threading import Event
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.git_config import ConfigKey, ConfigKind, LogDate
from .test_git_config import configure_global
from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until

D, L = ConfigKey.DIFF_CONTEXT, ConfigKey.LOG_DATE


def show_config(win, qt_app, pane):
    win.actions["git_config"].trigger()
    d = pane._git_config_dialog
    assert d is not None
    wait_until(qt_app, lambda: d.snapshot is not None and not d._busy
               and not pane.controller.active_task_names(), timeout=45)
    return d


def choose(d, value):
    pos=next(i for i in range(d.value.count()) if d.value.itemData(i)==value)
    d.value.setCurrentIndex(pos)


def test_gui_closed_choices_set_unset_and_existing_identity(window, qt_app, monkeypatch, make_repo, git):
    win, errors=window
    assert not win.actions["git_config"].isEnabled()
    root=make_repo("config GUI")
    configure_global(git,root,monkeypatch)
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    d=show_config(win,qt_app,pane)
    assert d.table.rowCount()==2 and d.table.item(0,0).text()=="diff.context"
    assert d.table.item(0,1).text()=="Не задано" and d.table.item(0,2).text()=="6"
    assert not d.value.isEditable() and d.value.count()==100
    choose(d,8)
    assert d.save_button.text()=="Добавить" and d.save_button.isEnabled() and not d.unset_button.isEnabled()
    before=(root/".git/config").read_bytes()
    monkeypatch.setattr(QMessageBox,"question",lambda *a:QMessageBox.StandardButton.No)
    d.save_button.click()
    assert not d._busy and (root/".git/config").read_bytes()==before
    monkeypatch.setattr(QMessageBox,"question",lambda *a:QMessageBox.StandardButton.Yes)
    d.save_button.click()
    wait_until(qt_app,lambda:not d._busy and d.snapshot is not None and
        d.snapshot.row(D).local.value==8 and not pane.controller.active_task_names(),timeout=45)
    assert d.snapshot.row(D).effective.value==8 and d.table.item(0,1).text()=="8"
    assert d.unset_button.isEnabled()
    d.unset_button.click()
    wait_until(qt_app,lambda:not d._busy and d.snapshot is not None and
        d.snapshot.row(D).local.kind is ConfigKind.ABSENT and not pane.controller.active_task_names(),timeout=45)
    assert d.table.item(0,2).text()=="6"
    d.table.selectRow(1)
    assert d.value.count()==4 and not d.value.isEditable()
    choose(d,LogDate.ISO_STRICT)
    d.save_button.click()
    wait_until(qt_app,lambda:not d._busy and d.snapshot is not None and
        d.snapshot.row(L).local.value is LogDate.ISO_STRICT and not pane.controller.active_task_names(),timeout=45)
    assert git(root,"config","--local","--get","log.date").strip()=="iso-strict"
    d.identity_button.click()
    wait_until(qt_app,lambda:pane._identity_dialog is not None and not pane.controller.active_task_names(),timeout=45)
    assert pane._identity_dialog.windowTitle()=="Git Identity" and pane._git_config_dialog is None
    pane._identity_dialog.close()
    assert not errors


def test_gui_unknown_duplicate_values_never_shown_or_editable(window,qt_app,monkeypatch,make_repo,git):
    win,errors=window
    root=make_repo("private GUI")
    git(root,"config","--local","--add","diff.context","8")
    git(root,"config","--local","--add","diff.context","9")
    git(root,"config","--local","log.date","SYNTHETIC-PRIVATE-DATE")
    # Native Git log rejects this actual invalid config. The tab's physical
    # context remains open; Git Config must still be readable independently,
    # without altering the pre-existing history error or exposing the value.
    ui_open(win,qt_app,monkeypatch,root,1,wait_loaded=False)
    pane=win.active_pane
    wait_until(qt_app,lambda:pane.controller.location is not None and
        not pane.controller.active_task_names() and bool(errors),timeout=45)
    assert pane.stack.currentWidget() is pane.workspace_page
    assert pane.workspace_page.workspace_data is None
    assert pane.workspace_page.graph_view._history_unavailable
    assert not pane.initial_workspace_waiting and not pane.start_screen._busy_label.loading
    prior_errors=len(errors)
    d=show_config(win,qt_app,pane)
    assert "Несколько" in d.table.item(0,1).text()
    assert not d.save_button.isEnabled() and not d.unset_button.isEnabled()
    d.table.selectRow(1)
    assert d.table.item(1,1).text()=="Вне поддерживаемого набора"
    assert "SYNTHETIC-PRIVATE-DATE" not in repr(d.snapshot)
    assert "SYNTHETIC-PRIVATE-DATE" not in " ".join(
        d.table.item(i,j).text() for i in range(2) for j in range(4))
    assert not d.save_button.isEnabled() and not d.unset_button.isEnabled()
    assert len(errors)==prior_errors
    d.close()


def test_gui_shared_common_reservation_tab_cancel_and_override(window,qt_app,monkeypatch,make_repo,git,tmp_path):
    win,errors=window
    root=make_repo("config parent")
    configure_global(git,root,monkeypatch)
    git(root,"config","--local","diff.context","8")
    git(root,"branch","topic")
    linked=tmp_path/"config child"
    git(root,"worktree","add","--",str(linked),"topic")
    git(root,"config","--local","extensions.worktreeConfig","true")
    git(linked,"config","--worktree","diff.context","12")
    ui_open(win,qt_app,monkeypatch,root,1)
    parent=win.active_pane
    ui_open(win,qt_app,monkeypatch,linked,2)
    child=win.active_pane
    win.tab_bar.setCurrentIndex(0)
    d=show_config(win,qt_app,parent)
    choose(d,9)
    before=(root/".git/config").read_bytes()
    monkeypatch.setattr(QMessageBox,"question",lambda *a:QMessageBox.StandardButton.Yes)
    entered,release=Event(),Event()
    def blocked():
        entered.set()
        if not release.wait(50):
            raise RuntimeError("Test common reservation timed out")
    task=win.runner.submit(blocked,name="test-linked-writer",resources=(f"git-common:{child.controller.location.common_dir.key}",),
                           owner_id=child.controller.task_scope.owner_id,writing=True)
    assert task is not None
    try:
        wait_until(qt_app,entered.is_set,timeout=8)
        d.save_button.click()
        assert not parent.controller.git_config_busy and not d._writing
        assert (root/".git/config").read_bytes()==before
    finally:
        release.set()
    wait_until(qt_app,lambda:not win.runner.active_tasks(),timeout=35)
    entered,release=Event(),Event()
    svc=parent.controller._repository_service
    original=svc.apply_local_config
    def held(*args,**kwargs):
        entered.set()
        if not release.wait(45):
            raise RuntimeError("Test gate timed out")
        return original(*args,**kwargs)
    monkeypatch.setattr(svc,"apply_local_config",held)
    try:
        d.save_button.click()
        wait_until(qt_app,entered.is_set,timeout=8)
        writer=next(t for t in win.runner.active_tasks() if t.name=="git-config-write")
        assert f"git-common:{child.controller.location.common_dir.key}" in writer.resources
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is child
        release.set()
        wait_until(qt_app,lambda:not parent.controller.git_config_busy and not win.runner.active_tasks(),timeout=50)
        assert (root/".git/config").read_bytes()==before
    finally:
        release.set()
    monkeypatch.setattr(svc,"apply_local_config",original)
    d=show_config(win,qt_app,child)
    assert d.snapshot.row(D).local.value==8 and d.snapshot.row(D).effective.value==12
    choose(d,9)
    d.save_button.click()
    wait_until(qt_app,lambda:not d._busy and d.snapshot is not None and d.snapshot.row(D).local.value==9
              and not win.runner.active_tasks(),timeout=45)
    assert d.snapshot.row(D).effective.value==12 and "отличается" in d.table.item(0,3).text()
    win.tab_bar.setCurrentIndex(0)
    d=show_config(win,qt_app,parent)
    assert d.snapshot.row(D).local.value==9 and d.snapshot.row(D).effective.value==9
    assert not errors
    d.close()
