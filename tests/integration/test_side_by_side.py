"""Real local Git tree diffs, both Git 2.56 and minimum 2.23."""
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import FileChange
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import HistoricalParentUnavailable, GitLocalReadUnavailable
from .test_repository_tree import mktree, oid, reader, state, commit


def contents(r,path, entries):
    return mktree(r,path,[("100644","blob",oid(r,path,"hash-object","-w","--stdin",data=data),name)
                          for name,data in entries.items()])


def subject(h,*parents):
    return SimpleNamespace(hash=h,parent_hashes=parents)


def setup(path,r):
    return SimpleNamespace(path=path),DiffService(lambda _:GitRepository(r,path))


def test_root_merge_and_unrelated_ab_literal_paths(make_repo,git,reader):
    path=make_repo()
    write=GitRunner()
    name="файл [ab]\t\n.txt".encode()
    original=b"first\r\nold\nlast"
    modified=b"first\r\nnew\nmore\nlast"
    root=commit(write,path,contents(write,path,{name:original,b"a.txt":b"ignore\n"}))
    first=commit(write,path,contents(write,path,{name:modified,b"a.txt":b"ignore\n"}),root)
    other=commit(write,path,contents(write,path,{name:b"opposite\n",b"a.txt":b"ignore\n"}))
    merged=commit(write,path,contents(write,path,{name:b"merge\n"}),first,other)
    before=state(git,path)
    repo,svc=setup(path,reader)
    root_file=next(c for c in svc.get_commit_files(repo,subject(root)) if c.raw_path==name)
    root_diff=svc.get_file_diff(repo,subject(root),root_file)
    assert root_diff.base_commit_hash is None and root_diff.side_by_side.reason is None
    assert [r.right.text for r in root_diff.side_by_side.rows if r.right]==["first\r","old","last"]
    assert all(r.left is None for r in root_diff.side_by_side.rows)
    diff=svc.get_file_diff(repo,subject(first,root),FileChange(path=name.decode(),change_type=FileChangeType.MODIFIED,raw_path=name))
    assert diff.side_by_side.reason is None
    assert [r.right.text for r in diff.side_by_side.rows if r.right]==["first\r","new","more","last"]
    assert diff.side_by_side.rows[-1].right.no_final_lf and diff.side_by_side.rows[-1].left.no_final_lf
    merge_diff=svc.get_file_diff(repo,subject(merged,first,other),FileChange(path=name.decode(),change_type=FileChangeType.MODIFIED,raw_path=name))
    assert merge_diff.base_commit_hash==first and merge_diff.side_by_side.reason is None
    compared=svc.compare_commits(repo,subject(other),subject(first,root))
    change=next(c.change for c in compared.files if c.change.raw_path==name)
    ab=svc.get_comparison_diff(repo,subject(other),subject(first,root),change)
    assert ab.side_by_side.reason is None and ab.base_commit_hash==other
    assert ab.side_by_side.rows[1].left.text=="opposite"
    assert ab.side_by_side.target_oid==first
    assert state(git,path)==before


@pytest.mark.parametrize("kind", [FileChangeType.COPIED,FileChangeType.RENAMED])
def test_rc_exact_selected_pair_and_pure_fallback(make_repo,git,reader,kind):
    path=make_repo()
    write=GitRunner()
    original=b"".join(f"line {i:02} some content\n".encode() for i in range(40))
    changed=original.replace(b"line 20 some content",b"line 20 changed")
    old=b"old [ab].txt"; new=b"new [ab].txt"
    root=commit(write,path,contents(write,path,{old:original}))
    keep={old:original} if kind is FileChangeType.COPIED else {}
    edit=commit(write,path,contents(write,path,{**keep,new:changed}),root)
    pure=commit(write,path,contents(write,path,{**keep,new:original}),root)
    before=state(git,path);repo,svc=setup(path,reader)
    for h,reason in [(edit,None),(pure,"no_hunks")]:
        target=subject(h,root);base=subject(root)
        file=next(c for c in svc.get_commit_files(repo,target) if c.raw_path==new)
        assert file.change_type is kind and file.raw_old_path==old
        diff=svc.get_file_diff(repo,target,file)
        assert diff.side_by_side.reason==reason and diff.side_by_side.old_path==old.decode()
        assert ("copy from" if kind is FileChangeType.COPIED else "rename from") in diff.text
        c=next(f.change for f in svc.compare_commits(repo,base,target).files if f.change.path==new.decode())
        ab=svc.get_comparison_diff(repo,base,target,c)
        assert ab.side_by_side.reason==reason
        if reason is None:
            rows=ab.side_by_side.rows
            assert any(r.left and r.right and r.left.number==21 and r.right.number==21 and
                       r.left.text!=r.right.text for r in rows)
    assert state(git,path)==before


def test_multi_file_copy_does_not_invent_empty_base(make_repo,git,reader):
    path=make_repo();write=GitRunner()
    original=b"".join(f"line {i:02}\n".encode() for i in range(20))
    old=b"old.txt";new=b"copy.txt"
    root=commit(write,path,contents(write,path,{old:original}))
    child=commit(write,path,contents(write,path,{old:original+b"extra\n",new:original}),root)
    repo,svc=setup(path,reader)
    file=next(c for c in svc.get_commit_files(repo,subject(child,root)) if c.raw_path==new)
    assert file.change_type is FileChangeType.COPIED
    diff=svc.get_file_diff(repo,subject(child,root),file)
    assert diff.text.count("diff --git ")==2 and diff.side_by_side.reason=="ambiguous"
    assert not diff.side_by_side.rows


def test_shallow_parent_not_empty_even_when_log_hides_it(make_repo,git,tmp_path,reader):
    source=make_repo("source",commits=2)
    shallow=tmp_path/"shallow"
    GitRunner().run(["clone","--quiet","--depth=1",source.as_uri(),str(shallow)],cwd=tmp_path,timeout=60)
    c=git(shallow,"rev-parse","HEAD").strip()
    parent=git(source,"rev-parse","HEAD^").strip()
    before=state(git,shallow); repo,svc=setup(shallow,reader)
    # The existing shallow file history remains readable on the tested Git:
    # it is the historical diff of the boundary, not the history, that refuses
    # to present an unavailable parent as an empty tree.
    page=HistoryService(lambda _:GitRepository(reader,shallow)).get_file_history(
        repo,start_commit_hash=c,path="file1.txt")
    assert len(page.entries)==1 and not page.has_more
    with pytest.raises(HistoricalParentUnavailable):
        svc.get_file_diff(repo,subject(c),FileChange(path="file1.txt",change_type=FileChangeType.ADDED))
    with pytest.raises(HistoricalParentUnavailable):
        svc.get_commit_files(repo,subject(c))
    assert GitRunner().run(["cat-file","-t",parent],cwd=shallow,check=False).returncode!=0
    assert state(git,shallow)==before


def test_binary_truncation_and_local_only_guard(make_repo,git,reader,monkeypatch):
    path=make_repo();write=GitRunner()
    root=commit(write,path,contents(write,path,{b"b.bin":b"\x00\x01",b"long.txt":b"long line\n"*100}))
    repo,svc=setup(path,reader)
    calls=[];read=reader.run_bytes
    def track(args,**kw):
        calls.append(tuple(args))
        return read(args,**kw)
    monkeypatch.setattr(reader,"run_bytes",track)
    changes=svc.get_commit_files(repo,subject(root))
    binary=svc.get_file_diff(repo,subject(root),next(c for c in changes if c.path=="b.bin"))
    assert binary.is_binary and binary.side_by_side.reason=="binary"
    small=DiffService(lambda _:GitRepository(reader,path),max_diff_chars=80)
    long=small.get_file_diff(repo,subject(root),next(c for c in changes if c.path=="long.txt"))
    assert long.is_truncated and long.text and long.side_by_side.reason=="truncated"
    assert any("diff-tree" in a for a in calls)
    git(path,"config","remote.origin.promisor","true")
    before=state(git,path)
    if "--no-lazy-fetch" in calls[-1]:
        assert svc.get_file_diff(repo,subject(root),next(c for c in changes if c.path=="long.txt")).side_by_side.reason is None
    else:
        with pytest.raises(GitLocalReadUnavailable):
            svc.get_file_diff(repo,subject(root),next(c for c in changes if c.path=="long.txt"))
    assert state(git,path)==before
