"""Integrated production routes from approved §128 on real disposable repos."""
from pathlib import Path
import os
import pytest
from PySide6.QtWidgets import QMessageBox
from git_visualizer.domain.models.git_config import ConfigKey
from git_visualizer.infrastructure.git import lfs
from .test_repository_tabs import window, ui_open
from .test_gui_main_flow import wait_until
from .test_gui_worktrees import show_dialog as worktree_dialog, select as worktree_select
from .test_gui_submodules import show_dialog as submodule_dialog, select_and_inspect
from .test_gui_git_config import show_config, choose
from .test_lfs import fixture as lfs_fixture
from .test_v090_wave2 import show_lfs

pytestmark=pytest.mark.skipif(os.name!="nt",reason="Native Windows release acceptance")
D=ConfigKey.DIFF_CONTEXT

def ready(win,qt_app,count):
    wait_until(qt_app,lambda:win.tab_count==count and not win._pending_open
               and not win.runner.active_tasks(),timeout=100)

def confirmed(monkeypatch):
    monkeypatch.setattr(QMessageBox,"question",lambda *a,**kw:QMessageBox.StandardButton.Yes)

def test_worktree_submodule_route_and_guarded_removal(window,qt_app,monkeypatch,make_repo,git,tmp_path):
    win,errors=window
    source=make_repo("leaf",commits=2)
    root=make_repo("A")
    git(root,"branch","topic")
    ui_open(win,qt_app,monkeypatch,root,1)
    first=win.active_pane
    confirmed(monkeypatch)
    target=tmp_path/"B"
    d=worktree_dialog(win,qt_app)
    d.target.setText(str(target))
    d.branch.setCurrentIndex(0)
    d.add_button.click()
    wait_until(qt_app,lambda:d.snapshot is not None and len(d.snapshot.entries)==2 and not d._busy
               and not win.runner.active_tasks(),timeout=130)
    worktree_select(d,"B")
    d.open_button.click()
    ready(win,qt_app,2)
    assert win.active_pane.controller.repository.path==target
    win.request_close_tab(1)
    ready(win,qt_app,1)
    # Fixture-only initialization of an already-existing direct, old-form
    # submodule in B. Worktree add itself must never checkout gitlinks/children.
    rel="module [literal]"
    child=target/rel
    git(target,"clone","--no-hardlinks","--",str(source),str(child))
    latest=git(child,"rev-parse","HEAD").strip()
    older=git(child,"rev-parse","HEAD^").strip()
    (target/".gitmodules").write_bytes(b'[submodule "leaf"]\n\tpath = module [literal]\n\turl = unused-local-fixture\n')
    git(target,"add","--",".gitmodules")
    git(target,"update-index","--add","--cacheinfo","160000",latest,rel)
    git(target,"-c","user.name=Tester","-c","user.email=t@example.com","-c","commit.gpgsign=false","commit","-qm","fixture module")
    with_module=git(target,"rev-parse","HEAD").strip()
    git(child,"checkout","--detach",older)
    d=worktree_dialog(win,qt_app)
    d.reload.click()
    wait_until(qt_app,lambda:not d._busy and not win.runner.active_tasks(),timeout=60)
    worktree_select(d,"B")
    d.open_button.click()
    ready(win,qt_app,2)
    parent=win.active_pane
    assert parent.controller.repository.path==target
    admin=Path(git(target,"rev-parse","--absolute-git-dir").strip())
    sub=submodule_dialog(win,qt_app,parent)
    detail=select_and_inspect(sub,qt_app,rel)
    assert detail.plan is not None and detail.oid==older
    assert next(row for row in sub.snapshot.entries if row.path==rel).index_oid==latest
    # Open only the proven initialized child via the proper user entry point.
    sub.open_button.click()
    ready(win,qt_app,3)
    child_pane=win.active_pane
    assert child_pane.controller.repository.path==child
    win.tab_bar.setCurrentIndex(1)
    sub=submodule_dialog(win,qt_app,parent)
    detail=select_and_inspect(sub,qt_app,rel)
    assert detail.plan is not None
    primary_index=(root/".git/index").read_bytes()
    parent_index=(admin/"index").read_bytes()
    primary_head=git(root,"rev-parse","HEAD")
    refs=git(root,"show-ref")
    sub.checkout_button.click()
    wait_until(qt_app,lambda:not sub._busy and sub.detail is not None and sub.detail.oid==latest
               and child_pane.controller.repository.head_commit==latest and not win.runner.active_tasks(),timeout=150)
    assert (admin/"index").read_bytes()==parent_index
    assert (root/".git/index").read_bytes()==primary_index and git(root,"rev-parse","HEAD")==primary_head
    assert git(root,"show-ref")==refs and git(target,"rev-parse","HEAD").strip()==with_module
    win.request_close_tab(2)
    ready(win,qt_app,2)
    win.request_close_tab(1)
    ready(win,qt_app,1)
    d=worktree_dialog(win,qt_app)
    worktree_select(d,"B")
    if d.remove_button.isEnabled():
        d.remove_button.click()
        wait_until(qt_app,lambda:not d._busy and not win.runner.active_tasks(),timeout=120)
    assert target.is_dir() and child.is_dir()
    assert "B" in {r.path.name for r in d.snapshot.entries}
    assert (admin/"index").read_bytes()==parent_index
    # Explicit, safe fixture-only move of the entire independent child (its
    # contents/history preserved); and remove the old gitlink from B's own
    # new commit. Only then can the now ordinary, clean worktree be removed.
    d.close()
    preserved=tmp_path/"preserved-module"
    child.rename(preserved)
    git(target,"rm","--cached","--",rel)
    git(target,"rm","--",".gitmodules")
    git(target,"-c","user.name=Tester","-c","user.email=t@example.com","-c","commit.gpgsign=false","commit","-qm","fixture cleanup")
    topic=git(target,"rev-parse","HEAD").strip()
    assert not git(target,"status","--porcelain")
    d=worktree_dialog(win,qt_app)
    worktree_select(d,"B")
    assert d.remove_button.isEnabled()
    d.remove_button.click()
    wait_until(qt_app,lambda:d.snapshot is not None and len(d.snapshot.entries)==1
               and not d._busy and not win.runner.active_tasks(),timeout=130)
    assert not target.exists() and git(root,"rev-parse","topic").strip()==topic
    assert git(root,"merge-base","--is-ancestor",with_module,topic)==""
    assert git(preserved,"rev-parse","HEAD").strip()==latest
    assert (root/".git/index").read_bytes()==primary_index and git(root,"rev-parse","HEAD")==primary_head
    assert not errors
    d.close()

def test_linked_config_and_root_ignore_route(window,qt_app,monkeypatch,make_repo,git,tmp_path):
    win,errors=window
    root=make_repo("A")
    git(root,"branch","topic")
    linked=tmp_path/"B"
    git(root,"worktree","add","--",str(linked),"topic")
    ui_open(win,qt_app,monkeypatch,root,1)
    parent=win.active_pane
    ui_open(win,qt_app,monkeypatch,linked,2)
    child=win.active_pane
    admin=Path(git(linked,"rev-parse","--absolute-git-dir").strip())
    primary_index=(root/".git/index").read_bytes()
    linked_index=(admin/"index").read_bytes()
    refs=git(root,"show-ref")
    win.tab_bar.setCurrentIndex(0)
    d=show_config(win,qt_app,parent)
    choose(d,11)
    confirmed(monkeypatch)
    d.save_button.click()
    wait_until(qt_app,lambda:not d._busy and d.snapshot is not None and d.snapshot.row(D).local.value==11
               and not win.runner.active_tasks(),timeout=60)
    d.close()
    win.tab_bar.setCurrentIndex(1)
    d=show_config(win,qt_app,child)
    assert d.snapshot.row(D).effective.value==11
    d.close()
    win.tab_bar.setCurrentIndex(0)
    win.actions["root_ignore"].trigger()
    edit=parent._ignore_dialog
    wait_until(qt_app,lambda:edit.doc is not None and not edit.busy and not win.runner.active_tasks(),timeout=45)
    text="build/\n*.txt\n!keep.txt\n"
    edit.edit.setPlainText(text)
    edit.save_button.click()
    wait_until(qt_app,lambda:not edit.busy and not edit.dirty() and not win.runner.active_tasks(),timeout=60)
    assert (root/".gitignore").read_bytes()==text.encode()
    edit.path.setText("keep.txt");edit.check_button.click()
    wait_until(qt_app,lambda:not edit.busy and not win.runner.active_tasks(),timeout=45)
    assert "отрицательное правило" in edit.rule.text()
    edit.edit.setPlainText("draft.log\n")
    (root/".gitignore").write_bytes(b"external\n")
    edit.save_button.click()
    wait_until(qt_app,lambda:not edit.busy and not win.runner.active_tasks(),timeout=60)
    assert edit.dirty() and edit.edit.toPlainText()=="draft.log\n" and "изменился" in edit.message.text()
    assert (root/".gitignore").read_bytes()==b"external\n"
    assert not (linked/".gitignore").exists()
    assert (root/".git/index").read_bytes()==primary_index
    assert (admin/"index").read_bytes()==linked_index and git(root,"show-ref")==refs
    monkeypatch.setattr(edit,"_close_choice",lambda:"discard")
    edit.close()
    assert not errors

def test_missing_lfs_client_keeps_browsing_and_editing_available(window,qt_app,monkeypatch,lfs_fixture,git):
    win,errors=window
    root,svc,loc,payload,raw,cache=lfs_fixture
    cache.parent.mkdir(parents=True)
    cache.write_bytes(payload)
    monkeypatch.setattr(lfs,"_trusted_executable",lambda:None)
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    d=show_lfs(win,qt_app,pane,"a[b].bin")
    assert d.overview and not d.overview.client.compatible and not d.detail.ready
    assert not d.restore_button.isEnabled()
    assert (root/"a[b].bin").read_bytes()==raw and cache.read_bytes()==payload
    d.close()
    config=show_config(win,qt_app,pane)
    choose(config,4)
    confirmed(monkeypatch)
    config.save_button.click()
    wait_until(qt_app,lambda:not config._busy and config.snapshot is not None and config.snapshot.row(D).local.value==4
               and not win.runner.active_tasks(),timeout=60)
    assert git(root,"config","--local","diff.context").strip()=="4"
    assert (root/"a[b].bin").read_bytes()==raw
    config.close()
    assert not errors
