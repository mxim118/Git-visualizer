import codecs
import os

import pytest
from PySide6.QtGui import QAction
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_gui_main_flow import wait_until
from .test_repository_tabs import ui_open, window

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Native Windows root file editor")


def context(root):
    runner=GitRunner()
    git=GitRepository(runner,root)
    return RepositoryService(lambda p: git),git,git.get_repository_location()


def evidence(root):
    return tuple((root/".git"/p).read_bytes() for p in
                 ("HEAD","refs/heads/main","index","config","logs/HEAD","logs/refs/heads/main"))


def test_native_create_edit_no_stage_and_equal_no_write(make_repo,monkeypatch):
    root=make_repo();svc,repo,loc=context(root);f=root/".gitignore"
    with monkeypatch.context() as m:
        m.setattr(repo._runner,"run",lambda *a,**kw:pytest.fail("opened bytes must not invoke Git"))
        empty=svc.read_root_ignore(loc)
    before=evidence(root)
    saved,changes=svc.save_root_ignore(loc,empty,"*.log\n",lambda:None)
    assert changes is not None and saved.file and f.read_bytes()==b"*.log\n"
    assert any(c.path==".gitignore" and c.is_untracked for c in changes.changes)
    assert evidence(root)==before
    f.write_bytes(codecs.BOM_UTF8+b"# first\r\n*.log\r\n!a.log")
    original=svc.read_root_ignore(loc);stamp=f.stat().st_mtime_ns
    equal,_=svc.save_root_ignore(loc,original,original.content.text,lambda:None)
    assert f.stat().st_mtime_ns==stamp and equal.file==original.file
    edited,_=svc.save_root_ignore(loc,equal,"# first\n*.log   \n!b.log\n",lambda:None)
    assert f.read_bytes()==codecs.BOM_UTF8+b"# first\r\n*.log   \r\n!b.log\r\n"
    assert evidence(root)==before and edited.file.acl==equal.file.acl


def test_saved_git_rules_tracked_nested_negative_and_literal(make_repo,git):
    root=make_repo();svc,repo,loc=context(root)
    (root/".gitignore").write_bytes(b"*.log\n!keep.log\n\\!literal\nfile0.txt\n\\[bracket\\]\n")
    (root/"nested").mkdir()
    (root/"nested"/".gitignore").write_bytes(b"!child.log\n")
    before=evidence(root)
    for name,kind,source,line in [("missing.txt","none","",0),("file0.txt","tracked","",0),
          ("x.log","ignored",".gitignore",1),("keep.log","included",".gitignore",2),
          ("!literal","ignored",".gitignore",3),("[bracket]","ignored",".gitignore",5),
          ("nested/child.log","included","nested/.gitignore",1)]:
        result=svc.check_root_ignore(loc,name)
        assert (result.kind,result.source,result.line)==(kind,source,line)
    assert evidence(root)==before


@pytest.mark.parametrize("reason",["unmerged","marker","late","hardlink","filter"])
def test_save_refusals_and_safe_refresh(make_repo,git,reason):
    root=make_repo();svc,repo,loc=context(root)
    path=root/".gitignore";path.write_bytes(b"old")
    doc=svc.read_root_ignore(loc)
    if reason=="unmerged":
        oid=git(root,"rev-parse","HEAD:file0.txt").strip()
        git(root,"update-index","--index-info",stdin=f"100644 {oid} 1\t.gitignore\n100644 {oid} 2\t.gitignore\n")
    if reason=="marker":
        (root/".git"/"MERGE_HEAD").write_text(git(root,"rev-parse","HEAD").strip()+"\n",encoding="ascii")
    if reason=="hardlink":
        os.link(path,root/"alias")
    def late():
        if reason=="late":
            path.write_bytes(b"external")
    if reason=="filter":
        (root/".gitattributes").write_bytes(b"file0.txt filter=synthetic\n")
        git(root,"config","filter.synthetic.clean","echo NEVER_RUN > should-not-exist")
        (root/"file0.txt").write_bytes(b"dirty\n")
    before=evidence(root)
    if reason=="filter":
        saved,state=svc.save_root_ignore(loc,doc,"draft",late)
        assert saved.file.data==b"draft" and state is None and not (root/"should-not-exist").exists()
    else:
        with pytest.raises(ProtectedFileError):
            svc.save_root_ignore(loc,doc,"draft",late)
        assert path.read_bytes()==(b"external" if reason=="late" else b"old")
    assert evidence(root)==before


def test_window_create_check_unsaved_stale_close_choices(window, qt_app, make_repo, monkeypatch):
    win,_=window;root=make_repo();ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    action=win.findChild(QAction,"action_root_ignore")
    action.trigger()
    wait_until(qt_app,lambda:pane._ignore_dialog and not pane._ignore_dialog.busy,timeout=35)
    d=pane._ignore_dialog
    assert d.doc is not None and d.doc.file is None and "Создать" in d.save_button.text()
    d.edit.setPlainText("*.log\n");d.save_button.click()
    wait_until(qt_app,lambda:not d.busy and d.doc.file is not None,timeout=50)
    assert (root/".gitignore").read_bytes()==b"*.log\n"
    d.edit.setPlainText("!draft.log\n")
    d.path.setText("draft.log");d.check_button.click()
    wait_until(qt_app,lambda:not d.busy,timeout=40)
    assert "Игнорируется." in d.rule.text() and d.dirty()
    (root/".gitignore").write_bytes(b"outside")
    monkeypatch.setattr(d,"_close_choice",lambda:"save")
    assert not d.close()
    wait_until(qt_app,lambda:not d.busy,timeout=40)
    assert d.isVisible() and d.dirty() and "изменился" in d.message.text() and d.edit.toPlainText()=="!draft.log\n"
    assert (root/".gitignore").read_bytes()==b"outside"
    monkeypatch.setattr(d,"_close_choice",lambda:"stay")
    d.reject();assert d.isVisible()
    monkeypatch.setattr(d,"_close_choice",lambda:"discard")
    d.reject();wait_until(qt_app,lambda:pane._ignore_dialog is None,timeout=10)


def test_owner_switch_during_save_revokes_write_and_retains_draft(window, qt_app, make_repo, monkeypatch):
    from threading import Event
    win,_=window
    a,b=make_repo("A"),make_repo("B")
    ui_open(win,qt_app,monkeypatch,a,1)
    pane=win.active_pane
    ui_open(win,qt_app,monkeypatch,b,2)
    win.tab_bar.setCurrentIndex(0)
    win.findChild(QAction,"action_root_ignore").trigger()
    wait_until(qt_app,lambda:pane._ignore_dialog and not pane._ignore_dialog.busy,timeout=45)
    d=pane._ignore_dialog
    gate, entered=Event(), Event()
    service=pane.controller._repository_service
    original=service.save_root_ignore
    def pause(location,doc,text,claim):
        def late():
            entered.set()
            assert gate.wait(30)
            claim()
        return original(location,doc,text,late)
    monkeypatch.setattr(service,"save_root_ignore",pause)
    try:
        d.edit.setPlainText("draft")
        d.save_button.click()
        wait_until(qt_app,entered.is_set,timeout=35)
        assert not d.save_button.isEnabled() and not d.close()
        win.tab_bar.setCurrentIndex(1)
        assert win.active_pane is not pane and not d.isVisible()
        gate.set()
        wait_until(qt_app,lambda:not d.busy,timeout=35)
        win.tab_bar.setCurrentIndex(0)
        assert d.isVisible() and d.dirty() and d.edit.toPlainText()=="draft"
        assert not (a/".gitignore").exists() and not (b/".gitignore").exists()
    finally:
        gate.set()
        monkeypatch.setattr(d,"_close_choice",lambda:"discard")
        d.close()


def test_exclude_file_sources_and_ambiguous_path_refuse(make_repo,git):
    root=make_repo();svc,_,loc=context(root)
    (root/".git"/"info"/"exclude").write_bytes(b"exclude-target\n")
    rule=svc.check_root_ignore(loc,"exclude-target")
    assert rule.kind=="ignored" and rule.source.replace("\\","/").endswith("info/exclude")
    for path in ["../escape", ".git/config", "C:/file", "GIT~1/config"]:
        with pytest.raises(ProtectedFileError):
            svc.check_root_ignore(loc,path)
    git(root,"config","core.fsmonitor","not-an-approved-monitor")
    with pytest.raises(ProtectedFileError,match="настроек"):
        svc.check_root_ignore(loc,"untracked")
