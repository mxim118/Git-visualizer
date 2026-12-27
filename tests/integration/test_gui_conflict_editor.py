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
from .test_squash_fixup import make_plan, raw, history
from git_visualizer.infrastructure.git.replay_receipt import Receipt
from git_visualizer.domain.models.operation import REASON_FIXUP_MESSAGE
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


@pytest.mark.parametrize("finish", ["continue", "abort", "blocked-tail"])
def test_grouped_replay_editor_save_stage_then_finish(window, qt_app, make_repo, git, monkeypatch,
                                                     private_storage, finish):
    """The integrated editor must not bypass the owned group, message or write gate."""
    win, errors = window
    root = make_repo("group-editor")
    configure(git, root)
    git(root, "config", "core.autocrlf", "false")
    filename = "file0.txt"
    work = root / filename
    base = commit(git, root, filename, b"uniform base\n", "Uniform base")
    anchor_oid = commit(git, root, filename, b"first\n", "Anchor")
    commit(git, root, filename, b"second\n", "Drop")
    commit(git, root, filename, b"third\n", "Squash")
    original_head = commit(git, root, "extra.txt", b"additional\n", "Fixup")
    original_tree = git(root, "rev-parse", "HEAD^{tree}").strip()
    runner = GitRunner()
    repo = GitRepository(runner, root)
    text = "\n# Точный текст  \nГруппа ☃ без последнего LF"
    actions = ([(0, "pick"), (2, "squash"), (3, "fixup"), (1, "drop")]
               if finish == "blocked-tail" else
               [(0, "pick"), (3, "fixup"), (2, "squash"), (1, "drop")])
    proposed = make_plan(repo.preview_interactive_rebase(base), actions, (text,))
    repo.start_interactive_rebase(proposed)
    receipt = Receipt(repo.get_repository_location())
    assert receipt.read() is not None
    stopped_head = git(root, "rev-parse", "HEAD").strip()
    branch_before = git(root, "rev-parse", "refs/heads/main").strip()
    unmerged = lambda: runner.run_bytes(
        ["--literal-pathspecs", "ls-files", "-u", "-z", "--", filename],
        cwd=root, max_bytes=200000).stdout
    before_stages = unmerged()
    assert before_stages and branch_before == original_head
    ui_open(win, qt_app, monkeypatch, root, 1)
    pane = win.active_pane
    wait_until(qt_app, lambda: pane.controller.operation_state is not None, timeout=60)
    e = click_editor(qt_app, pane)
    wait_until(qt_app, lambda: not e.loading, timeout=60)
    assert e.document is not None, e.status.text()
    state = pane.controller.operation_state
    assert state.rebase.owned_plan and state.rebase.group_size == 3
    assert state.rebase.group_action == "squash" and not state.can_skip
    d = pane.operation_dialog
    assert not d.skip_operation_button.isEnabled() and not d.continue_operation_button.isEnabled()
    # Actual four-pane editor writes only the resolved working file, not the
    # index or the approved group message. A clean native Stage is still needed.
    before_bytes = (root / ".git" / "index").read_bytes()
    e.result.selectAll()
    e.result.insertPlainText("resolved exactly\n")
    e.save.click()
    wait_until(qt_app, lambda: e.stale or "Файл сохранён" in e.status.text(), timeout=90)
    assert not e.stale, e.status.text()
    assert work.read_bytes() == b"resolved exactly\n" and unmerged() == before_stages
    assert (root / ".git" / "index").read_bytes() == before_bytes
    assert git(root, "rev-parse", "HEAD").strip() == stopped_head
    assert git(root, "rev-parse", "refs/heads/main").strip() == branch_before
    assert receipt.read() is not None and not d.continue_operation_button.isEnabled()
    # Separate Stage through the operation window; no automatic commit.
    e.close()
    wait_until(qt_app, d.mark_resolved_button.isEnabled, timeout=60)
    d.mark_resolved_button.click()
    if finish == "blocked-tail":
        wait_until(qt_app, lambda: pane.controller.operation_state is not None
                   and not pane.controller.operation_state.conflicted_paths
                   and not pane.controller.rebase_write_busy and not d._loading, timeout=90)
        assert pane.controller.operation_state.rebase.continue_block_reason == REASON_FIXUP_MESSAGE
        assert not d.continue_operation_button.isEnabled()
        # Save and Stage cannot grant permission for native Fixup cleanup of
        # the user's noncanonical confirmed text.
        index_after_stage = (root / ".git" / "index").read_bytes()
        d.continue_operation_button.click()
        qt_app.processEvents()
        assert (root / ".git" / "index").read_bytes() == index_after_stage
        assert receipt.read() is not None
    else:
        wait_until(qt_app, d.continue_operation_button.isEnabled, timeout=90)
    assert not unmerged()
    assert runner.run_bytes(["cat-file", "blob", ":" + filename],
                            cwd=root, max_bytes=200000).stdout == b"resolved exactly\n"
    assert git(root, "rev-parse", "HEAD").strip() == stopped_head
    assert not d.skip_operation_button.isEnabled() and d.abort_operation_button.isEnabled()
    monkeypatch.setattr(pane, "_confirm_operation", lambda *_: True)
    if finish == "continue":
        d.continue_operation_button.click()
    else:
        d.abort_operation_button.click()
    wait_until(qt_app, lambda: pane.controller.operation_state is None
               and not pane.controller.rebase_write_busy, timeout=120)
    assert receipt.read() is None and not errors
    assert git(root, "symbolic-ref", "HEAD").strip() == "refs/heads/main"
    assert git(root, "status", "--porcelain") == ""
    if finish == "continue":
        actual = history(git, root, base)
        assert len(actual) == 1
        header, body = raw(runner, root, actual[0])
        assert body == text.encode()
        original_author = next(line for line in raw(runner, root, anchor_oid)[0].split(b"\n")
                               if line.startswith(b"author "))
        assert original_author in header.split(b"\n")
        assert work.read_bytes() == b"resolved exactly\n"
    else:
        assert git(root, "rev-parse", "HEAD").strip() == original_head
        assert git(root, "rev-parse", "HEAD^{tree}").strip() == original_tree
        assert work.read_bytes() == b"third\n"
    assert (root / "extra.txt").read_bytes() == b"additional\n"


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
