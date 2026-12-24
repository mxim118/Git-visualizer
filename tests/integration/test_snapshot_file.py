"""Immutable file reading on both supported Git versions."""
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.snapshot_service import SnapshotService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.snapshot import (
    MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, SnapshotFileTarget, TreeEntry, snapshot_change_path,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitOutputParseError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_repository_tree import mktree, oid, commit, reader, state


def read_service(path,reader):
    return SnapshotService(lambda _:GitRepository(reader,path)), SimpleNamespace(path=path)


def blob(r,path,data):
    return oid(r,path,"hash-object","-w","--stdin",data=data)


def test_two_versions_rename_raw_collision_and_worktree_untouched(make_repo,git,reader):
    path=make_repo()
    write=GitRunner()
    old=blob(write,path,b"old\n")
    new=blob(write,path,b"\xef\xbb\xbf\tnew\r\nend")
    rename=blob(write,path,b"rename file\n")
    copy=blob(write,path,b"copy file\n")
    children=mktree(write,path,[("100644","blob",new,b"[ab]\t\n.txt")])
    a=mktree(write,path,[("100644","blob",old,b"file0.txt"),("100644","blob",rename,b"from"),
                        ("100644","blob",copy,b"source")])
    b=mktree(write,path,[("100644","blob",new,b"file0.txt"),("100644","blob",rename,b"to"),
                        ("100644","blob",copy,b"source"),("100644","blob",copy,b"copy"),
                        ("040000","tree",children,b"dir"),("100644","blob",old,b"bad\xff"),
                        ("100644","blob",new,"bad\uFFFD".encode())])
    A=commit(write,path,a)
    B=commit(write,path,b,A)
    (path/"file0.txt").write_bytes(b"dirty worktree data")
    before=state(git,path)
    svc,repo=read_service(path,reader)
    def read(o,parts):
        return svc.read_file(repo,target=SnapshotFileTarget(commit_oid=o,components=parts))
    assert read(A,(b"file0.txt",)).text=="old\n"
    assert read(B,(b"file0.txt",)).lines==("\tnew","end")
    assert read(B,(b"dir",b"[ab]\t\n.txt")).text=="\tnew\nend"
    changes=GitRepository(reader,path).get_commit_files(commit_hash=B,parent_hash=A)
    renamed=next(ch for ch in changes if ch.change_type==FileChangeType.RENAMED and ch.path=="to")
    assert renamed.old_path=="from" and snapshot_change_path(renamed)==(b"to",)
    assert read(B,snapshot_change_path(renamed)).text=="rename file\n"
    copied=next(ch for ch in changes if ch.path=="copy")
    assert snapshot_change_path(copied)==(b"copy",)
    assert read(B,snapshot_change_path(copied)).text=="copy file\n"
    collisions=[c for c in changes if c.path=="bad\uFFFD"]
    assert {c.raw_path for c in collisions}=={b"bad\xff","bad\uFFFD".encode()}
    invalid=next(c for c in collisions if c.raw_path==b"bad\xff")
    with pytest.raises(ValueError):
        snapshot_change_path(invalid)
    valid = next(c for c in collisions if c.raw_path=="bad\uFFFD".encode())
    assert read(B,snapshot_change_path(valid)).text=="\tnew\nend"
    with pytest.raises(ValueError,match="не найден"):
        read(B,(b"from",))
    assert state(git,path)==before


def test_real_blob_boundaries_non_text_and_missing_object(make_repo,git,reader,monkeypatch):
    path=make_repo()
    write=GitRunner()
    data={"bytes_exact":b"x"*MAX_BLOB_BYTES,"bytes_over":b"x"*(MAX_BLOB_BYTES+1),
          "lines_exact":b"\n"*MAX_SNAPSHOT_LINES,"lines_over":b"\n"*(MAX_SNAPSHOT_LINES+1),
          "empty":b"","binary":b"a\0b","invalid":b"\xff","bom":b"\xef\xbb\xbfA\r\nB",
          "link":b"../outside"}
    ids={name:blob(write,path,v) for name,v in data.items()}
    t=mktree(write,path,[("120000" if name=="link" else "100644","blob",v,name.encode())
                         for name,v in ids.items()])
    c=commit(write,path,t)
    svc,repo=read_service(path,reader)
    tree=GitRepository(reader,path).list_tree(oid=c,timeout=30)
    by_name={e.name:e for e in tree}
    before=state(git,path)
    raw=reader.run_bytes
    calls=[]
    def track(args,**kw):
        calls.append(tuple(args))
        return raw(args,**kw)
    monkeypatch.setattr(reader,"run_bytes",track)
    expected={"bytes_exact":"text","bytes_over":"too_large","lines_exact":"text","lines_over":"too_many_lines",
              "empty":"empty","binary":"non_text","invalid":"non_text","bom":"text","link":"link"}
    for name,kind in expected.items():
        calls.clear()
        e=by_name[name]
        result=svc.read_file(repo,target=SnapshotFileTarget(commit_oid=c,components=(name.encode(),),entry=e))
        assert result.kind==kind and result.size==len(data[name])
        if name=="bytes_over":
            assert any("-s" in call and "cat-file" in call for call in calls)
            assert not any("blob" in call and "cat-file" in call for call in calls)
        if name=="lines_exact":
            assert len(result.lines)==MAX_SNAPSHOT_LINES
        if name=="lines_over":
            assert not result.lines and result.line_count==MAX_SNAPSHOT_LINES+1
        if name=="bom":
            assert result.text=="A\nB"
        if name=="link":
            assert result.text=="../outside"
    absent=TreeEntry(name="file0.txt",raw_name=b"file0.txt",mode="100644",type="blob",oid="1"*40,size=5)
    with pytest.raises(GitCommandError):
        svc.read_file(repo,target=SnapshotFileTarget(commit_oid=c,components=(b"file0.txt",),entry=absent))
    assert state(git,path)==before

def test_no_tag_peeling_in_blob_read(make_repo,git,reader):
    path=make_repo()
    write=GitRunner()
    value=blob(write,path,b"not the requested object")
    git(path,"-c","user.name=Test","-c","user.email=test@example.com",
        "-c","tag.gpgsign=false","tag","-a","blob-tag",value,"-m","fixture")
    tag=git(path,"rev-parse","refs/tags/blob-tag").strip()
    assert git(path,"cat-file","-t",tag).strip()=="tag"
    repo=GitRepository(reader,path)
    with pytest.raises(GitOutputParseError):
        repo.read_blob(oid=tag,max_bytes=MAX_BLOB_BYTES,timeout=30)
