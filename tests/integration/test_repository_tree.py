"""Tree object reads, including names unavailable as ordinary Windows paths."""
import os
import pytest

from git_visualizer.infrastructure.git.git_errors import GitError, GitLocalReadUnavailable, GitReadLimitError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner


def oid(runner, path, *args, data=None):
    return runner.run(args, cwd=path, stdin_data=data).stdout.strip()


def mktree(runner, path, entries):
    data = b"".join(f"{mode} {kind} {object_id}\t".encode()+name+b"\0"
                    for mode,kind,object_id,name in entries)
    return oid(runner,path,"mktree","-z",data=data)


def commit(runner,path,tree,*parents):
    return oid(runner,path,"-c","user.name=Test","-c","user.email=test@example.com",
               "-c","commit.gpgsign=false","commit-tree",tree,
               *[part for parent in parents for part in ("-p",parent)],data=b"snapshot\n")


def state(git, path):
    return (git(path,"symbolic-ref","HEAD"),git(path,"rev-parse","HEAD"),
            git(path,"for-each-ref","--format=%(refname) %(objectname)"),
            (path/".git/index").read_bytes(),(path/".git/config").read_bytes(),
            (path/"file0.txt").read_bytes())


@pytest.fixture(params=["git","old"])
def reader(request):
    if request.param=="git":
        return GitRunner()
    old=os.environ.get("GIT_223_EXECUTABLE")
    if not old:
        pytest.skip("Set GIT_223_EXECUTABLE")
    return GitRunner(old)


def test_tree_empty_merge_names_mode_and_read_only(make_repo, git, reader):
    path=make_repo()
    write=GitRunner()
    root=git(path,"rev-parse","HEAD").strip()
    blob=oid(write,path,"hash-object","-w","--stdin",data=b"unchanged\n")
    link=oid(write,path,"hash-object","-w","--stdin",data=b"../../outside")
    empty=mktree(write,path,[])
    branch=mktree(write,path,[("100644","blob",blob,b"same")])
    top=mktree(write,path,[("040000","tree",branch,b"one"),("040000","tree",branch,b"two"),
             ("100644","blob",blob,b"[\tab]\n.txt"),("100755","blob",blob,b"-leading "),
             ("100644","blob",blob,b"bad\xff"),("100644","blob",blob,"bad\uFFFD".encode()),
             ("120000","blob",link,b"link"),("160000","commit",root,b"module")])
    zero=commit(write,path,empty)
    child=commit(write,path,top,root)
    merge=commit(write,path,top,root,child)
    (path/"file0.txt").write_bytes(b"dirty worktree\n")
    before=state(git,path)
    repo=GitRepository(reader,path)
    assert repo.list_tree(oid=zero,timeout=30)==()
    rows=repo.list_tree(oid=merge,timeout=30)
    assert rows==repo.list_tree(oid=child,timeout=30)
    by_name={e.raw_name:e for e in rows}
    assert by_name[b"[\tab]\n.txt"].name=="[\tab]\n.txt"
    assert not by_name[b"bad\xff"].addressable and by_name["bad\uFFFD".encode()].addressable
    assert by_name[b"module"].is_gitlink and by_name[b"module"].oid==root
    assert by_name[b"link"].is_link
    assert repo.read_blob(oid=link,max_bytes=100,timeout=30)==b"../../outside"
    assert by_name[b"one"].oid==by_name[b"two"].oid
    assert [e.name for e in repo.list_tree(oid=branch,timeout=30)]==["same"]
    assert state(git,path)==before


def test_wide_201_and_excess(make_repo,reader):
    path=make_repo()
    runner=GitRunner()
    blob=oid(runner,path,"hash-object","-w","--stdin",data=b"x")
    entries=[("100644","blob",blob,f"file{i:05d}".encode()) for i in range(10001)]
    repo=GitRepository(reader,path)
    t=mktree(runner,path,entries[:201])
    assert len(repo.list_tree(oid=t,timeout=30))==201
    t=mktree(runner,path,entries)
    with pytest.raises(GitReadLimitError) as e:
        repo.list_tree(oid=t,timeout=30)
    assert e.value.limit==10000


def test_old_git_partial_repo_is_blocked_without_object_access(make_repo, git, reader):
    path=make_repo()
    head=git(path,"rev-parse","HEAD").strip()
    git(path,"config","remote.origin.promisor","true")
    git(path,"config","remote.origin.partialclonefilter","blob:none")
    before=state(git,path)
    repo=GitRepository(reader,path)
    if "2.23." in reader.get_version().raw:
        with pytest.raises(GitLocalReadUnavailable):
            repo.list_tree(oid=head,timeout=30)
    else:
        assert repo.list_tree(oid=head,timeout=30)
    assert state(git,path)==before


def test_real_blobless_clone_never_fetches(make_repo, git, tmp_path, reader):
    source=make_repo("source")
    git(source,"config","uploadpack.allowFilter","true")
    target=tmp_path/"partial"
    current=GitRunner()
    current.run(["clone","--quiet","--no-checkout","--filter=blob:none",
                 source.as_uri(),str(target)],cwd=tmp_path,timeout=60)
    head=git(target,"rev-parse","HEAD").strip()
    blob=git(source,"rev-parse","HEAD:file0.txt").strip()
    def missing():
        return f"?{blob}" in git(target,"rev-list","--objects","HEAD","--missing=print")
    assert missing()
    packs=sorted(x.name for x in (target/".git/objects/pack").iterdir())
    before=(target/".git/config").read_bytes()
    repo=GitRepository(reader,target)
    with pytest.raises(GitError):
        repo.read_blob(oid=blob,max_bytes=100,timeout=30)
    # ls-tree -l may report an unavailable object rather than a complete level;
    # either way the missing bytes must never be fetched or substituted.
    try:
        repo.list_tree(oid=head,timeout=30)
    except GitError:
        pass
    assert missing() and packs==sorted(x.name for x in (target/".git/objects/pack").iterdir())
    assert before==(target/".git/config").read_bytes() and not (target/".git/index").exists()

def test_missing_child_tree_does_not_hide_sibling(make_repo, reader):
    path=make_repo()
    write=GitRunner()
    b=oid(write,path,"hash-object","-w","--stdin",data=b"other")
    missing="1"*40
    root=oid(write,path,"mktree","--missing","-z",data=(
        f"040000 tree {missing}\\tmissing\\0"
        f"100644 blob {b}\\tother\\0").encode().replace(b"\\t",b"\t").replace(b"\\0",b"\0"))
    repo=GitRepository(reader,path)
    entries=repo.list_tree(oid=root,timeout=30)
    assert [entry.name for entry in entries]==["missing","other"]
    with pytest.raises(GitError):
        repo.list_tree(oid=missing,timeout=30)
    assert entries[1].size==5
