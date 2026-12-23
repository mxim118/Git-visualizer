"""Real FR-BRANCH-15 operations only in isolated, local tmp_path repos."""

import pytest

from git_visualizer.application.errors import OperationWriteBlockedError
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.domain.models.operation import GitOperationKind
from .test_git_operations import commit_all,configure,make_factory


def get(path):
    f=make_factory()
    return RepositoryService(f).open_repository(path),BranchService(f),GitOperationService(f)


def setup(make_repo, git, *, conflict=False):
    p=make_repo()
    configure(git,p)
    git(p,"checkout","-q","-b","topic")
    (p/("file0.txt" if conflict else "topic.txt")).write_bytes(b"mine\n")
    top=commit_all(git,p,"local change")
    git(p,"branch","untouched",top)
    git(p,"checkout","-q","main")
    (p/"file0.txt").write_bytes(b"upstream\n")
    base=commit_all(git,p,"upstream")
    git(p,"checkout","-q","topic")
    return p,top,base


def test_divergence_direction_refs_and_config(make_repo,git):
    p,top,base=setup(make_repo,git)
    for key in ("rebase.updateRefs","rebase.autoStash","rebase.rebaseMerges"):
        git(p,"config",key,"true")
    r,s,_=get(p)
    expected=s.prepare_rebase(r,"refs/heads/main")
    assert expected.current=="topic" and expected.onto=="main" and expected.current_oid==top and expected.onto_oid==base
    s.start_rebase(r,expected)
    assert git(p,"symbolic-ref","HEAD").strip()=="refs/heads/topic"
    assert git(p,"rev-parse","HEAD^").strip()==git(p,"rev-parse","main").strip()==base
    assert git(p,"rev-parse","untouched").strip()==top and git(p,"rev-parse","HEAD").strip()!=top
    assert git(p,"show","HEAD:topic.txt")=="mine\n" and git(p,"show","HEAD:file0.txt")=="upstream\n"
    assert not git(p,"status","--porcelain")
    assert git(p,"config","rebase.updateRefs").strip()=="true"


def test_same_branch_unborn_and_source_tip_race(make_repo,git):
    p,top,base=setup(make_repo,git)
    r,s,_=get(p)
    with pytest.raises(ValueError):
        s.prepare_rebase(r,"refs/heads/topic")
    expected=s.prepare_rebase(r,"refs/heads/main")
    (p/"after").touch()
    new=commit_all(git,p,"unconfirmed change")
    with pytest.raises(ValueError):
        s.start_rebase(r,expected)
    assert git(p,"rev-parse","HEAD").strip()==new and git(p,"rev-parse","main").strip()==base
    git(p,"symbolic-ref","HEAD","refs/heads/unborn")
    with pytest.raises(ValueError):
        s.prepare_rebase(r,"refs/heads/main")


def test_ff_and_unnecessary_do_not_replay(make_repo,git):
    p=make_repo(commits=2)
    tip=git(p,"rev-parse","HEAD").strip()
    git(p,"branch","old","HEAD^")
    git(p,"branch","behind","HEAD^")
    r,s,_=get(p)
    noop=s.prepare_rebase(r,"refs/heads/old")
    assert noop.unnecessary
    before=git(p,"reflog","-1","--format=%gD:%gs")
    s.start_rebase(r,noop)
    assert git(p,"reflog","-1","--format=%gD:%gs")==before
    git(p,"checkout","-q","behind")
    r,s,_=get(p)
    ff=s.prepare_rebase(r,"refs/heads/main")
    assert ff.base_oid==ff.current_oid and not ff.unnecessary
    s.start_rebase(r,ff)
    assert git(p,"rev-parse","HEAD").strip()==tip and git(p,"symbolic-ref","HEAD").strip()=="refs/heads/behind"


@pytest.mark.parametrize("what",["current","onto","untracked","staged","unstaged","detached","operation","shallow"])
def test_stale_dirty_and_no_common_base(make_repo,git,what):
    p,top,base=setup(make_repo,git)
    git(p,"config","rebase.autoStash","true")
    r,s,_=get(p)
    preview=s.prepare_rebase(r,"refs/heads/main")
    if what=="onto":
        git(p,"update-ref","refs/heads/main",top)
    elif what=="current":
        git(p,"checkout","-q","untouched")
    elif what=="shallow":
        (p/".git/shallow").write_bytes((top+"\n"+base+"\n").encode("ascii"))
        assert git(p,"rev-parse","--is-shallow-repository").strip()=="true"
    elif what=="operation":
        (p/".git/MERGE_HEAD").write_text(base+"\n",encoding="ascii")
    elif what=="detached":
        git(p,"checkout","-q","--detach")
    else:
        f=p/("new" if what=="untracked" else "file0.txt")
        f.write_bytes(b"change")
        if what=="staged":
            git(p,"add","file0.txt")
    old=git(p,"reflog","-1","--format=%gD:%gs")
    with pytest.raises((ValueError,OperationWriteBlockedError)):
        s.start_rebase(r,preview)
    assert git(p,"rev-parse","HEAD").strip()==top and git(p,"reflog","-1","--format=%gD:%gs")==old
    assert not git(p,"stash","list")


@pytest.mark.parametrize("action",["continue","skip","abort"])
def test_conflict_managed_by_existing_operation_state(make_repo,git,action):
    p,top,base=setup(make_repo,git,conflict=True)
    r,s,op=get(p)
    start=s.prepare_rebase(r,"refs/heads/main")
    s.start_rebase(r,start)
    snap=op.get_snapshot(r)
    assert snap.state.kind is GitOperationKind.REBASE and snap.state.conflicted_paths==("file0.txt",)
    with pytest.raises(OperationWriteBlockedError):
        s.start_rebase(r,start)
    if action=="continue":
        (p/"file0.txt").write_bytes(b"resolved\n")
        op.mark_resolved(r,"file0.txt",expected_snapshot=snap)
        snap=op.get_snapshot(r)
    result=getattr(op,action+"_operation")(r,expected_kind=GitOperationKind.REBASE,expected_snapshot=snap)
    assert result.state is None
    assert git(p,"symbolic-ref","HEAD").strip()=="refs/heads/topic"
    assert git(p,"rev-parse","main").strip()==base and git(p,"rev-parse","untouched").strip()==top
    if action=="continue":
        assert git(p,"rev-parse","HEAD^").strip()==base and git(p,"show","HEAD:file0.txt")=="resolved\n"
    else:
        assert git(p,"rev-parse","HEAD").strip()==(top if action=="abort" else base)
