"""Exercise the visible operation and editor actions, not just stand-alone slots."""
import os
import subprocess
from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.infrastructure.git.conflict_editor import ConflictStorage
from .test_conflict_editor import start
from .test_repository_tabs import window, ui_open
from .test_interactive_rebase import commit, configure, plan, private_storage
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_gui_operation_flow import open_window, wait_until

pytestmark=pytest.mark.skipif(os.name!="nt",reason="Native Windows editor")


@pytest.fixture(autouse=True)
def noninteractive_errors(monkeypatch):
    # The normal application still shows real error dialogs. Do not deadlock
    # an unattended GUI regression on an unexpected modal platform message.
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.No)


def click_editor(app,window):
    panel=window.workspace_page.changes_panel
    panel.operation_button.click()
    operations=window.operation_dialog
    wait_until(app,lambda:operations._status_available and not operations._loading and operations.conflicts_tree.topLevelItemCount()>0,timeout=60)
    operations.conflicts_tree.setCurrentItem(operations.conflicts_tree.topLevelItem(0))
    assert operations.edit_conflict_button.isEnabled()
    operations.edit_conflict_button.click()
    editor=window._conflict_editor
    assert editor is not None and editor.isVisible()
    return editor


@pytest.mark.parametrize("kind", ["merge","rebase"])
def test_open_draft_edit_save_and_separate_mark(qt_app,app_settings,make_repo,git,monkeypatch,kind):
    p,name,_=start(make_repo,git,kind)
    f=p/name
    index=lambda:subprocess.check_output(["git","--literal-pathspecs","ls-files","-u","-z","--",name],cwd=p)
    before=index(); orig=f.read_bytes()
    w=open_window(qt_app,app_settings,p)
    try:
        e=click_editor(qt_app,w)
        wait_until(qt_app,lambda:not e.loading,timeout=60)
        assert e.document is not None, e.status.text()
        assert e.text()=="my unresolved draft\nlast" and all(v.isReadOnly() for v in e.views)
        assert f.read_bytes()==orig and index()==before
        if kind=="rebase": assert "новая база" in e.explanation.text()
        e.sources.setCurrentIndex(1); e.use.click(); assert e.text()==e.document.sources[1].text
        e.undo.click(); assert e.text()==e.document.work.text
        e.result.selectAll(); e.result.insertPlainText("<<<<<<"+ "< sample\nline\u00a0two")
        e.result.setFocus(); QTest.keyClick(e.result,Qt.Key.Key_Return)
        assert e.text().endswith("two\n") and f.read_bytes()==orig and index()==before
        asks=[]; monkeypatch.setattr(e,"_ask",lambda text: asks.append(text) or False)
        e.save.click(); assert asks and "маркеров" in asks[-1] and f.read_bytes()==orig
        QTest.keyClick(e,Qt.Key.Key_Escape)
        assert e.isVisible() and "черновика" in asks[-1]
        e.result.selectAll(); e.result.insertPlainText("answer\nwith\u00a0space")
        e.save.click()
        wait_until(qt_app,lambda:e.stale or (not e.saving and "Файл сохранён" in e.status.text()),timeout=75)
        assert not e.stale, e.status.text()
        assert f.read_bytes()==b"\xef\xbb\xbfanswer\r\nwith\xc2\xa0space" and index()==before
        e.close()
        d=w.operation_dialog
        wait_until(qt_app,lambda:d.mark_resolved_button.isEnabled())
        d.mark_resolved_button.click()
        wait_until(qt_app,lambda:d.continue_operation_button.isEnabled(),timeout=60)
        assert not index() and w.workspace_page.changes_panel.operation_state is not None
    finally:
        if w._conflict_editor:
            monkeypatch.setattr(w._conflict_editor,"_ask",lambda *_:True)
            w._conflict_editor.close()
        w.close()


def test_owned_replay_editor_through_real_tabbed_shell(window,qt_app,make_repo,git,monkeypatch,private_storage):
    win, errors = window
    root = make_repo("owned-editor")
    configure(git,root)
    git(root,"config","core.autocrlf","false")
    base = commit(git,root,"file0.txt",b"uniform base\n","Uniform base")
    commit(git,root,"file0.txt",b"one\n","First")
    head = commit(git,root,"file0.txt",b"two\n","Second")
    repo = GitRepository(GitRunner(),root)
    repo.start_interactive_rebase(plan(repo.preview_interactive_rebase(base),[1,0]))
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    wait_until(qt_app,lambda:pane.controller.operation_state is not None,timeout=60)
    e=click_editor(qt_app,pane)
    wait_until(qt_app,lambda:not e.loading,timeout=60)
    assert e.document is not None,e.status.text()
    assert pane.controller.operation_state.rebase.owned_plan
    e.sources.setCurrentIndex(2); e.use.click(); e.save.click()
    wait_until(qt_app,lambda:e.stale or "Файл сохранён" in e.status.text(),timeout=90)
    assert not e.stale,e.status.text()
    assert (root/"file0.txt").read_bytes()==b"two\n"
    assert git(root,"ls-files","-u")
    e.close()
    d=pane.operation_dialog
    wait_until(qt_app,d.mark_resolved_button.isEnabled,timeout=60)
    d.mark_resolved_button.click()
    wait_until(qt_app,d.continue_operation_button.isEnabled,timeout=90)
    assert not git(root,"ls-files","-u") and git(root,"rev-parse","HEAD").strip()==base
    monkeypatch.setattr(pane,"_confirm_operation",lambda *_:True)
    d.abort_operation_button.click()
    wait_until(qt_app,lambda:pane.controller.operation_state is None and not pane.controller.rebase_write_busy,timeout=90)
    assert git(root,"rev-parse","HEAD").strip()==head and not errors


def test_refusal_retains_draft_and_reload_is_explicit(qt_app,app_settings,make_repo,git,monkeypatch):
    p,name,_=start(make_repo,git); w=open_window(qt_app,app_settings,p)
    try:
        e=click_editor(qt_app,w)
        wait_until(qt_app,lambda:not e.loading,timeout=60)
        assert e.document is not None,e.status.text()
        e.result.selectAll(); e.result.insertPlainText("keep this")
        (p/name).write_bytes(b"external")
        e.save.click()
        wait_until(qt_app,lambda:e.stale,timeout=60)
        assert (p/name).read_bytes()==b"external" and e.text()=="keep this" and not e.save.isEnabled()
        monkeypatch.setattr(e,"_ask",lambda *_:False)
        e.reload.click(); assert e.text()=="keep this" and not e.loading
        monkeypatch.setattr(e,"_ask",lambda *_:True)
        e.reload.click(); wait_until(qt_app,lambda:not e.loading,timeout=60)
        assert e.text()=="external" and not e.dirty()
    finally:
        if w._conflict_editor:
            monkeypatch.setattr(w._conflict_editor,"_ask",lambda *_:True); w._conflict_editor.close()
        w.close()


def test_close_while_worker_held_never_revives_view(qt_app,app_settings,make_repo,git,monkeypatch):
    p,name,_=start(make_repo,git); w=open_window(qt_app,app_settings,p)
    entered,go,done=Event(),Event(),Event()
    original=ConflictStorage.read
    def held(self,path):
        entered.set()
        try:
            assert go.wait(30)
            return original(self,path)
        finally:
            done.set()
    monkeypatch.setattr(ConflictStorage,"read",held)
    try:
        e=click_editor(qt_app,w); wait_until(qt_app,entered.is_set)
        assert e.close() and w._conflict_editor is None
        go.set(); wait_until(qt_app,done.is_set)
        assert w._conflict_editor is None and (p/name).read_bytes().startswith(b"\xef\xbb\xbfmy")
    finally:
        go.set(); w.close()
