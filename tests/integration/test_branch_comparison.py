"""Real branch-tip resolution and two-tree diffs on both supported Git versions."""
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.branch import BranchTip
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import (
    BranchPairUnavailable, GitReadLimitError, GitLocalReadUnavailable,
)
from .test_repository_tree import mktree, oid, reader, commit
from .test_side_by_side import contents

RA,RB,RC="refs/heads/topic","refs/remotes/origin/topic","refs/remotes/other/topic"


def frozen(git,path):
    return ((path/".git/HEAD").read_bytes(),git(path,"for-each-ref","--format=%(refname) %(objectname)"),
            (path/".git/index").read_bytes(),(path/".git/config").read_bytes(),
            (path/"file0.txt").read_bytes())


def setup(path,r):
    factory=lambda _:GitRepository(r,path)
    return SimpleNamespace(path=path), BranchService(factory), DiffService(factory)


def compare(repo,branches,diffs,refs):
    a,b=branches.resolve_branch_pair(repo,refs=refs,timeout=60)
    return diffs.compare_branch_tips(repo,BranchTip(ref_name=refs[0],hash=a),
                                    BranchTip(ref_name=refs[1],hash=b),timeout=60)


def refs(git,path,a,b,c):
    for ref,object_id in ((RA,a),(RB,b),(RC,c),("refs/heads/identical",a),("refs/heads/origin/topic",c)):
        git(path,"update-ref",ref,object_id)
    git(path,"symbolic-ref","refs/remotes/origin/HEAD",RB)


def test_divergence_direct_reverse_detached_exact_names_fixed_tips(make_repo,git,reader,monkeypatch):
    path=make_repo();write=GitRunner()
    root=commit(write,path,contents(write,path,{b"base.txt":b"root\n",b"shared.txt":b"initial\n"}))
    a=commit(write,path,contents(write,path,{b"base.txt":b"root\n",b"only-a.txt":b"A\n",b"shared.txt":b"from A\n"}),root)
    b=commit(write,path,contents(write,path,{b"base.txt":b"root\n",b"only-b.txt":b"B\n",b"shared.txt":b"from B\n"}),root)
    c=commit(write,path,contents(write,path,{b"shared.txt":b"replacement\n"})) # unrelated
    refs(git,path,a,b,c)
    git(path,"switch","--detach","HEAD")
    (path/"file0.txt").write_bytes(b"dirty worktree data")
    initial=frozen(git,path)
    repo,branches,diffs=setup(path,reader)
    calls=[];read=reader.run_bytes
    def track(args,**kw):
        calls.append(tuple(args))
        return read(args,**kw)
    monkeypatch.setattr(reader,"run_bytes",track)
    result=compare(repo,branches,diffs,(RA,RB))
    assert (result.base.hash,result.target.hash)==(a,b)
    files={f.change.path:f for f in result.comparison.files}
    assert files["only-a.txt"].change.change_type is FileChangeType.DELETED
    assert files["only-b.txt"].change.change_type is FileChangeType.ADDED
    assert files["shared.txt"].additions==files["shared.txt"].deletions==1
    # A...B would compare from root and omit deletion of only-a.txt.
    assert "only-a.txt" not in git(path,"diff","--name-only",a+"..."+b,"--")
    reverse=compare(repo,branches,diffs,(RB,RA))
    assert {f.change.path:f.change.change_type for f in reverse.comparison.files}["only-a.txt"] is FileChangeType.ADDED
    assert branches.resolve_branch_pair(repo,refs=("refs/heads/origin/topic",RB),timeout=60)==(c,b)
    unrelated=compare(repo,branches,diffs,(RA,RC))
    assert unrelated.comparison.summary.changed_files>0
    assert any("for-each-ref" in args for args in calls)
    assert frozen(git,path)==initial

    # A ref can move or disappear while this comparison is open. The
    # selected file still reads exactly the earlier OIDs.
    git(path,"update-ref",RB,c)
    changed=frozen(git,path)
    calls.clear()
    detail=diffs.get_comparison_diff(repo,result.base,result.target,files["shared.txt"].change)
    assert detail.base_commit_hash==a and detail.side_by_side.target_oid==b
    assert "+from B" in detail.text and "+replacement" not in detail.text
    assert not any("for-each-ref" in args for args in calls)
    assert frozen(git,path)==changed
    repeated=compare(repo,branches,diffs,(RA,RB))
    assert repeated.target.hash==c
    git(path,"update-ref","-d",RB)
    with pytest.raises(BranchPairUnavailable):
        compare(repo,branches,diffs,(RA,RB))
    with pytest.raises(BranchPairUnavailable):
        compare(repo,branches,diffs,(RA,"refs/remotes/origin/HEAD"))


def test_identical_oid_and_identical_trees_and_symbolic_alias(make_repo,git,reader,monkeypatch):
    path=make_repo();write=GitRunner();tree=contents(write,path,{b"x":b"text\n"})
    a=commit(write,path,tree)
    b=commit(write,path,tree,a) # different OID, same tree
    refs(git,path,a,b,a)
    repo,branches,diffs=setup(path,reader)
    calls=[];run=reader.run_bytes
    monkeypatch.setattr(reader,"run_bytes",lambda args,**kw:(calls.append(tuple(args)),run(args,**kw))[1])
    literal_unicode="refs/heads/valid\ufffd"
    git(path,"update-ref",literal_unicode,a)
    branch=next(item for item in GitRepository(reader,path).get_branches()
                if item.ref_name==literal_unicode)
    assert branch.is_comparable and branch.raw_ref_name==literal_unicode.encode()
    same=compare(repo,branches,diffs,(RA,branch.ref_name))
    assert same.base.hash==same.target.hash==a and not same.comparison.files
    assert not any("diff" in args for args in calls)
    calls.clear()
    equal=compare(repo,branches,diffs,(RA,RB))
    assert equal.base.hash!=equal.target.hash and not equal.comparison.files
    assert sum("diff" in args for args in calls)==2
    with pytest.raises(BranchPairUnavailable):
        compare(repo,branches,diffs,(RA,"refs/remotes/origin/HEAD"))
    # Remote-tracking refs need not be real remote configurations or commits.
    blob=oid(write,path,"hash-object","-w","--stdin",data=b"not a commit\n")
    git(path,"update-ref",RC,blob)
    with pytest.raises(BranchPairUnavailable):
        compare(repo,branches,diffs,(RA,RC))


def test_exact_rc_t_binary_and_raw_paths(make_repo,git,reader):
    path=make_repo();write=GitRunner()
    rename=oid(write,path,"hash-object","-w","--stdin",data=b"renamed content\n")
    copy=oid(write,path,"hash-object","-w","--stdin",data=b"copied content\n")
    typ=oid(write,path,"hash-object","-w","--stdin",data=b"ordinary file\n")
    target=oid(write,path,"hash-object","-w","--stdin",data=b"relative-target")
    binary=oid(write,path,"hash-object","-w","--stdin",data=b"\0\xff")
    text=oid(write,path,"hash-object","-w","--stdin",data=b"new text\n")
    oldname=b"old [ab]\t\n.txt";newname=b"new [ab]\t\n.txt"
    a_tree=mktree(write,path,[("100644","blob",rename,oldname),("100644","blob",copy,b"source.txt"),
                             ("100644","blob",typ,b"typed")])
    b_tree=mktree(write,path,[("100644","blob",rename,newname),("100644","blob",copy,b"source.txt"),
                             ("100644","blob",copy,b"copy.txt"),("120000","blob",target,b"typed"),
                             ("100644","blob",binary,b"binary.bin"),("100644","blob",text,b"bad\xff"),
                             ("100644","blob",text,"bad\ufffd".encode())])
    a=commit(write,path,a_tree);b=commit(write,path,b_tree,a)
    refs(git,path,a,b,a)
    before=frozen(git,path);repo,branches,diffs=setup(path,reader)
    result=compare(repo,branches,diffs,(RA,RB))
    files={f.change.raw_path:f for f in result.comparison.files}
    assert files[newname].change.change_type is FileChangeType.RENAMED
    assert files[newname].change.raw_old_path==oldname
    assert files[b"copy.txt"].change.change_type is FileChangeType.COPIED
    assert files[b"copy.txt"].change.raw_old_path==b"source.txt"
    assert files[b"typed"].change.change_type is FileChangeType.TYPE_CHANGED
    assert files[b"binary.bin"].is_binary and files[b"binary.bin"].additions is None
    # Git may classify identical new blobs as copies depending on source;
    # either way the exact raw path is retained independently.
    assert b"bad\xff" in files and "bad\ufffd".encode() in files
    with pytest.raises(ValueError):
        diffs.get_comparison_diff(repo,result.base,result.target,files[b"bad\xff"].change)
    real=diffs.get_comparison_diff(repo,result.base,result.target,files["bad\ufffd".encode()].change)
    assert "new text" in real.text
    assert frozen(git,path)==before


def test_real_file_limit_rejects_entire_comparison(make_repo,git,reader,monkeypatch):
    path=make_repo();write=GitRunner()
    blob=oid(write,path,"hash-object","-w","--stdin",data=b"same\n")
    a=commit(write,path,mktree(write,path,[]))
    tree=mktree(write,path,[("100644","blob",blob,f"file{i:05}.txt".encode()) for i in range(10_001)])
    b=commit(write,path,tree,a)
    refs(git,path,a,b,a)
    before=frozen(git,path);repo,branches,diffs=setup(path,reader)
    calls=[];run=reader.run_bytes
    monkeypatch.setattr(reader,"run_bytes",lambda args,**kw:(calls.append(tuple(args)),run(args,**kw))[1])
    with pytest.raises(GitReadLimitError) as caught:
        compare(repo,branches,diffs,(RA,RB))
    assert (caught.value.limit,caught.value.unit)==(10000,"files")
    assert not any("--numstat" in args for args in calls)
    assert frozen(git,path)==before


def test_local_only_guard_for_branch_resolution_and_comparison(make_repo,git,reader):
    path=make_repo();write=GitRunner()
    a=commit(write,path,contents(write,path,{b"x":b"a\n"}))
    b=commit(write,path,contents(write,path,{b"x":b"b\n"}),a)
    refs(git,path,a,b,a);repo,branches,diffs=setup(path,reader)
    result=compare(repo,branches,diffs,(RA,RB))
    assert result.comparison.summary.changed_files==1
    git(path,"config","remote.origin.promisor","true")
    before=frozen(git,path)
    modern=reader.run(["--no-lazy-fetch","--version"],cwd=path,check=False).returncode==0
    if modern:
        assert compare(repo,branches,diffs,(RA,RB)).comparison.summary.changed_files==1
    else:
        with pytest.raises(GitLocalReadUnavailable):
            compare(repo,branches,diffs,(RA,RB))
        with pytest.raises(GitLocalReadUnavailable):
            diffs.compare_branch_tips(repo,result.base,result.target)
    assert frozen(git,path)==before
