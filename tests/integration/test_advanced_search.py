"""Real Git filters and immutable branch-bound pages on Git 2.56 and 2.23."""
from datetime import date
import os
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.history_service import (
    HistoryService, prepare_search_query, search_date_bounds,
)
from git_visualizer.domain.models.search import SearchFilters
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import BranchPairUnavailable, GitLocalReadUnavailable
from .test_repository_tree import mktree, oid, reader
from .test_branch_comparison import frozen

DAY=date(2024,5,6)
BRANCH="refs/heads/filtered"
PAGED="refs/heads/paged"


def service(path,r):
    return SimpleNamespace(path=path), HistoryService(lambda _:GitRepository(r,path))


def commit_at(write,path,monkeypatch,tree,stamp,message,*,parents=(),author="Борис",
              email="boris@example.invalid",committer="Clock"):
    for name,value in {
        "GIT_AUTHOR_NAME":author,"GIT_AUTHOR_EMAIL":email,
        "GIT_COMMITTER_NAME":committer,"GIT_COMMITTER_EMAIL":"clock@example.invalid",
        "GIT_AUTHOR_DATE":f"@{stamp-3*86400} +0000","GIT_COMMITTER_DATE":f"@{stamp} +0000",
    }.items():
        monkeypatch.setenv(name,value)
    return oid(write,path,"-c","commit.gpgsign=false","commit-tree",tree,
               *[part for parent in parents for part in ("-p",parent)],
               data=message.encode("utf-8")+b"\n")


def test_combined_filters_author_not_committer_dates_and_foreign_tag(make_repo,git,reader,monkeypatch):
    path=make_repo();write=GitRunner()
    since,until=search_date_bounds(DAY,DAY);tree=mktree(write,path,[])
    msg="MIX[x]. \\E literal"
    low_out=commit_at(write,path,monkeypatch,tree,since-1,msg)
    lower=commit_at(write,path,monkeypatch,tree,since,msg,parents=(low_out,))
    wrong_author=commit_at(write,path,monkeypatch,tree,since+10,msg,parents=(lower,),
                           author="Someone Else",email="someone@example.invalid",committer="Борис")
    unicode_msg="Кириллица \\E *."
    # Git 2.23 commit-tree trims a trailing dot from an author name. Keep the
    # literal regex metacharacters inside the name so both fixture writers
    # create the intended searchable text, then verify the actual metadata.
    by_email=commit_at(write,path,monkeypatch,tree,since+20,unicode_msg,parents=(wrong_author,),
                       author="Name [literal]. Tail",email="author+edge@example.invalid")
    assert git(path,"show","-s","--format=%an",by_email).strip()=="Name [literal]. Tail"
    regex_distractor=commit_at(write,path,monkeypatch,tree,since+30,unicode_msg,parents=(by_email,),
                               author="Name lX",email="other@example.invalid")
    upper=commit_at(write,path,monkeypatch,tree,until,msg,parents=(regex_distractor,))
    high_out=commit_at(write,path,monkeypatch,tree,until+1,msg,parents=(upper,))
    unrelated=commit_at(write,path,monkeypatch,tree,since+40,msg)
    git(path,"update-ref",BRANCH,high_out)
    git(path,"update-ref","refs/remotes/origin/filtered",high_out)
    git(path,"symbolic-ref","refs/remotes/origin/HEAD","refs/remotes/origin/filtered")
    git(path,"tag","foreign",unrelated)
    (path/"file0.txt").write_bytes(b"dirty worktree data")
    before=frozen(git,path);repo,svc=service(path,reader)
    query=svc.prepare_advanced_search(repo,SearchFilters(text="mix[x]. \\E",author="БОРИС",
                                      date_from=DAY,date_to=DAY,branch_ref=BRANCH))
    page=svc.search_commits(repo,query=query)
    assert [c.hash for c in page.commits]==[upper,lower]
    assert int(page.commits[-1].committed_at.timestamp())==since
    assert int(page.commits[0].committed_at.timestamp())==until
    assert all(int(c.authored_at.timestamp()) < since for c in page.commits)
    assert query.branch_oid==high_out and not page.has_more

    # Both text filters have to be literal in the one Unicode PCRE mode.
    q=svc.prepare_advanced_search(repo,SearchFilters(text="КИРИЛЛИЦА \\E",author="name [literal].",
                                    branch_ref="refs/remotes/origin/filtered"))
    assert [c.hash for c in svc.search_commits(repo,query=q).commits]==[by_email]
    author=svc.prepare_advanced_search(repo,SearchFilters(author="AUTHOR+EDGE@EXAMPLE.INVALID",branch_ref=BRANCH))
    assert [c.hash for c in svc.search_commits(repo,query=author).commits]==[by_email]
    date_only=svc.prepare_advanced_search(repo,SearchFilters(date_from=DAY,date_to=DAY,branch_ref=BRANCH))
    assert {c.hash for c in svc.search_commits(repo,query=date_only).commits}=={
        lower,wrong_author,by_email,regex_distractor,upper}
    lo=svc.prepare_advanced_search(repo,SearchFilters(date_from=DAY,branch_ref=BRANCH))
    assert high_out in {c.hash for c in svc.search_commits(repo,query=lo).commits}
    assert low_out not in {c.hash for c in svc.search_commits(repo,query=lo).commits}
    hi=svc.prepare_advanced_search(repo,SearchFilters(date_to=DAY,branch_ref=BRANCH))
    assert low_out in {c.hash for c in svc.search_commits(repo,query=hi).commits}
    assert high_out not in {c.hash for c in svc.search_commits(repo,query=hi).commits}
    branch_only=svc.prepare_advanced_search(repo,SearchFilters(branch_ref=BRANCH))
    assert len(svc.search_commits(repo,query=branch_only).commits)==7
    assert unrelated not in {c.hash for c in svc.search_commits(repo,query=branch_only).commits}
    global_query=prepare_search_query("mix[x]. \\E",author="борис",date_from=DAY,date_to=DAY)
    assert {c.hash for c in svc.search_commits(repo,query=global_query).commits}=={lower,upper,unrelated}
    assert not svc.search_commits(repo,query=prepare_search_query("missing",author="Борис")).commits
    legacy=svc.search_commits(repo,query="MIX[X]. \\E")
    assert {c.hash for c in legacy.commits}=={low_out,lower,wrong_author,upper,high_out,unrelated}
    with pytest.raises(BranchPairUnavailable):
        svc.prepare_advanced_search(repo,SearchFilters(branch_ref="refs/remotes/origin/HEAD"))
    assert frozen(git,path)==before


def fast_import_history(path,git,*,count=201,branch=PAGED):
    """Build long real ancestry in one isolated fast-import, no 201 processes."""
    stamp,_=search_date_bounds(DAY,DAY)
    stream=bytearray()
    for i in range(1,count+1):
        message=f"pagehit {i:03}\n".encode()
        stream.extend(f"commit {branch}\nmark :{i}\nauthor Filter Person <filter@example.invalid> {stamp+i} +0000\n"
                      f"committer Clock <clock@example.invalid> {stamp+i} +0000\ndata {len(message)}\n".encode())
        stream.extend(message+b"\n")
        if i>1:
            stream.extend(f"from :{i-1}\n".encode())
        stream.extend(b"\n")
    GitRunner(os.environ.get("GIT_FIXTURE_EXECUTABLE", "git")).run(
        ["fast-import","--quiet"],cwd=path,stdin_data=bytes(stream),timeout=60)
    return git(path,"rev-list","--reverse",branch,"--").splitlines()


def test_100_101_201_and_fixed_branch_snapshot_after_ref_moves(make_repo,git,reader,monkeypatch):
    path=make_repo();created=fast_import_history(path,git)
    assert len(created)==201
    git(path,"tag","foreign",git(path,"rev-parse","HEAD").strip())
    before=frozen(git,path);repo,svc=service(path,reader)
    calls=[];run=reader.run_bytes
    monkeypatch.setattr(reader,"run_bytes",lambda args,**kw:(calls.append(tuple(args)),run(args,**kw))[1])
    filters=SearchFilters(text="pagehit",author="filter@example.invalid",date_from=DAY,date_to=DAY,branch_ref=PAGED)
    q=svc.prepare_advanced_search(repo,filters)
    p1=svc.search_commits(repo,query=q)
    assert len(p1.commits)==100 and p1.has_more and q.branch_oid==created[-1]
    assert frozen(git,path)==before
    git(path,"update-ref",PAGED,created[99])
    changed=frozen(git,path)
    p2=svc.search_commits(repo,query=q,skip=100)
    p3=svc.search_commits(repo,query=q,skip=200)
    assert (len(p2.commits),len(p3.commits))==(100,1) and p2.has_more and not p3.has_more
    assert [c.hash for c in (*p1.commits,*p2.commits,*p3.commits)]==created[::-1]
    assert sum("for-each-ref" in args for args in calls)==1
    logs=[args for args in calls if "log" in args]
    assert len(logs)==3 and all(q.branch_oid in args and "HEAD" not in args and "--tags" not in args
                                and "--branches" not in args and "--max-count=101" in args for args in logs)
    assert "--skip=100" in logs[1] and "--skip=200" in logs[2]
    assert frozen(git,path)==changed

    exact=svc.prepare_advanced_search(repo,filters)
    assert exact.branch_oid==created[99]
    page=svc.search_commits(repo,query=exact)
    assert len(page.commits)==100 and not page.has_more
    git(path,"update-ref",PAGED,created[100])
    plus=svc.prepare_advanced_search(repo,filters)
    page=svc.search_commits(repo,query=plus)
    assert len(page.commits)==100 and page.has_more
    assert len(svc.search_commits(repo,query=plus,skip=100).commits)==1


def test_local_only_guard_and_single_ref_validation(make_repo,git,reader):
    path=make_repo();repo,svc=service(path,reader)
    head=git(path,"rev-parse","HEAD").strip()
    git(path,"update-ref",BRANCH,head)
    assert svc.prepare_advanced_search(repo,SearchFilters(branch_ref=BRANCH)).branch_oid==head
    with pytest.raises(BranchPairUnavailable):
        svc.prepare_advanced_search(repo,SearchFilters(branch_ref="refs/heads/absent"))
    git(path,"config","remote.origin.promisor","true")
    before=frozen(git,path)
    modern=reader.run(["--no-lazy-fetch","--version"],cwd=path,check=False).returncode==0
    if modern:
        q=svc.prepare_advanced_search(repo,SearchFilters(branch_ref=BRANCH))
        assert svc.search_commits(repo,query=q).commits
    else:
        with pytest.raises(GitLocalReadUnavailable):
            svc.prepare_advanced_search(repo,SearchFilters(branch_ref=BRANCH))
        with pytest.raises(GitLocalReadUnavailable):
            svc.search_commits(repo,query="commit")
    assert frozen(git,path)==before
