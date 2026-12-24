from types import SimpleNamespace
import pytest

from git_visualizer.application.services.snapshot_service import SnapshotService, decode_file
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import FileChange
from git_visualizer.domain.models.snapshot import (
    MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, SnapshotFileTarget, TreeEntry, snapshot_change_path,
    validate_snapshot_path,
)
from git_visualizer.infrastructure.git.git_errors import GitReadLimitError
from git_visualizer.infrastructure.git.git_parser import parse_name_status

OID = "a"*40
DIR = "b"*40
BLOB = "c"*40


def entry(name=b"file", mode="100644", oid=BLOB):
    return TreeEntry(name=name.decode(), raw_name=name, mode=mode,
                     type="tree" if mode=="040000" else "blob", oid=oid, size=1)


def target(e=None):
    return SnapshotFileTarget(commit_oid=OID, components=(b"dir",b"file"), entry=e)


def test_lf_copy_and_unicode_only_utf8_bom_crlf():
    raw=b"\xef\xbb\xbf\tfirst\r\nsecond\rline\n"+ "third\u2028split\u2029end".encode()
    got=decode_file(target(),entry(),raw)
    assert got.kind=="text" and got.size==len(raw)
    assert got.text=="\tfirst\nsecond\rline\nthird\u2028split\u2029end"
    assert got.lines==("\tfirst","second\rline","third\u2028split\u2029end")
    assert got.line_count==3
    for data,expected in [(b"x\n",("x",)),(b"x",("x",)),(b"\n",("",)),(b"x\n\n",("x",""))]:
        out=decode_file(target(),entry(),data)
        assert out.lines==expected and out.text.encode()==data


@pytest.mark.parametrize("data,kind", [
    (b"","empty"),(b"\xef\xbb\xbf","bom_only"),(b"abc\0def","non_text"),
    (b"\xff","non_text"),(b"\xff\xfea\0","non_text")
])
def test_unviewable(data,kind):
    got=decode_file(target(),entry(),data)
    assert got.kind==kind and got.size==len(data) and not got.lines


def test_blob_and_line_limits_inclusive():
    for data,expected_kind in [
        (b"x"*MAX_BLOB_BYTES,"text"),(b"x"*(MAX_BLOB_BYTES+1),"too_large"),
        (b"\n"*MAX_SNAPSHOT_LINES,"text"),(b"\n"*(MAX_SNAPSHOT_LINES+1),"too_many_lines"),
        (b"\n"*(MAX_SNAPSHOT_LINES-1)+b"x","text"),
    ]:
        out=decode_file(target(),entry(),data)
        assert out.kind==expected_kind and out.size==len(data)
        if expected_kind=="too_many_lines":
            assert out.line_count==MAX_SNAPSHOT_LINES+1 and out.lines==()


@pytest.mark.parametrize("parts", [(),(b".",),(b"dir",b".."),(b"dir",b""),
    (b"/abs",),(b"C:",b"abs"),(b"nul\0",),(b"\xff",)])
def test_bad_path_before_git(parts):
    service=SnapshotService(lambda _:pytest.fail("factory must not run"))
    with pytest.raises(ValueError):
        service.read_file(None,target=SnapshotFileTarget(commit_oid=OID,components=parts))


def test_raw_name_status_provenance_exact_not_substituted():
    correct="bad\uFFFD".encode()
    raw=b"A\0bad\xff\0R100\0old\0"+correct+b"\0"
    changes=parse_name_status(raw.decode("utf-8",errors="replace"),raw_output=raw)
    assert changes[0].path==changes[1].path
    assert changes[0].raw_path==b"bad\xff"
    assert changes[1].raw_old_path==b"old" and changes[1].raw_path==correct
    with pytest.raises(ValueError):
        snapshot_change_path(changes[0])
    assert snapshot_change_path(changes[1])==(correct,)
    with pytest.raises(ValueError):
        snapshot_change_path(FileChange(path="gone",change_type=FileChangeType.DELETED))
    assert snapshot_change_path(FileChange(path="dir/[ab]\t\n.txt",change_type=FileChangeType.ADDED))==(
        b"dir",b"[ab]\t\n.txt")


def test_exact_tree_walk_and_no_path_fallback():
    calls=[]
    class Port:
        def list_tree(self, *, oid, timeout):
            calls.append(("tree",oid))
            return (entry(b"dir","040000",DIR),) if oid==OID else (entry(),)
        def read_blob(self, *, oid,max_bytes,timeout):
            calls.append(("blob",oid,max_bytes))
            return b"actual\n"
    service=SnapshotService(lambda _:Port())
    repo=SimpleNamespace(path=None)
    out=service.read_file(repo,target=target())
    assert out.text=="actual\n"
    assert calls==[("tree",OID),("tree",DIR),("blob",BLOB,MAX_BLOB_BYTES)]
    calls.clear()
    out=service.read_file(repo,target=target(entry()))
    assert out.lines==("actual",) and calls==[("blob",BLOB,MAX_BLOB_BYTES)]
    calls.clear()
    with pytest.raises(ValueError,match="не найден"):
        service.read_file(repo,target=SnapshotFileTarget(commit_oid=OID,components=(b"wrong",)))
    assert calls==[("tree",OID)]


def test_preflight_actual_limit_and_read_error():
    class Port:
        def read_blob(self, **kw):
            raise GitReadLimitError(MAX_BLOB_BYTES,"bytes",actual=MAX_BLOB_BYTES+19)
    service=SnapshotService(lambda _:Port())
    out=service.read_file(SimpleNamespace(path=None),target=target(entry()))
    assert out.kind=="too_large" and out.size==MAX_BLOB_BYTES+19

def test_menu_raw_collision_and_stale_selection(qt_app):
    from datetime import datetime, timezone
    from dataclasses import replace
    from git_visualizer.domain.models import Commit
    from git_visualizer.presentation.widgets.commit_details_panel import CommitDetailsPanel
    now=datetime(2026,1,1,tzinfo=timezone.utc)
    commit=Commit(hash=OID,short_hash=OID[:7],parent_hashes=(),author_name="A",author_email="a@example.invalid",
                  authored_at=now,committer_name="C",committer_email="c@example.invalid",committed_at=now,
                  subject="root",body="")
    raw=b"A\\0bad\\xff\\0A\\0"+ "bad\ufffd".encode()+b"\\0"
    raw=raw.replace(b"\\0",b"\0").replace(b"\\xff",b"\xff")
    bad,good=parse_name_status(raw.decode("utf-8",errors="replace"),raw_output=raw)
    panel=CommitDetailsPanel()
    try:
        panel.show_commit(commit)
        panel.set_files((bad,good))
        assert panel.files_tree.topLevelItem(0).text(0)!=panel.files_tree.topLevelItem(1).text(0)
        def action(ch):
            return next(a for a in panel.build_files_menu(ch).actions()
                        if a.objectName()=="commit_snapshot_file_action")
        assert not action(bad).isEnabled()
        selected=[]
        panel.snapshot_file_requested.connect(lambda h,c:selected.append((h,c)))
        wanted=action(good)
        assert wanted.isEnabled()
        wanted.trigger()
        assert selected==[(OID,good)]
        panel.show_commit(replace(commit,hash=DIR,short_hash=DIR[:7]))
        wanted.trigger()
        assert len(selected)==1
    finally:
        panel.close()
