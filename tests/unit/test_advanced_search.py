"""Canonical filter preparation, exact argv and fixed search pagination."""
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from types import SimpleNamespace
import pytest

from git_visualizer.application.errors import (
    InvalidSearchQueryError, SEARCH_QUERY_EMPTY, SEARCH_QUERY_MULTILINE, SEARCH_QUERY_NUL,
    SEARCH_QUERY_TOO_LONG, SEARCH_QUERY_DATES, SEARCH_QUERY_BRANCH, SEARCH_QUERY_INVALID,
)
from git_visualizer.application.services.history_service import (
    HistoryService, prepare_search_query, search_date_bounds,
)
from git_visualizer.domain.models.search import SearchFilters, SearchQuery
from git_visualizer.infrastructure.git.git_repository import GitRepository, build_history_arguments
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError, GitOutputParseError, GitReadLimitError, SearchPcreUnavailable,
    BranchPairUnavailable,
)
from git_visualizer.infrastructure.git.branch_comparison import resolve_ref_tip

OID="a"*40
REF="refs/remotes/origin/feature"
SEP="__testsep__"


def argv(query, *, skip=0):
    return build_history_arguments(include_head=True,limit=101,skip=skip,separator=SEP,search=query)


def test_combined_ascii_stays_fixed_and_order():
    query=prepare_search_query("  message.*[] ",author=" name[a]+$ ")
    assert query.text=="message.*[]" and query.author=="name[a]+$"
    assert not query.is_regexp
    assert argv(query)[:10]==["log","--branches","--remotes","--tags","HEAD","--topo-order",
                             "--grep=message.*[]","--author=name[a]+$","--fixed-strings","--regexp-ignore-case"]


@pytest.mark.parametrize("msg,author,mp,ap",[
    ("mix[x].\\E","БОРИС",r"\Qmix[x].\E\\E\Q\E",r"\QБОРИС\E"),
    ("Ошибка","a.*[x]\\E",r"\QОшибка\E",r"\Qa.*[x]\E\\E\Q\E"),
])
def test_one_unicode_filter_quotes_both_including_embedded_end(msg,author,mp,ap):
    query=prepare_search_query(msg,author=author)
    assert query.is_regexp
    assert (query.pattern,query.author_pattern)==(mp,ap)
    args=argv(query)
    assert "--fixed-strings" not in args and args.count("--perl-regexp")==1
    assert "--grep="+mp in args and "--author="+ap in args


def test_author_only_and_date_only_and_branch_only():
    author=prepare_search_query("",author="Mail+name@example.org")
    assert "--grep=" not in " ".join(argv(author))
    assert "--author=Mail+name@example.org" in argv(author)
    day=date(2024,5,6)
    date_only=prepare_search_query("",date_from=day,date_to=day,zone=timezone.utc)
    args=argv(date_only)
    assert not any(x.startswith(("--grep","--author","--perl","--fixed","--regexp")) for x in args)
    assert args[6:8]==[f"--since=@{date_only.since}",f"--until=@{date_only.until}"]
    branch=prepare_search_query("",branch_ref=REF,branch_oid=OID)
    args=argv(branch)
    assert args[:4]==["log",OID,"--topo-order","--max-count=101"]
    assert not any(x in args for x in ("HEAD","--branches","--remotes","--tags","--all"))
    assert "--decorate-refs=refs/tags/" in args # decorations unchanged


def test_full_argv_fixed_branch_skip_date_order_format():
    day=date(2024,5,6)
    q=prepare_search_query("x",author="y",date_from=day,date_to=day,
                           branch_ref=REF,branch_oid=OID,zone=timezone.utc)
    args=argv(q,skip=200)
    assert args[:11]==["log",OID,"--topo-order","--grep=x","--author=y","--fixed-strings",
                      "--regexp-ignore-case",f"--since=@{q.since}",f"--until=@{q.until}",
                      "--skip=200","--max-count=101"]
    assert args[-1]=="--" and "-z" in args and args[-2].startswith("--format=")
    assert "--skip=0" not in argv(q)


class Eastern2024(tzinfo):
    """Deterministic midnight offsets on the two 2024 DST transition days."""
    def utcoffset(self, dt):
        return timedelta(hours=-4 if date(2024,3,11)<=dt.date()<date(2024,11,4) else -5)
    def dst(self, dt):
        return self.utcoffset(dt)+timedelta(hours=5)


@pytest.mark.parametrize("day,duration,start_utc",[
    (date(2024,3,10),23*3600,datetime(2024,3,10,5,tzinfo=timezone.utc)),
    (date(2024,11,3),25*3600,datetime(2024,11,3,4,tzinfo=timezone.utc)),
])
def test_dst_calendar_day_bounds_are_separate_midnights(day,duration,start_utc):
    since,until=search_date_bounds(day,day,zone=Eastern2024())
    assert since==int(start_utc.timestamp()) and until-since+1==duration


def test_system_local_dates_and_open_bounds():
    day=date(2024,5,6)
    start=int(datetime.combine(day,time.min).timestamp())
    end=int(datetime.combine(day+timedelta(days=1),time.min).timestamp())-1
    assert search_date_bounds(day,None)==(start,None)
    assert search_date_bounds(None,day)==(None,end)
    assert search_date_bounds(day,day)==(start,end)
    assert prepare_search_query("",date_from=date(1970,1,1),zone=timezone.utc).since==0
    assert "--since=@0" in argv(prepare_search_query("",date_from=date(1970,1,1),zone=timezone.utc))


@pytest.mark.parametrize("message,kw,reason",[
    ("",{},SEARCH_QUERY_EMPTY),
    ("  ",{"author":"   "},SEARCH_QUERY_EMPTY),
    ("bad\0msg",{},SEARCH_QUERY_NUL),("ok",{"author":"bad\0mail"},SEARCH_QUERY_NUL),
    ("x\n",{},SEARCH_QUERY_MULTILINE),("x",{"author":"\rname"},SEARCH_QUERY_MULTILINE),
    ("x"*257,{},SEARCH_QUERY_TOO_LONG),("x",{"author":"a"*257},SEARCH_QUERY_TOO_LONG),
    ("",{"date_from":date(2024,5,7),"date_to":date(2024,5,6)},SEARCH_QUERY_DATES),
    ("x",{"date_from":"2024-01-01"},SEARCH_QUERY_DATES),("x",{"date_to":date.max},SEARCH_QUERY_DATES),
    ("",{"branch_ref":"refs/tags/tag","branch_oid":OID},SEARCH_QUERY_BRANCH),
    ("",{"branch_ref":REF},SEARCH_QUERY_BRANCH),("x",{"branch_oid":"123"},SEARCH_QUERY_BRANCH),
])
def test_invalid_filters_rejected_before_git(message,kw,reason):
    with pytest.raises(InvalidSearchQueryError) as caught:
        prepare_search_query(message,**kw)
    assert caught.value.reason==reason


def test_invalid_prepared_query_refused_without_port():
    q=prepare_search_query("x",author="y")
    called=[]
    service=HistoryService(lambda path:called.append(path))
    repo=SimpleNamespace(path=Path("repo"))
    for bad in (replace(q,pattern=".*"),replace(q,author_pattern=".*"),
                replace(q,since=10,until=9),replace(q,branch_oid="-oops"),
                replace(q,branch_ref=REF),replace(q,is_regexp=True)):
        with pytest.raises(InvalidSearchQueryError):
            service.search_commits(repo,query=bad)
    assert not called


def test_advanced_prepare_resolves_once_all_pages_use_fixed_value():
    calls=[]
    commits=tuple(range(201))
    class Port:
        def resolve_branch_ref(self,**kw):
            calls.append(("ref",kw));return OID
        def search_commits(self,*,query,limit,skip,timeout):
            calls.append(("page",query,limit,skip,timeout))
            return commits[skip:skip+limit]
    service=HistoryService(lambda _:Port())
    repo=SimpleNamespace(path=Path("repo"))
    with pytest.raises(InvalidSearchQueryError):
        service.prepare_advanced_search(repo,SearchFilters(author="x\0",branch_ref=REF))
    assert not calls
    q=service.prepare_advanced_search(repo,SearchFilters(text="hit",author="test",branch_ref=REF))
    a=service.search_commits(repo,query=q)
    b=service.search_commits(repo,query=q,skip=100)
    c=service.search_commits(repo,query=q,skip=200)
    assert (len(a.commits),len(b.commits),len(c.commits))==(100,100,1)
    assert (a.has_more,b.has_more,c.has_more)==(True,True,False)
    assert a.commits+b.commits+c.commits==commits
    assert calls[0]==("ref",{"ref":REF,"timeout":120.0})
    assert all(call[1] is q and call[2]==101 for call in calls[1:])
    assert [call[3] for call in calls[1:]]==[0,100,200]


def test_exact_branch_ref_parser_refuses_alias():
    raw=(REF.encode()+b"\0"+OID.encode()+b"\0\0\n"+
         b"refs/remotes/origin/HEAD\0"+OID.encode()+b"\0"+REF.encode()+b"\0\n")
    assert resolve_ref_tip(raw,REF)==OID
    with pytest.raises(BranchPairUnavailable):
        resolve_ref_tip(raw,"refs/remotes/origin/HEAD")


@pytest.mark.parametrize("raw,expected",[(b"bad",GitOutputParseError),(b"\0"*102,GitReadLimitError)])
def test_raw_search_response_must_be_complete_and_bounded(monkeypatch,raw,expected):
    calls=[]
    class Reader:
        def __init__(self,*args):pass
        def run(self,args,*,limit,check=True):
            calls.append(args)
            if args[0] == "rev-parse":
                return SimpleNamespace(stdout=OID.encode()+b"\n",command=tuple(args),returncode=0)
            return SimpleNamespace(stdout=raw,command=tuple(args),returncode=0)
    monkeypatch.setattr("git_visualizer.infrastructure.git.git_repository.LocalObjectReader",Reader)
    git=GitRepository(None,Path("repo"))
    with pytest.raises(expected):
        git.search_commits(query=prepare_search_query("",branch_oid=OID),limit=101,skip=0,timeout=120)
    assert calls[0]==["rev-parse","--verify","-q","HEAD"]
    assert len(calls)==2 and calls[1][:3]==["log",OID,"--topo-order"]


def test_no_pcre_is_explicit_failure_without_fallback(monkeypatch):
    calls=[]
    class Reader:
        def __init__(self,*args):pass
        def run(self,args,*,limit,check=True):
            calls.append(args)
            if args[0] == "rev-parse":
                return SimpleNamespace(stdout=OID.encode()+b"\n",command=tuple(args),returncode=0)
            raise GitCommandError(128,command=tuple(args),
                stderr="fatal: cannot use Perl-compatible regexes when not compiled with USE_LIBPCRE")
    monkeypatch.setattr("git_visualizer.infrastructure.git.git_repository.LocalObjectReader",Reader)
    git=GitRepository(None,Path("repo"))
    with pytest.raises(SearchPcreUnavailable):
        git.search_commits(query=prepare_search_query("",author="Борис",branch_oid=OID),limit=101,skip=0,timeout=120)
    assert len(calls)==2 and "--perl-regexp" in calls[1]
    with pytest.raises(GitCommandError):
        git.search_commits(query=prepare_search_query("ascii",branch_oid=OID),limit=101,skip=0,timeout=120)
