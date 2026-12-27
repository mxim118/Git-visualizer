import hashlib
import os
from pathlib import Path

import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.lfs import LFSClient
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.infrastructure.git import lfs
from .test_repository_tabs import service, ui_open, window
from .test_gui_main_flow import wait_until
def pointer(data):
    return b"version https://git-lfs.github.com/spec/v1\noid sha256:"+hashlib.sha256(data).hexdigest().encode()+b"\nsize "+str(len(data)).encode()+b"\n"

pytestmark=pytest.mark.skipif(os.name!="nt",reason="native Windows LFS writer")


@pytest.fixture
def fixture(make_repo,git):
    root=make_repo("lfs")
    git(root,"config","core.autocrlf","false")
    (root/".gitattributes").write_bytes(b"*.bin filter=lfs\n")
    payload=b"abc"*10000+b"\x00"
    raw=pointer(payload)
    for name in ("a[b].bin","ab.bin","space name.bin","copy.txt"):
        (root/name).write_bytes(raw)
    (root/"bad.bin").write_bytes(b"not a pointer")
    git(root,"add","--",".")
    git(root,"-c","user.name=Test","-c","user.email=test@example.com","-c","commit.gpgsign=false","commit","-qm","pointers")
    svc=service();loc=svc.open_context(root).location
    oid=hashlib.sha256(payload).hexdigest()
    cache=root/".git"/"lfs"/"objects"/oid[:2]/oid[2:4]/oid
    return root,svc,loc,payload,raw,cache


def entry(svc,loc,name="a[b].bin"):
    overview=svc.list_lfs(loc,lambda:True)
    return next(e for e in overview.entries if e.path==name)


def before(root):
    return tuple((root/".git"/p).read_bytes() for p in ("HEAD","index","config","refs/heads/main","logs/HEAD"))


def test_overview_without_program_or_cache(fixture,monkeypatch):
    root,svc,loc,_,_,cache=fixture
    monkeypatch.setattr(lfs,"_trusted_executable",lambda:None)
    original=before(root)
    overview=svc.list_lfs(loc,lambda:True)
    assert not overview.client.compatible and set(e.path for e in overview.entries)=={"a[b].bin","ab.bin","space name.bin","bad.bin"}
    assert next(e for e in overview.entries if e.path=="bad.bin").issue
    detail=svc.detail_lfs(loc,entry(svc,loc),lambda:True)
    assert not detail.ready and detail.state=="Нет локальных данных"
    assert before(root)==original and not (root/".git"/"lfs").exists()


@pytest.mark.parametrize("case",["ok","space","corrupt","dirty","late","missing_client","custom_store","cache_link","target_link","mode"])
def test_guarded_restore(fixture,git,monkeypatch,case):
    root,svc,loc,payload,raw,cache=fixture
    cache.parent.mkdir(parents=True)
    cache.write_bytes((b"x"*len(payload)) if case=="corrupt" else payload)
    name="space name.bin" if case=="space" else "a[b].bin"
    target=root/name
    if case=="dirty":target.write_bytes(b"external")
    if case=="missing_client":
        monkeypatch.setattr(lfs,"_trusted_executable",lambda:None)
    if case=="custom_store":git(root,"config","lfs.storage","custom")
    if case=="cache_link":os.link(cache,cache.with_name("alias"))
    if case=="target_link":os.link(target,root/"alias")
    if case=="mode":
        import ctypes
        assert ctypes.windll.kernel32.SetFileAttributesW(str(target),2)
    item=entry(svc,loc,name)
    meta=before(root)
    detail=svc.detail_lfs(loc,item,lambda:True)
    if case in ("ok","space","corrupt","late","mode"):
        assert detail.ready,detail.reason
        def claim():
            if case=="late":target.write_bytes(b"external")
        if case in ("corrupt","late"):
            with pytest.raises(ProtectedFileError):
                svc.restore_lfs(loc,detail,lambda:True,claim)
            assert target.read_bytes()==(b"external" if case=="late" else raw)
        else:
            state=svc.restore_lfs(loc,detail,lambda:True,lambda:None)
            assert state.state=="Материализован" and target.read_bytes()==payload
            assert svc.detail_lfs(loc,item,lambda:True).state=="Материализован"
    else:
        assert not detail.ready
    assert cache.read_bytes()==((b"x"*len(payload)) if case=="corrupt" else payload)
    assert (root/"ab.bin").read_bytes()==raw and (root/"copy.txt").read_bytes()==raw
    assert before(root)==meta and not list(root.glob(".gv-*"))


def test_lfs_dialog(window,qt_app,fixture,monkeypatch):
    win,_=window
    root,svc,loc,payload,raw,cache=fixture
    cache.parent.mkdir(parents=True);cache.write_bytes(payload)
    ui_open(win,qt_app,monkeypatch,root,1)
    pane=win.active_pane
    win.findChild(QAction,"action_lfs").trigger()
    wait_until(qt_app,lambda:pane._lfs_dialog and not pane._lfs_dialog.busy,timeout=40)
    d=pane._lfs_dialog
    assert d.overview and d.overview.client.compatible
    row=next(i for i,e in enumerate(d.overview.entries) if e.path=="a[b].bin")
    d.table.setCurrentCell(row,0)
    d.inspect_button.click()
    wait_until(qt_app,lambda:not d.busy and d.detail is not None,timeout=40)
    assert d.restore_button.isEnabled(),d.message.text()
    monkeypatch.setattr(QMessageBox,"question",lambda *a,**kw:QMessageBox.StandardButton.No)
    d.restore_button.click();assert (root/"a[b].bin").read_bytes()==raw
    monkeypatch.setattr(QMessageBox,"question",lambda *a,**kw:QMessageBox.StandardButton.Yes)
    d.restore_button.click()
    wait_until(qt_app,lambda:not d.busy,timeout=120)
    assert (root/"a[b].bin").read_bytes()==payload,d.message.text()
    d.close()


def test_unknown_version_and_native_filter_never_run(fixture,git,monkeypatch):
    from git_visualizer.infrastructure.git.git_runner import GitRunner
    root,svc,loc,payload,raw,cache=fixture
    cache.parent.mkdir(parents=True);cache.write_bytes(payload)
    git(root,"config","filter.lfs.clean","echo NEVER_RUN > filter-ran")
    calls=[]
    original=GitRunner.run
    def spy(self,args,**kw):
        calls.append((Path(self.executable).name.lower(),tuple(args)))
        return original(self,args,**kw)
    monkeypatch.setattr(GitRunner,"run",spy)
    before_state=before(root)
    with monkeypatch.context() as m:
        m.setattr(lfs,"client_probe",lambda *a:LFSClient(version="3.9.9",reason="Несовместимая версия."))
        view=svc.list_lfs(loc,lambda:True)
        assert view.entries and not view.client.compatible
        assert not svc.detail_lfs(loc,view.entries[0],lambda:True).ready
    detail=svc.detail_lfs(loc,entry(svc,loc),lambda:True)
    assert detail.ready
    result=svc.restore_lfs(loc,detail,lambda:True,lambda:None)
    assert result.state=="Материализован"
    assert calls and all(a==("version",) if name=="git-lfs.exe" else
                           not set(a)&{"lfs","status","update-index","checkout","fetch","push","add","filter-process"}
                           for name,a in calls)
    assert before(root)==before_state and not (root/"filter-ran").exists()


def test_linked_overview_only(fixture,git,tmp_path):
    root,svc,loc,payload,raw,cache=fixture
    cache.parent.mkdir(parents=True);cache.write_bytes(payload)
    linked=tmp_path/"linked"
    git(root,"worktree","add","--detach",str(linked))
    other=svc.open_context(linked).location
    view=svc.list_lfs(other,lambda:True)
    item=next(e for e in view.entries if e.path=="a[b].bin")
    detail=svc.detail_lfs(other,item,lambda:True)
    assert not detail.ready and "linked" in detail.reason and detail.state=="Указатель"
    assert (linked/"a[b].bin").read_bytes()==raw and cache.read_bytes()==payload


def test_unmerged_missing_objects_and_extended_pointer(fixture,git):
    root,svc,loc,payload,raw,cache=fixture
    oid=git(root,"rev-parse","HEAD:a[b].bin").strip()
    git(root,"update-index","--index-info",stdin=f"0 {'0'*40}\ta[b].bin\n100644 {oid} 1\ta[b].bin\n100644 {oid} 2\ta[b].bin\n")
    git(root,"update-index","--add","--cacheinfo",f"100644,{'a'*40},missing.bin")
    (root/"ext.bin").write_bytes(raw+b"ext-custom something\n")
    git(root,"add","--","ext.bin")
    overview=svc.list_lfs(loc,lambda:True)
    entries={x.path:x for x in overview.entries}
    assert "Конфликт" in entries["a[b].bin"].issue
    assert "отсутствует" in entries["missing.bin"].issue
    assert "расширенный" in entries["ext.bin"].issue


def test_acl_and_raw_index_external_stale(fixture,git):
    import subprocess
    root,svc,loc,payload,raw,cache=fixture
    target=root/"a[b].bin"
    subprocess.run(["icacls",str(target),"/inheritance:d"],check=True,capture_output=True)
    from git_visualizer.infrastructure.git.protected_file import read_file, stream_file
    old=read_file(target)
    cache.parent.mkdir(parents=True);cache.write_bytes(payload)
    detail=svc.detail_lfs(loc,entry(svc,loc),lambda:True)
    assert detail.ready
    git(root,"update-index","--assume-unchanged","ab.bin")
    with pytest.raises(ProtectedFileError,match="изменилось"):
        svc.restore_lfs(loc,detail,lambda:True,lambda:None)
    assert target.read_bytes()==raw
    detail=svc.detail_lfs(loc,entry(svc,loc),lambda:True)
    assert detail.ready
    meta=before(root)
    svc.restore_lfs(loc,detail,lambda:True,lambda:None)
    assert stream_file(target,limit=len(payload),check=lambda:None).acl==old.acl
    assert before(root)==meta and target.read_bytes()==payload
