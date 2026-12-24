"""Projection correctness, no patch building and no invented line numbers."""
import pytest

from git_visualizer.application.services.side_by_side import MAX_SIDE_ROWS, prepare_side_by_side
from git_visualizer.domain.enums import DiffLineType, FileChangeType
from git_visualizer.domain.models import Diff, FileChange

A, B = "a"*40, "b"*40
HEADER = "diff --git a/x b/x\nindex 1234567..7654321 100644\n--- a/x\n+++ b/x\n"
CHANGE = FileChange(path="x", change_type=FileChangeType.MODIFIED)


def project(text, change=CHANGE, **kwargs):
    diff = Diff(path=change.path, old_path=change.old_path, base_commit_hash=A, text=text, **kwargs)
    result = prepare_side_by_side(diff, change, B)
    assert result.text == text and result.partial is None
    return result.side_by_side


def test_unbalanced_context_hunks_no_lf_and_plus_prefix():
    text = HEADER + (
        "@@ -2,5 +7,4 @@\n keep\r\n-old1\n-old2\n-old3\n+++ literal\n"
        "+new2\n last\n\\ No newline at end of file\n"
    )
    pair = project(text)
    assert pair.reason is None and (pair.base_oid,pair.target_oid)==(A,B)
    hunk, context, first, second, third, last = pair.rows
    assert hunk.hunk == "@@ -2,5 +7,4 @@"
    assert context.left.number==2 and context.right.number==7 and context.left.text=="keep\r"
    assert first.left.number==3 and first.right.number==8 and first.right.text=="++ literal"
    assert first.left.kind is DiffLineType.DELETION and first.right.kind is DiffLineType.ADDITION
    assert second.left.number==4 and second.right.number==9
    assert third.left.number==5 and third.right is None
    assert last.left.number==6 and last.right.number==10
    assert last.left.no_final_lf and last.right.no_final_lf


def test_independent_numbers_gaps_and_empty_ranges():
    pair = project(HEADER+"@@ -1 +1,2 @@ section\n-old\n+one\n+two\n"
                           "@@ -8,0 +10,2 @@\n+extra\n+tail\n"
                           "@@ -20,2 +23,0 @@\n-gone\n-gone2\n")
    assert pair.reason is None
    assert [r.hunk for r in pair.rows if r.hunk] == [
        "@@ -1 +1,2 @@ section","@@ -8,0 +10,2 @@","@@ -20,2 +23,0 @@"]
    assert pair.rows[2].left is None and pair.rows[2].right.number==2
    assert pair.rows[4].left is None and pair.rows[4].right.number==10
    assert pair.rows[-1].left.number==21 and pair.rows[-1].right is None


def test_marker_attaches_to_each_change_side_only():
    pair=project(HEADER+"@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n")
    assert pair.reason is None
    assert pair.rows[-1].left.no_final_lf and not pair.rows[-1].right.no_final_lf
    other=project(HEADER+"@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n")
    assert not other.rows[-1].left.no_final_lf and other.rows[-1].right.no_final_lf


@pytest.mark.parametrize("kind,old_path,new_path,patch", [
    (FileChangeType.ADDED,None,"x","new file mode 100644\n--- /dev/null\n+++ b/x\n@@ -0,0 +1 @@\n+new\n"),
    (FileChangeType.DELETED,"x",None,"deleted file mode 100644\n--- a/x\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"),
])
def test_added_deleted(kind,old_path,new_path,patch):
    pair=project("diff --git a/x b/x\n"+patch, FileChange(path="x",change_type=kind))
    assert pair.reason is None
    assert (pair.old_path,pair.new_path)==(old_path,new_path)
    assert (pair.rows[-1].left is None)==(old_path is None)
    assert (pair.rows[-1].right is None)==(new_path is None)


@pytest.mark.parametrize("body", [
    "@@ -1,2 +1 @@\n-old\n+new\n", "@@ -1 +1 @@\n-old\n+new\n+surplus\n",
    "@@ -0 +1 @@\n-old\n+new\n", "@@ -1,0 +1,0 @@\n",
    "@@ -1 +1 @@\n\\ No newline at end of file\n-old\n+new\n",
    "@@ -1,2 +1 @@\n-old\n\\ No newline at end of file\n-old2\n+new\n",
    "@@ -1 +1 @@\n-old\n+new", "@@ -1 +1 @@\n-old\n+new\n@@ -1 +1 @@\n-a\n+b\n",
])
def test_malformed_not_partially_projected(body):
    pair=project(HEADER+body)
    assert pair.reason=="malformed" and not pair.rows


@pytest.mark.parametrize("text,kwargs,reason", [
    ("diff --cc x\n@@@ -1 -1 +1 @@@\n",{},"combined"),
    (HEADER+"@@ -1 +1 @@\n-old\n+new\n"+HEADER,{},"ambiguous"),
    (HEADER+"@@ -1 +1 @@\n-old\n+new\n",{"is_truncated":True},"truncated"),
    ("",{"is_binary":True},"binary"),
    ("diff --git a/x b/x\nold mode 100644\nnew mode 100755\n",{},"no_hunks"),
])
def test_fallbacks(text,kwargs,reason):
    pair=project(text,**kwargs)
    assert pair.reason==reason and not pair.rows


@pytest.mark.parametrize("kind,prefix",[(FileChangeType.RENAMED,"rename"),(FileChangeType.COPIED,"copy")])
def test_exact_rc_pair_with_quoted_names(kind,prefix):
    change=FileChange(path="new [x]\t.txt",old_path="old\n.txt",change_type=kind)
    header='diff --git "a/old\\n.txt" "b/new [x]\\t.txt"\n'
    pair_header=f'{prefix} from "old\\n.txt"\n{prefix} to "new [x]\\t.txt"\n'
    patch='--- "a/old\\n.txt"\n+++ "b/new [x]\\t.txt"\n@@ -1 +1 @@\n-old\n+new\n'
    result=project(header+pair_header+patch,change)
    assert result.reason is None and result.old_path==change.old_path and result.new_path==change.path
    assert project(header+pair_header,change).reason=="no_hunks"
    assert project(header+pair_header.replace('old\\n.txt','wrong')+patch,change).reason=="pair"
    assert project(header+patch,change).reason=="pair"


def test_row_limit_counts_padding_and_gaps():
    n=MAX_SIDE_ROWS-1
    change=FileChange(path="x",change_type=FileChangeType.ADDED)
    header="diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/x\n"
    ok=project(header+f"@@ -0,0 +1,{n} @@\n"+"+\n"*n,change)
    assert ok.reason is None and len(ok.rows)==MAX_SIDE_ROWS
    exceeded=project(header+f"@@ -0,0 +1,{n+1} @@\n"+"+\n"*(n+1),change)
    assert exceeded.reason=="row_limit" and not exceeded.rows
