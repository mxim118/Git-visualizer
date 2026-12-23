"""Lease writes use a private tmp_path bare remote and two separate local clones."""

import pytest

from git_visualizer.domain.models.lease import LeasePushOutcome as Outcome
from git_visualizer.infrastructure.git.git_repository import GitRepository
from .test_remote_operations import (make_seed_with_bare_remote,clone_local,configure_author,
    commit_file,rev,open_repository,remote_service)


def pair(tmp_path,git,make_repo):
    seed,bare=make_seed_with_bare_remote(tmp_path,git,make_repo)
    a=rev(git,seed,"HEAD")
    b=commit_file(git,seed,"old remote","published old tip")
    git(seed,"push","-q","origin","main")
    git(bare,"update-ref","refs/heads/other",a)
    local=clone_local(tmp_path,git,bare)
    peer=tmp_path/"peer"
    git(tmp_path,"clone","-q","-b","main",str(bare),str(peer))
    configure_author(git,peer)
    return local,peer,bare,a,b


def refs(git,p):
    return dict(line.split(" ",1) for line in git(p,"for-each-ref","--format=%(refname) %(objectname)").splitlines())


def test_unicode_slash_target_and_dirty_tree_preserved(tmp_path,git,make_repo):
    local,_,bare,_,old=pair(tmp_path,git,make_repo)
    name="имя/ветка"
    git(local,"push","-q","origin",old+":refs/heads/"+name)
    git(local,"branch","--set-upstream-to=origin/"+name,"main")
    c=commit_file(git,local,"other","new tip")
    (local/"file0.txt").write_bytes(b"dirty")
    (local/"untracked").touch()
    before=refs(git,bare)
    r,s,p=start(local,git)
    assert p.branch==name and p.expected_oid==old
    assert s.send_lease(r,p,typed_branch=name) is Outcome.UPDATED
    assert refs(git,bare)=={**before,"refs/heads/"+name:c}
    assert (local/"file0.txt").read_bytes()==b"dirty" and (local/"untracked").is_file()


def start(local,git,branch="main"):
    r=open_repository(local);s=remote_service()
    return r,s,s.prepare_lease(r,"refs/heads/"+branch)


@pytest.mark.parametrize("rewrite",[False,True])
def test_updated_only_one_ref_and_no_tags(tmp_path,git,make_repo,rewrite):
    local,_,bare,a,b=pair(tmp_path,git,make_repo)
    branch="main"
    if rewrite:
        branch="перенос"
        git(local,"checkout","-q","-b",branch,a)
        git(local,"branch","--set-upstream-to=origin/main",branch)
    c=commit_file(git,local,"local","new tip")
    git(local,"tag","-a","not-pushed","-m","local tag")
    git(local,"config","push.followTags","true")
    before=refs(git,bare)
    r,s,p=start(local,git,branch)
    assert (p.remote,p.branch,p.expected_oid,p.source_oid)==("origin","main",b,c)
    assert s.send_lease(r,p,typed_branch="main") is Outcome.UPDATED
    assert refs(git,bare)=={**before,"refs/heads/main":c} and rev(git,local,"HEAD")==c
    assert git(local,"config","push.followTags").strip()=="true"


@pytest.mark.parametrize("case",["equal","stale_equal","stale","deleted"])
def test_competitor_and_neutral_outcome(tmp_path,git,make_repo,case):
    local,peer,bare,_,b=pair(tmp_path,git,make_repo)
    if case!="equal":
        c=commit_file(git,local,"local","C")
    else:
        c=b
    r,s,p=start(local,git)
    if case=="stale_equal":
        git(peer,"fetch","-q",str(local),"refs/heads/main")
        git(peer,"push","-q","origin",c+":refs/heads/main")
    elif case=="stale":
        commit_file(git,peer,"peer","D")
        git(peer,"push","-q","origin","main")
    elif case=="deleted":
        git(bare,"update-ref","-d","refs/heads/main",b)
    before=refs(git,bare)
    assert rev(git,local,"refs/remotes/origin/main")==b
    if case in ("equal","stale_equal"):
        assert s.send_lease(r,p,typed_branch="main") is Outcome.UP_TO_DATE
    else:
        with pytest.raises(ValueError,match="lease"):
            s.send_lease(r,p,typed_branch="main")
    assert refs(git,bare)==before


@pytest.mark.parametrize("change",["tracking","source","config","mirror","local","missing","pushurls","fetchurls","ambiguous","same_remote_overlap","push_override","missing_tracking","symbolic_tracking","noncommit_tracking","typed"])
def test_preflight_guards_before_transport(tmp_path,git,make_repo,monkeypatch,change):
    local,_,bare,a,b=pair(tmp_path,git,make_repo)
    r,s,p=start(local,git)
    before=refs(git,bare)
    if change=="tracking":
        git(local,"update-ref","refs/remotes/origin/main",a)
    elif change=="source":
        commit_file(git,local,"another","source advanced")
    elif change=="config":
        git(local,"config","remote.origin.pushurl",str(bare.parent/"different.git"))
    elif change=="mirror":
        git(local,"config","remote.origin.mirror","true")
    elif change=="local":
        git(local,"config","branch.main.remote",".")
    elif change=="missing":
        git(local,"branch","--unset-upstream","main")
    elif change=="symbolic_tracking":
        git(local,"symbolic-ref","refs/remotes/origin/main","refs/remotes/origin/other")
    elif change=="noncommit_tracking":
        git(local,"update-ref","refs/remotes/origin/main",rev(git,local,"HEAD^{tree}"))
    elif change=="push_override":
        git(local,"config","branch.main.pushRemote","different")
    elif change=="missing_tracking":
        git(local,"update-ref","-d","refs/remotes/origin/main",b)
    elif change=="pushurls":
        for _ in range(2):
            git(local,"config","--add","remote.origin.pushurl",str(bare))
    elif change=="fetchurls":
        git(local,"config","--add","remote.origin.url",str(bare))
    elif change=="ambiguous":
        git(local,"config","--add","remote.second.fetch","+refs/heads/*:refs/remotes/origin/*")
    elif change=="same_remote_overlap":
        git(local,"config","--add","remote.origin.fetch","refs/heads/main:refs/remotes/origin/alias")
    def unexpected(*args,**kwargs):
        pytest.fail("transport started")
    monkeypatch.setattr(GitRepository,"push_with_lease",unexpected)
    with pytest.raises(ValueError):
        s.send_lease(r,p,typed_branch=" main" if change=="typed" else "main")
    assert refs(git,bare)==before
