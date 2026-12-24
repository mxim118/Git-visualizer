"""Real porcelain against historical blobs on both supported Git versions."""
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.snapshot_service import SnapshotService
from git_visualizer.domain.models.snapshot import SnapshotFileTarget
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_errors import HistoricalParentUnavailable
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_repository_tree import mktree, oid, reader, state


def commit_as(r,path,tree,author,msg,parents=()):
    return oid(r,path,"-c",f"user.name={author}","-c","user.email=test@example.com",
               "-c","commit.gpgsign=false","commit-tree",tree,
               *[part for parent in parents for part in ("-p",parent)],data=msg.encode()+b"\n")


def tree_with(r,path,name,content):
    blob=oid(r,path,"hash-object","-w","--stdin",data=content)
    attr=oid(r,path,"hash-object","-w","--stdin",data=b"* diff=denied\n")
    return mktree(r,path,[("100644","blob",blob,name),("100644","blob",attr,b".gitattributes")])


def read(path,reader,commit,name):
    svc=SnapshotService(lambda _:GitRepository(reader,path))
    repo=SimpleNamespace(path=path)
    view=svc.read_file(repo,target=SnapshotFileTarget(commit_oid=commit,components=(name,)))
    return view,svc.blame_file(repo,snapshot=view)


def test_two_authors_rename_merge_repeat_tabs_and_no_textconv(make_repo,git,reader,monkeypatch):
    path=make_repo()
    write=GitRunner()
    monkeypatch.setenv("GIT_AUTHOR_DATE","@1699000000 +0300")
    original=[b"\xef\xbb\xbf\tstart\r",b"same",b"same",b"left",b"right",b"keep1",
              b"keep2",b"keep3",b"keep4",b"end"]
    old=b"old[ab]\t\n.txt"; name=b"new[ab]\t\n.txt"
    A=commit_as(write,path,tree_with(write,path,old,b"\n".join(original)),"Автор","root")
    second=original.copy();second[5]=b"renamed-edited"
    B=commit_as(write,path,tree_with(write,path,name,b"\n".join(second)),"Борис","rename",(A,))
    left=second.copy();left[3]=b"from left"
    right=second.copy();right[4]=b"from right"
    C=commit_as(write,path,tree_with(write,path,name,b"\n".join(left)),"Left","left",(B,))
    D=commit_as(write,path,tree_with(write,path,name,b"\n".join(right)),"Right","right",(B,))
    merged=left.copy();merged[4]=right[4]
    M=commit_as(write,path,tree_with(write,path,name,b"\n".join(merged)),"Merge","merge",(C,D))
    (path/".gitattributes").write_bytes(b"* diff=denied\n")
    git(path,"config","diff.denied.textconv","command-that-must-not-run")
    (path/"file0.txt").write_bytes(b"dirty worktree data")
    before=state(git,path)
    snapshot,rows=read(path,reader,M,name)
    assert snapshot.lines[0]=="\tstart"
    assert [row.raw_content for row in rows]==merged
    assert rows[0].oid==A and rows[0].author=="Автор" and rows[0].boundary
    assert rows[5].oid==B and rows[5].author=="Борис"
    assert rows[3].oid==C and rows[4].oid==D # both parents, not first-parent-only
    assert rows[1].number==2 and rows[2].number==3
    assert rows[0].authored_at.utcoffset().total_seconds()==10800
    assert not any(row.shallow for row in rows)
    assert state(git,path)==before


def test_actual_shallow_boundary_without_missing_parent_fetch(make_repo,git,tmp_path,reader):
    source=make_repo("source",commits=2)
    shallow=tmp_path/"shallow"
    GitRunner().run(["clone","--quiet","--depth=1",source.as_uri(),str(shallow)],
                    cwd=tmp_path,timeout=60)
    c=git(shallow,"rev-parse","HEAD").strip()
    parent=git(source,"rev-parse","HEAD^").strip()
    assert GitRunner().run(["cat-file","-t",parent],cwd=shallow,check=False).returncode!=0
    before=state(git,shallow)
    model,rows=read(shallow,reader,c,b"file0.txt")
    assert model.text=="0\n"
    assert len(rows)==1 and rows[0].oid==c and rows[0].shallow and rows[0].boundary
    with pytest.raises(HistoricalParentUnavailable):
        GitRepository(reader,shallow).get_commit_files(commit_hash=c,parent_hash=None,local_only=True)
    assert GitRunner().run(["cat-file","-t",parent],cwd=shallow,check=False).returncode!=0
    assert state(git,shallow)==before


def test_local_history_and_graph_file_list_read_without_optional_locks(make_repo,git,reader,monkeypatch):
    path=make_repo(commits=3)
    head=git(path,"rev-parse","HEAD").strip()
    parent=git(path,"rev-parse","HEAD^").strip()
    before=state(git,path)
    calls=[]
    original=reader.run_bytes
    def track(args,**kw):
        calls.append(tuple(args))
        return original(args,**kw)
    monkeypatch.setattr(reader,"run_bytes",track)
    repo=GitRepository(reader,path)
    history=repo.get_history(limit=2,skip=1,local_only=True)
    assert history[0].hash==parent
    changes=repo.get_commit_files(commit_hash=head,parent_hash=parent,local_only=True)
    assert changes and changes[0].raw_path==b"file2.txt"
    assert any("log" in args for args in calls) and any("--name-status" in args for args in calls)
    assert state(git,path)==before
