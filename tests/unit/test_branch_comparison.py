"""Exact refs and raw comparison protocols, including limits and malformed data."""
from pathlib import Path
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.branch import BranchTip, validate_branch_pair
from git_visualizer.domain.models import ComparedFile, FileChange, Diff
from git_visualizer.infrastructure.git.branch_comparison import (
    MAX_COMPARISON_FILES, REF_PAIR_ARGUMENTS, resolve_ref_pair, parse_comparison_names,
    reconcile_comparison_counts,
)
from git_visualizer.infrastructure.git.git_errors import (
    BranchPairUnavailable, GitOutputParseError, GitReadLimitError,
)

A,B,C = "a"*40, "b"*40, "c"*40
RA = "refs/heads/origin/topic"
RB = "refs/remotes/origin/topic"
RC = "refs/remotes/upstream/topic"


def record(ref, oid, symref=""):
    return ref.encode()+b"\0"+oid.encode()+b"\0"+symref.encode()+b"\0\n"


def test_resolve_pair_exact_order_full_ref_and_alias():
    raw=record(RA,A)+record(RB,B)+record(RC,C)+record("refs/remotes/origin/HEAD",B,RB)
    assert REF_PAIR_ARGUMENTS == ("for-each-ref","--format=%(refname)%00%(objectname)%00%(symref)%00",
                                  "refs/heads/","refs/remotes/")
    assert resolve_ref_pair(raw,(RB,RA))==(B,A)
    assert resolve_ref_pair(raw,(RC,RB))==(C,B)
    with pytest.raises(BranchPairUnavailable):
        resolve_ref_pair(raw,(RA,"refs/remotes/origin/HEAD"))
    with pytest.raises(BranchPairUnavailable):
        resolve_ref_pair(raw,(RA,"refs/heads/gone"))


@pytest.mark.parametrize("refs",[(RA,RA),("main",RB),("refs/tags/tag",RB),("refs/heads/",RB),
                                ("refs/heads/a..b",RB),
                                ("refs/remotes/-remote/main",RB),
                                ("refs/heads/a\n",RB)])
def test_invalid_refs_rejected_before_port(refs):
    called=[]
    svc=BranchService(lambda path:called.append(path))
    with pytest.raises(ValueError):
        svc.resolve_branch_pair(SimpleNamespace(path=Path("x")),refs=refs,timeout=10)
    assert not called


@pytest.mark.parametrize("raw",[
    record(RA,A)+record(RB,B)[:-1],
    record(RA,A)+record(RB,B)[:-2]+b"\n",
    record(RA,A)+record(RA,B)+record(RB,B),
    record(RA,"bad")+record(RB,B),
    record("refs/tags/no",A)+record(RB,B),
])
def test_bad_ref_records_refuse_entire_pair(raw):
    with pytest.raises(GitOutputParseError):
        resolve_ref_pair(raw,(RA,RB))


def test_raw_paths_and_counts_are_exact_for_all_statuses():
    names=(b"A\0added\t\n\0D\0deleted\0M\0modified\0T\0typed\0"
           b"R000\0old\xff\0new\xff\0C100\0source\0copy\0M\0binary\0")
    counts=(b"1\t0\tadded\t\n\0"+"0\t2\tdeleted\0".encode()+b"3\t4\tmodified\0"
            b"0\t0\ttyped\0"+"5\t6\t\0".encode()+b"old\xff\0new\xff\0"
            b"0\t0\t\0source\0copy\0-\t-\tbinary\0")
    changes=parse_comparison_names(names)
    result=reconcile_comparison_counts(changes,counts)
    assert [c.change.change_type for c in result]==[
        FileChangeType.ADDED,FileChangeType.DELETED,FileChangeType.MODIFIED,FileChangeType.TYPE_CHANGED,
        FileChangeType.RENAMED,FileChangeType.COPIED,FileChangeType.MODIFIED]
    assert result[4].change.raw_old_path==b"old\xff" and result[4].change.raw_path==b"new\xff"
    assert result[4].additions==5 and result[4].deletions==6
    assert result[-1].is_binary and result[-1].additions is None


@pytest.mark.parametrize("names",[
    b"M\0x",b"R\0a\0b\0",b"C101\0a\0b\0",b"Rbad\0a\0b\0",
    b"R100\0a\0",b"C100\0a\0a\0",b"M\0\0",b"X\0a\0",b"M2\0a\0",
    b"M\0same\0A\0same\0",
])
def test_bad_name_records_refused(names):
    with pytest.raises(GitOutputParseError):
        parse_comparison_names(names)


@pytest.mark.parametrize("counts",[
    b"1\t2\tone", b"1\t2\ttwo\0", b"1\t2\tone\0", b"1\t2\tone\0" b"1\t2\twrong\0",
    b"-\t2\tone\0" b"0\t0\ttwo\0", b"-1\t2\tone\0" b"0\t0\ttwo\0",
    b"0\t0\tone\0" b"0\t0\ttwo\0" b"0\t0\textra\0",
])
def test_bad_numstat_counts_paths_order_refused(counts):
    changes=parse_comparison_names(b"M\0one\0M\0two\0")
    with pytest.raises(GitOutputParseError):
        reconcile_comparison_counts(changes,counts)


def test_rc_pair_and_raw_byte_mismatch_even_if_display_could_match():
    changes=parse_comparison_names(b"C100\0old\xff\0new\xff\0")
    for counts in (b"0\t0\t\0new\xff\0old\xff\0",b"0\t0\tnew\xff\0",
                   b"0\t0\t\0old\xfe\0new\xff\0",b"0\t0\t\0old\xff\0new\xfe\0"):
        with pytest.raises(GitOutputParseError):
            reconcile_comparison_counts(changes,counts)


def test_limits_empty_and_exactly_ten_thousand():
    assert reconcile_comparison_counts(parse_comparison_names(b""),b"")==()
    names=b"".join(f"M\0f{i}\0".encode() for i in range(MAX_COMPARISON_FILES))
    counts=b"".join(f"1\t2\tf{i}\0".encode() for i in range(MAX_COMPARISON_FILES))
    assert len(reconcile_comparison_counts(parse_comparison_names(names),counts))==MAX_COMPARISON_FILES
    with pytest.raises(GitReadLimitError) as caught:
        parse_comparison_names(names+b"A\0extra\0")
    assert caught.value.unit=="files" and caught.value.limit==MAX_COMPARISON_FILES


def test_services_resolve_once_and_reuse_fixed_comparison_and_detail():
    calls=[]
    class Port:
        def resolve_branch_pair(self,**kw):
            calls.append(("refs",kw));return A,B
        def get_commit_comparison_files(self,**kw):
            calls.append(("files",kw))
            return (ComparedFile(change=FileChange(path="x",change_type=FileChangeType.MODIFIED),
                                 additions=1,deletions=1),)
        def get_commit_comparison_diff(self,**kw):
            calls.append(("diff",kw))
            return Diff(path="x",base_commit_hash=A,text="diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n")
    repo=SimpleNamespace(path=Path("repo")); port=Port()
    branch=BranchService(lambda _:port); diff=DiffService(lambda _:port)
    a,b=branch.resolve_branch_pair(repo,refs=(RA,RB),timeout=7)
    result=diff.compare_branch_tips(repo,BranchTip(ref_name=RA,hash=a),BranchTip(ref_name=RB,hash=b),timeout=7)
    pair=diff.get_comparison_diff(repo,result.base,result.target,result.comparison.files[0].change,timeout=7)
    assert pair.side_by_side.reason is None
    assert calls==[("refs",{"refs":(RA,RB),"timeout":7}),
                   ("files",{"base_hash":A,"target_hash":B,"timeout":7}),
                   ("diff",{"base_hash":A,"target_hash":B,"path":"x","old_path":None,"max_chars":200000,"timeout":7})]


def test_identical_oid_branch_pair_skips_git_but_graph_same_commit_stays_rejected():
    called=[]
    service=DiffService(lambda p:called.append(p))
    repo=SimpleNamespace(path=Path("repo"))
    a,b=BranchTip(ref_name=RA,hash=A),BranchTip(ref_name=RB,hash=A)
    result=service.compare_branch_tips(repo,a,b)
    assert not result.comparison.files and result.comparison.summary.changed_files==0 and not called
    with pytest.raises(ValueError):
        service.compare_commits(repo,a,a)
    with pytest.raises(ValueError):
        service.compare_branch_tips(repo,a,a)
    assert not called

@pytest.mark.parametrize("path",["/absolute","C:/absolute","dir/../x","./x","x//y","x\0y",""])
def test_invalid_historical_path_no_git(path):
    called=[]
    diff=DiffService(lambda p:called.append(p))
    repo=SimpleNamespace(path=Path("repo"))
    a,b=BranchTip(ref_name=RA,hash=A),BranchTip(ref_name=RB,hash=B)
    with pytest.raises(ValueError):
        diff.get_comparison_diff(repo,a,b,FileChange(path=path,change_type=FileChangeType.MODIFIED))
    assert not called

def test_branch_ref_provenance_distinguishes_real_replacement_character():
    from git_visualizer.infrastructure.git.git_parser import parse_branches
    a = b"refs/heads/bad\xff"
    b = "refs/heads/bad\ufffd".encode()
    raw = b"".join(name+b"\0"+A.encode()+b"\0 \0\0\n" for name in (a,b))
    invalid, valid = parse_branches(raw.decode("utf-8",errors="replace"),raw_output=raw)
    assert invalid.name == valid.name and invalid.raw_ref_name==a and valid.raw_ref_name==b
    assert not invalid.is_comparable and valid.is_comparable
    assert resolve_ref_pair(record(valid.ref_name,A)+record(RB,B),(valid.ref_name,RB))==(A,B)
