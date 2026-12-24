from datetime import timedelta
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.snapshot_service import SnapshotService, decode_file
from git_visualizer.domain.models.snapshot import MAX_BLAME_LINES, SnapshotFileTarget, TreeEntry
from git_visualizer.infrastructure.git.blame import blame_arguments, parse_blame
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError, GitReadLimitError

OID="a"*40
OTHER="b"*40


def block(n, content, *, oid=OID, source=None, group=None, boundary=False):
    header=f"{oid} {source or n} {n}" + (f" {group}" if group is not None else "")
    fields=["author Борис","author-time 1699000000","author-tz +0300","summary summary",
            "committer-time 1699000030",'filename "name\\t\\n.txt"',"future-key anything"]
    if boundary: fields.append("boundary")
    return (header+"\n"+"\n".join(fields)+"\n").encode()+b"\t"+content+b"\n"


def test_exact_argv_and_invalid_inputs():
    assert blame_arguments(OID,"dir/[ab]\t\n.txt")==[
        "--literal-pathspecs","-c","core.quotePath=false","blame","--no-textconv",
        "--line-porcelain","--encoding=UTF-8",OID,"--","dir/[ab]\t\n.txt"]
    for commit,path in [("HEAD","a"),(OID,""),(OID,"../a"),(OID,"a//b"),(OID,"/a"),(OID,"a\0b")]:
        with pytest.raises(ValueError):blame_arguments(commit,path)


def test_lf_porcelain_required_metadata_tabs_bom_and_boundaries():
    raw=block(1,b"\xef\xbb\xbf\tfirst\r",group=2,source=8,boundary=True)+block(
        2,b"second",source=9,boundary=True)+block(3,b"third",oid=OTHER,group=1)
    rows=parse_blame(raw,shallow=True)
    assert [r.number for r in rows]==[1,2,3]
    assert [r.source_number for r in rows]==[8,9,3]
    assert rows[0].raw_content==b"\xef\xbb\xbf\tfirst\r"
    assert rows[1].raw_content==b"second"
    assert rows[0].author=="Борис" and rows[0].summary=="summary"
    assert rows[0].authored_at.utcoffset()==timedelta(hours=3)
    assert [r.boundary for r in rows]==[True,True,False]
    assert all(r.shallow for r in rows)
    assert rows[-1].oid==OTHER


@pytest.mark.parametrize("raw",[
    block(2,b"x"),block(1,b"x")[:-1],block(1,b"x").replace(b"\tx\n",b""),
    block(1,b"x").replace(b"author-time 1699000000\n",b""),
    block(1,b"x").replace(b"+0300",b"+9999"),
    block(1,b"x").replace(b"summary summary",b"summary x\nsummary y"),
    block(1,b"x",group=2),block(1,b"x")+block(1,b"y"),
    block(1,b"x").replace(b"author-time 1699000000",b"author-time notime"),
    b"broken header\n",
])
def test_bad_or_truncated_protocol_rejected(raw):
    with pytest.raises(GitOutputParseError):
        parse_blame(raw)


def test_parser_exact_line_limit():
    data=b"".join(block(n,b"x") for n in range(1,MAX_BLAME_LINES+1))
    assert len(parse_blame(data))==MAX_BLAME_LINES
    with pytest.raises(GitReadLimitError):
        parse_blame(data+block(MAX_BLAME_LINES+1,b"x"))
    with pytest.raises(GitReadLimitError):
        parse_blame(block(1,b"x",group=MAX_BLAME_LINES+1))


def snapshot(data):
    target=SnapshotFileTarget(commit_oid=OID,components=(b"[ab]\t\n.txt",))
    entry=TreeEntry(name="[ab]\t\n.txt",raw_name=target.components[0],mode="100644",
                    type="blob",oid=OTHER,size=len(data))
    return decode_file(target,entry,data)


def test_service_compares_the_previously_read_raw_blob_and_never_rereads():
    view=snapshot(b"\xef\xbb\xbf\tfirst\r\nsecond")
    rows=parse_blame(block(1,b"\xef\xbb\xbf\tfirst\r")+block(2,b"second"))
    calls=[]
    class Port:
        def blame_file(self, **kw):
            calls.append(kw)
            return rows
    svc=SnapshotService(lambda _:Port())
    out=svc.blame_file(SimpleNamespace(path=None),snapshot=view)
    assert out==rows and calls==[{"commit_hash":OID,"path":"[ab]\t\n.txt","timeout":120.0}]
    rows=parse_blame(block(1,b"wrong")+block(2,b"second"))
    with pytest.raises(GitOutputParseError):
        svc.blame_file(SimpleNamespace(path=None),snapshot=view)
    rows=parse_blame(block(1,b"\xef\xbb\xbf\tfirst\r"))
    with pytest.raises(GitOutputParseError):
        svc.blame_file(SimpleNamespace(path=None),snapshot=view)


def test_unsupported_text_and_line_limit_before_git():
    svc=SnapshotService(lambda _:pytest.fail("factory must not run"))
    for data in (b"",b"\0",b"\xff",b"\xef\xbb\xbf"):
        with pytest.raises(ValueError):
            svc.blame_file(None,snapshot=snapshot(data))
    with pytest.raises(GitReadLimitError):
        svc.blame_file(None,snapshot=snapshot(b"\n"*(MAX_BLAME_LINES+1)))
