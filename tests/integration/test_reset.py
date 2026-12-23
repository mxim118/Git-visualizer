"""Real reset operations only inside make_repo (tmp_path)."""

import pytest

from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.infrastructure.git.git_errors import GitError
from .test_git_operations import commit_all, make_factory


def service(path):
    factory = make_factory()
    return RepositoryService(factory).open_repository(path), CommitService(factory)


@pytest.fixture
def layers(make_repo, git):
    path = make_repo()
    name = "-файл [ab].txt"
    for f in (name, "obstacle", "ignored"):
        (path/f).write_bytes(b"A")
    a = commit_all(git, path, "A")
    (path/".gitignore").write_text("ignored\n", encoding="utf-8")
    (path/name).write_bytes(b"B")
    (path/"obstacle").unlink()
    (path/"ignored").unlink()
    b = commit_all(git, path, "B")
    (path/name).write_bytes(b"I")
    git(path,"--literal-pathspecs","add","--",name)
    (path/name).write_bytes(b"W")
    (path/"obstacle").mkdir()
    (path/"obstacle"/"extra").write_bytes(b"unknown")
    (path/"ignored").write_bytes(b"private")
    (path/"keep").write_bytes(b"keep")
    return path, name, a, b


@pytest.mark.parametrize("mode,idx,working", [(ResetMode.SOFT,"I",b"W"),(ResetMode.MIXED,"A",b"W"),(ResetMode.HARD,"A",b"A")])
def test_three_layers_obstacles_and_reflog(layers, git, mode, idx, working):
    path, name, a, b = layers
    r,s = service(path)
    before = (path/".git/index").read_bytes()
    p = s.prepare_reset(r,a,mode)
    assert (path/".git/index").read_bytes() == before and p.branch == "main" and p.head == b
    s.reset(r,p,hard_word="HARD")
    assert git(path,"rev-parse","HEAD").strip() == a
    assert git(path,"show",":"+name) == idx and (path/name).read_bytes() == working
    if mode is ResetMode.HARD:
        assert (path/"obstacle").read_bytes() == (path/"ignored").read_bytes() == b"A"
    else:
        assert (path/"obstacle"/"extra").read_bytes() == b"unknown" and (path/"ignored").read_bytes() == b"private"
    assert (path/"keep").read_bytes() == b"keep" and git(path,"rev-parse","HEAD@{1}").strip() == b


@pytest.mark.parametrize("change", ["working", "index", "ignored", "membership", "branch", "nested", "flags"])
def test_stale_evidence_no_write(layers,git,change):
    path,name,a,b = layers
    r,s = service(path)
    mode = ResetMode.MIXED if change in ("index","flags") else ResetMode.HARD
    p = s.prepare_reset(r,a,mode)
    if change == "index":
        (path/name).write_bytes(b"II")
        git(path,"--literal-pathspecs","add","--",name)
        (path/name).write_bytes(b"W")
    elif change == "working":
        (path/name).write_bytes(b"X")
    elif change == "ignored":
        (path/"ignored").write_bytes(b"changed")
    elif change == "membership":
        (path/"obstacle"/"new").touch()
    elif change == "nested":
        (path/"obstacle"/".git").mkdir()
    elif change == "flags":
        git(path, "update-index", "--assume-unchanged", "--", "file0.txt")
    else:
        git(path,"checkout","-q","-b","other")
    with pytest.raises(ValueError):
        s.reset(r,p,hard_word="HARD")
    assert git(path,"rev-parse","HEAD").strip() == b and (path/"obstacle"/"extra").is_file()


@pytest.mark.parametrize("mode", list(ResetMode))
def test_same_head(layers,git,mode):
    path,name,_,b=layers
    r,s=service(path)
    p=s.prepare_reset(r,b,mode)
    if mode is ResetMode.SOFT:
        with pytest.raises(ValueError):
            s.reset(r,p)
    else:
        if mode is ResetMode.HARD:
            with pytest.raises(ValueError):
                s.reset(r,p,hard_word="hard")
            assert (path/name).read_bytes() == b"W"
        s.reset(r,p,hard_word="HARD")
        assert git(path,"show",":"+name) == "B"
        assert (path/name).read_bytes() == (b"B" if mode is ResetMode.HARD else b"W")


def test_guard_target_and_lock(layers,git):
    path,name,a,b=layers
    r,s=service(path)
    with pytest.raises((ValueError,GitError)):
        s.prepare_reset(r,git(path,"rev-parse","HEAD^{tree}").strip(),ResetMode.MIXED)
    p=s.prepare_reset(r,a,ResetMode.MIXED)
    (path/".git/index.lock").touch()
    with pytest.raises(GitError):
        s.reset(r,p)
    assert (path/".git/index.lock").is_file() and git(path,"rev-parse","HEAD").strip()==b
    (path/".git/index.lock").unlink()
    (path/".git/MERGE_HEAD").write_text(a+"\n",encoding="ascii")
    with pytest.raises(ValueError):
        s.reset(r,p)
    assert git(path,"rev-parse","HEAD").strip()==b


def test_detached_and_unborn(make_repo,git):
    path=make_repo()
    a=git(path,"rev-parse","HEAD").strip()
    git(path,"checkout","--detach","-q")
    for p in (path,make_repo("unborn",commits=0)):
        r,s=service(p)
        with pytest.raises(ValueError):
            s.prepare_reset(r,a,ResetMode.MIXED)


def test_root_merge_and_side_target(make_repo,git):
    path=make_repo()
    root=git(path,"rev-parse","HEAD").strip()
    git(path,"checkout","-q","-b","side")
    (path/"side").touch()
    side=commit_all(git,path,"side")
    git(path,"checkout","-q","main")
    (path/"main").touch()
    commit_all(git,path,"main")
    git(path,"-c","user.name=Test","-c","user.email=test@example.com","merge","--no-ff","--no-edit","side")
    merge=git(path,"rev-parse","HEAD").strip()
    r,s=service(path)
    for oid in (root,merge,side):
        s.reset(r,s.prepare_reset(r,oid,ResetMode.MIXED))
        assert git(path,"rev-parse","HEAD").strip()==oid
        assert git(path,"symbolic-ref","HEAD").strip()=="refs/heads/main"


@pytest.mark.parametrize("mode", list(ResetMode))
def test_initialized_dirty_submodule_never_recurses(make_repo,git,mode):
    path=make_repo()
    sub=make_repo("repo/module")
    sha=git(sub,"rev-parse","HEAD").strip()
    (path/".gitmodules").write_text('[submodule "module"]\n path = module\n url = ../module\n',encoding="utf-8")
    git(path,"config","submodule.module.url","../module")
    git(path,"config","submodule.module.active","true")
    a=commit_all(git,path,"old submodule ref")
    (sub/"file0.txt").write_bytes(b"second")
    tip=commit_all(git,sub,"second")
    commit_all(git,path,"new submodule ref")
    (sub/"file0.txt").write_bytes(b"dirty")
    git(path,"config","submodule.recurse","true")
    r,s=service(path)
    p=s.prepare_reset(r,a,mode)
    s.reset(r,p,hard_word="HARD")
    assert (sha if mode is not ResetMode.SOFT else tip) in git(path,"ls-files","--stage","module")
    assert git(sub,"rev-parse","HEAD").strip()==tip and (sub/"file0.txt").read_bytes()==b"dirty"
    assert git(path,"config","submodule.recurse").strip()=="true"
