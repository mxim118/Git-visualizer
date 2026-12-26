"""Real object DB/index/operation markers in disposable repositories."""
import codecs
import os
import subprocess

import pytest

from git_visualizer.domain.models.conflict_editor import BYTE_LIMIT, ConflictEditorError
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader
from .test_git_operations import configure, commit_all, open_repository, rename_delete_repository

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Native Windows filesystem contract")


def start(make_repo, git, kind="merge", *, stage_data=None):
    p = make_repo("conflict-editor-"+kind, commits=1)
    configure(git,p)
    git(p,"config","core.autocrlf","false")
    name = "nested/[a] файл.txt"
    f = p/name; f.parent.mkdir()
    base, side, main = stage_data or (b"base\n", codecs.BOM_UTF8+b"side\r\n", b"main")
    def version(data, msg):
        f.write_bytes(data)
        return commit_all(git,p,msg)
    version(base, "base")
    git(p,"checkout","-qb","side")
    other = version(side,"side")
    if kind == "revert":
        version(main,"later"); cmd = ["revert","--no-edit",other]
    else:
        git(p,"checkout","-q","main")
        version(main,"main")
        cmd = {"merge":["merge","--no-edit","side"],"rebase":["rebase","side"],
               "cherry-pick":["cherry-pick","side"]}[kind]
    proc=subprocess.run(["git",*cmd],cwd=p,capture_output=True)
    assert proc.returncode != 0
    assert subprocess.check_output(["git", "--literal-pathspecs", "ls-files", "-u", "-z", "--", name], cwd=p).count(b"\0") == 3
    f.write_bytes(codecs.BOM_UTF8+b"my unresolved draft\r\nlast")
    return p,name,GitRepository(GitRunner(),p)


@pytest.mark.parametrize("kind", ["merge","rebase","revert","cherry-pick"])
def test_open_noop_save_then_separate_stage(make_repo,git,kind):
    p,name,repo = start(make_repo,git,kind)
    f=p/name
    def index():
        return subprocess.check_output(["git","--literal-pathspecs","ls-files","-u","-z","--",name],cwd=p)
    before=index(); old=f.read_bytes(); token=git(p,"rev-parse","HEAD")
    doc=repo.read_conflict_stages(name,timeout=30)
    assert doc.kind is GitOperationKind(kind) and doc.work.bom and doc.work.crlf
    assert index()==before and f.read_bytes()==old and len(doc.sources)==3
    if kind == "merge":
        assert [(v.bom,v.crlf,v.text) for v in doc.sources]==[(False,False,"base\n"),(False,False,"main"),(True,True,"side\n")]
    noop=repo.save_resolution(doc,doc.work.text,timeout=30,is_current=lambda: True)
    assert noop.file == doc.file
    saved=repo.save_resolution(noop,"ready\nend",timeout=30,is_current=lambda: True)
    assert f.read_bytes()==codecs.BOM_UTF8+b"ready\r\nend" and index()==before
    assert token==git(p,"rev-parse","HEAD")
    model,svc=open_repository(p)
    snapshot=svc.get_snapshot(model)
    outcome=svc.mark_resolved(model,name,expected_snapshot=snapshot,editor_document=saved)
    assert outcome.resolved and not index() and outcome.snapshot.state.kind==doc.kind
    assert token==git(p,"rev-parse","HEAD")
    assert subprocess.check_output(["git","show",":"+name],cwd=p)==f.read_bytes()


@pytest.mark.parametrize("change", ["file","file-id","directory","stage","operation","acl","attributes","session"])
def test_external_change_does_not_save(make_repo,git,change):
    p,name,repo=start(make_repo,git); f=p/name
    doc=repo.read_conflict_stages(name,timeout=30)
    if change=="file": f.write_bytes(b"externally edited")
    elif change=="file-id":
        f.rename(f.with_suffix(".before")); f.write_bytes(doc.file.data)
    elif change=="directory":
        f.parent.rename(p/"original-parent"); f.parent.mkdir(); f.write_bytes(doc.file.data)
    elif change=="stage": git(p,"--literal-pathspecs","add","--",name)
    elif change=="operation": (p/".git"/"MERGE_HEAD").unlink()
    elif change=="acl": subprocess.run(["icacls",str(f),"/inheritance:d"],check=True,capture_output=True)
    elif change=="attributes": (p/".gitattributes").write_bytes(b"* filter=unverified\n")
    before=f.read_bytes()
    with pytest.raises(ConflictEditorError):
        repo.save_resolution(doc,"must not be written",timeout=30,is_current=lambda:change!="session")
    assert f.read_bytes()==before and not list(f.parent.glob(".gv-*"))


def test_reparse_missing_and_unsupported_worktree(make_repo,git):
    p,name,repo=start(make_repo,git); f=p/name
    f.unlink()
    with pytest.raises(ConflictEditorError,match="отсутствует"): repo.read_conflict_stages(name,timeout=30)
    for raw in (b"x"*(BYTE_LIMIT+1), b"x\n"*20001, b"\x00", b"\xff", b"a\r\nb\n"):
        f.write_bytes(raw)
        with pytest.raises(ConflictEditorError): repo.read_conflict_stages(name,timeout=30)
    f.parent.rename(p/"real-directory")
    proc=subprocess.run(["cmd","/d","/c","mklink","/J",str(f.parent),str(p/"real-directory")],capture_output=True)
    assert proc.returncode==0
    with pytest.raises(ConflictEditorError,match="reparse"): repo.read_conflict_stages(name,timeout=30)
    assert (p/"real-directory"/f.name).read_bytes()==b"a\r\nb\n"


def test_reject_oversized_stage_before_cat_file_body(make_repo,git,monkeypatch):
    p,name,repo=start(make_repo,git,stage_data=(b"x"*(BYTE_LIMIT+1),b"side\n",b"main\n"))
    bodies=[]
    old=LocalObjectReader.run
    def run(self,args,**kwargs):
        if args[:2]==["cat-file","blob"]: bodies.append(args[-1])
        return old(self,args,**kwargs)
    monkeypatch.setattr(LocalObjectReader,"run",run)
    with pytest.raises(ConflictEditorError,match="1 МиБ"): repo.read_conflict_stages(name,timeout=30)
    assert bodies == []


def test_rename_delete_keeps_external_workflow(make_repo,git):
    p=rename_delete_repository(git,make_repo,"rename-delete-editor",rename_in_head=True)
    repo=GitRepository(GitRunner(),p)
    conflict=next(c for c in repo.get_status() if c.is_conflicted)
    with pytest.raises(ConflictEditorError):
        repo.read_conflict_stages(conflict.path,timeout=30)
